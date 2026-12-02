"""Persistence for the *isolated* set — a curated cross-section list of files.

An isolated item is just a reference: ``{"section": <name>, "id": <file id>}``.
The file's real data always lives in its home section's manifest CSV, so the
isolated view is a live window onto those files rather than a separate copy.
"""
from __future__ import annotations

import json
from pathlib import Path


def load_refs(path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    refs = []
    for item in data if isinstance(data, list) else []:
        sec = str(item.get("section", "")).strip()
        fid = str(item.get("id", "")).strip()
        if sec and fid:
            refs.append({"section": sec, "id": fid})
    return refs


def save_refs(path, refs: list[dict]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(refs, indent=2), encoding="utf-8")


def contains(refs: list[dict], section: str, file_id: str) -> bool:
    return any(r["section"] == section and r["id"] == file_id for r in refs)


def add(path, section: str, file_id: str) -> bool:
    refs = load_refs(path)
    if contains(refs, section, file_id):
        return False
    refs.append({"section": section, "id": file_id})
    save_refs(path, refs)
    return True


def remove(path, section: str, file_id: str) -> bool:
    refs = load_refs(path)
    kept = [r for r in refs if not (r["section"] == section and r["id"] == file_id)]
    if len(kept) == len(refs):
        return False
    save_refs(path, kept)
    return True


def count(path) -> int:
    return len(load_refs(path))
