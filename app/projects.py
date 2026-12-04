"""Projects: named, link-only collections of files.

A project never owns, moves or copies a file.  It stores a *link* to each file
where it already lives, plus enough identity to find the file again if it is
renamed or moved outside the app:

* the full path (how the file is opened),
* size and modified time (to notice it changed or was replaced),
* the file's identity on its volume (``st_dev`` + ``st_ino``; on Windows these
  are the volume serial number and the NTFS file ID, which survive a rename or
  a move within the same drive).

Projects nest without a depth limit: each project may have one parent project
(``parent_id``), so projects form a tree.  A parent shows its own files plus
every file of the projects inside it (``ProjectStore.all_links``).  Loops are
refused.

Each project is one JSON file in ``data/projects/<id>.json``.  This module has
no GUI dependency.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths

# Link states reported by check_link / check_project.
OK = "ok"
CHANGED = "changed"  # still at its path, but size or modified time differ
MISSING = "missing"  # nothing at its path any more

DEFAULT_COLORS = ["#2f9bff", "#3fb950", "#a371f7", "#d29922", "#f0883e", "#db61a2"]

# Folders never worth descending into while hunting for a moved file.
_SKIP_DIRS = {"$recycle.bin", "system volume information", ".git", "node_modules"}


def norm_path(path: str | os.PathLike) -> str:
    """Absolute, normalised path; case-folded where the OS ignores case."""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def file_identity(st: os.stat_result) -> str:
    """Volume + file id, or '' when the OS does not provide a useful one."""
    if not st.st_ino:
        return ""
    return f"{st.st_dev}:{st.st_ino}"


@dataclass
class Link:
    path: str
    size: int = 0
    mtime: float = 0.0
    identity: str = ""
    group: str = ""
    tags: dict[str, str] = field(default_factory=dict)
    note: str = ""
    added: float = 0.0

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def folder(self) -> str:
        return os.path.dirname(self.path)

    @classmethod
    def for_file(cls, path: str | os.PathLike, group: str = "") -> "Link":
        p = os.path.abspath(os.fspath(path))
        st = os.stat(p)
        return cls(path=p, size=st.st_size, mtime=st.st_mtime,
                   identity=file_identity(st), group=group, added=time.time())

    def refresh_from_disk(self) -> None:
        """Re-read size, modified time and identity from the current path."""
        st = os.stat(self.path)
        self.size, self.mtime, self.identity = st.st_size, st.st_mtime, file_identity(st)

    @classmethod
    def from_dict(cls, d: dict) -> "Link":
        return cls(
            path=str(d.get("path", "")),
            size=int(d.get("size", 0) or 0),
            mtime=float(d.get("mtime", 0) or 0),
            identity=str(d.get("identity", "")),
            group=str(d.get("group", "")),
            tags={str(k): str(v) for k, v in (d.get("tags") or {}).items()},
            note=str(d.get("note", "")),
            added=float(d.get("added", 0) or 0),
        )


@dataclass
class Project:
    name: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    color: str = DEFAULT_COLORS[0]
    groups: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    parent_id: str = ""  # "" = a top-level project

    # ----- links -------------------------------------------------------
    def find(self, path: str | os.PathLike) -> Link | None:
        key = norm_path(path)
        for link in self.links:
            if norm_path(link.path) == key:
                return link
        return None

    def add(self, path: str | os.PathLike, group: str = "") -> Link:
        """Link one file.  Linking a file that is already in the project just
        returns (and, if a group is given, regroups) the existing link."""
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Not a file: {path}")
        existing = self.find(path)
        if existing:
            if group:
                existing.group = group
            return existing
        link = Link.for_file(path, group)
        if group and group not in self.groups:
            self.groups.append(group)
        self.links.append(link)
        return link

    def add_many(self, paths_: list, group: str = "") -> tuple[list[Link], list[str]]:
        """Link several files.  Returns (links, errors) — one bad path does not
        stop the rest."""
        added, errors = [], []
        for p in paths_:
            try:
                added.append(self.add(p, group))
            except OSError as exc:
                errors.append(f"{p}: {exc}")
        return added, errors

    def remove(self, path: str | os.PathLike) -> bool:
        """Unlink a file.  The file itself is never touched."""
        key = norm_path(path)
        before = len(self.links)
        self.links = [l for l in self.links if norm_path(l.path) != key]
        return len(self.links) != before

    def in_group(self, group: str) -> list[Link]:
        return [l for l in self.links if l.group == group]

    def rename_group(self, old: str, new: str) -> None:
        self.groups = [new if g == old else g for g in self.groups]
        for l in self.links:
            if l.group == old:
                l.group = new

    def folders(self) -> list[str]:
        """Distinct folders the project's files live in (sorted)."""
        return sorted({l.folder for l in self.links}, key=str.lower)

    # ----- persistence ---------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        d["version"] = 1
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        return cls(
            name=str(d.get("name", "Untitled")),
            id=str(d.get("id") or uuid.uuid4().hex[:12]),
            color=str(d.get("color", DEFAULT_COLORS[0])),
            groups=[str(g) for g in d.get("groups", [])],
            links=[Link.from_dict(x) for x in d.get("links", [])],
            created=float(d.get("created", 0) or 0),
            parent_id=str(d.get("parent_id", "") or ""),
        )


