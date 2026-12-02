"""Tests for the pure helpers in gui.quality_view (no display needed).

Run:  python tests/test_quality_view.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import FileEntry  # noqa: E402
from gui.quality_view import (  # noqa: E402
    _clean_title, codec_label, data_rate, find_loose_subs, resolution_label,
    squarify,
)


def _entry(name: str, ext: str, directory: str = "D:/films", size: int = 1000):
    return FileEntry(id=name, current_dir=directory, current_name=name,
                     ext=ext, size_bytes=size)


def run() -> None:
    # --- squarify -------------------------------------------------------
    W, H = 10.0, 10.0
    areas = [40.0, 30.0, 20.0, 10.0]  # already scaled: sum == W*H
    rects = squarify(areas, 0, 0, W, H)
    assert len(rects) == len(areas)
    covered = 0.0
    for (x, y, w, h) in rects:
        assert x >= -1e-6 and y >= -1e-6
        assert x + w <= W + 1e-6 and y + h <= H + 1e-6
        covered += w * h
    assert abs(covered - W * H) < 1.0, covered
    assert squarify([], 0, 0, 10, 10) == []
    print("✓ squarify: right count, in bounds, fills the box")

    # bigger area -> larger-or-equal rect (monotonic with value)
    assert rects[0][2] * rects[0][3] >= rects[-1][2] * rects[-1][3]
    print("✓ squarify: larger value -> larger block")

    # --- find_loose_subs ------------------------------------------------
    entries = [
        _entry("Inception.mkv", "mkv"),
        _entry("Inception.srt", "srt"),
        _entry("Inception.en.srt", "srt"),
        _entry("Orphan Movie.srt", "srt"),
        _entry("Heat.mp4", "mp4", "D:/more"),
        _entry("Heat.eng.srt", "srt", "D:/more"),
        _entry("notes.txt", "txt"),  # ignored: not a subtitle
    ]
    subs = find_loose_subs(entries)
    by_name = {s["sub"].current_name: s for s in subs}

    assert len(subs) == 4, [s["sub"].current_name for s in subs]
    assert by_name["Inception.srt"]["matched"]
    assert by_name["Inception.en.srt"]["matched"]
    assert by_name["Heat.eng.srt"]["matched"]            # matched across folder
    assert not by_name["Orphan Movie.srt"]["matched"]    # no video -> orphan
    print("✓ find_loose_subs: matches sidecars, flags orphans, ignores non-subs")

    # title cleanup strips language tokens
    assert by_name["Inception.en.srt"]["title"].lower() == "inception"
    assert by_name["Heat.eng.srt"]["title"].lower() == "heat"
    assert _clean_title("The Matrix.1999.eng.forced") == "The Matrix 1999"
    print("✓ find_loose_subs / _clean_title: language tokens stripped")

    # matched-first ordering
    assert subs[-1]["sub"].current_name == "Orphan Movie.srt"
    print("✓ find_loose_subs: matched sorted before orphans")

    # --- color / size metric helpers ------------------------------------
    v = FileEntry(id="x", current_dir="d", current_name="m.mkv", ext="mkv",
                  codec="hevc", resolution="3840x2160", size_bytes=4_800_000_000,
                  extra={"duration": "1:40:00"})
    assert codec_label(v) == "HEVC"
    assert codec_label(FileEntry(id="y", current_dir="d", current_name="a.mp4",
                                 ext="mp4", codec="h264")) == "H.264"
    assert resolution_label(v) == "4K"
    assert resolution_label(FileEntry(id="z", current_dir="d", current_name="b",
                                      ext="mp4", resolution="1920x800")) == "1080p"
    assert resolution_label(FileEntry(id="w", current_dir="d", current_name="c",
                                      ext="mp4", resolution="640x480")) == "SD"
    assert abs(data_rate(v) - 4_800_000_000 / 6000) < 1.0
    assert data_rate(FileEntry(id="n", current_dir="d", current_name="d",
                               ext="mkv", size_bytes=1000)) == 0.0  # no duration
    print("✓ codec_label / resolution_label / data_rate")

    print("\nQUALITY VIEW TESTS PASSED")


if __name__ == "__main__":
    run()
