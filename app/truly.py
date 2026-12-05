"""Truly connection: lets Ian's local assistant Truly work with projects.

Truly finds apps through a ``truly-connection.toml`` in her
``connections/<id>/`` folder.  For an http connection she:

* checks ``GET /truly/v1/health``  -> ``{"ok": true}``
* calls ``POST /truly/v1/actions/<name>`` with
  ``{"truly_connection": 1, "request_id": ..., "action": ..., "args": {...}}``
  and the header ``X-Truly-Secret``; the reply is
  ``{"ok": true, "summary": ..., "output": ...}`` or ``{"ok": false, "error": ...}``
* asks a copy she started to close with ``POST /truly/v1/quit``.

Apps may tell Truly things (notices) with
``POST http://127.0.0.1:<truly channel port>/v1/connections/<id>/notice``
``{"name": ..., "message": ...}`` plus the same secret header.

Everything here is standard library.  ``Actions`` is the command set and has
no web or GUI code, so it can be tested on its own.  ``Listener`` is the tiny
web server (127.0.0.1 only).  Every command that adds, changes or removes
saves an undo step first (last 20 kept), which ``undo_last`` walks back.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import string
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

from . import paths, projects
from .projects import CHANGED, MISSING, OK, Project, ProjectStore

CONNECTION_ID = "manifest_studio"
PORT = 7466
HOST = "127.0.0.1"
VERSION = "2.0.0"
SEARCH_LIMIT_S = 25.0
UNDO_KEEP = 20
MAX_FILES = 500
MAX_FOLDER_FILES = 5000
NOTICE_EVERY_S = 24 * 3600
TRULY_CHANNEL_PORT = 7342  # Truly's own default; read from her config when found

SECRET_PATH = paths.DATA_DIR / "truly.json"
UNDO_PATH = paths.DATA_DIR / "truly_undo.json"
WATCH_PATH = paths.DATA_DIR / "truly_watch.json"
TEMPLATE_PATH = paths.ASSETS_DIR / "truly-connection.toml"

COLOR_NAMES = {
    "blue": "#2f9bff", "green": "#3fb950", "purple": "#a371f7", "violet": "#a371f7",
    "yellow": "#d29922", "gold": "#d29922", "orange": "#f0883e", "pink": "#db61a2",
    "red": "#f85149", "teal": "#2bb3a3", "cyan": "#39c5cf", "brown": "#a0705a",
    "grey": "#8b949e", "gray": "#8b949e", "white": "#e6edf3", "black": "#30363d",
}

LOOKS = {"list_projects", "describe_project", "list_project_files",
         "find_projects_with_file", "search_projects", "find_missing_files"}


class ActionError(Exception):
    """A plain-words reason a command could not be done."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _text(args: dict, key: str, required: bool = False) -> str:
    v = args.get(key)
    v = "" if v is None else str(v).strip()
    if required and not v:
        raise ActionError(f"Please say the {key.replace('_', ' ')}.")
    return v


def _yes(args: dict, key: str) -> bool:
    v = args.get(key)
    if isinstance(v, str):
        return v.strip().lower() in {"yes", "y", "true", "1", "on"}
    return bool(v)


def _number(args: dict, key: str, default: int, low: int, high: int) -> int:
    v = args.get(key)
    if v in (None, ""):
        return default
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        raise ActionError(f"{key} should be a number.") from None
    return max(low, min(high, n))


def _lines(value: str) -> list[str]:
    out = []
    for line in re.split(r"[\r\n]+", value or ""):
        line = line.strip().strip('"').strip()
        if line:
            out.append(line)
    return out


