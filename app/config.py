"""Load and save application settings.

The config now holds a list of independent *sections*, each with its own
directories and scan options, plus which section is active and whether the
scanner reads media metadata.  Older single-list configs are migrated on load.
"""
from __future__ import annotations

import json
import shutil
import string

from . import paths
from .models import Section, all_column_keys, default_visible_keys


def _clean_columns(cols: list[str] | None) -> list[str]:
    """Validate stored column keys: drop unknown ones, keep registry order,
    and always include the Name column (the live-rename anchor)."""
    if not cols:
        return default_visible_keys()
    valid = all_column_keys()
    order = {k: i for i, k in enumerate(valid)}
    kept = [c for c in dict.fromkeys(cols) if c in order]
    if "current_name" not in kept:
        kept.append("current_name")
    if not kept:
        return default_visible_keys()
    return sorted(kept, key=lambda k: order[k])


class Config:
    def __init__(
        self,
        sections: list[Section] | None = None,
        active_section: str = "",
        read_media: bool = True,
        visible_columns: list[str] | None = None,
    ) -> None:
        self.sections: list[Section] = sections or [Section(name="A")]
        self.active_section = active_section or self.sections[0].name
        self.read_media = read_media
        self.visible_columns = _clean_columns(visible_columns)

    # ----- persistence -------------------------------------------------
    @classmethod
    def load(cls) -> "Config":
        paths.ensure_data_dirs()
        if not paths.CONFIG_PATH.exists():
            cfg = cls()
            cfg.save()
            return cfg
        try:
            data = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cfg = cls()
            cfg.save()
            return cfg

        # --- new format -------------------------------------------------
        if "sections" in data:
            sections = [
                Section(
                    name=str(s.get("name", "A")),
                    directories=list(dict.fromkeys(s.get("directories", []))),
                    recursive=bool(s.get("recursive", True)),
                    include_hidden=bool(s.get("include_hidden", False)),
                )
                for s in data["sections"]
            ] or [Section(name="A")]
            active = data.get("active_section") or sections[0].name
            if active not in {s.name for s in sections}:
                active = sections[0].name
            return cls(sections, active, bool(data.get("read_media", True)),
                       data.get("visible_columns"))

        # --- legacy single-list format -> migrate into section "A" ------
        legacy = Section(
            name="A",
            directories=list(dict.fromkeys(data.get("directories", []))),
            recursive=bool(data.get("recursive", True)),
            include_hidden=bool(data.get("include_hidden", False)),
        )
        cfg = cls([legacy], "A", True)
        # carry the old manifest.csv over to the new per-section location
        if paths.MANIFEST_PATH.exists():
            try:
                shutil.copyfile(paths.MANIFEST_PATH, paths.section_csv_path("A"))
            except OSError:
                pass
        cfg.save()
        return cfg

    def save(self) -> None:
        paths.ensure_data_dirs()
        data = {
            "active_section": self.active_section,
            "read_media": self.read_media,
            "visible_columns": self.visible_columns,
            "sections": [
                {
                    "name": s.name,
                    "directories": s.directories,
                    "recursive": s.recursive,
                    "include_hidden": s.include_hidden,
                }
                for s in self.sections
            ],
        }
        paths.CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # ----- section access ---------------------------------------------
    def names(self) -> list[str]:
        return [s.name for s in self.sections]

    def get_section(self, name: str) -> Section | None:
        for s in self.sections:
            if s.name == name:
                return s
        return None

    def active(self) -> Section:
        sec = self.get_section(self.active_section)
        if sec is None:
            sec = self.sections[0]
            self.active_section = sec.name
        return sec

    def set_active(self, name: str) -> bool:
        if self.get_section(name):
            self.active_section = name
            return True
        return False

    # ----- section management -----------------------------------------
    def _next_name(self) -> str:
        existing = set(self.names())
        for letter in string.ascii_uppercase:
            if letter not in existing:
                return letter
        i = 1
        while f"Section {i}" in existing:
            i += 1
        return f"Section {i}"

    def add_section(self, name: str | None = None) -> Section:
        if name is None or not name.strip():
            name = self._next_name()
        name = name.strip()
        if self.get_section(name):
            raise ValueError(f"A section named '{name}' already exists.")
        sec = Section(name=name)
        self.sections.append(sec)
        return sec

    def rename_section(self, old: str, new: str) -> None:
        new = new.strip()
        if not new:
            raise ValueError("Section name cannot be empty.")
        sec = self.get_section(old)
        if sec is None:
            raise ValueError(f"No section named '{old}'.")
        if old == new:
            return
        if self.get_section(new):
            raise ValueError(f"A section named '{new}' already exists.")
        # move the CSV file if it exists
        old_csv = paths.section_csv_path(old)
        new_csv = paths.section_csv_path(new)
        if old_csv.exists() and old_csv != new_csv:
            try:
                old_csv.replace(new_csv)
            except OSError:
                pass
        sec.name = new
        if self.active_section == old:
            self.active_section = new

    def remove_section(self, name: str) -> bool:
        if len(self.sections) <= 1:
            return False  # always keep at least one section
        sec = self.get_section(name)
        if sec is None:
            return False
        self.sections.remove(sec)
        csv = paths.section_csv_path(name)
        try:
            if csv.exists():
                csv.unlink()
        except OSError:
            pass
        if self.active_section == name:
            self.active_section = self.sections[0].name
        return True
