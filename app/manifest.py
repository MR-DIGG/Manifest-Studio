"""Read and write the combined manifest CSV."""
from __future__ import annotations

import csv
from pathlib import Path

from .models import MANIFEST_FIELDNAMES, FileEntry, custom_tag_keys


def read_manifest(path: Path) -> list[FileEntry]:
    """Parse manifest.csv into FileEntry objects (empty list if missing)."""
    if not Path(path).exists():
        return []
    entries: list[FileEntry] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if not (row.get("id") or "").strip():
                continue  # skip blank / malformed rows
            entries.append(FileEntry.from_row(row))
    return entries


def write_manifest(entries: list[FileEntry], path: Path) -> None:
    """Overwrite manifest.csv with the given entries (atomic via temp file)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # base columns + a column for each custom tag present in the data, so
    # app-managed tags (e.g. peak_quality) are stored right in the manifest.
    fieldnames = MANIFEST_FIELDNAMES + [
        k for k in custom_tag_keys(entries) if k not in MANIFEST_FIELDNAMES
    ]
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for entry in entries:
            writer.writerow(entry.to_row())
    tmp.replace(path)
