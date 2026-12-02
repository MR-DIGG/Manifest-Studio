"""Validate (dry-run) and execute the staged actions in the manifest."""
from __future__ import annotations

import os
import shutil
import stat
from datetime import datetime
from pathlib import Path

from . import undo
from .models import (
    ACTION_COPY,
    ACTION_DELETE,
    ACTION_MKDIR,
    ACTION_MOVE,
    ACTION_RENAME,
    ACTION_RENAMEDIR,
    ACTION_RMDIR,
    ACTION_TAG,
    ILLEGAL_NAME_CHARS,
    VALID_ACTIONS,
    DirOp,
    FileEntry,
    PlanResult,
    PlannedAction,
    Problem,
)


# --------------------------------------------------------------------------
# Validation / dry-run
# --------------------------------------------------------------------------
def _illegal_chars(name: str) -> set[str]:
    return {c for c in name if c in ILLEGAL_NAME_CHARS}


def _modified_str(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")


def plan(
    entries: list[FileEntry],
    trash_dir: Path,
    dir_ops: list[DirOp] | None = None,
) -> PlanResult:
    """Validate every staged entry and return executable actions + problems.

    ``dir_ops`` (MKDIR/RMDIR/RENAMEDIR) act on folder paths rather than manifest
    entries; they are validated into the same PlanResult after the files.
    """
    result = PlanResult()
    dest_owner: dict[str, str] = {}  # normalized dest path -> entry id

    for entry in entries:
        act = entry.normalized_action
        if not act:
            continue
        if act not in VALID_ACTIONS:
            result.problems.append(
                Problem(entry.id, entry.current_name, f"Unknown action '{entry.action}'.")
            )
            continue

        # TAG is manifest-only: it edits stored metadata, never the file, so it
        # is validated and planned before the on-disk checks below.
        if act == ACTION_TAG:
            if not entry.meta_writes:
                result.problems.append(
                    Problem(entry.id, entry.current_name, "TAG has no tags to write.")
                )
                continue
            bad = [k for k in entry.meta_writes
                   if not k or any(c.isspace() for c in k)]
            if bad:
                result.problems.append(
                    Problem(entry.id, entry.current_name,
                            f"Invalid tag name(s): {' '.join(bad)}")
                )
                continue
            summary = ", ".join(
                f"{k}={v}" if v else f"{k}=(remove)"
                for k, v in entry.meta_writes.items()
            )
            result.actions.append(
                PlannedAction(
                    entry.id, ACTION_TAG, entry.current_path, None,
                    f"TAG     {entry.current_name}  set {summary}",
                    meta=dict(entry.meta_writes),
                )
            )
            continue

        src = entry.current_path
        if not src.exists():
            result.problems.append(
                Problem(entry.id, entry.current_name, "Source file no longer exists.")
            )
            continue

        # staleness check (non-fatal warning)
        try:
            if entry.size_bytes and src.stat().st_size != entry.size_bytes:
                result.problems.append(
                    Problem(
                        entry.id,
                        entry.current_name,
                        "File changed since last scan (size differs) — re-scan recommended.",
                        fatal=False,
                    )
                )
            elif entry.modified and _modified_str(src) != entry.modified:
                result.problems.append(
                    Problem(
                        entry.id,
                        entry.current_name,
                        "File modified since last scan — re-scan recommended.",
                        fatal=False,
                    )
                )
        except OSError:
            pass

        # ----- per-action planning ------------------------------------
        if act == ACTION_DELETE:
            result.actions.append(
                PlannedAction(
                    entry.id, ACTION_DELETE, src, None,
                    f"DELETE  {src.name}  (-> trash)",
                )
            )
            continue

        if act == ACTION_RENAME:
            if not entry.new_name:
                result.problems.append(
                    Problem(entry.id, entry.current_name, "RENAME needs a new_name.")
                )
                continue
            bad = _illegal_chars(entry.new_name)
            if bad:
                result.problems.append(
                    Problem(
                        entry.id, entry.current_name,
                        f"new_name contains illegal characters: {' '.join(sorted(bad))}",
                    )
                )
                continue
            dst = src.parent / entry.new_name

        elif act in (ACTION_MOVE, ACTION_COPY):
            if not entry.new_dir:
                result.problems.append(
                    Problem(entry.id, entry.current_name, f"{act} needs a destination folder.")
                )
                continue
            target_name = entry.new_name or entry.current_name
            bad = _illegal_chars(target_name)
            if bad:
                result.problems.append(
                    Problem(
                        entry.id, entry.current_name,
                        f"name contains illegal characters: {' '.join(sorted(bad))}",
                    )
                )
                continue
            dst = Path(entry.new_dir) / target_name
        else:  # pragma: no cover - guarded above
            continue

        # destination must differ from source
        if os.path.normcase(str(dst)) == os.path.normcase(str(src)):
            result.problems.append(
                Problem(entry.id, entry.current_name, "Destination equals source (no change).", fatal=False)
            )
            continue

        # collide with an already-existing file?
        if dst.exists():
            result.problems.append(
                Problem(
                    entry.id, entry.current_name,
                    f"Destination already exists: {dst}",
                )
            )
            continue

        # collide with another planned action's destination?
        key = os.path.normcase(str(dst))
        if key in dest_owner:
            result.problems.append(
                Problem(
                    entry.id, entry.current_name,
                    f"Two actions target the same destination: {dst}",
                )
            )
            continue
        dest_owner[key] = entry.id

        result.actions.append(
            PlannedAction(entry.id, act, src, dst, f"{act:<7} {src.name}  ->  {dst}")
        )

    for op in dir_ops or []:
        _plan_dir_op(op, result, dest_owner)

    # Execute folders-first / trash-last so directory scaffolding exists before
    # files land in it, and source folders are only removed once emptied:
    #   MKDIR  ->  file ops (+ TAG)  ->  RENAMEDIR  ->  RMDIR
    # list.sort is stable, so original order is preserved within each phase.
    phase = {ACTION_MKDIR: 0, ACTION_RENAMEDIR: 2, ACTION_RMDIR: 3}
    result.actions.sort(key=lambda a: phase.get(a.kind, 1))

    return result


def _plan_dir_op(op: DirOp, result: PlanResult, dest_owner: dict[str, str]) -> None:
    """Validate one directory operation into ``result`` (shared collision map)."""
    src = Path(op.path)
    eid = f"dir:{op.path}"
    label = src.name or op.path

    if op.kind == ACTION_MKDIR:
        if src.exists():
            result.problems.append(
                Problem(eid, label, f"Folder already exists: {src}", fatal=False)
            )
            return
        result.actions.append(
            PlannedAction(eid, ACTION_MKDIR, src, src, f"MKDIR   {src}")
        )
        return

    if op.kind == ACTION_RMDIR:
        if not src.exists():
            # Non-fatal: the folder is already gone (e.g. a re-run of a command
            # file whose earlier pass already trashed it). Skip, don't block the
            # whole run.
            result.problems.append(
                Problem(eid, label, f"Folder already gone (skipped): {src}", fatal=False)
            )
            return
        if not src.is_dir():
            result.problems.append(Problem(eid, label, f"Not a folder: {src}"))
            return
        result.actions.append(
            PlannedAction(eid, ACTION_RMDIR, src, None, f"RMDIR   {src}  (-> trash)")
        )
        return

    if op.kind == ACTION_RENAMEDIR:
        if not op.new_name:
            result.problems.append(Problem(eid, label, "RENAMEDIR needs a new name."))
            return
        bad = _illegal_chars(op.new_name)
        if bad:
            result.problems.append(
                Problem(eid, label,
                        f"new folder name has illegal characters: {' '.join(sorted(bad))}")
            )
            return
        if not src.exists():
            result.problems.append(Problem(eid, label, f"Folder does not exist: {src}"))
            return
        if not src.is_dir():
            result.problems.append(Problem(eid, label, f"Not a folder: {src}"))
            return
        dst = src.parent / op.new_name
        if os.path.normcase(str(dst)) == os.path.normcase(str(src)):
            result.problems.append(
                Problem(eid, label, "New name equals current name (no change).", fatal=False)
            )
            return
        if dst.exists():
            result.problems.append(Problem(eid, label, f"Destination already exists: {dst}"))
            return
        key = os.path.normcase(str(dst))
        if key in dest_owner:
            result.problems.append(
                Problem(eid, label, f"Two actions target the same destination: {dst}")
            )
            return
        dest_owner[key] = eid
        result.actions.append(
            PlannedAction(eid, ACTION_RENAMEDIR, src, dst, f"RENAMEDIR {src}  ->  {dst}")
        )
        return

    result.problems.append(Problem(eid, label, f"Unknown folder action '{op.kind}'."))


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------
def execute(
    actions: list[PlannedAction],
    trash_dir: Path,
    undo_log_path: Path,
    section: str | None = None,
    progress=None,
) -> dict[str, str]:
    """Apply actions, journal them for undo, and return id -> status results.

    ``progress``, if given, is called as ``progress(done, total, description,
    status)`` before each action starts (status="start") and after it finishes
    (status="done"/"error"), so a caller can show a live trail.  It must be safe
    to call from a worker thread.
    """
    trash_dir = Path(trash_dir)
    trash_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, str] = {}
    journal: list[dict] = []
    batch_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    total = len(actions)

    for index, action in enumerate(actions, start=1):
        if progress is not None:
            progress(index, total, action.description, "start")
        try:
            if action.kind == ACTION_DELETE:
                trashed = _to_trash(action.src, trash_dir, batch_id)
                journal.append(
                    {"kind": "DELETE", "original": str(action.src), "trash": str(trashed)}
                )
                results[action.entry_id] = "ok: moved to trash"
            elif action.kind == ACTION_MKDIR:
                action.src.mkdir(parents=True, exist_ok=True)
                journal.append({"kind": "MKDIR", "path": str(action.src)})
                results[action.entry_id] = "ok: folder created"
            elif action.kind == ACTION_RMDIR:
                # trash the whole folder (recoverable); reuse the DELETE journal
                # shape so undo restores it with no extra code.
                trashed = _to_trash(action.src, trash_dir, batch_id)
                journal.append(
                    {"kind": "DELETE", "original": str(action.src), "trash": str(trashed)}
                )
                results[action.entry_id] = "ok: folder moved to trash"
            elif action.kind == ACTION_RENAMEDIR:
                dst = action.dst
                if dst.exists():
                    # Another command in this same run already created this path
                    # (e.g. file MOVEs into it). A blind shutil.move would nest
                    # the source folder *inside* dst instead of renaming it, so
                    # refuse rather than silently corrupt the layout.
                    raise FileExistsError(f"destination folder already exists: {dst}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(action.src), str(dst))
                journal.append(
                    {"kind": "RENAMEDIR", "src": str(action.src), "dst": str(dst)}
                )
                results[action.entry_id] = "ok: folder renamed"
            elif action.kind == ACTION_COPY:
                dst = action.dst
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(action.src), str(dst))
                journal.append({"kind": "COPY", "dst": str(dst)})
                results[action.entry_id] = "ok: copied"
            else:
                dst = action.dst
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(action.src), str(dst))
                journal.append(
                    {"kind": action.kind, "src": str(action.src), "dst": str(dst)}
                )
                results[action.entry_id] = f"ok: {action.kind.lower()}d"
        except Exception as exc:  # noqa: BLE001 - report any FS error per row
            results[action.entry_id] = f"error: {exc}"
        if progress is not None:
            status = results.get(action.entry_id, "")
            progress(index, total, action.description,
                     "error" if status.startswith("error") else "done")

    if journal:
        undo.append_batch(undo_log_path, batch_id, journal, section=section)
    return results


