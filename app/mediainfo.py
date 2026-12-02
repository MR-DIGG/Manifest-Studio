"""Best-effort media metadata extraction.

Images are read with pure-stdlib header parsing (no decode, no Pillow), and
JPEG/TIFF EXIF is parsed by hand.  Video/audio use ``ffprobe`` *if* ffmpeg is
installed; otherwise their fields are left blank.  Every function is
failure-tolerant and returns an empty result rather than raising, so a bad file
never breaks a scan.

The public surface:

* ``extract(path, ext) -> dict[str, str]`` — the full metadata dict, keyed by
  the column keys in ``models`` (``resolution``/``codec`` plus the extended
  keys).  Missing fields are simply absent from the dict.
* ``probe(path, ext) -> (resolution, codec)`` — the original two-field helper,
  kept for backwards compatibility.
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "bmp", "webp"}
VIDEO_EXTS = {"mp4", "mkv", "mov", "avi", "webm", "m4v", "wmv", "flv", "mpg", "mpeg"}
AUDIO_EXTS = {"mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "wma"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS

_FFPROBE: str | None | bool = False  # cached path; False = not yet checked


# --------------------------------------------------------------------------
def ffprobe_available() -> bool:
    global _FFPROBE
    if _FFPROBE is False:
        _FFPROBE = shutil.which("ffprobe")
    return _FFPROBE is not None


def is_media(ext: str) -> bool:
    return ext.lower().lstrip(".") in MEDIA_EXTS


def extract(path: Path, ext: str) -> dict[str, str]:
    """Return every metadata field we can read for a media file.

    Keys are the column keys defined in ``models`` (``resolution``, ``codec``,
    and the extended keys).  Never raises — a bad file yields ``{}``.
    """
    ext = ext.lower().lstrip(".")
    try:
        if ext in IMAGE_EXTS:
            return _image_meta(Path(path), ext)
        if ext in VIDEO_EXTS or ext in AUDIO_EXTS:
            return _ffprobe_meta(Path(path), want_resolution=ext in VIDEO_EXTS)
    except Exception:  # noqa: BLE001 - never let a bad file break scanning
        return {}
    return {}


def probe(path: Path, ext: str) -> tuple[str, str]:
    """Backwards-compatible ``(resolution, codec)`` helper."""
    meta = extract(path, ext)
    return (meta.get("resolution", ""), meta.get("codec", ""))


# --------------------------------------------------------------------------
# images (stdlib)
# --------------------------------------------------------------------------
def _image_meta(path: Path, ext: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    with open(path, "rb") as f:
        head = f.read(64)

        if ext == "png" or head[:8] == b"\x89PNG\r\n\x1a\n":
            if len(head) >= 26:
                w = int.from_bytes(head[16:20], "big")
                h = int.from_bytes(head[20:24], "big")
                meta["resolution"] = f"{w}x{h}"
                meta["codec"] = "PNG"
                meta["bit_depth"] = str(head[24])
                mode = {0: "Grayscale", 2: "RGB", 3: "Palette",
                        4: "Grayscale+A", 6: "RGBA"}.get(head[25])
                if mode:
                    meta["color_mode"] = mode
                meta["alpha"] = "Yes" if head[25] in (4, 6) else "No"
            return meta

        if ext == "gif" or head[:3] == b"GIF":
            if len(head) >= 10:
                w = int.from_bytes(head[6:8], "little")
                h = int.from_bytes(head[8:10], "little")
                meta["resolution"] = f"{w}x{h}"
                meta["codec"] = "GIF"
            return meta

        if ext == "bmp" or head[:2] == b"BM":
            if len(head) >= 26:
                w = int.from_bytes(head[18:22], "little", signed=True)
                h = int.from_bytes(head[22:26], "little", signed=True)
                meta["resolution"] = f"{abs(w)}x{abs(h)}"
                meta["codec"] = "BMP"
                if len(head) >= 30:  # bit depth is an optional extra read
                    bpp = int.from_bytes(head[28:30], "little")
                    if bpp:
                        meta["bit_depth"] = str(bpp)
            return meta

        if ext == "webp" or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
            res = _webp(head)
            if res:
                meta["resolution"] = res
                meta["codec"] = "WEBP"
            return meta

        if ext in ("jpg", "jpeg") or head[:2] == b"\xff\xd8":
            dims = _jpeg(f)
            if dims:
                meta["resolution"] = f"{dims[0]}x{dims[1]}"
                meta["codec"] = "JPEG"

    # EXIF lives in a JPEG/TIFF APP1 segment — read it with a separate, bounded
    # open so a corrupt tag can never disturb the header parse above.
    if ext in ("jpg", "jpeg"):
        meta.update(_exif(path))
    return meta


def _webp(b: bytes) -> str | None:
    if len(b) < 16:
        return None
    fourcc = b[12:16]
    try:
        if fourcc == b"VP8 " and len(b) >= 30:
            w = int.from_bytes(b[26:28], "little") & 0x3FFF
            h = int.from_bytes(b[28:30], "little") & 0x3FFF
            return f"{w}x{h}"
        if fourcc == b"VP8L" and len(b) >= 25:
            n = int.from_bytes(b[21:25], "little")
            w = (n & 0x3FFF) + 1
            h = ((n >> 14) & 0x3FFF) + 1
            return f"{w}x{h}"
        if fourcc == b"VP8X" and len(b) >= 30:
            w = (b[24] | (b[25] << 8) | (b[26] << 16)) + 1
            h = (b[27] | (b[28] << 8) | (b[29] << 16)) + 1
            return f"{w}x{h}"
    except Exception:  # noqa: BLE001
        return None
    return None


def _jpeg(f) -> tuple[int, int] | None:
    f.seek(0)
    if f.read(2) != b"\xff\xd8":
        return None
    while True:
        byte = f.read(1)
        if not byte:
            return None
        if byte != b"\xff":
            continue
        marker = f.read(1)
        while marker == b"\xff":  # skip fill bytes
            marker = f.read(1)
        if not marker:
            return None
        m = marker[0]
        # standalone markers (no length): RSTn, SOI, EOI, TEM
        if m == 0x01 or 0xD0 <= m <= 0xD9:
            continue
        if m == 0xDA:  # start of scan -> no frame header found
            return None
        length_bytes = f.read(2)
        if len(length_bytes) < 2:
            return None
        length = int.from_bytes(length_bytes, "big")
        # SOF0..SOF15 except DHT(C4), JPG(C8), DAC(CC) carry the dimensions
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            f.read(1)  # sample precision
            h = int.from_bytes(f.read(2), "big")
            w = int.from_bytes(f.read(2), "big")
            return (w, h)
        if length < 2:
            return None
        f.seek(length - 2, 1)


# --------------------------------------------------------------------------
# EXIF (stdlib TIFF/IFD parsing)
# --------------------------------------------------------------------------
_EXIF_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}

_EXIF_MAIN = {0x010F: "camera_make", 0x0110: "camera_model", 0x0112: "orientation"}
_EXIF_SUB = {
    0x829A: "shutter",        # ExposureTime (RATIONAL)
    0x829D: "aperture",       # FNumber (RATIONAL)
    0x8827: "iso",            # ISOSpeedRatings (SHORT)
    0x9003: "date_taken",     # DateTimeOriginal (ASCII)
    0x920A: "focal_length",   # FocalLength (RATIONAL)
    0xA434: "lens",           # LensModel (ASCII)
}
_ORIENT = {1: "Normal", 2: "Mirror H", 3: "180°", 4: "Mirror V",
           5: "Mirror+90°CW", 6: "90° CW", 7: "Mirror+90°CCW", 8: "90° CCW"}


def _exif(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, "rb") as f:
            blob = f.read(256 * 1024)  # EXIF sits near the front of the file
    except OSError:
        return out
    try:
        marker = blob.find(b"Exif\x00\x00")
        if marker < 0:
            return out
        tiff = blob[marker + 6:]
        if len(tiff) < 8:
            return out
        if tiff[:2] == b"II":
            en = "<"
        elif tiff[:2] == b"MM":
            en = ">"
        else:
            return out

        n = len(tiff)

        def u16(off: int) -> int:
            return struct.unpack_from(en + "H", tiff, off)[0]

        def u32(off: int) -> int:
            return struct.unpack_from(en + "I", tiff, off)[0]

        def ascii_at(off: int, count: int) -> str:
            raw = tiff[off:off + max(count, 0)]
            return raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()

        def entries_of(ifd_off: int) -> dict[int, tuple[int, int, int]]:
            res: dict[int, tuple[int, int, int]] = {}
            if ifd_off < 0 or ifd_off + 2 > n:
                return res
            count = u16(ifd_off)
            for k in range(count):
                e = ifd_off + 2 + k * 12
                if e + 12 > n:
                    break
                typ = u16(e + 2)
                size = _EXIF_TYPE_SIZE.get(typ, 0)
                if size == 0:
                    continue
                cnt = u32(e + 4)
                total = size * cnt
                voff = e + 8 if total <= 4 else u32(e + 8)
                res[u16(e)] = (typ, cnt, voff)
            return res

        def long_value(spec: tuple[int, int, int]) -> int | None:
            _typ, _cnt, voff = spec
            if voff < 0 or voff + 4 > n:
                return None
            return u32(voff)

        def rational(off: int) -> tuple[int, int] | None:
            if off < 0 or off + 8 > n:
                return None
            return u32(off), u32(off + 4)

        def scalar(spec: tuple[int, int, int]) -> str:
            typ, cnt, voff = spec
            if voff < 0 or voff > n:
                return ""
            if typ == 2:
                return ascii_at(voff, cnt)
            if typ == 3:
                return str(u16(voff)) if voff + 2 <= n else ""
            if typ == 4:
                return str(u32(voff)) if voff + 4 <= n else ""
            if typ in (5, 10):
                r = rational(voff)
                if not r or r[1] == 0:
                    return ""
                return _num_str(r[0] / r[1])
            return ""

        ifd0 = entries_of(u32(4))

        for tag, key in _EXIF_MAIN.items():
            if tag in ifd0:
                v = scalar(ifd0[tag])
                if key == "orientation":
                    try:
                        v = _ORIENT.get(int(v), v)
                    except ValueError:
                        pass
                if v:
                    out[key] = v

        # DateTime (IFD0) is the fallback if DateTimeOriginal is missing
        dt_fallback = scalar(ifd0[0x0132]) if 0x0132 in ifd0 else ""

        if 0x8769 in ifd0:  # EXIF sub-IFD pointer
            p = long_value(ifd0[0x8769])
            if p is not None:
                sub = entries_of(p)
                for tag, key in _EXIF_SUB.items():
                    if tag not in sub:
                        continue
                    if key == "shutter":
                        v = _shutter(rational(sub[tag][2]))
                    else:
                        v = scalar(sub[tag])
                        if v and key == "aperture":
                            v = "f/" + v
                        elif v and key == "focal_length":
                            v = v + " mm"
                    if v:
                        out[key] = v

        if "date_taken" not in out and dt_fallback:
            out["date_taken"] = dt_fallback

        if 0x8825 in ifd0:  # GPS sub-IFD pointer
            p = long_value(ifd0[0x8825])
            if p is not None:
                coord = _gps(entries_of(p), rational, ascii_at, n)
                if coord:
                    out["gps"] = coord
    except Exception:  # noqa: BLE001 - any malformed tag => no EXIF, never a crash
        return out
    return out


def _num_str(val: float) -> str:
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.3g}"


def _shutter(r: tuple[int, int] | None) -> str:
    if not r or r[0] == 0 or r[1] == 0:
        return ""
    val = r[0] / r[1]
    if val < 1:
        return f"1/{round(r[1] / r[0])} s"
    return f"{_num_str(val)} s"


def _gps(gps, rational, ascii_at, n) -> str:
    def coord(spec) -> float | None:
        typ, cnt, voff = spec
        if typ not in (5, 10) or cnt < 3 or voff + 24 > n:
            return None
        parts = []
        for j in range(3):
            r = rational(voff + j * 8)
            if not r or r[1] == 0:
                return None
            parts.append(r[0] / r[1])
        return parts[0] + parts[1] / 60 + parts[2] / 3600

    if 2 not in gps or 4 not in gps:
        return ""
    lat = coord(gps[2])
    lon = coord(gps[4])
    if lat is None or lon is None:
        return ""
    if 1 in gps and ascii_at(gps[1][2], gps[1][1]).upper().startswith("S"):
        lat = -lat
    if 3 in gps and ascii_at(gps[3][2], gps[3][1]).upper().startswith("W"):
        lon = -lon
    return f"{lat:.5f}, {lon:.5f}"


# --------------------------------------------------------------------------
# video / audio (ffprobe, optional)
# --------------------------------------------------------------------------
def _ffprobe_meta(path: Path, want_resolution: bool) -> dict[str, str]:
    if not ffprobe_available():
        return {}
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=format_name,duration,bit_rate:"
        "format_tags=title,artist,album,genre,date,track:"
        "stream=index,codec_type,codec_name,codec_long_name,profile,width,height,"
        "pix_fmt,avg_frame_rate,r_frame_rate,bit_rate,nb_frames,duration,"
        "sample_rate,channels,channel_layout,display_aspect_ratio,color_space,field_order",
        "-of", "json", str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL,
                             # no console window flashing up per file in the exe
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (subprocess.TimeoutExpired, OSError):
        return {}
    if out.returncode != 0:
        return {}
    try:
        data = json.loads(out.stdout or "{}")
    except json.JSONDecodeError:
        return {}

    meta: dict[str, str] = {}
    fmt = data.get("format", {}) or {}
    streams = data.get("streams", []) or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fname = fmt.get("format_name", "")
    if fname:
        meta["container"] = fname.split(",")[0]
    dur = (fmt.get("duration") or (video or {}).get("duration")
           or (audio or {}).get("duration"))
    d = _fmt_duration(dur)
    if d:
        meta["duration"] = d

    tags = {str(k).lower(): v for k, v in (fmt.get("tags") or {}).items()}
    for key, tag in (("title", "title"), ("artist", "artist"),
                     ("album", "album"), ("genre", "genre")):
        if tags.get(tag):
            meta[key] = str(tags[tag])
    date = tags.get("date") or tags.get("year")
    if date:
        digits = "".join(c for c in str(date)[:4] if c.isdigit())
        meta["year"] = digits or str(date)
    if tags.get("track"):
        meta["track"] = str(tags["track"]).split("/")[0]

    if want_resolution and video:
        w, h = video.get("width"), video.get("height")
        if w and h:
            meta["resolution"] = f"{w}x{h}"
        if video.get("codec_name"):
            meta["codec"] = video["codec_name"]
        if video.get("codec_long_name"):
            meta["codec_long"] = video["codec_long_name"]
        if video.get("profile"):
            meta["profile"] = str(video["profile"])
        if video.get("pix_fmt"):
            meta["pix_fmt"] = video["pix_fmt"]
        fps = _fmt_fps(video.get("avg_frame_rate") or video.get("r_frame_rate"))
        if fps:
            meta["fps"] = fps
        br = _fmt_bitrate(video.get("bit_rate"))
        if br:
            meta["video_bitrate"] = br
        if video.get("nb_frames"):
            meta["frames"] = str(video["nb_frames"])
        if video.get("display_aspect_ratio"):
            meta["aspect"] = video["display_aspect_ratio"]
        if video.get("color_space"):
            meta["color_space"] = video["color_space"]
        fo = video.get("field_order")
        if fo:
            meta["scan_type"] = "Progressive" if fo == "progressive" else "Interlaced"

    if audio:
        if not meta.get("codec") and audio.get("codec_name"):
            meta["codec"] = audio["codec_name"]
        if audio.get("codec_name"):
            meta["audio_codec"] = audio["codec_name"]
        sr = _fmt_sample_rate(audio.get("sample_rate"))
        if sr:
            meta["sample_rate"] = sr
        if audio.get("channels") is not None:
            meta["channels"] = str(audio["channels"])
        if audio.get("channel_layout"):
            meta["channel_layout"] = audio["channel_layout"]
        abr = _fmt_bitrate(audio.get("bit_rate"))
        if abr:
            meta["audio_bitrate"] = abr

    if not meta.get("codec") and streams and streams[0].get("codec_name"):
        meta["codec"] = streams[0]["codec_name"]
    return meta


# --------------------------------------------------------------------------
# value formatting
# --------------------------------------------------------------------------
def _fmt_duration(val) -> str:
    try:
        s = int(round(float(val)))
    except (TypeError, ValueError):
        return ""
    if s < 0:
        return ""
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _fmt_bitrate(val) -> str:
    try:
        b = int(val)
    except (TypeError, ValueError):
        return ""
    if b <= 0:
        return ""
    if b >= 1_000_000:
        return f"{b / 1_000_000:.1f} Mbps"
    return f"{round(b / 1000)} kbps"


def _fmt_sample_rate(val) -> str:
    try:
        hz = int(val)
    except (TypeError, ValueError):
        return ""
    if hz <= 0:
        return ""
    return f"{hz // 1000} kHz" if hz % 1000 == 0 else f"{hz / 1000:.1f} kHz"


def _fmt_fps(frac) -> str:
    if not frac or frac in ("0/0", "0"):
        return ""
    try:
        if "/" in str(frac):
            num, den = str(frac).split("/")
            num, den = float(num), float(den)
            if den == 0:
                return ""
            v = num / den
        else:
            v = float(frac)
    except (ValueError, ZeroDivisionError):
        return ""
    if v <= 0:
        return ""
    return str(int(round(v))) if abs(v - round(v)) < 0.01 else f"{v:.2f}"
