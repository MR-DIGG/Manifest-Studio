"""Central definition of where the app keeps its data files.

Everything (config, manifest, undo journal, trash) lives in a ``data/`` folder
next to the project root so the tool is fully self-contained and portable.
"""
from __future__ import annotations

import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # Running as the built ManifestStudio.exe: keep data/ next to the exe
    # (not in the temporary unpack folder, which is wiped on exit).
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    # Bundled read-only files (assets/) live in the unpack folder.
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
else:
    # project_root/app/paths.py  ->  project_root
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_ROOT = PROJECT_ROOT
ASSETS_DIR = BUNDLE_ROOT / "assets"
DATA_DIR = PROJECT_ROOT / "data"

CONFIG_PATH = DATA_DIR / "config.json"
MANIFEST_PATH = DATA_DIR / "manifest.csv"  # legacy single manifest (migration only)
INSTRUCTIONS_PATH = DATA_DIR / "INSTRUCTIONS.txt"
COMMAND_FILE_PATH = DATA_DIR / "commands.txt"
ISOLATED_PATH = DATA_DIR / "isolated.json"  # legacy (isolated tab removed)
UNDO_LOG_PATH = DATA_DIR / "undo_log.json"
TRASH_DIR = DATA_DIR / ".trash"
SECTIONS_DIR = DATA_DIR / "sections"
PROJECTS_DIR = DATA_DIR / "projects"  # one JSON file per project

# Characters not allowed in a section's CSV filename.
_UNSAFE = set('\\/:*?"<>| ')


def ensure_data_dirs() -> None:
    """Create the data, trash, sections and projects directories if they don't exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    SECTIONS_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


def slugify_section(name: str) -> str:
    """Turn a section name into a safe filename stem."""
    cleaned = "".join("_" if c in _UNSAFE else c for c in name.strip())
    return cleaned or "section"


def section_csv_path(name: str):
    """Path to a section's manifest CSV."""
    return SECTIONS_DIR / f"{slugify_section(name)}.csv"