def _color(value: str) -> str:
    v = value.strip().lower()
    if v in COLOR_NAMES:
        return COLOR_NAMES[v]
    if re.fullmatch(r"#?[0-9a-f]{6}", v):
        return "#" + v.lstrip("#")
    if re.fullmatch(r"#?[0-9a-f]{3}", v):
        return "#" + "".join(c * 2 for c in v.lstrip("#"))
    raise ActionError(f"I don't know the colour {value!r}. Try a name like "
                      f"{', '.join(list(COLOR_NAMES)[:8])}, or #hex.")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _snapshot(store: ProjectStore) -> dict[str, dict]:
    """Every project and binned project, as plain dicts (for undo)."""
    state = {f"p:{p.id}": p.to_dict() for p in store.projects}
    if store.bin_folder.is_dir():
        for f in store.bin_folder.glob("*.json"):
            try:
                state[f"b:{f.stem}"] = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
    return state


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------
class Actions:
    """Truly's project commands.  ``run(name, args)`` -> (summary, output)."""

    def __init__(self, projects_dir: str | os.PathLike | None = None,
                 undo_path: str | os.PathLike | None = None) -> None:
        self.projects_dir = projects_dir
        self.undo_path = Path(undo_path) if undo_path else UNDO_PATH
        self.store = ProjectStore(projects_dir)

    @property
    def names(self) -> list[str]:
        return sorted(n[3:] for n in dir(self) if n.startswith("do_"))

    def run(self, name: str, args: dict | None) -> tuple[str, str]:
        handler = getattr(self, "do_" + name, None)
        if handler is None:
            raise KeyError(name)
        args = args if isinstance(args, dict) else {}
        self.store = ProjectStore(self.projects_dir)  # always work on what is on disk now
        if name in LOOKS or name == "undo_last":
            return handler(args)
        before = _snapshot(self.store)
        summary, output = handler(args)
        after = _snapshot(self.store)
        changed = {k: before.get(k) for k in set(before) | set(after) if before.get(k) != after.get(k)}
        if changed:
            steps = _read_json(self.undo_path, [])
            steps.append({"action": name, "summary": summary, "at": time.time(), "before": changed})
            _write_json(self.undo_path, steps[-UNDO_KEEP:])
            summary += " Say 'undo' to reverse it."
        return summary, output

    # ----- finding things ---------------------------------------------------
    def _label(self, p: Project) -> str:
        return " / ".join(x.name for x in self.store.path_of(p))

    def _project(self, value: str, what: str = "project") -> Project:
        value = value.strip()
        if not value:
            raise ActionError(f"Please say which {what}.")
        store = self.store
        hit = store.get(value)
        if hit:
            return hit
        low = value.lower()
        if "/" in value:
            parts = [x.strip().lower() for x in value.split("/") if x.strip()]
            fits = [p for p in store.projects
                    if [x.name.lower() for x in store.path_of(p)][-len(parts):] == parts]
            if len(fits) == 1:
                return fits[0]
            if fits:
                raise ActionError(self._ambiguous(value, fits))
        exact = [p for p in store.projects if p.name.lower() == low]
        if len(exact) == 1:
            return exact[0]
        if exact:
            raise ActionError(self._ambiguous(value, exact))
        part = [p for p in store.projects if low in p.name.lower()]
        if len(part) == 1:
            return part[0]
        if part:
            raise ActionError(self._ambiguous(value, part))
        names = ", ".join(self._label(p) for p in store.projects[:15]) or "none yet"
        raise ActionError(f"No project is called {value!r}. Projects: {names}.")

    def _ambiguous(self, value: str, fits: list[Project]) -> str:
        listed = "; ".join(f"{self._label(p)} (id {p.id})" for p in fits[:8])
        return f"More than one project fits {value!r}: {listed}. Which one?"

    def _links(self, project: Project, value: str) -> list[projects.Link]:
        """Links named by full paths or names, one per line."""
        items = _lines(value)
        if not items:
            raise ActionError("Please give the files, one per line.")
        if len(items) > MAX_FILES:
            raise ActionError(f"That's {len(items)} files; {MAX_FILES} at most at a time.")
        out, problems = [], []
        for item in items:
            link = project.find(item) if (os.sep in item or "/" in item or ":" in item) else None
            if link is None:
                named = [l for l in project.links if l.name.lower() == os.path.basename(item).lower()]
                if len(named) == 1:
                    link = named[0]
                elif len(named) > 1:
                    problems.append(f"{len(named)} files in {project.name} are called "
                                    f"{os.path.basename(item)}; give the full path")
                    continue
            if link is None:
                problems.append(f"no file in {project.name} is called {item}")
                continue
            if link not in out:
                out.append(link)
        if problems:
            raise ActionError("Nothing was changed: " + "; ".join(problems[:5]) + ".")
        return out

    def _state_counts(self, links) -> dict[str, int]:
        counts = {OK: 0, CHANGED: 0, MISSING: 0}
        for l in links:
            counts[projects.check_link(l)] += 1
        return counts

    # ----- looks -------------------------------------------------------------
    def do_list_projects(self, args: dict) -> tuple[str, str]:
        store = self.store
        inside = _text(args, "inside")
        tops = [self._project(inside)] if inside else store.roots()
        lines: list[str] = []

        def add(p: Project, depth: int) -> None:
            links = [l for _, l in store.all_links(p)]
            missing = sum(1 for l in links if projects.check_link(l) == MISSING)
            extra = f", {missing} missing" if missing else ""
            lines.append(f"{'    ' * depth}- {p.name} (id {p.id}, {p.color}, {_plural(len(links), 'file')}{extra})")
            for kid in store.children(p):
                add(kid, depth + 1)

        for p in tops:
            add(p, 0)
        count = len(lines)
        if _yes(args, "include_deleted"):
            binned = store.binned()
            lines.append(f"In the bin ({len(binned)}):" if binned else "The bin is empty.")
            for p, when in binned:
                lines.append(f"- {p.name} (id {p.id}, deleted {time.strftime('%Y-%m-%d', time.localtime(when))}, "
                             f"{_plural(len(p.links), 'file')})")
        if not count:
            return "There are no projects yet.", "\n".join(lines)
        return f"{_plural(count, 'project')}.", "\n".join(lines)

    def do_describe_project(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        store = self.store
        parent = store.parent(p)
        kids = store.children(p)
        counts = self._state_counts(p.links)
        lines = [f"Name: {p.name} (id {p.id})", f"Path: {self._label(p)}",
                 f"Inside: {parent.name if parent else 'top level'}",
                 f"Colour: {p.color}",
                 f"Note: {p.note or '(none)'}",
                 f"Sub-projects: {', '.join(k.name for k in kids) if kids else 'none'}",
                 f"Files: {len(p.links)} (ok {counts[OK]}, changed {counts[CHANGED]}, missing {counts[MISSING]})"]
        if kids:
            lines.append(f"Files including sub-projects: {len(store.all_links(p))}")
        groups = list(p.groups) + sorted({l.group for l in p.links if l.group and l.group not in p.groups})
        if groups:
            lines.append("Groups: " + ", ".join(f"{g} ({len(p.in_group(g))})" for g in groups))
        ungrouped = len(p.in_group(""))
        if ungrouped and groups:
            lines.append(f"Files in no group: {ungrouped}")
        folders = p.folders()
        if folders:
            lines.append("Folders: " + "; ".join(folders[:20]) + (f" (+{len(folders) - 20} more)" if len(folders) > 20 else ""))
        return (f"{p.name}: {_plural(len(p.links), 'file')}, {counts[MISSING]} missing, "
                f"{_plural(len(kids), 'sub-project')}."), "\n".join(lines)

    def do_list_project_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        group = _text(args, "group")
        state = _text(args, "state").lower()
        if state and state not in (OK, CHANGED, MISSING):
            raise ActionError("state should be ok, changed or missing.")
        limit = _number(args, "limit", 100, 1, 1000)
        pairs = self.store.all_links(p) if _yes(args, "include_subprojects") else [(p, l) for l in p.links]
        rows = []
        for owner, l in pairs:
            if group and l.group.lower() != group.lower():
                continue
            st = projects.check_link(l)
            if state and st != state:
                continue
            bits = [l.name, f"in {l.folder}", st]
            if owner is not p:
                bits.append(f"project {owner.name}")
            if l.group:
                bits.append(f"group {l.group}")
            if l.tags:
                bits.append("tags " + ", ".join(f"{k}={v}" for k, v in l.tags.items()))
            if l.note:
                bits.append(f"note {l.note}")
            rows.append(" | ".join(bits))
        shown = rows[:limit]
        more = f" Showing the first {limit}." if len(rows) > limit else ""
        return f"{_plural(len(rows), 'file')} in {p.name}.{more}", "\n".join(shown)

    def do_find_projects_with_file(self, args: dict) -> tuple[str, str]:
        f = _text(args, "file", True)
        hits = self.store.projects_with(f)
        if not hits:
            return f"No project links to {os.path.basename(f)}.", ""
        return (f"{os.path.basename(f)} is in {_plural(len(hits), 'project')}.",
                "\n".join(f"- {self._label(p)} (id {p.id})" for p in hits))

    def do_search_projects(self, args: dict) -> tuple[str, str]:
        words = [w.lower() for w in _text(args, "query", True).split()]
        scope_name = _text(args, "project")
        if scope_name:
            top = self._project(scope_name)
            scope = [top] + self.store.descendants(top)
        else:
            scope = list(self.store.projects)

        def fits(text: str) -> bool:
            t = text.lower()
            return all(w in t for w in words)

        proj_hits = [p for p in scope if fits(p.name + " " + p.note)]
        file_hits = []
        for p in scope:
            for l in p.links:
                hay = " ".join([l.name, l.note, l.group] + [f"{k} {v}" for k, v in l.tags.items()])
                if fits(hay):
                    file_hits.append((p, l))
        lines = [f"Project: {self._label(p)} (id {p.id})" + (f" - {p.note}" if p.note else "") for p in proj_hits]
        lines += [f"File: {l.path} (project {p.name})" for p, l in file_hits[:200]]
        return (f"Found {_plural(len(proj_hits), 'project')} and {_plural(len(file_hits), 'file')}.",
                "\n".join(lines))

    def _hunt(self, p: Project, search_in: str):
        branch = [p] + self.store.descendants(p)
        owners, missing = [], []
        for q in branch:
            for l in q.links:
                if projects.check_link(l) == MISSING:
                    owners.append(q)
                    missing.append(l)
        roots: list[str] = []
        for q in branch:
            roots += projects.default_search_roots(q)
        if search_in:
            if not os.path.isdir(search_in):
                raise ActionError(f"There is no folder {search_in}.")
            roots.insert(0, search_in)
        roots = list(dict.fromkeys(roots))
        res = projects.search_moved(missing, roots, time_limit=SEARCH_LIMIT_S) if missing else projects.SearchResult()
        return owners, missing, res

    def _hunt_text(self, missing, res) -> list[str]:
        lines = []
        for i, new in res.found.items():
            lines.append(f"Found: {missing[i].path} -> {new}")
        for i, cands in res.unsure.items():
            lines.append(f"Not sure: {missing[i].path} could be " + " or ".join(cands[:5]))
        for i, l in enumerate(missing):
            if i not in res.found and i not in res.unsure:
                lines.append(f"Not found: {l.path}")
        return lines

    def do_find_missing_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        owners, missing, res = self._hunt(p, _text(args, "search_in"))
        if not missing:
            return f"Nothing is missing in {p.name}.", ""
        stop = f" I stopped after {res.scanned:,} files ({int(SEARCH_LIMIT_S)} s), so there may be more." if res.timed_out else ""
        return (f"{_plural(len(missing), 'file')} missing in {p.name}: found {len(res.found)} for sure, "
                f"{len(res.unsure)} unsure. Nothing was changed.{stop}"), "\n".join(self._hunt_text(missing, res))

    # ----- adds --------------------------------------------------------------
    def do_create_project(self, args: dict) -> tuple[str, str]:
        name = _text(args, "name", True)
        inside = _text(args, "inside")
        parent = self._project(inside) if inside else None
        color = _color(_text(args, "color")) if _text(args, "color") else None
        p = self.store.create(name, color, parent=parent)
        note = _text(args, "note")
        if note:
            p.note = note
            self.store.save(p)
        where = f" inside {self._label(parent)}" if parent else ""
        return f"Made the project {p.name}{where}.", f"id {p.id}"

    def do_add_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        files = _lines(_text(args, "files", True))
        if len(files) > MAX_FILES:
            raise ActionError(f"That's {len(files)} files; {MAX_FILES} at most at a time.")
        return self._link(p, files, _text(args, "group"))

    def _link(self, p: Project, files: list[str], group: str, extra: str = "") -> tuple[str, str]:
        before = {projects.norm_path(l.path) for l in p.links}
        added, errors = p.add_many(files, group)
        new = [l for l in added if projects.norm_path(l.path) not in before]
        if group and group not in p.groups:
            p.groups.append(group)
        self.store.save(p)
        already = len(added) - len(new)
        bits = [f"Linked {_plural(len(new), 'file')} to {p.name}" + (f" in group {group}" if group else "") + "."]
        if already:
            bits.append(f"{already} were already in it.")
        if errors:
            bits.append(f"{len(errors)} couldn't be linked.")
        out = "\n".join(errors[:50])
        return " ".join(bits) + extra, out

    def do_add_folder(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        folder = _text(args, "folder", True)
        only = [x for x in re.split(r"[,;\s]+", _text(args, "only")) if x]
        only = [x if any(c in x for c in "*?") else ("*." + x.lstrip(".")) for x in only]
        try:
            files, capped = projects.folder_files(folder, _yes(args, "include_subfolders"), only, MAX_FOLDER_FILES)
        except FileNotFoundError:
            raise ActionError(f"There is no folder {folder}.") from None
        if not files:
            return f"No matching files in {folder}; nothing was linked.", ""
        extra = f" I stopped at {MAX_FOLDER_FILES:,} files." if capped else ""
        return self._link(p, files, _text(args, "group"), extra)

    def do_create_group(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        g = _text(args, "group", True)
        if any(x.lower() == g.lower() for x in p.groups):
            return f"{p.name} already has a group called {g}.", ""
        p.groups.append(g)
        self.store.save(p)
        return f"Added the group {g} to {p.name}.", ""

    def do_restore_project(self, args: dict) -> tuple[str, str]:
        value = _text(args, "project", True).lower()
        binned = self.store.binned()
        fits = [p for p, _ in binned if p.id == value] or [p for p, _ in binned if p.name.lower() == value] \
            or [p for p, _ in binned if value in p.name.lower()]
        if not fits:
            names = ", ".join(p.name for p, _ in binned[:15]) or "it is empty"
            raise ActionError(f"No project called {value!r} is in the bin ({names}).")
        if len(fits) > 1:
            raise ActionError("More than one deleted project fits: "
                              + "; ".join(f"{p.name} (id {p.id})" for p in fits[:8]) + ". Which one?")
        p = self.store.restore(fits[0].id)
        parent = self.store.parent(p)
        where = f" inside {self._label(parent)}" if parent else " at the top level"
        return f"Brought {p.name} back{where} with {_plural(len(p.links), 'file')}.", f"id {p.id}"

    # ----- changes -----------------------------------------------------------
    def do_rename_project(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        new = _text(args, "new_name", True)
        old, p.name = p.name, new
        self.store.save(p)
        return f"Renamed {old} to {new}.", ""

    def do_move_project(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        into = _text(args, "into")
        parent = self._project(into) if into else None
        try:
            self.store.set_parent(p, parent)
        except ValueError as exc:
            raise ActionError(str(exc)) from None
        return (f"Moved {p.name} " + (f"inside {self._label(parent)}." if parent else "to the top level.")), ""

    def do_set_project_color(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        p.color = _color(_text(args, "color", True))
        self.store.save(p)
        return f"{p.name} is now {p.color}.", ""

    def do_set_project_note(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        p.note = _text(args, "note")
        self.store.save(p)
        return (f"Updated the note on {p.name}." if p.note else f"Cleared the note on {p.name}."), ""

    def _group(self, p: Project, name: str) -> str:
        for g in list(p.groups) + [l.group for l in p.links]:
            if g and g.lower() == name.lower():
                return g
        raise ActionError(f"{p.name} has no group called {name!r}. Groups: {', '.join(p.groups) or 'none'}.")

    def do_rename_group(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        old = self._group(p, _text(args, "group", True))
        new = _text(args, "new_name", True)
        p.rename_group(old, new)
        self.store.save(p)
        return f"Renamed the group {old} to {new} in {p.name}.", ""

    def do_move_to_group(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        links = self._links(p, _text(args, "files", True))
        g = _text(args, "group")
        if g:
            existing = [x for x in p.groups if x.lower() == g.lower()]
            g = existing[0] if existing else g
            if g not in p.groups:
                p.groups.append(g)
        for l in links:
            l.group = g
        self.store.save(p)
        return (f"Put {_plural(len(links), 'file')} " + (f"in the group {g}." if g else "in no group.")), ""

    def do_tag_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        links = self._links(p, _text(args, "files", True))
        tag, value = _text(args, "tag", True), _text(args, "value", True)
        for l in links:
            l.tags[tag] = value
        self.store.save(p)
        return f"Tagged {_plural(len(links), 'file')} {tag} = {value}.", ""

    def do_set_file_note(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        links = self._links(p, _text(args, "file", True))
        if len(links) != 1:
            raise ActionError("Give just one file.")
        links[0].note = _text(args, "note")
        self.store.save(p)
        return (f"Set the note on {links[0].name}." if links[0].note else f"Cleared the note on {links[0].name}."), ""

    def do_relink_file(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        links = self._links(p, _text(args, "file", True))
        new = _text(args, "new_path", True)
        if len(links) != 1:
            raise ActionError("Give just one file.")
        if not os.path.isfile(new):
            raise ActionError(f"There is no file at {new}.")
        other = p.find(new)
        if other and other is not links[0]:
            raise ActionError(f"{p.name} already links to {new}.")
        old = links[0].path
        projects.relink(links[0], new)
        self.store.save(p)
        return f"Pointed {os.path.basename(old)} at {new}.", ""

    def do_file_moved(self, args: dict) -> tuple[str, str]:
        old, new = _text(args, "old_path", True), _text(args, "new_path", True)
        if not os.path.isfile(new):
            raise ActionError(f"There is no file at {new}.")
        n = self.store.path_renamed(old, new)
        if not n:
            return f"No project links to {os.path.basename(old)}, so nothing needed changing.", ""
        return f"Updated {_plural(n, 'project')} to the new place.", ""

    def do_repair_project(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        owners, missing, res = self._hunt(p, _text(args, "search_in"))
        if not missing:
            return f"Nothing is missing in {p.name}.", ""
        touched = set()
        for i, new in res.found.items():
            projects.relink(missing[i], new)
            touched.add(owners[i].id)
        for q in [p] + self.store.descendants(p):
            if q.id in touched:
                self.store.save(q)
        left = len(missing) - len(res.found)
        stop = f" I stopped after {res.scanned:,} files ({int(SEARCH_LIMIT_S)} s)." if res.timed_out else ""
        unsure = f" {len(res.unsure)} have more than one possible match, so I left them for Ian." if res.unsure else ""
        return (f"Relinked {_plural(len(res.found), 'file')} in {p.name}; {left} still missing.{unsure}{stop}",
                "\n".join(self._hunt_text(missing, res)))

    def do_accept_changes(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        files = _text(args, "files")
        links = self._links(p, files) if files else [l for l in p.links if projects.check_link(l) == CHANGED]
        n = 0
        for l in links:
            if projects.check_link(l) == CHANGED:
                l.refresh_from_disk()
                n += 1
        self.store.save(p)
        return f"Marked {_plural(n, 'changed file')} as OK in {p.name}.", ""

    def do_move_links(self, args: dict) -> tuple[str, str]:
        src = self._project(_text(args, "from_project", True))
        dst = self._project(_text(args, "to_project", True))
        if src.id == dst.id:
            raise ActionError("Those are the same project.")
        files = _text(args, "files", True)
        links = list(src.links) if files.lower() == "all" else self._links(src, files)
        group = _text(args, "group")
        if group and group not in dst.groups:
            dst.groups.append(group)
        moved = 0
        for l in links:
            if not dst.find(l.path):
                l.group = group
                dst.links.append(l)
                moved += 1
            src.links.remove(l)
        self.store.save(src)
        self.store.save(dst)
        dup = len(links) - moved
        return (f"Moved {_plural(len(links), 'link')} from {src.name} to {dst.name}."
                + (f" {dup} were already in {dst.name}." if dup else "")), ""

    # ----- removes -----------------------------------------------------------
    def do_remove_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        files = _text(args, "files", True)
        if files.lower() == "missing":
            links = [l for l in p.links if projects.check_link(l) == MISSING]
        else:
            links = self._links(p, files)
        for l in links:
            p.links.remove(l)
        self.store.save(p)
        return f"Took {_plural(len(links), 'file')} out of {p.name}. The files themselves are untouched.", \
            "\n".join(l.path for l in links[:100])

    def do_untag_files(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        links = self._links(p, _text(args, "files", True))
        tag = _text(args, "tag", True)
        n = 0
        for l in links:
            for k in [k for k in l.tags if k.lower() == tag.lower()]:
                del l.tags[k]
                n += 1
        self.store.save(p)
        return f"Took the tag {tag} off {_plural(n, 'file')}.", ""

    def do_delete_group(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        g = self._group(p, _text(args, "group", True))
        n = p.delete_group(g)
        self.store.save(p)
        return f"Deleted the group {g}; its {_plural(n, 'file')} stay in {p.name} with no group.", ""

    def do_delete_project(self, args: dict) -> tuple[str, str]:
        p = self._project(_text(args, "project", True))
        kids = self.store.children(p)
        gone = self.store.delete(p, with_children=_yes(args, "include_subprojects"))
        self.store.empty_bin()
        extra = ""
        if len(gone) > 1:
            extra = f" Its {_plural(len(gone) - 1, 'sub-project')} went too."
        elif kids:
            extra = f" Its {_plural(len(kids), 'sub-project')} moved up a level."
        return (f"Put {p.name} in the project bin (kept {projects.ProjectStore.BIN_DAYS} days; "
                f"restore_project brings it back).{extra} No file was touched."), ""

    def do_undo_last(self, args: dict) -> tuple[str, str]:
        n = _number(args, "steps", 1, 1, UNDO_KEEP)
        steps = _read_json(self.undo_path, [])
        if not steps:
            return "There is nothing of Truly's to undo.", ""
        done = []
        for _ in range(min(n, len(steps))):
            step = steps.pop()
            self._apply(step.get("before") or {})
            done.append(step.get("summary", step.get("action", "")).replace(" Say 'undo' to reverse it.", ""))
        _write_json(self.undo_path, steps)
        self.store = ProjectStore(self.projects_dir)
        return f"Undid {_plural(len(done), 'change')}.", "\n".join("Undid: " + d for d in done)

    def _apply(self, before: dict) -> None:
        store = self.store
        for key, data in before.items():
            kind, pid = key.split(":", 1)
            target = (store.folder / f"{pid}.json") if kind == "p" else (store.bin_folder / f"{pid}.json")
            if data is None:
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
            else:
                _write_json(target, data)


# ---------------------------------------------------------------------------
# secret and connection file
# ---------------------------------------------------------------------------
def _make_secret() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(40))


def truly_folder() -> Path | None:
    """Truly's folder: a sibling of Manifest Studio's own folder."""
    cand = paths.PROJECT_ROOT.parent / "Truly"
    return cand if (cand / "connections").is_dir() else None


def connection_file() -> Path | None:
    t = truly_folder()
    return t / "connections" / CONNECTION_ID / "truly-connection.toml" if t else None


def get_secret() -> str:
    """This install's secret: kept in data/truly.json; on first run taken from
    an existing connection file, else made at random."""
    saved = _read_json(SECRET_PATH, {})
    if isinstance(saved, dict) and len(str(saved.get("secret", ""))) >= 24:
        return str(saved["secret"])
    secret = ""
    f = connection_file()
    if f and f.is_file():
        m = re.search(r'^secret\s*=\s*"([^"]+)"', f.read_text(encoding="utf-8"), re.M)
        if m and len(m.group(1)) >= 24 and "{{" not in m.group(1):
            secret = m.group(1)
    secret = secret or _make_secret()
    _write_json(SECRET_PATH, {"secret": secret})
    return secret


def render_connection(secret: str, exe: str) -> str:
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    return text.replace("{{SECRET}}", secret).replace("{{START}}", exe.replace("\\", "/"))


def install_connection() -> str:
    """Write Truly's connection file when Truly is installed next to us and the
    file is missing or out of date.  Only the built exe does this.  Returns
    what happened (for the log)."""
    if not getattr(sys, "frozen", False):
        return "not the built app"
    f = connection_file()
    if f is None:
        return "Truly not found"
    text = render_connection(get_secret(), sys.executable)
    try:
        if f.is_file() and f.read_text(encoding="utf-8") == text:
            return "up to date"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        return "written"
    except OSError as exc:
        return f"couldn't write: {exc}"


def _channel_port() -> int:
    t = truly_folder()
    if t:
        try:
            text = (t / "config" / "jason.toml").read_text(encoding="utf-8")
            m = re.search(r"^\[channel\][^\[]*?^port\s*=\s*(\d+)", text, re.M | re.S)
            if m:
                return int(m.group(1))
        except OSError:
            pass
    return TRULY_CHANNEL_PORT


def send_notice(name: str, message: str) -> bool:
    """Tell Truly something.  Quietly gives up if she isn't listening."""
    body = json.dumps({"name": name, "message": message}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{_channel_port()}/v1/connections/{CONNECTION_ID}/notice", data=body,
        headers={"Content-Type": "application/json", "X-Truly-Secret": get_secret()}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return 200 <= r.status < 300
    except OSError:
        return False


def check_for_missing(projects_dir=None, watch_path: Path | None = None,
                      notify: Callable[[str, str], bool] = send_notice) -> list[str]:
    """Notice files that were fine last time and are missing now; tell Truly at
    most once per project per day.  Returns the messages sent."""
    watch_path = watch_path or WATCH_PATH
    seen = _read_json(watch_path, {})
    store = ProjectStore(projects_dir)
    sent, now = [], time.time()
    new_seen = {}
    for p in store.projects:
        gone = sorted(l.path for l in p.links if projects.check_link(l) == MISSING)
        old = seen.get(p.id)
        rec = {"missing": gone, "last_notice": (old or {}).get("last_notice", 0)}
        if old is not None:
            fresh = [g for g in gone if g not in set(old.get("missing", []))]
            if fresh and now - rec["last_notice"] >= NOTICE_EVERY_S:
                names = ", ".join(os.path.basename(x) for x in fresh[:5]) + (" and more" if len(fresh) > 5 else "")
                msg = (f"{_plural(len(fresh), 'file')} in the project {p.name} can no longer be found "
                       f"where they were: {names}. repair_project can look for them.")
                if notify("files_went_missing", msg):
                    rec["last_notice"] = now
                    sent.append(msg)
        new_seen[p.id] = rec
    _write_json(watch_path, new_seen)
    return sent


# ---------------------------------------------------------------------------
# the web listener
# ---------------------------------------------------------------------------
class _Server(HTTPServer):
    # On Windows SO_REUSEADDR would let a second copy share the port; refuse it.
    allow_reuse_address = sys.platform != "win32"


class Listener:
    """127.0.0.1 web server for Truly.  ``on_changed`` runs (on this thread)
    after any command that changed projects; ``on_quit`` / ``on_show`` handle
    /truly/v1/quit and /truly/v1/show and return (ok, message)."""

    def __init__(self, on_changed: Callable[[], None] = lambda: None,
                 on_quit: Callable[[], tuple[bool, str]] = lambda: (False, "no window"),
                 on_show: Callable[[], tuple[bool, str]] = lambda: (False, "no window"),
                 port: int = PORT, secret: str | None = None, actions: Actions | None = None) -> None:
        self.secret = secret or get_secret()
        self.actions = actions or Actions()
        self.on_changed, self.on_quit, self.on_show = on_changed, on_quit, on_show
        self.lock = threading.Lock()
        listener = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # windowed exe has no console
                pass

            def _reply(self, code: int, data: dict) -> None:
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _authorised(self) -> bool:
                got = self.headers.get("X-Truly-Secret", "")
                return hmac.compare_digest(got.encode("utf-8"), listener.secret.encode("utf-8"))

            def do_GET(self):
                if self.path.rstrip("/") == "/truly/v1/health":
                    return self._reply(200, {"ok": True, "app": "Manifest Studio", "version": VERSION})
                self._reply(404, {"ok": False, "error": "unknown endpoint"})

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n > 2_000_000:
                    return self._reply(413, {"ok": False, "error": "body too large"})
                raw = self.rfile.read(n) if n else b"{}"
                if not self._authorised():
                    return self._reply(403, {"ok": False, "error": "wrong secret"})
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self._reply(400, {"ok": False, "error": "body must be JSON"})
                if not isinstance(body, dict):
                    body = {}
                path = self.path.rstrip("/")
                if path == "/truly/v1/quit":
                    ok, msg = listener.on_quit()
                    return self._reply(200, {"ok": ok, "summary": msg} if ok else {"ok": False, "error": msg})
                if path == "/truly/v1/show":
                    ok, msg = listener.on_show()
                    return self._reply(200, {"ok": ok, "summary": msg} if ok else {"ok": False, "error": msg})
                prefix = "/truly/v1/actions/"
                if not path.startswith(prefix):
                    return self._reply(404, {"ok": False, "error": "unknown endpoint"})
                name = path[len(prefix):]
                code, reply = listener.handle(name, body.get("args") or {})
                self._reply(code, reply)

        self.server = _Server((HOST, port), Handler)  # raises OSError if the port is taken
        self.thread = threading.Thread(target=self.server.serve_forever, name="TrulyListener", daemon=True)

    def handle(self, name: str, args: dict) -> tuple[int, dict]:
        with self.lock:  # one command at a time
            try:
                summary, output = self.actions.run(name, args)
            except KeyError:
                return 404, {"ok": False, "error": f"Manifest Studio has no command called {name}."}
            except ActionError as exc:
                return 200, {"ok": False, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 - a bug must not kill the listener
                _log_error(name, exc)
                return 200, {"ok": False, "error": f"Something went wrong in Manifest Studio: {exc}"}
        if name not in LOOKS:
            try:
                self.on_changed()
            except Exception:  # noqa: BLE001
                pass
        return 200, {"ok": True, "summary": summary, "output": output}

    def start(self) -> "Listener":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _log_error(name: str, exc: BaseException) -> None:
    import traceback
    try:
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(paths.DATA_DIR / "error.log", "a", encoding="utf-8") as fh:
            fh.write(f"\n===== Truly command {name} {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
            fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    except OSError:
        pass


def ask_running_copy(path: str, timeout: float = 2.0) -> dict | None:
    """Talk to a Manifest Studio that is already running.  None if none is."""
    try:
        if path.endswith("/health"):
            req = urllib.request.Request(f"http://{HOST}:{PORT}{path}")
        else:
            req = urllib.request.Request(f"http://{HOST}:{PORT}{path}", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "X-Truly-Secret": get_secret()})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read() or b"{}")
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def running_copy() -> bool:
    r = ask_running_copy("/truly/v1/health")
    return bool(r and r.get("ok") and r.get("app") == "Manifest Studio")
