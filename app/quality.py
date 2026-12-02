"""Derive a single quality tier from a file's own media metadata.

The tier answers "how close is this file to disc-grade for what it is?" using
bits-per-pixel (bpp) = video_bitrate / (width * height * fps), adjusted for
codec efficiency.  bpp already normalises for resolution, so one scale covers
1080p and 4K alike and letterboxed frames (e.g. 1920x800) are judged on the
pixels they actually use rather than being penalised for black bars.

Tiers (effective, H.264-equivalent bpp).  The scale is deliberately weighted
toward the low end, because a heavily-compressed library clusters in a narrow
1-3 Mbps band; spreading tiers there is what separates a normal compressed file
from a genuinely bad one (the top tiers stay meaningful for any disc-grade files
that get added later).  Approx. H.264 1080p24 bitrate shown for intuition:
    Reference  >= 0.32    ~16 Mbps+   borderline disc
    Pristine   0.18-0.32  ~9-16 Mbps  may be visually lossless
    Good       0.075-0.18 ~3.7-9 Mbps solid compressed HD
    Standard   0.038-0.075 ~1.9-3.7   normal okay compressed (the bulk)
    Low        0.026-0.038 ~1.3-1.9   visibly soft
    Poor       < 0.026    < ~1.3 Mbps badly compressed (tiny files)

A resolution floor forces anything narrower than ``MIN_WIDTH`` (720p and below,
including SD) to ``Poor`` regardless of bitrate.  Inputs that cannot be parsed
yield ``UNKNOWN``.

This is the single source of truth for quality scoring: the scanner calls it on
every scan and ``scripts/add_quality.py`` imports it for one-off CSV passes.
"""
from __future__ import annotations

# --- tunable config --------------------------------------------------------

REFERENCE = "Reference"
PRISTINE = "Pristine"
GOOD = "Good"
STANDARD = "Standard"
LOW = "Low"
POOR = "Poor"
UNKNOWN = "Unknown"

# Effective (H.264-equivalent) bits-per-pixel floors, highest first.
# Weighted toward the low end so the dense 1-3 Mbps cluster spreads out.
THRESHOLDS = [
    (REFERENCE, 0.32),
    (PRISTINE, 0.18),
    (GOOD, 0.075),
    (STANDARD, 0.038),
    (LOW, 0.026),
    # below the last floor -> POOR
]

# Frame width (px) under which a file is forced to LOSSY (720p and below).
# 1400 keeps genuine 1080p content (incl. 4:3 1440x1080) and floors 1280-wide
# 720p plus all SD.
MIN_WIDTH = 1400

# Codec efficiency relative to H.264 (>1 = more efficient: needs less bitrate
# for the same quality, so its bpp counts for more).
CODEC_EFFICIENCY = {
    "av1": 2.0,
    "hevc": 1.5, "h265": 1.5, "x265": 1.5,
    "vp9": 1.4,
    "h264": 1.0, "avc": 1.0, "x264": 1.0,
    "vc1": 0.9,
    "mpeg4": 0.7, "msmpeg4": 0.7, "divx": 0.7, "xvid": 0.7,
    "mpeg2": 0.5, "mpeg2video": 0.5, "mpeg1": 0.5,
}
DEFAULT_EFFICIENCY = 1.0

# When a stream bitrate is missing and we estimate it from file size, knock off
# a little for container/muxing overhead after subtracting the known audio rate.
CONTAINER_OVERHEAD = 0.99

# --- parsing helpers (tolerant of the string forms the scanner stores) ------


def parse_resolution(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    v = value.strip().lower().replace("×", "x")  # unicode multiplication sign
    if "x" not in v:
        return None
    try:
        w, h = v.split("x", 1)
        return int(w), int(h)
    except ValueError:
        return None


def parse_bitrate_bps(value: str) -> float | None:
    """Parse '2.2 Mbps' / '224 kbps' / '1500000' into bits per second."""
    if not value:
        return None
    v = value.strip().lower().replace(",", "")
    try:
        if "mbps" in v or "mb/s" in v:
            return float(v.split("m")[0].strip()) * 1_000_000
        if "kbps" in v or "kb/s" in v:
            return float(v.split("k")[0].strip()) * 1_000
        if "bps" in v:
            return float(v.replace("bps", "").strip())
        return float(v)  # bare number assumed to be bps
    except ValueError:
        return None


def parse_fps(value: str) -> float | None:
    if not value:
        return None
    v = value.strip()
    try:
        if "/" in v:  # e.g. "24000/1001"
            num, den = v.split("/", 1)
            return float(num) / float(den)
        return float(v)
    except (ValueError, ZeroDivisionError):
        return None


def codec_efficiency(value: str) -> float:
    if not value:
        return DEFAULT_EFFICIENCY
    v = value.strip().lower()
    for key, eff in CODEC_EFFICIENCY.items():
        if key in v:
            return eff
    return DEFAULT_EFFICIENCY


def parse_duration(value: str) -> float | None:
    """Parse 'H:MM:SS', 'M:SS', or a bare seconds string into seconds."""
    if not value:
        return None
    v = value.strip()
    if not v:
        return None
    try:
        parts = [float(p) for p in v.split(":")]
    except ValueError:
        return None
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs if secs > 0 else None


def _estimate_video_bps(size_bytes, duration: str, audio_bitrate: str):
    """Estimate video bitrate from container size when no stream rate exists.

    total = size*8 / duration; video ~= (total - audio) * overhead.  Returns
    None if size or duration are unusable.  This is the fallback for Matroska /
    AVI files, whose containers don't expose a per-stream bitrate.
    """
    if not size_bytes:
        return None
    secs = parse_duration(duration)
    if not secs:
        return None
    total = (size_bytes * 8) / secs
    audio = parse_bitrate_bps(audio_bitrate) or 0.0
    video = (total - audio) * CONTAINER_OVERHEAD
    return video if video > 0 else None


# --- the function ----------------------------------------------------------


def compute_quality(
    resolution: str,
    video_bitrate: str,
    codec: str,
    fps: str,
    size_bytes: int | None = None,
    duration: str = "",
    audio_bitrate: str = "",
) -> str:
    """Return one of Reference/Pristine/Good/Standard/Low/Poor, or Unknown.

    The first four arguments are the raw strings stored on a manifest row (e.g.
    resolution="1920x800", video_bitrate="2.2 Mbps", codec="hevc", fps="23.98").

    When ``video_bitrate`` is missing/unparseable (common for Matroska/AVI, whose
    containers don't expose a stream bitrate), the video bitrate is estimated
    from ``size_bytes`` and ``duration`` minus the known ``audio_bitrate`` and a
    small overhead allowance.  Pass those three to enable the fallback; without
    them such files return Unknown.
    """
    res = parse_resolution(resolution)
    if not res:
        return UNKNOWN
    w, h = res
    if w < MIN_WIDTH:  # 720p and below -> bottom tier (bitrate irrelevant)
        return POOR

    f = parse_fps(fps)
    if not f:
        return UNKNOWN

    bps = parse_bitrate_bps(video_bitrate)
    if bps is None:  # no stream bitrate -> estimate from size (mkv/avi)
        bps = _estimate_video_bps(size_bytes, duration, audio_bitrate)
    if bps is None or bps <= 0:
        return UNKNOWN

    pixels_per_sec = w * h * f
    if pixels_per_sec <= 0:
        return UNKNOWN

    eff_bpp = (bps / pixels_per_sec) * codec_efficiency(codec)

    for label, floor in THRESHOLDS:
        if eff_bpp >= floor:
            return label
    return POOR
