"""End-to-end tests for the scan / plan / execute / undo engine.

Run from the project root with:  python -m pytest -q   (or)   python tests/test_engine.py
These tests use a temporary sandbox directory and never touch real user files.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import executor, manifest, scanner, undo  # noqa: E402
from app.models import ACTION_DELETE, ACTION_MOVE, ACTION_RENAME  # noqa: E402


def _make_tree(root: Path) -> None:
    (root / "a").mkdir()
    (root / "b").mkdir()
    (root / "a" / "photo.jpg").write_text("img", encoding="utf-8")
    (root / "a" / "notes.txt").write_text("hello", encoding="utf-8")
    (root / "b" / "old.tmp").write_text("junk", encoding="utf-8")


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "work"
        work.mkdir()
        _make_tree(work)
        trash = root / "trash"
        undo_log = root / "undo.json"
        manifest_path = root / "manifest.csv"

        # --- scan ---------------------------------------------------
        entries = scanner.scan_directories([str(work)], recursive=True)
        assert len(entries) == 3, f"expected 3 files, got {len(entries)}"
        manifest.write_manifest(entries, manifest_path)
        reloaded = manifest.read_manifest(manifest_path)
        assert len(reloaded) == 3
        assert {e.id for e in reloaded} == {e.id for e in entries}
        print("✓ scan + manifest round-trip")

        # --- stage actions ------------------------------------------
        by_name = {e.current_name: e for e in entries}
        by_name["photo.jpg"].action = ACTION_RENAME
        by_name["photo.jpg"].new_name = "vacation.jpg"
        by_name["notes.txt"].action = ACTION_MOVE
        by_name["notes.txt"].new_dir = str(work / "b")
        by_name["old.tmp"].action = ACTION_DELETE

        # --- dry-run ------------------------------------------------
        plan = executor.plan(entries, trash)
        assert plan.ok, [p.message for p in plan.fatal_problems]
        assert len(plan.actions) == 3
        print("✓ dry-run produced 3 valid actions, no blocking problems")

        # --- execute ------------------------------------------------
        results = executor.execute(plan.actions, trash, undo_log)
        assert all(v.startswith("ok") for v in results.values()), results
        assert (work / "a" / "vacation.jpg").exists()
        assert not (work / "a" / "photo.jpg").exists()
        assert (work / "b" / "notes.txt").exists()
        assert not (work / "b" / "old.tmp").exists()  # moved to trash
        print("✓ execute renamed, moved, and trashed correctly")

        # --- collision detection ------------------------------------
        e2 = scanner.scan_directories([str(work)], recursive=True)
        nmap = {e.current_name: e for e in e2}
        nmap["vacation.jpg"].action = ACTION_RENAME
        nmap["vacation.jpg"].new_name = "notes.txt"  # collides with existing
        bad_plan = executor.plan(e2, trash)
        assert not bad_plan.ok, "expected a blocking collision"
        print("✓ collision with existing file detected")

        # --- undo ---------------------------------------------------
        count, errors = undo.undo_last(undo_log)
        assert not errors, errors
        assert count == 3
        assert (work / "a" / "photo.jpg").exists()
        assert (work / "b" / "old.tmp").exists()
        assert not (work / "a" / "vacation.jpg").exists()
        print("✓ undo restored all three files")

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    run()
