"""Tests for the sections model: legacy migration, management, isolation.

Redirects app.paths to a temp directory so real user data is never touched.
Run:  python tests/test_sections.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import paths  # noqa: E402


def _point_paths_at(tmp: Path) -> None:
    paths.DATA_DIR = tmp
    paths.CONFIG_PATH = tmp / "config.json"
    paths.MANIFEST_PATH = tmp / "manifest.csv"
    paths.UNDO_LOG_PATH = tmp / "undo_log.json"
    paths.TRASH_DIR = tmp / ".trash"
    paths.SECTIONS_DIR = tmp / "sections"


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _point_paths_at(root)

        # import Config AFTER redirecting paths so it binds the temp module state
        from app.config import Config

        # --- legacy migration --------------------------------------------
        root.mkdir(exist_ok=True)
        paths.CONFIG_PATH.write_text(json.dumps({
            "directories": ["C:/old/one", "C:/old/two"],
            "recursive": False,
            "include_hidden": True,
        }), encoding="utf-8")
        paths.MANIFEST_PATH.write_text("id,action\nx,\n", encoding="utf-8")

        cfg = Config.load()
        assert cfg.names() == ["A"], cfg.names()
        a = cfg.active()
        assert a.name == "A"
        assert a.directories == ["C:/old/one", "C:/old/two"]
        assert a.recursive is False and a.include_hidden is True
        assert paths.section_csv_path("A").exists(), "legacy manifest not migrated"
        print("✓ legacy config migrated into section A (with manifest)")

        # --- add / switch sections ---------------------------------------
        b = cfg.add_section()           # auto-named -> "B"
        assert b.name == "B"
        cfg.set_active("B")
        cfg.active().add_directory("C:/photos")
        cfg.save()

        cfg2 = Config.load()            # reload from disk
        assert set(cfg2.names()) == {"A", "B"}
        assert cfg2.get_section("B").directories == ["C:/photos"]
        assert cfg2.get_section("A").directories == ["C:/old/one", "C:/old/two"]
        print("✓ sections persist independently with their own directories")

        # --- rename -------------------------------------------------------
        cfg2.rename_section("B", "Photos")
        assert "Photos" in cfg2.names() and "B" not in cfg2.names()
        assert cfg2.active_section == "Photos"  # active followed the rename
        print("✓ rename works and active section follows")

        # --- duplicate name rejected -------------------------------------
        try:
            cfg2.add_section("Photos")
            raise AssertionError("expected duplicate-name error")
        except ValueError:
            print("✓ duplicate section name rejected")

        # --- delete + last-section guard ---------------------------------
        assert cfg2.remove_section("Photos") is True
        assert cfg2.names() == ["A"]
        assert cfg2.remove_section("A") is False, "must keep at least one section"
        print("✓ delete works; last section is protected")

    print("\nSECTIONS TESTS PASSED")


if __name__ == "__main__":
    run()
