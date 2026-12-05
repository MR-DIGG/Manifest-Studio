"""Folder browsing helpers for the explorer window (no GUI dependency).

Lists a folder's contents, finds the standard places (drives, Downloads, ...),
and keeps the user's pinned locations in ``data/explorer.json``.
"""
from __future__ import annotations

import json
import os
import string
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import paths

SETTINGS_PATH = paths.DATA_DIR / "explorer.json"


@dataclass
class Item:
    path: str
    name: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0

    @property
    def ext(self) -> str:
        return "" if self.is_dir else os.path.splitext(self.name)[1].lower()


def list_folder(folder: str, show_hidden: bool = False) -> tuple[list[Item], list[str]]:
    """Folders first, then files, each sorted by name.  Returns (items, errors);
    an unreadable folder gives no items and one error."""
    items: list[Item] = []
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError as exc:
        return [], [f"{folder}: {exc.strerror or exc}"]
    for e in entries:
        if not show_hidden and _hidden(e):
            continue
        try:
            is_dir = e.is_dir()
            st = e.stat()
        except OSError:
            continue
        items.append(Item(e.path, e.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
    items.sort(key=lambda i: (not i.is_dir, i.name.lower()))
    return items, []


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith("."):
        return True
    if sys.platform == "win32":
        try:
            attrs = entry.stat().st_file_attributes  # type: ignore[attr-defined]
            return bool(attrs & 0x2 or attrs & 0x4)  # hidden or system
        except (OSError, AttributeError):
            return False
    return False


def drives() -> list[str]:
    """Drive roots that exist (C:\\, D:\\, ...) on Windows; '/' elsewhere."""
    if sys.platform != "win32":
        return ["/"]
    return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]


def standard_places() -> list[tuple[str, str]]:
    """(label, path) for Home, Desktop, Documents, Downloads, Pictures, Videos
    and Music where they exist."""
    home = Path.home()
    out = [("Home", str(home))]
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"):
        p = home / name
        if p.is_dir():
            out.append((name, str(p)))
    return out


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def fmt_time(ts: float) -> str:
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    if d.date() == datetime.now().date():
        return d.strftime("%H:%M")
    return d.strftime("%Y-%m-%d")


def drive_of(path: str) -> str:
    """'C:' on Windows, the first path part elsewhere (for 'spread over N drives')."""
    drive = os.path.splitdrive(path)[0]
    if drive:
        return drive.upper()
    parts = Path(path).parts
    return parts[1] if len(parts) > 1 else "/"


# ----- pinned locations -----------------------------------------------------
def load_settings(path: Path | None = None) -> dict:
    p = path or SETTINGS_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data: dict, path: Path | None = None) -> None:
    p = path or SETTINGS_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)
