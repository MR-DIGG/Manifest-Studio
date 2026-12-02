"""Walk the tracked directories and build the combined manifest."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import mediainfo
from .models import MEDIA_DERIVED_KEYS, FileEntry, is_custom_tag
from .quality import compute_quality


def _stable_id(abs_path: str) -> str:
    """Deterministic short id derived from the absolute path."""
    norm = os.path.normcase(os.path.normpath(abs_path))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _fmt_time(ts: float) -> str:
    """Format a stat timestamp like the ``modified`` column ('' on failure)."""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return ""


def _attr_string(st: os.stat_result) -> str:
    """Compact Windows attribute flags, e.g. 'H,R' ('' elsewhere / on none)."""
    try:
        a = st.st_file_attributes  # type: ignore[attr-defined]
    except AttributeError:
        return ""
    flags = []
    if a & 0x2:
        flags.append("H")   # hidden
    if a & 0x1:
        flags.append("R")   # read-only
    if a & 0x4:
        flags.append("S")   # system
    if a & 0x20:
        flags.append("A")   # archive
    return ",".join(flags)


def _is_hidden(path: Path) -> bool:
    name = path.name
    if name.startswith("."):
        return True
    # Windows hidden attribute
    try:
        attrs = os.stat(path).st_file_attributes  # type: ignore[attr-defined]
        return bool(attrs & 2)  # FILE_ATTRIBUTE_HIDDEN
    except (AttributeError, OSError):
        return False


# Probe-evidence keys: media-derived fields that prove an actual probe ran.
# The derived ``quality`` tier is excluded because it is computed arithmetic,
# not read from the file, so on its own it does not prove the file was probed.
_PROBE_EVIDENCE_KEYS = MEDIA_DERIVED_KEYS - {"quality"}


def _has_media_data(entry: FileEntry) -> bool:
    """True if a prior scan actually captured media info for this file.

    Used to tell a genuinely-probed entry apart from one that was recorded with
    empty media fields (e.g. because ffprobe was unavailable at the time).  The
    former can be reused from cache; the latter should be re-probed so the
    missing data gets filled in.
    """
    if entry.resolution or entry.codec:
        return True
    return any(entry.extra.get(k) for k in _PROBE_EVIDENCE_KEYS)


def scan_directories(
    directories: list[str],
    recursive: bool = True,
    include_hidden: bool = False,
    read_media: bool = True,
    previous: list[FileEntry] | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> list[FileEntry]:
    """Return a FileEntry for every file across all directories.

    Directories are de-duplicated and missing ones are skipped silently
    (the caller can report them separately).

    Every file records its filesystem metadata (created/accessed times and
    Windows attribute flags).  When ``read_media`` is on, media files are probed
    for ``resolution``/``codec`` plus all extended fields (see
    ``mediainfo.extract``).

    ``previous`` is the prior scan's entries and serves two purposes:
      * cache — a media file whose id, size, and modified time are unchanged
        reuses the prior probe instead of re-running ffprobe; and
      * custom-tag carry-forward — app-managed tags (e.g. peak_quality) live
        ONLY in the manifest, so they are copied forward from the prior entry
        for every file (they are never read from disk).

    ``progress``, if given, is called as ``progress(files_seen, media_probed)``
    periodically so a caller (e.g. the GUI) can show activity during a long
    scan.  It must be safe to call from a worker thread.  ``cancel``, if given,
    is polled the same way; returning ``True`` stops the scan early and returns
    whatever has been collected so far.
    """
    prev_by_id = {p.id: p for p in (previous or [])}
    seen_ids: set[str] = set()
    entries: list[FileEntry] = []
    files_seen = 0
    media_probed = 0

    for directory in dict.fromkeys(directories):
        root = Path(directory)
        if not root.is_dir():
            continue

        if recursive:
            walker = os.walk(root)
        else:
            walker = [(str(root), [], [f.name for f in os.scandir(root) if f.is_file()])]

        for dirpath, dirnames, filenames in walker:
            dpath = Path(dirpath)
            if not include_hidden and recursive:
                # prune hidden subdirectories in-place so os.walk skips them
                dirnames[:] = [d for d in dirnames if not _is_hidden(dpath / d)]

            if cancel is not None and cancel():
                entries.sort(key=lambda e: (e.current_dir.lower(), e.current_name.lower()))
                return entries

            for filename in filenames:
                fpath = dpath / filename
                try:
                    if not include_hidden and _is_hidden(fpath):
                        continue
                    st = fpath.stat()
                except OSError:
                    continue

                fid = _stable_id(str(fpath.resolve()))
                if fid in seen_ids:
                    continue  # same file reachable from two tracked roots
                seen_ids.add(fid)
                files_seen += 1

                ext = fpath.suffix.lower().lstrip(".")
                modified = datetime.fromtimestamp(st.st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )

                prev = prev_by_id.get(fid)

                # filesystem metadata is free (already have the stat result)
                extra: dict[str, str] = {}
                created = _fmt_time(getattr(st, "st_birthtime", st.st_ctime))
                if created:
                    extra["created"] = created
                accessed = _fmt_time(st.st_atime)
                if accessed:
                    extra["accessed"] = accessed
                attrs = _attr_string(st)
                if attrs:
                    extra["attributes"] = attrs

                # carry forward app-managed custom tags (manifest-only, e.g.
                # peak_quality) — these are never read from the file itself.
                if prev:
                    for key, value in prev.extra.items():
                        if value and is_custom_tag(key):
                            extra[key] = value

                resolution = ""
                codec = ""
                if read_media and mediainfo.is_media(ext):
                    # Reuse a prior probe only when the file is unchanged AND the
                    # prior entry actually holds media data.  An unchanged file
                    # whose prior record has empty media fields (never probed,
                    # e.g. ffprobe was missing) falls through and is probed now.
                    cached = (prev is not None
                              and prev.size_bytes == st.st_size
                              and prev.modified == modified
                              and _has_media_data(prev))
                    if cached:
                        # reuse the prior probe: unchanged file, no ffprobe
                        resolution = prev.resolution
                        codec = prev.codec
                        for key, value in prev.extra.items():
                            if value and key in MEDIA_DERIVED_KEYS:
                                extra[key] = value
                    else:
                        if cancel is not None and cancel():
                            entries.sort(
                                key=lambda e: (e.current_dir.lower(),
                                               e.current_name.lower()))
                            return entries
                        meta = mediainfo.extract(fpath, ext)
                        resolution = meta.get("resolution", "")
                        codec = meta.get("codec", "")
                        for key, value in meta.items():
                            if key in ("resolution", "codec") or not value:
                                continue
                            extra[key] = value
                        media_probed += 1
                        if progress is not None and media_probed % 25 == 0:
                            progress(files_seen, media_probed)

                    # derived quality tier — recomputed every scan (so config
                    # threshold changes take effect) for video files; cheap
                    # arithmetic, no extra file access. fps present => video.
                    # size/duration/audio let it estimate a bitrate for mkv/avi
                    # whose containers don't report a stream rate.
                    if extra.get("fps"):
                        extra["quality"] = compute_quality(
                            resolution,
                            extra.get("video_bitrate", ""),
                            codec,
                            extra.get("fps", ""),
                            size_bytes=st.st_size,
                            duration=extra.get("duration", ""),
                            audio_bitrate=extra.get("audio_bitrate", ""),
                        )

                entries.append(
                    FileEntry(
                        id=fid,
                        current_dir=str(dpath),
                        current_name=filename,
                        ext=ext,
                        size_bytes=st.st_size,
                        modified=modified,
                        resolution=resolution,
                        codec=codec,
                        extra=extra,
                    )
                )

    if progress is not None:
        progress(files_seen, media_probed)
    entries.sort(key=lambda e: (e.current_dir.lower(), e.current_name.lower()))
    return entries


def merge_staged_actions(
    fresh: list[FileEntry], previous: list[FileEntry]
) -> list[FileEntry]:
    """Carry staged actions from a previous manifest onto a fresh scan.

    Metadata (size, modified, etc.) always comes from the fresh scan, but any
    ``action``/``new_name``/``new_dir`` the user already staged for a file that
    still exists is preserved so a re-scan does not wipe pending work.
    """
    staged = {
        e.id: e
        for e in previous
        if e.has_action or e.new_name or e.new_dir
    }
    for entry in fresh:
        old = staged.get(entry.id)
        if old:
            entry.action = old.action
            entry.new_name = old.new_name
            entry.new_dir = old.new_dir
    return fresh
