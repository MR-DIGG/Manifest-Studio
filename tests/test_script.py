"""Tests for the action-script parser and action builder.

Run:  python tests/test_script.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import script_runner  # noqa: E402
from app.models import (  # noqa: E402
    ACTION_DELETE,
    ACTION_MOVE,
    ACTION_RENAME,
    FileEntry,
)


def _entries() -> list[FileEntry]:
    return [
        FileEntry(id="aaa111", current_dir="C:/d", current_name="report.pdf"),
        FileEntry(id="bbb222", current_dir="C:/d", current_name="scan001.jpg"),
        FileEntry(id="ccc333", current_dir="C:/d", current_name="old.tmp"),
        FileEntry(id="ddd444", current_dir="C:/e", current_name="junk.tmp"),
    ]


def run() -> None:
    script = """\
# a comment, ignored
RENAME id=aaa111 to=quarterly report final.pdf

MOVE glob=*.tmp to=C:/Archive/Temp Files
DELETE name=scan001.jpg
RENAME glob=*.pdf to=nope.pdf
DELETE id=zzz999
WHoops id=aaa111
"""
    commands, errors = script_runner.parse_script(script)

    # 3 good commands parse (RENAME id, MOVE glob, DELETE name)
    good = {(c.action, c.selector_key) for c in commands}
    assert ("RENAME", "id") in good
    assert ("MOVE", "glob") in good
    assert ("DELETE", "name") in good
    print(f"✓ parsed {len(commands)} valid commands")

    # RENAME glob and the unknown 'WHoops' command both error out
    assert any("glob" in e for e in errors), errors
    assert any("unknown command" in e for e in errors), errors
    print(f"✓ flagged {len(errors)} malformed line(s)")

    # spaces after to= are preserved
    rename_cmd = next(c for c in commands if c.action == "RENAME")
    assert rename_cmd.target == "quarterly report final.pdf"
    print("✓ 'to=' values keep their spaces")

    # build actions against the entries
    working, dir_ops, parse_errors, problems = script_runner.build_actions_from_script(
        script, _entries()
    )
    by_id = {e.id: e for e in working}
    assert by_id["aaa111"].action == ACTION_RENAME
    assert by_id["aaa111"].new_name == "quarterly report final.pdf"
    assert by_id["ccc333"].action == ACTION_MOVE
    assert by_id["ddd444"].action == ACTION_MOVE
    assert by_id["ccc333"].new_dir == "C:/Archive/Temp Files"
    assert by_id["bbb222"].action == ACTION_DELETE
    print("✓ actions staged onto the right files (glob hit both .tmp files)")

    # DELETE id=zzz999 has no match -> a problem, but never raises
    assert any("zzz999" in p for p in problems), problems
    print("✓ unmatched selector reported as a problem")

    print("\nSCRIPT TESTS PASSED")


if __name__ == "__main__":
    run()
