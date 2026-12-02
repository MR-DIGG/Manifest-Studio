"""Data models shared across the engine.

The manifest is a flat CSV; each row maps to a :class:`FileEntry`.  The columns
are split into three groups:

* written by the scanner (current state) -- do not edit
* filled in by the editor (desired action) -- ``action``/``new_name``/``new_dir``
* written by the program after execution -- ``status``
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Canonical column order for the manifest CSV. The manifest is now purely
# INFORMATIONAL — it lists files so a bot can reference them; it no longer holds
# staged actions. (action/new_name/new_dir remain as in-memory FileEntry fields
# used by the command runner, but are not serialized.)
FIELDNAMES = [
    "id",
    "current_dir",
    "current_name",
    "ext",
    "size_bytes",
    "modified",
    "resolution",
    "codec",
]

# ---------------------------------------------------------------------------
# Column registry
# ---------------------------------------------------------------------------
# Every column the table can show, in display order.  Each spec is
# ``(key, label, width, anchor, default_visible)``.
#
# CORE columns map to real FileEntry attributes and are always serialized in
# the manifest's first columns.  EXTENDED columns live in ``FileEntry.extra``
# (a flat ``{key: str}`` dict) and are filled in by the scanner when "read media
# info" is on.  Adding a new metadata field is a two-step change: add a row here
# and have the scanner/mediainfo populate that key in ``extra``.
CORE_COLUMNS = [
    # (key, label, width, anchor, default_visible)
    ("current_name", "Name", 240, "w", True),   # editable -> live rename
    ("current_dir", "Folder", 250, "w", True),
    ("ext", "Type", 60, "center", True),
    ("size_bytes", "Size", 85, "e", True),
    ("modified", "Modified", 150, "center", True),
    ("resolution", "Resolution", 100, "center", True),
    ("codec", "Codec", 90, "center", True),
]

EXTENDED_COLUMNS = [
    # derived — computed by the scanner from resolution/bitrate/codec/fps
    # (see app/quality.py). Not read from or written to the file itself.
    ("quality", "Quality", 90, "center", True),
    # filesystem (free — from os.stat, no file open)
    ("created", "Created", 150, "center", False),
    ("accessed", "Accessed", 150, "center", False),
    ("attributes", "Attrs", 70, "center", False),
    # general media
    ("duration", "Duration", 90, "center", False),
    ("container", "Container", 110, "center", False),
    # video
    ("codec_long", "Codec (full)", 160, "w", False),
    ("profile", "Profile", 90, "center", False),
    ("pix_fmt", "Pixel Fmt", 90, "center", False),
    ("fps", "FPS", 70, "center", False),
    ("video_bitrate", "Video Rate", 100, "e", False),
    ("aspect", "Aspect", 80, "center", False),
    ("color_space", "Color Space", 100, "center", False),
    ("scan_type", "Scan", 95, "center", False),
    ("frames", "Frames", 80, "e", False),
    # audio
    ("audio_codec", "Audio Codec", 110, "center", False),
    ("sample_rate", "Sample Rate", 95, "e", False),
    ("channels", "Channels", 75, "center", False),
    ("channel_layout", "Layout", 90, "center", False),
    ("audio_bitrate", "Audio Rate", 100, "e", False),
    # container / tag metadata
    ("title", "Title", 160, "w", False),
    ("artist", "Artist", 130, "w", False),
    ("album", "Album", 130, "w", False),
    ("genre", "Genre", 90, "center", False),
    ("year", "Year", 60, "center", False),
    ("track", "Track", 60, "center", False),
    # image header
    ("color_mode", "Color Mode", 100, "center", False),
    ("bit_depth", "Bit Depth", 80, "center", False),
    ("alpha", "Alpha", 60, "center", False),
    # image EXIF (photos)
    ("date_taken", "Date Taken", 150, "center", False),
    ("camera_make", "Cam Make", 110, "w", False),
    ("camera_model", "Cam Model", 130, "w", False),
    ("lens", "Lens", 130, "w", False),
    ("gps", "GPS", 140, "w", False),
    ("orientation", "Orientation", 90, "center", False),
    ("iso", "ISO", 60, "e", False),
    ("aperture", "Aperture", 80, "center", False),
    ("shutter", "Shutter", 80, "center", False),
    ("focal_length", "Focal", 75, "center", False),
]

ALL_COLUMNS = CORE_COLUMNS + EXTENDED_COLUMNS

# keys that live in FileEntry.extra and get their own manifest CSV columns
EXTENDED_KEYS = [c[0] for c in EXTENDED_COLUMNS]

# full CSV header: the eight core columns followed by every extended key.
# Custom-tag columns (see below) are appended dynamically by the manifest
# writer, so this is the *base* header, not the complete one.
MANIFEST_FIELDNAMES = FIELDNAMES + EXTENDED_KEYS

# --- field provenance -------------------------------------------------------
# Filesystem fields are read fresh from os.stat on every scan (cheap).
# Media/EXIF fields are read by probing the file and are cached by size+mtime.
# Anything else in FileEntry.extra is an app-managed CUSTOM TAG that lives ONLY
# in the manifest (e.g. peak_quality) — never read from or written to the file.
FILESYSTEM_KEYS = {"created", "accessed", "attributes"}
FILE_DERIVED_KEYS = set(EXTENDED_KEYS)
MEDIA_DERIVED_KEYS = FILE_DERIVED_KEYS - FILESYSTEM_KEYS

# row columns that are NOT custom tags (so from_row knows what to treat as one)
_RESERVED_ROW_KEYS = set(FIELDNAMES) | {"action", "new_name", "new_dir", "status"}


def is_custom_tag(key: str) -> bool:
    """True if ``key`` is an app-managed custom tag (manifest-only)."""
    return key not in FILE_DERIVED_KEYS


def custom_tag_keys(entries) -> list[str]:
    """Sorted custom-tag keys present (with a value) across ``entries``."""
    keys: set[str] = set()
    for e in entries:
        for k, v in e.extra.items():
            if v and is_custom_tag(k):
                keys.add(k)
    return sorted(keys)


def all_column_keys() -> list[str]:
    """Every static column key, in display order."""
    return [c[0] for c in ALL_COLUMNS]


def default_visible_keys() -> list[str]:
    """Column keys shown by default (the original seven)."""
    return [c[0] for c in ALL_COLUMNS if c[4]]

# Action values used internally by the command runner / executor.
ACTION_NONE = ""
ACTION_RENAME = "RENAME"
ACTION_MOVE = "MOVE"
ACTION_COPY = "COPY"
ACTION_DELETE = "DELETE"
ACTION_TAG = "TAG"  # write embedded metadata / custom tags into a media file
# Directory-level actions: these operate on a folder PATH, not a manifest entry.
ACTION_MKDIR = "MKDIR"          # create a folder (and any missing parents)
ACTION_RMDIR = "RMDIR"          # send a folder (with contents) to the trash
ACTION_RENAMEDIR = "RENAMEDIR"  # rename a folder in place
DIR_ACTIONS = {ACTION_MKDIR, ACTION_RMDIR, ACTION_RENAMEDIR}
VALID_ACTIONS = {
    ACTION_NONE, ACTION_RENAME, ACTION_MOVE, ACTION_COPY, ACTION_DELETE, ACTION_TAG,
    ACTION_MKDIR, ACTION_RMDIR, ACTION_RENAMEDIR,
}

# Characters Windows forbids in a file name (the name only, not the path).
ILLEGAL_NAME_CHARS = set('\\/:*?"<>|')


@dataclass
class Section:
    """An independent working set: its own directories, options, and manifest."""

    name: str
    directories: list[str] = field(default_factory=list)
    recursive: bool = True
    include_hidden: bool = False

    def add_directory(self, path: str) -> bool:
        path = path.strip()
        if not path or path in self.directories:
            return False
        self.directories.append(path)
        return True

    def remove_directory(self, path: str) -> bool:
        if path in self.directories:
            self.directories.remove(path)
            return True
        return False


@dataclass
class FileEntry:
    """One file as represented by a single manifest row."""

    id: str
    current_dir: str
    current_name: str
    ext: str = ""
    size_bytes: int = 0
    modified: str = ""
    resolution: str = ""
    codec: str = ""
    action: str = ACTION_NONE
    new_name: str = ""
    new_dir: str = ""
    status: str = ""
    # extended, optional metadata keyed by EXTENDED_KEYS (see column registry).
    extra: dict[str, str] = field(default_factory=dict)
    # staged embedded-tag writes for ACTION_TAG: {tag_name: value}.  An empty
    # value means "remove this tag".  In-memory only; never serialized.
    meta_writes: dict[str, str] = field(default_factory=dict)

    # ----- convenience -------------------------------------------------
    @property
    def current_path(self) -> Path:
        return Path(self.current_dir) / self.current_name

    @property
    def has_action(self) -> bool:
        return self.action.strip().upper() in {
            ACTION_RENAME,
            ACTION_MOVE,
            ACTION_DELETE,
            ACTION_TAG,
        }

    @property
    def normalized_action(self) -> str:
        return self.action.strip().upper()

    def to_row(self) -> dict[str, str]:
        # core columns + everything in extra (file-derived fields AND custom
        # tags); the manifest writer's fieldnames decide the column order.
        row = {
            "id": self.id,
            "current_dir": self.current_dir,
            "current_name": self.current_name,
            "ext": self.ext,
            "size_bytes": str(self.size_bytes),
            "modified": self.modified,
            "resolution": self.resolution,
            "codec": self.codec,
        }
        for key, value in self.extra.items():
            if value:
                row[key] = value
        return row

    @classmethod
    def from_row(cls, row: dict[str, str]) -> "FileEntry":
        def get(key: str) -> str:
            return (row.get(key) or "").strip()

        size_raw = get("size_bytes")
        try:
            size = int(size_raw) if size_raw else 0
        except ValueError:
            size = 0

        # every non-core, non-action column becomes an extra value: this covers
        # both file-derived extended fields and app-managed custom tags.
        extra = {
            k: (v or "").strip()
            for k, v in row.items()
            if k not in _RESERVED_ROW_KEYS and (v or "").strip()
        }

        return cls(
            id=get("id"),
            current_dir=get("current_dir"),
            current_name=get("current_name"),
            ext=get("ext"),
            size_bytes=size,
            modified=get("modified"),
            resolution=get("resolution"),
            codec=get("codec"),
            action=get("action"),
            new_name=get("new_name"),
            new_dir=get("new_dir"),
            status=get("status"),
            extra=extra,
        )


@dataclass
class DirOp:
    """A staged directory operation (MKDIR / RMDIR / RENAMEDIR).

    Directories are not manifest entries, so folder commands carry their own
    target ``path`` instead of a file selector.  ``new_name`` is the new leaf
    name for RENAMEDIR (unused by MKDIR/RMDIR).  This is the neutral hand-off
    from the script parser to the executor.
    """

    kind: str          # MKDIR | RMDIR | RENAMEDIR
    path: str          # the folder this operation targets (absolute)
    new_name: str = ""  # RENAMEDIR only: the new leaf folder name
    lineno: int = 0     # source line in the command file (for error messages)


@dataclass
class PlannedAction:
    """A validated operation ready to be executed."""

    entry_id: str
    kind: str  # RENAME | MOVE | COPY | DELETE | TAG
    src: Path
    dst: Path | None = None  # destination path (None for DELETE -> trash, TAG -> in place)
    description: str = ""
    meta: dict[str, str] | None = None  # tag writes for ACTION_TAG


@dataclass
class Problem:
    """A validation issue that blocks (or warns about) an entry."""

    entry_id: str
    name: str
    message: str
    fatal: bool = True


@dataclass
class PlanResult:
    """Outcome of validating the manifest before execution."""

    actions: list[PlannedAction] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(p.fatal for p in self.problems)

    @property
    def fatal_problems(self) -> list[Problem]:
        return [p for p in self.problems if p.fatal]

    @property
    def warnings(self) -> list[Problem]:
        return [p for p in self.problems if not p.fatal]