def _clear_readonly(path: Path) -> None:
    """Strip the read-only bit from a file or a whole directory tree.

    On Windows a single read-only file inside a folder makes a cross-drive
    trash (copy-then-delete) fail with 'Access is denied'. Clearing the bit
    lets the move/cleanup proceed. Locks held by another process can't be
    cleared this way — those need the holding program closed.
    """
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    if path.is_dir():
        for child in path.rglob("*"):
            try:
                os.chmod(child, stat.S_IWRITE)
            except OSError:
                pass


def _on_rm_error(func, path, _exc):
    """rmtree onerror: clear read-only and retry the failed removal once."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _to_trash(src: Path, trash_dir: Path, batch_id: str) -> Path:
    """Move a file or folder into a per-batch trash folder, avoiding clashes.

    Hardened against the common Windows case where a read-only leftover inside
    a folder blocks a cross-drive trash: on failure we clear read-only bits and
    retry, and if the cross-drive copy already completed we just remove the
    (now-copied) source instead of nesting it inside the target.
    """
    batch_folder = trash_dir / batch_id
    batch_folder.mkdir(parents=True, exist_ok=True)
    target = batch_folder / src.name
    counter = 1
    while target.exists():
        target = batch_folder / f"{src.stem}__{counter}{src.suffix}"
        counter += 1
    try:
        shutil.move(str(src), str(target))
    except (PermissionError, OSError):
        _clear_readonly(src)
        if target.exists():
            # the cross-drive copy already landed; drop the leftover source
            if src.is_dir():
                shutil.rmtree(str(src), onerror=_on_rm_error)
            else:
                src.unlink(missing_ok=True)
        else:
            shutil.move(str(src), str(target))
    return target


# --------------------------------------------------------------------------
# Live (immediate) operations — used by the real-time side of the UI.
# These are permanent and are NOT journaled for undo, by design.
# --------------------------------------------------------------------------
def live_rename(src: Path, new_name: str) -> tuple[bool, str]:
    """Rename a file in place, immediately. Returns (ok, message)."""
    src = Path(src)
    new_name = (new_name or "").strip()
    if not new_name:
        return False, "New name is empty."
    bad = _illegal_chars(new_name)
    if bad:
        return False, f"Name contains illegal characters: {' '.join(sorted(bad))}"
    if not src.exists():
        return False, "File no longer exists."
    dst = src.parent / new_name
    if os.path.normcase(str(dst)) == os.path.normcase(str(src)):
        return False, "Name unchanged."
    if dst.exists():
        return False, f"A file named '{new_name}' already exists here."
    try:
        src.rename(dst)
    except OSError as exc:
        return False, f"Rename failed: {exc}"
    return True, f"Renamed to {new_name}"


def live_delete(src: Path) -> tuple[bool, str]:
    """Permanently delete a file, immediately. Returns (ok, message)."""
    src = Path(src)
    if not src.exists():
        return False, "File no longer exists."
    try:
        src.unlink()
    except OSError as exc:
        return False, f"Delete failed: {exc}"
    return True, f"Deleted {src.name}"
