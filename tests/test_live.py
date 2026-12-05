"""Tests for live (immediate) rename/delete and the COPY command.

Run:  python tests/test_live.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import executor, scanner, undo  # noqa: E402
from app.models import ACTION_COPY, FileEntry  # noqa: E402


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "a.txt").write_text("hello", encoding="utf-8")
        (root / "b.txt").write_text("world", encoding="utf-8")

        # --- live rename -------------------------------------------------
        ok, _ = executor.live_rename(root / "a.txt", "renamed.txt")
        assert ok and (root / "renamed.txt").exists() and not (root / "a.txt").exists()
        print("✓ live_rename renames immediately")

        ok, msg = executor.live_rename(root / "renamed.txt", "b.txt")  # collision
        assert not ok and "already exists" in msg
        ok, msg = executor.live_rename(root / "renamed.txt", "bad:name.txt")  # illegal
        assert not ok and "illegal" in msg
        print("✓ live_rename blocks collisions and illegal names")

        # --- live delete (permanent) ------------------------------------
        ok, _ = executor.live_delete(root / "b.txt")
        assert ok and not (root / "b.txt").exists()
        ok, msg = executor.live_delete(root / "b.txt")  # already gone
        assert not ok
        print("✓ live_delete removes the file (Recycle Bin on Windows)")

        # --- COPY command via plan/execute/undo -------------------------
        dest = root / "copies"
        entries = scanner.scan_directories([str(root)], recursive=False, read_media=False)
        target = next(e for e in entries if e.current_name == "renamed.txt")
        target.action = ACTION_COPY
        target.new_dir = str(dest)

        trash = root / "trash"
        undo_log = root / "undo.json"
        plan = executor.plan(entries, trash)
        assert plan.ok and len(plan.actions) == 1, [p.message for p in plan.problems]
        executor.execute(plan.actions, trash, undo_log, section="A")
        assert (dest / "renamed.txt").exists(), "copy should be created"
        assert (root / "renamed.txt").exists(), "original should remain after COPY"
        print("✓ COPY duplicates the file and keeps the original")

        count, errors = undo.undo_last(undo_log)
        assert count == 1 and not errors
        assert not (dest / "renamed.txt").exists(), "undo should remove the copy"
        assert (root / "renamed.txt").exists()
        print("✓ undo of COPY removes the copy, keeps the original")

    print("\nLIVE/COPY TESTS PASSED")


if __name__ == "__main__":
    run()
