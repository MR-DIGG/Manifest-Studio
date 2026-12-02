"""Tests for the quality scorer in app.quality.

Pure arithmetic on metadata strings — no files, no ffprobe.
Run:  python tests/test_quality.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.quality import compute_quality  # noqa: E402


def run() -> None:
    cases = [
        # (resolution, video_bitrate, codec, fps, expected)
        # disc-grade
        ("1920x1080", "30 Mbps", "h264", "23.98", "Reference"),
        ("3840x2160", "60 Mbps", "hevc", "24", "Reference"),
        # transparency band
        ("1920x1080", "12 Mbps", "h264", "24", "Pristine"),
        ("1920x1080", "6 Mbps", "av1", "24", "Pristine"),    # codec efficiency
        # solid compressed HD
        ("1920x800", "2.0 Mbps", "hevc", "23.98", "Good"),   # efficient + scope
        ("1920x1080", "8000 kbps", "h264", "24", "Good"),    # kbps parsing
        ("3840x2160", "10 Mbps", "hevc", "24", "Good"),      # compressed 4K
        # the normal okay bulk (~2 Mbps 1080p) -> Standard
        ("1920x1080", "2.0 Mbps", "h264", "24", "Standard"),
        ("1920x800", "2.2 Mbps", "h264", "23.98", "Standard"),
        ("1920x1080", "2.0 Mbps", "hevc", "24", "Standard"),
        # visibly soft -> Low
        ("1920x1080", "1.6 Mbps", "h264", "24", "Low"),
        ("1920x1080", "1.2 Mbps", "hevc", "24", "Low"),      # hevc saves it from Poor
        ("3840x2160", "4 Mbps", "hevc", "24", "Low"),
        # terrible (the ~800 MB flicks) -> Poor
        ("1920x1080", "1.2 Mbps", "h264", "24", "Poor"),
        ("1920x1080", "1.0 Mbps", "h264", "24", "Poor"),
        # resolution floor: 720p / SD forced to Poor regardless of bitrate
        ("1280x720", "8 Mbps", "h264", "24", "Poor"),
        ("624x352", "1.0 Mbps", "mpeg4", "29.97", "Poor"),
        # genuine 1080p variants stay above the floor
        ("1440x1080", "25 Mbps", "h264", "24", "Reference"),  # 4:3 full height
        ("1920x720", "20 Mbps", "h264", "24", "Reference"),   # scope, not 720p
        # fractional fps string
        ("1920x1080", "30 Mbps", "h264", "24000/1001", "Reference"),
        # unparseable -> Unknown
        ("1920x1080", "", "h264", "24", "Unknown"),
        ("", "10 Mbps", "h264", "24", "Unknown"),
        ("1920x1080", "10 Mbps", "h264", "", "Unknown"),
    ]
    for res, br, codec, fps, expected in cases:
        got = compute_quality(res, br, codec, fps)
        assert got == expected, (
            f"{res} {br} {codec} {fps}: got {got!r}, expected {expected!r}"
        )
        print(f"✓ {res:<11} {br:<10} {codec:<6} -> {got}")

    # --- size/duration fallback (mkv/avi with no stream bitrate) --------
    # (res, codec, fps, size_bytes, duration, audio_bitrate, expected)
    fb_cases = [
        # 47 Meters Down: 1.5 GB, 90:05, ac3 320k -> ~1.9 Mbps video
        ("1920x808", "h264", "23.98", 1_504_811_946, "1:30:05", "320 kbps", "Standard"),
        # 1UP: 4.8 GB 4K HEVC, 1:40:33, no audio rate -> ~6.3 Mbps video
        ("3840x2160", "hevc", "23.98", 4_817_581_758, "1:40:33", "", "Standard"),
        # no duration -> cannot estimate -> Unknown
        ("1920x1080", "h264", "24", 1_000_000_000, "", "", "Unknown"),
        # no size -> Unknown
        ("1920x1080", "h264", "24", 0, "1:30:00", "", "Unknown"),
        # SD floor wins even when the duration is unusable (no bitrate possible)
        ("720x400", "h264", "23.96", 732_962_816, "Unknown", "", "Poor"),
    ]
    for res, codec, fps, size, dur, abr, expected in fb_cases:
        got = compute_quality(res, "", codec, fps, size_bytes=size,
                              duration=dur, audio_bitrate=abr)
        assert got == expected, (
            f"fallback {res} {size}B {dur}: got {got!r}, expected {expected!r}"
        )
        print(f"✓ fallback {res:<11} {size:>13}B {dur:<8} -> {got}")

    # a present stream bitrate must win over the size estimate
    assert compute_quality("1920x1080", "2.0 Mbps", "h264", "24",
                           size_bytes=999, duration="0:10") == "Standard"
    print("✓ stream bitrate overrides size estimate")

    print("\nQUALITY TESTS PASSED")


if __name__ == "__main__":
    run()
