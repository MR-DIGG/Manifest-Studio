"""Tests for the isolated-set references and stale-ref pruning.

Run:  python tests/test_isolation.py
"""
from __future__ import annotations

import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import paths  # noqa: E402


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths.DATA_DIR = root
        paths.SECTIONS_DIR = root / "sections"
        paths.ISOLATED_PATH = root / "isolated.json"
        paths.SECTIONS_DIR.mkdir(parents=True, exist_ok=True)

        from app import isolation, manifest
        from app.models import FileEntry

        # two sections with a couple of files each
        manifest.write_manifest(
            [FileEntry(id="a1", current_dir="C:/A", current_name="one.txt"),
             FileEntry(id="a2", current_dir="C:/A", current_name="two.txt")],
            paths.section_csv_path("A"),
        )
        manifest.write_manifest(
            [FileEntry(id="b1", current_dir="C:/B", current_name="pic.jpg")],
            paths.section_csv_path("B"),
        )

        # isolate three things, one of which (a-ghost) won't resolve
        assert isolation.add(paths.ISOLATED_PATH, "A", "a1") is True
        assert isolation.add(paths.ISOLATED_PATH, "B", "b1") is True
        assert isolation.add(paths.ISOLATED_PATH, "A", "ghost") is True
        assert isolation.add(paths.ISOLATED_PATH, "A", "a1") is False  # dedupe
        assert isolation.count(paths.ISOLATED_PATH) == 3
        print("✓ add/dedupe/count work")

        # resolve refs the way the isolated view does, pruning stale ones
        refs = isolation.load_refs(paths.ISOLATED_PATH)
        by_section: dict[str, list[str]] = defaultdict(list)
        for r in refs:
            by_section[r["section"]].append(r["id"])
        resolved, kept = [], []
        for section, ids in by_section.items():
            secmap = {e.id: e for e in manifest.read_manifest(paths.section_csv_path(section))}
            for fid in ids:
                e = secmap.get(fid)
                if e is not None:
                    resolved.append((section, e))
                    kept.append({"section": section, "id": fid})
        isolation.save_refs(paths.ISOLATED_PATH, kept)

        resolved_ids = {e.id for _, e in resolved}
        assert resolved_ids == {"a1", "b1"}, resolved_ids
        assert isolation.count(paths.ISOLATED_PATH) == 2, "stale ref should be pruned"
        print("✓ refs resolve across sections and stale refs are pruned")

        # simulate isolated-view write-through: set DELETE on a1, push to A.csv
        home = {e.id: sec for sec, e in resolved}
        target = next(e for _, e in resolved if e.id == "a1")
        target.action = "DELETE"
        sec_entries = manifest.read_manifest(paths.section_csv_path(home["a1"]))
        for se in sec_entries:
            if se.id == "a1":
                se.action = target.action
        manifest.write_manifest(sec_entries, paths.section_csv_path(home["a1"]))

        # the regular section list now reflects the action set in the isolated view
        a_again = {e.id: e for e in manifest.read_manifest(paths.section_csv_path("A"))}
        assert a_again["a1"].action == "DELETE"
        assert a_again["a2"].action == ""  # untouched
        print("✓ action set in isolated view syncs back to the section manifest")

        # remove from isolated
        assert isolation.remove(paths.ISOLATED_PATH, "A", "a1") is True
        assert isolation.count(paths.ISOLATED_PATH) == 1
        print("✓ remove works")

    print("\nISOLATION TESTS PASSED")


if __name__ == "__main__":
    run()
