"""Tests for the manifest-only tag system.

Tags are stored in the manifest (FileEntry.extra), never written to files, so
these tests need no real files and no ffmpeg. They cover parsing, staging,
planning (no disk checks), apply/revert (undo), and CSV round-trip.

Run:  python tests/test_tags.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import executor, manifest, script_runner, tags  # noqa: E402
from app.models import ACTION_TAG, FileEntry  # noqa: E402


def _entries() -> list[FileEntry]:
    return [
        FileEntry(id="aaa111", current_dir="E:/Film Archive", current_name="A.mp4", ext="mp4"),
        FileEntry(id="bbb222", current_dir="E:/Film Archive", current_name="B.mkv", ext="mkv"),
        FileEntry(id="ccc333", current_dir="E:/Film Archive", current_name="C.avi", ext="avi"),
    ]


def run() -> None:
    script = """\
TAG id=aaa111 peak_quality=2160p
TAG glob=*.avi peak_quality=480p
TAG id=aaa111 mood=tense
"""
    working, _dir_ops, perr, problems = script_runner.build_actions_from_script(script, _entries())
    by_id = {e.id: e for e in working}
    assert by_id["aaa111"].meta_writes == {"peak_quality": "2160p", "mood": "tense"}, \
        by_id["aaa111"].meta_writes
    assert by_id["ccc333"].meta_writes == {"peak_quality": "480p"}, by_id["ccc333"].meta_writes
    assert not perr and not problems, (perr, problems)
    print("✓ TAG parsed and staged onto manifest entries (any file type)")

    # plan: manifest-only, so NO file-existence or format checks block it
    res = executor.plan(working, Path("E:/nope/trash"))
    assert res.ok, [p.message for p in res.fatal_problems]
    tag_actions = [a for a in res.actions if a.kind == ACTION_TAG]
    assert len(tag_actions) == 2, len(tag_actions)  # aaa111 + ccc333
    print("✓ plan produced TAG actions without touching the disk")

    # apply writes into extra and journals previous values
    results, journal = tags.apply_tag_actions(by_id, tag_actions)
    assert by_id["aaa111"].extra["peak_quality"] == "2160p"
    assert by_id["aaa111"].extra["mood"] == "tense"
    assert by_id["ccc333"].extra["peak_quality"] == "480p"
    assert all(v.startswith("ok") for v in results.values()), results
    print("✓ apply stored tags in the manifest entries")

    # revert removes tags that did not exist before
    tags.revert_tag_ops(by_id, journal)
    assert "peak_quality" not in by_id["aaa111"].extra
    assert "mood" not in by_id["aaa111"].extra
    assert "peak_quality" not in by_id["ccc333"].extra
    print("✓ undo removed tags that were newly added")

    # revert restores a PRIOR value (not just delete)
    e = FileEntry(id="x", current_dir="d", current_name="f.mp4", ext="mp4",
                  extra={"peak_quality": "1080p"})
    bid = {"x": e}
    acts = executor.plan(
        [FileEntry(id="x", current_dir="d", current_name="f.mp4", ext="mp4",
                   meta_writes={"peak_quality": "2160p"})],
        Path("t"),
    ).actions
    _r, j = tags.apply_tag_actions(bid, acts)
    assert e.extra["peak_quality"] == "2160p"
    tags.revert_tag_ops(bid, j)
    assert e.extra["peak_quality"] == "1080p", e.extra
    print("✓ undo restores a tag's previous value")

    # CSV round-trip keeps the custom-tag column
    with tempfile.TemporaryDirectory() as tmp:
        csv = Path(tmp) / "A.csv"
        tagged = _entries()
        tagged[0].extra["peak_quality"] = "2160p"
        manifest.write_manifest(tagged, csv)
        header = csv.read_text(encoding="utf-8").splitlines()[0]
        assert "peak_quality" in header, header
        rb = {e.id: e for e in manifest.read_manifest(csv)}
        assert rb["aaa111"].extra.get("peak_quality") == "2160p"
        assert "peak_quality" not in rb["bbb222"].extra
    print("✓ custom tag survives manifest write + read")

    print("\nTAG (manifest) TESTS PASSED")


if __name__ == "__main__":
    run()
