"""Apply and revert manifest-only custom tags — no file I/O, no dependencies.

A "tag" here (e.g. ``peak_quality``) is an app-managed value that lives ONLY in
the manifest, stored in ``FileEntry.extra`` and serialized as its own CSV
column.  Writing a tag is just editing that value, which is instant regardless
of how large the underlying media file is.  Undo is field-level: we record each
tag's previous value and re-apply it.
"""
from __future__ import annotations

from .models import FileEntry, PlannedAction


def apply_tag_actions(
    entries_by_id: dict[str, FileEntry], actions: list[PlannedAction]
) -> tuple[dict[str, str], list[dict]]:
    """Apply ACTION_TAG planned actions to entries in place.

    Returns ``(results, journal_ops)``:
      * ``results`` maps entry id -> status string ("ok: …" or "error: …").
      * ``journal_ops`` records ``{"id", "key", "old"}`` for each changed tag so
        the write can be reversed (``old`` is ``None`` if the tag did not exist).
    """
    results: dict[str, str] = {}
    journal_ops: list[dict] = []

    for action in actions:
        entry = entries_by_id.get(action.entry_id)
        if entry is None:
            results[action.entry_id] = "error: file not in manifest"
            continue
        changed: list[str] = []
        for key, value in (action.meta or {}).items():
            old = entry.extra.get(key)  # None if it didn't exist
            if value:
                entry.extra[key] = value
            else:
                entry.extra.pop(key, None)  # empty value removes the tag
            journal_ops.append({"id": entry.id, "key": key, "old": old})
            changed.append(key)
        results[action.entry_id] = "ok: tagged (" + ", ".join(changed) + ")"

    return results, journal_ops


def revert_tag_ops(entries_by_id: dict[str, FileEntry], ops: list[dict]) -> int:
    """Reverse a list of tag journal ops in place. Returns count reverted."""
    reverted = 0
    for op in ops:
        entry = entries_by_id.get(op.get("id"))
        if entry is None:
            continue
        key = op.get("key")
        old = op.get("old")
        if old:  # had a previous value -> restore it
            entry.extra[key] = old
        else:    # didn't exist before -> remove it
            entry.extra.pop(key, None)
        reverted += 1
    return reverted
