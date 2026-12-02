"""Tests for the directory commands (MKDIR / RMDIR / RENAMEDIR).

Run from the project root with:  python tests/test_dirops.py
Uses a temporary sandbox directory and never touches real user files.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import executor, script_runner, undo  # noqa: E402
from app.models import (  # noqa: E402
    ACTION_MKDIR,
    ACTION_RENAMEDIR,
    ACTION_RMDIR,
    DirOp,
)


def _parse_checks() -> None:
    script = """\
RENAMEDIR path=C:/TV/Show to=Show · 2010
MKDIR path=C:/TV/New Folder
RMDIR path=C:/TV/Junk
MKDIR id=nope
RENAMEDIR path=C:/TV/Show
RMDIR path=C:/TV/Junk to=whoops
"""
    commands, errors = script_runner.parse_script(script)
    kinds = {(c.action, c.selector_key) for c in commands}
    assert (ACTION_RENAMEDIR, "path") in kinds
    assert (ACTION_MKDIR, "path") in kinds
    assert (ACTION_RMDIR, "path") in kinds
    assert len(commands) == 3, [(c.action, c.selector_val) for c in commands]
    # the RENAMEDIR target keeps its spaces and middot
    rd = next(c for c in commands if c.action == ACTION_RENAMEDIR)
    assert rd.target == "Show · 2010", rd.target
    # three malformed lines errored: id= selector, missing to=, stray to=
    assert len(errors) == 3, errors
    assert any("path=" in e for e in errors), errors
    assert any("needs a 'to=" in e for e in errors), errors
    assert any("does not take a 'to='" in e for e in errors), errors
    print(f"✓ parsed {len(commands)} folder commands, flagged {len(errors)} bad lines")


def _exec_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "work"
        (work / "Show" / "Season 1").mkdir(parents=True)
        (work / "Show" / "Season 1" / "ep01.mkv").write_text("v", encoding="utf-8")
        (work / "Junk").mkdir()
        (work / "Junk" / "stray.txt").write_text("x", encoding="utf-8")
        trash = root / "trash"
        undo_log = root / "undo.json"

        script = (
            f"RENAMEDIR path={work / 'Show'} to=Show · 2010\n"
            f"MKDIR path={work / 'New Folder'}\n"
            f"RMDIR path={work / 'Junk'}\n"
        )
        working, dir_ops, perr, problems = script_runner.build_actions_from_script(
            script, []
        )
        assert not perr and not problems, (perr, problems)
        assert len(dir_ops) == 3, dir_ops
        print("✓ build produced 3 dir ops, no file actions")

        result = executor.plan([], trash, dir_ops=dir_ops)
        assert result.ok, [p.message for p in result.fatal_problems]
        assert len(result.actions) == 3, result.actions
        kinds = {a.kind for a in result.actions}
        assert kinds == {ACTION_RENAMEDIR, ACTION_MKDIR, ACTION_RMDIR}, kinds
        print("✓ plan validated 3 folder actions")

        results = executor.execute(result.actions, trash, undo_log)
        assert all(v.startswith("ok") for v in results.values()), results
        # rename moved the whole subtree
        assert (work / "Show · 2010" / "Season 1" / "ep01.mkv").exists()
        assert not (work / "Show").exists()
        # create
        assert (work / "New Folder").is_dir()
        # trash (recoverable)
        assert not (work / "Junk").exists()
        print("✓ execute renamed (with contents), created, and trashed folders")

        # --- collision: renaming onto an existing folder is blocked ---------
        bad = executor.plan(
            [], trash,
            dir_ops=[
                DirOp(kind=ACTION_RENAMEDIR, path=str(work / "Show · 2010"),
                      new_name="New Folder")
            ],
        )
        assert not bad.ok, "expected a blocking collision with existing folder"
        print("✓ rename onto an existing folder detected as a collision")

        # --- undo restores everything ---------------------------------------
        count, errors = undo.undo_last(undo_log)
        assert not errors, errors
        assert (work / "Show" / "Season 1" / "ep01.mkv").exists()
        assert not (work / "Show · 2010").exists()
        assert not (work / "New Folder").exists()
        assert (work / "Junk" / "stray.txt").exists()
        print(f"✓ undo reversed all {count} folder ops (rename back, mkdir removed, trash restored)")


def run() -> None:
    _parse_checks()
    _exec_checks()
    print("\nDIR-OPS TESTS PASSED")


if __name__ == "__main__":
    run()
