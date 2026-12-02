"""Undo journal: record executed batches and roll the last one back."""
from __future__ import annotations

import json
from pathlib import Path


def _load(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def _save(path: Path, batches: list[dict]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(batches, indent=2), encoding="utf-8")


def append_batch(
    path: Path, batch_id: str, operations: list[dict], section: str | None = None
) -> None:
    batches = _load(path)
    batches.append(
        {"batch_id": batch_id, "section": section, "operations": operations}
    )
    _save(path, batches)


def last_batch(path: Path) -> dict | None:
    batches = _load(path)
    return batches[-1] if batches else None


def undo_last(path: Path) -> tuple[int, list[str]]:
    """Reverse the most recent batch. Returns (count_undone, errors)."""
    import shutil

    from . import manifest, tags

    batches = _load(path)
    if not batches:
        return 0, ["Nothing to undo."]

    batch = batches[-1]
    errors: list[str] = []
    undone = 0

    # Tag reverts edit the manifest CSV, so collect them and apply per file
    # after the file operations have unwound.
    tag_ops_by_manifest: dict[str, list[dict]] = {}

    # reverse order so chained operations unwind cleanly
    for op in reversed(batch["operations"]):
        kind = op.get("kind")
        try:
            if kind == "TAG_SET":  # manifest-only tag change
                tag_ops_by_manifest.setdefault(op["manifest"], []).append(op)
            elif kind == "DELETE":
                trash = Path(op["trash"])
                original = Path(op["original"])
                original.parent.mkdir(parents=True, exist_ok=True)
                if trash.exists():
                    shutil.move(str(trash), str(original))
                    undone += 1
                else:
                    errors.append(f"Trashed file missing: {trash}")
            elif kind == "COPY":  # undo a copy by removing the new file
                dst = Path(op["dst"])
                if dst.exists():
                    dst.unlink()
                    undone += 1
            elif kind == "MKDIR":  # undo a folder create by removing it (if empty)
                p = Path(op["path"])
                if p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
                    undone += 1
                elif p.is_dir():
                    errors.append(f"Folder not empty, left in place: {p}")
            else:  # RENAME / MOVE / RENAMEDIR -> move dst back to src
                src = Path(op["src"])
                dst = Path(op["dst"])
                src.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    shutil.move(str(dst), str(src))
                    undone += 1
                else:
                    errors.append(f"File to restore missing: {dst}")
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    # revert manifest tag writes, one CSV load/save per manifest touched
    for mpath, ops in tag_ops_by_manifest.items():
        try:
            entries = manifest.read_manifest(Path(mpath))
            by_id = {e.id: e for e in entries}
            undone += tags.revert_tag_ops(by_id, ops)
            manifest.write_manifest(entries, Path(mpath))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Tag undo failed for {mpath}: {exc}")

    batches.pop()  # remove the batch we just reversed
    _save(path, batches)
    return undone, errors