# ---------------------------------------------------------------------------
# Link health
# ---------------------------------------------------------------------------
def check_link(link: Link) -> str:
    try:
        st = os.stat(link.path)
    except OSError:
        return MISSING
    if not os.path.isfile(link.path):
        return MISSING
    if st.st_size != link.size or abs(st.st_mtime - link.mtime) > 1:
        return CHANGED
    return OK


def check_project(project: Project) -> dict[str, list[Link]]:
    """Group a project's links by state: {'ok': [...], 'changed': [...], 'missing': [...]}."""
    out: dict[str, list[Link]] = {OK: [], CHANGED: [], MISSING: []}
    for link in project.links:
        out[check_link(link)].append(link)
    return out


def default_search_roots(project: Project) -> list[str]:
    """Where to look for missing files: every folder the project uses and the
    folder above each, deduplicated (a parent replaces its children)."""
    cands = set()
    for f in project.folders():
        cands.add(norm_path(f))
        parent = os.path.dirname(f)
        if parent and parent != f:
            cands.add(norm_path(parent))
    roots = []
    for c in sorted(cands, key=len):
        if not any(c == r or c.startswith(r.rstrip(os.sep) + os.sep) for r in roots):
            roots.append(c)
    return [r for r in roots if os.path.isdir(r)]


def _walk_files(roots: list[str], limit: int):
    seen = 0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS]
            for fn in filenames:
                seen += 1
                if seen > limit:
                    return
                yield os.path.join(dirpath, fn)


def find_moved(links: list[Link], roots: list[str], limit: int = 200_000) -> dict[int, str]:
    """Look for where missing files went.

    Pass 1 matches the file identity (survives rename + move on one drive).
    Pass 2, for anything still unmatched, matches name + size.
    Returns {index into ``links``: new path}.  Nothing is changed.
    """
    by_id = {l.identity: i for i, l in enumerate(links) if l.identity}
    by_name = {(l.name.lower(), l.size): i for i, l in enumerate(links)}
    found: dict[int, str] = {}
    name_hits: dict[int, str] = {}
    for path in _walk_files(roots, limit):
        try:
            st = os.stat(path)
        except OSError:
            continue
        ident = file_identity(st)
        if ident and ident in by_id:
            found[by_id[ident]] = path
            continue
        key = (os.path.basename(path).lower(), st.st_size)
        if key in by_name and by_name[key] not in name_hits:
            name_hits[by_name[key]] = path
        if len(found) == len(links):
            break
    for i, p in name_hits.items():
        found.setdefault(i, p)
    return found


def relink(link: Link, new_path: str | os.PathLike) -> None:
    """Point a link at a new file and refresh its details."""
    if not os.path.isfile(new_path):
        raise FileNotFoundError(f"Not a file: {new_path}")
    link.path = os.path.abspath(os.fspath(new_path))
    link.refresh_from_disk()


def repair_project(project: Project, roots: list[str] | None = None) -> tuple[int, int]:
    """Find and relink every missing file it can.  Returns (fixed, still_missing)."""
    missing = check_project(project)[MISSING]
    if not missing:
        return 0, 0
    hits = find_moved(missing, roots if roots is not None else default_search_roots(project))
    for i, new_path in hits.items():
        relink(missing[i], new_path)
    return len(hits), len(missing) - len(hits)


