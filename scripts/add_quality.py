#!/usr/bin/env python3
"""
add_quality.py — append/refresh the computed `quality` column on a section CSV.

This is a one-off batch pass for an existing manifest. Normal scans already
compute quality automatically (app/scanner.py); use this only to (re)stamp a
CSV without rescanning — e.g. after tweaking the thresholds in app/quality.py.

Quality is derived from each row's own metadata (resolution, video_bitrate,
codec, fps) by the shared scorer in app.quality, so it always matches what a
live scan would produce.

Usage:
    python scripts/add_quality.py                  # defaults to data/sections/A.csv
    python scripts/add_quality.py path/to/file.csv
The original file is backed up to <name>.bak before being overwritten.
Re-running updates the existing `quality` column in place (idempotent).
"""

import csv
import os
import shutil
import sys

# allow `from app.quality import ...` when run from anywhere
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.quality import compute_quality  # noqa: E402


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    default = os.path.join(here, "..", "data", "sections", "A.csv")
    path = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else default)

    if not os.path.exists(path):
        sys.exit(f"File not found: {path}")

    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))

    if not rows:
        sys.exit("CSV is empty.")

    header = rows[0]

    def col(name):
        try:
            return header.index(name)
        except ValueError:
            sys.exit(f"Required column '{name}' not found in header.")

    i_res, i_codec, i_fps, i_br = (
        col("resolution"), col("codec"), col("fps"), col("video_bitrate"),
    )
    i_size, i_dur, i_abr = col("size_bytes"), col("duration"), col("audio_bitrate")

    if "quality" in header:
        i_q = header.index("quality")
    else:
        i_q = len(header)
        header.append("quality")

    def cell(row, idx):
        return row[idx] if idx < len(row) else ""

    counts = {}
    for row in rows[1:]:
        while len(row) <= i_q:  # pad short rows
            row.append("")
        try:
            size = int(cell(row, i_size) or 0)
        except ValueError:
            size = 0
        tier = compute_quality(
            cell(row, i_res), cell(row, i_br), cell(row, i_codec), cell(row, i_fps),
            size_bytes=size, duration=cell(row, i_dur),
            audio_bitrate=cell(row, i_abr),
        )
        row[i_q] = tier
        counts[tier] = counts.get(tier, 0) + 1

    backup = path + ".bak"
    shutil.copy2(path, backup)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(rows)

    total = sum(counts.values())
    print(f"Updated {total} rows in {path}")
    print(f"Backup saved to {backup}")
    print("Quality distribution:")
    for tier in ["Reference", "Pristine", "Standard", "Lossy", "Unknown"]:
        if tier in counts:
            n = counts[tier]
            print(f"  {tier:<10} {n:>6}  ({n / total * 100:4.1f}%)")


if __name__ == "__main__":
    main()
