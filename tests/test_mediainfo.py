"""Tests for stdlib image header parsing in app.mediainfo.

These build tiny but valid file headers in a temp dir — no real media needed,
no third-party libraries, and ffprobe is not required.
Run:  python tests/test_mediainfo.py
"""
from __future__ import annotations

import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import mediainfo  # noqa: E402


def _png(w: int, h: int) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_len = struct.pack(">I", 13)
    ihdr = b"IHDR" + struct.pack(">II", w, h) + b"\x08\x06\x00\x00\x00"
    return sig + ihdr_len + ihdr + b"\x00\x00\x00\x00"


def _gif(w: int, h: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00" * 4


def _bmp(w: int, h: int) -> bytes:
    header = bytearray(b"BM" + b"\x00" * 24)
    struct.pack_into("<i", header, 18, w)
    struct.pack_into("<i", header, 22, h)
    return bytes(header)


def _jpeg(w: int, h: int) -> bytes:
    # SOI + SOF0 with precision/height/width, enough for the parser
    return b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", h, w) + b"\x00" * 8


def _webp_vp8x(w: int, h: int) -> bytes:
    body = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00"
    body += struct.pack("<I", w - 1)[:3] + struct.pack("<I", h - 1)[:3]
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cases = [
            ("a.png", "png", _png(800, 600), "800x600", "PNG"),
            ("a.gif", "gif", _gif(120, 90), "120x90", "GIF"),
            ("a.bmp", "bmp", _bmp(64, 48), "64x48", "BMP"),
            ("a.jpg", "jpg", _jpeg(1920, 1080), "1920x1080", "JPEG"),
            ("a.webp", "webp", _webp_vp8x(256, 144), "256x144", "WEBP"),
        ]
        for name, ext, data, exp_res, exp_codec in cases:
            p = root / name
            p.write_bytes(data)
            res, codec = mediainfo.probe(p, ext)
            assert res == exp_res, f"{name}: resolution {res!r} != {exp_res!r}"
            assert codec == exp_codec, f"{name}: codec {codec!r} != {exp_codec!r}"
            print(f"✓ {name}: {res} {codec}")

        # non-media returns blanks, never raises
        txt = root / "note.txt"
        txt.write_text("hi", encoding="utf-8")
        assert mediainfo.probe(txt, "txt") == ("", "")
        assert not mediainfo.is_media("txt")
        assert mediainfo.is_media("mp4")
        print("✓ non-media returns ('', '')")

    print("\nMEDIAINFO TESTS PASSED")


if __name__ == "__main__":
    run()