# ---------------------------------------------------------------------------
# Store: all projects on disk
# ---------------------------------------------------------------------------
class ProjectStore:
    def __init__(self, folder: str | os.PathLike | None = None) -> None:
        self.folder = Path(folder) if folder else paths.PROJECTS_DIR
        self.folder.mkdir(parents=True, exist_ok=True)
        self.projects: list[Project] = []
        self.load()

    def _file(self, project: Project) -> Path:
        return self.folder / f"{project.id}.json"

    def load(self) -> None:
        self.projects = []
        for f in sorted(self.folder.glob("*.json")):
            try:
                self.projects.append(Project.from_dict(json.loads(f.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError, AttributeError):
                continue  # a damaged file is skipped, not fatal
        self.projects.sort(key=lambda p: p.created)
        # a parent that no longer exists (or a damaged loop) -> top level
        ids = {p.id for p in self.projects}
        for p in self.projects:
            if p.parent_id and (p.parent_id not in ids or p.id in self._ancestor_ids(p.parent_id)):
                p.parent_id = ""

    def save(self, project: Project) -> None:
        target = self._file(project)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(project.to_dict(), indent=1), encoding="utf-8")
        os.replace(tmp, target)  # atomic: a crash never leaves half a file

    def get(self, project_id: str) -> Project | None:
        return next((p for p in self.projects if p.id == project_id), None)

    def create(self, name: str, color: str | None = None, parent: Project | None = None) -> Project:
        name = name.strip() or "Untitled"
        if color is None:
            color = DEFAULT_COLORS[len(self.projects) % len(DEFAULT_COLORS)]
        project = Project(name=name, color=color, parent_id=parent.id if parent else "")
        self.projects.append(project)
        self.save(project)
        return project

    def delete(self, project: Project, with_children: bool = False) -> None:
        """Delete the project (its list of links).  Linked files are untouched.

        Projects inside it move up one level to its parent, unless
        ``with_children`` is true, in which case the whole branch is deleted."""
        kids = self.children(project)
        if with_children:
            for kid in kids:
                self.delete(kid, with_children=True)
        else:
            for kid in kids:
                kid.parent_id = project.parent_id
                self.save(kid)
        self.projects = [p for p in self.projects if p.id != project.id]
        try:
            self._file(project).unlink()
        except FileNotFoundError:
            pass

    # ----- nesting ---------------------------------------------------------
    def _ancestor_ids(self, project_id: str) -> list[str]:
        """Ids from ``project_id`` up to the top, stopping safely at a loop."""
        out, seen, cur = [], set(), project_id
        while cur and cur not in seen:
            seen.add(cur)
            out.append(cur)
            nxt = self.get(cur)
            cur = nxt.parent_id if nxt else ""
        return out

    def parent(self, project: Project) -> Project | None:
        return self.get(project.parent_id) if project.parent_id else None

    def ancestors(self, project: Project) -> list[Project]:
        """Parent, grandparent, ... up to the top (nearest first)."""
        ids = self._ancestor_ids(project.parent_id) if project.parent_id else []
        return [p for p in (self.get(i) for i in ids) if p]

    def path_of(self, project: Project) -> list[Project]:
        """Breadcrumb from the top-level project down to ``project``."""
        return list(reversed(self.ancestors(project))) + [project]

    def roots(self) -> list[Project]:
        return [p for p in self.projects if not p.parent_id]

    def children(self, project: Project) -> list[Project]:
        return [p for p in self.projects if p.parent_id == project.id]

    def descendants(self, project: Project) -> list[Project]:
        """Every project inside ``project``, at any depth (depth-first)."""
        out, stack = [], list(reversed(self.children(project)))
        while stack:
            p = stack.pop()
            out.append(p)
            stack.extend(reversed(self.children(p)))
        return out

    def can_nest(self, child: Project, parent: Project | None) -> bool:
        """False if putting ``child`` inside ``parent`` would make a loop."""
        if parent is None:
            return True
        return child.id not in self._ancestor_ids(parent.id)

    def set_parent(self, child: Project, parent: Project | None) -> None:
        """Move ``child`` (with everything inside it) into ``parent``;
        ``None`` makes it top-level.  Raises ValueError on a loop."""
        if not self.can_nest(child, parent):
            raise ValueError(f"Can't put {child.name!r} inside itself or one of its own sub-projects.")
        child.parent_id = parent.id if parent else ""
        self.save(child)

    def wrap(self, projects_: list[Project], name: str, color: str | None = None) -> Project:
        """Create a new project and put the given projects inside it.
        The new project takes the place of the first one in the tree, so
        wrapping always works upward without limit."""
        if not projects_:
            raise ValueError("Pick at least one project to wrap.")
        home = self.parent(projects_[0])
        outer = self.create(name, color, parent=home)
        for p in projects_:
            self.set_parent(p, outer)
        return outer

    def all_links(self, project: Project) -> list[tuple[Project, Link]]:
        """The project's own links plus those of every project inside it,
        as (owning project, link).  A file linked in several places in the
        branch appears once, under the nearest (highest) project."""
        seen, out = set(), []
        for p in [project] + self.descendants(project):
            for link in p.links:
                key = norm_path(link.path)
                if key not in seen:
                    seen.add(key)
                    out.append((p, link))
        return out

    def projects_with(self, path: str | os.PathLike) -> list[Project]:
        return [p for p in self.projects if p.find(path)]

    def path_renamed(self, old: str | os.PathLike, new: str | os.PathLike) -> int:
        """A file was renamed or moved by the app: update every link to it.
        Returns how many projects changed."""
        changed = 0
        for project in self.projects:
            link = project.find(old)
            if link:
                link.path = os.path.abspath(os.fspath(new))
                try:
                    link.refresh_from_disk()
                except OSError:
                    pass
                self.save(project)
                changed += 1
        return changed
