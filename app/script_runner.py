"""Parse and apply the plain-text *command file* (the EXECUTE side of the app).

The command file is edited OUTSIDE the app (it cannot be edited in the UI). When
the user presses EXECUTE, the program reads it, validates it, and runs it through
the same plan/execute/undo machinery as everything else.

Adding a new command is intentionally easy: register it in ``_COMMAND_SPECS``
below (whether it needs a ``to=`` target, and whether ``glob=`` may match many
files), then teach ``apply_to_entries`` how to stage it.

Grammar (one command per line; ``#`` starts a comment; blank lines ignored):

    RENAME <selector> to=<new file name>
    MOVE   <selector> to=<destination folder>
    COPY   <selector> to=<destination folder>
    DELETE <selector>

selectors: ``id=…`` (recommended), ``name=…``, ``glob=…``.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, replace

from .models import (
    ACTION_COPY,
    ACTION_DELETE,
    ACTION_MOVE,
    ACTION_RENAME,
    ACTION_RENAMEDIR,
    ACTION_TAG,
    DIR_ACTIONS,
    DirOp,
    FileEntry,
)

SELECTORS = {"id", "name", "glob"}


@dataclass(frozen=True)
class _Spec:
    needs_target: bool       # requires a "to=" value
    allow_multi: bool        # may a glob/name hit more than one file?


# The command registry — extend this to add "plenty more" commands later.
# TAG has its own grammar (selector + tag=value) and is parsed specially, but
# it still appears here so it's a recognized action and can be multi-target.
_COMMAND_SPECS: dict[str, _Spec] = {
    ACTION_RENAME: _Spec(needs_target=True, allow_multi=False),
    ACTION_MOVE: _Spec(needs_target=True, allow_multi=True),
    ACTION_COPY: _Spec(needs_target=True, allow_multi=True),
    ACTION_DELETE: _Spec(needs_target=False, allow_multi=True),
    ACTION_TAG: _Spec(needs_target=False, allow_multi=True),
}
# File/tag actions come from the spec registry; directory actions are parsed by
# their own branch (they take a path=, not a file selector).
ACTIONS = set(_COMMAND_SPECS) | DIR_ACTIONS


# ---- the self-documenting header written to data/commands.txt ---------------
COMMAND_TEMPLATE = """\
# ============================================================
#  COMMAND FILE  —  HOW THE COMMAND SYSTEM WORKS
# ============================================================
# This file is the "EXECUTE" side of the app. Press the EXECUTE button in the
# program and every command below is validated and run.
#
# This file CANNOT be edited inside the app. Edit it in any text editor (or have
# a bot edit it). To know which files exist and their ids, read the active
# section's manifest CSV at:  data/sections/<SectionName>.csv
#
# GENERAL RULES
#   * One command per line.
#   * Blank lines and lines starting with  #  are ignored (comments).
#   * The action word is case-insensitive; file names are case-sensitive.
#   * Commands run against the CURRENTLY ACTIVE section's files.
#   * EXECUTE shows a preview + confirmation, and DELETE here goes to the
#     recoverable trash (use the Undo button to reverse the whole run).
#
# COMMANDS
#   RENAME <selector> to=<new file name with extension>
#   MOVE   <selector> to=<destination folder>
#   COPY   <selector> to=<destination folder>
#   DELETE <selector>
#   TAG    <selector> <tagname>=<value>
#
# FOLDER COMMANDS  (act on a directory PATH, not a file — no id/name/glob)
#   MKDIR     path=<folder>                  create a folder (and missing parents)
#   RMDIR     path=<folder>                  send a folder + contents to the trash
#   RENAMEDIR path=<folder> to=<new name>    rename a folder in place
#     * RENAMEDIR moves the whole subtree at once, so nothing is left behind.
#     * <new name> is a leaf name (no \ / : * ? " < > |), like a file RENAME.
#     * RMDIR is recoverable: "Undo last EXECUTE" restores the folder.
#       e.g.  RENAMEDIR path=K:\TV Shows\Adventure Time to=Adventure Time · 2010
#
# SELECTORS  (which file(s) a command affects)
#   id=<file id>         Exact match on the manifest 'id'. RECOMMENDED (unique).
#   name=<current name>  Every file whose current name equals this.
#   glob=<pattern>       Wildcard on the current name, e.g. *.tmp, IMG_*.
#                        Allowed for MOVE/COPY/DELETE/TAG. NOT for RENAME.
#
# READING METADATA
#   The active section's manifest CSV (data/sections/<SectionName>.csv) lists
#   every file with all its metadata columns (resolution, codec, duration,
#   artist, album, camera, GPS, and more). Read that to SEE current values.
#
# WRITING TAGS  (the TAG command)
#   TAG stores a value in the MANIFEST (this app's own records) — it does NOT
#   modify the media file. So it is instant for files of any size and type, and
#   the value shows up as its own column in the table. One tag per line; repeat
#   TAG to set several.
#       TAG id=ab12cd34ef56 peak_quality=2160p
#       TAG id=ab12cd34ef56 mood=mellow        # any tag name works
#       TAG id=ab12cd34ef56 peak_quality=      # empty value REMOVES the tag
#   * The value is literal — spaces are fine; it runs to end of line.
#   * The tag name itself may not contain spaces. Prefer id= as the selector.
#   * Works for EVERY file (video, audio, images, anything) — no ffmpeg, no
#     external tools, nothing copied. Tags live only in the manifest, so other
#     programs (Plex, Explorer) won't see them.
#   * Fully reversible: "Undo last EXECUTE" restores the previous values.
#   * Tags follow a file through an in-app RENAME/MOVE.
#
# DETAILS
#   * Everything after  to=  is literal, so spaces are fine:
#       MOVE id=ab12cd34ef56 to=C:\\Users\\me\\Holiday Photos 2025
#   * RENAME must resolve to exactly ONE file (prefer id=).
#   * New names may not contain  \\ / : * ? " < > |
#   * Destination folders are created automatically if missing.
#
# EXAMPLES (delete these and write your real commands below)
#   RENAME id=ab12cd34ef56 to=quarterly_report_final.pdf
#   MOVE   id=99ff88ee77dd to=C:\\Users\\me\\Documents\\Invoices
#   COPY   glob=*.png to=C:\\Users\\me\\Pictures\\PNG backup
#   DELETE glob=*.tmp
#   TAG    id=77aa11bb22cc artist=Miles Davis
#
# ============================================================
#  WRITE COMMANDS BELOW THIS LINE
# ============================================================

"""


@dataclass
class ScriptCommand:
    lineno: int
    action: str
    selector_key: str
    selector_val: str
    target: str | None
    tag_name: str | None = None   # ACTION_TAG: the tag/field to write
    tag_value: str | None = None  # ACTION_TAG: its value ("" means remove)


# --------------------------------------------------------------------------
def parse_script(text: str) -> tuple[list[ScriptCommand], list[str]]:
    """Return (commands, errors). Errors are human-readable strings."""
    commands: list[ScriptCommand] = []
    errors: list[str] = []

    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        parts = line.split(None, 1)
        action = parts[0].upper()
        if action not in ACTIONS:
            errors.append(f"line {i}: unknown command '{parts[0]}'.")
            continue

        # ----- directory commands have their own grammar: <ACTION> path=… -----
        if action in DIR_ACTIONS:
            if len(parts) == 1:
                errors.append(f"line {i}: '{action}' needs a path=<folder>.")
                continue
            cmd_or_err = _parse_dir(i, action, parts[1])
            (errors if isinstance(cmd_or_err, str) else commands).append(cmd_or_err)
            continue

        spec = _COMMAND_SPECS[action]
        if len(parts) == 1:
            errors.append(f"line {i}: '{action}' is missing a selector.")
            continue

        rest = parts[1]

        # ----- TAG has its own grammar: TAG <selector> <tag>=<value> --------
        if action == ACTION_TAG:
            cmd_or_err = _parse_tag(i, rest)
            (errors if isinstance(cmd_or_err, str) else commands).append(cmd_or_err)
            continue

        target: str | None = None
        if " to=" in rest:
            selector_part, target = rest.split(" to=", 1)
            selector_part = selector_part.strip()
            target = target.strip()
        elif rest.startswith("to="):
            errors.append(f"line {i}: missing a selector before 'to='.")
            continue
        else:
            selector_part = rest.strip()

        if "=" not in selector_part:
            errors.append(
                f"line {i}: selector must look like id=... / name=... / glob=..."
            )
            continue
        key, val = selector_part.split("=", 1)
        key, val = key.strip().lower(), val.strip()
        if key not in SELECTORS:
            errors.append(f"line {i}: unknown selector '{key}'.")
            continue
        if not val:
            errors.append(f"line {i}: selector '{key}=' has no value.")
            continue

        if spec.needs_target and not target:
            errors.append(f"line {i}: {action} needs a 'to=' value.")
            continue
        if not spec.needs_target and target:
            errors.append(f"line {i}: {action} does not take a 'to=' value.")
            continue
        if key == "glob" and not spec.allow_multi:
            errors.append(f"line {i}: {action} cannot use glob= (it must hit one file).")
            continue

        commands.append(ScriptCommand(i, action, key, val, target))

    return commands, errors


# --------------------------------------------------------------------------
def _parse_dir(lineno: int, action: str, rest: str):
    """Parse a directory command body. Returns ScriptCommand | error str.

    Grammar:
        MKDIR     path=<folder>
        RMDIR     path=<folder>
        RENAMEDIR path=<folder> to=<new leaf name>

    The directory is referenced by ``path=`` (an absolute folder path), never a
    file selector.  The carrier ScriptCommand stores it as ``selector_key="path"``,
    ``selector_val=<path>``, with ``target`` holding the new name for RENAMEDIR.
    """
    rest = rest.strip()
    target: str | None = None
    if " to=" in rest:
        selector_part, target = rest.split(" to=", 1)
        selector_part, target = selector_part.strip(), target.strip()
    else:
        selector_part = rest

    if "=" not in selector_part:
        return f"line {lineno}: {action} needs a path=<folder>."
    key, val = selector_part.split("=", 1)
    key, val = key.strip().lower(), val.strip()
    if key != "path":
        return f"line {lineno}: {action} uses path=<folder>, not '{key}='."
    if not val:
        return f"line {lineno}: {action} has an empty path=."

    if action == ACTION_RENAMEDIR:
        if not target:
            return f"line {lineno}: RENAMEDIR needs a 'to=<new folder name>'."
        return ScriptCommand(lineno, action, "path", val, target)

    # MKDIR / RMDIR take no target
    if target:
        return f"line {lineno}: {action} does not take a 'to=' value."
    return ScriptCommand(lineno, action, "path", val, None)


# --------------------------------------------------------------------------
def _parse_tag(lineno: int, rest: str):
    """Parse a TAG body 'selector tagname=value'. Returns ScriptCommand | error str.

    The value is literal (spaces allowed); an empty value means 'remove this
    tag'.  The selector should be space-free here (id= is recommended), since
    the first whitespace separates the selector from the tag assignment.
    """
    sub = rest.split(None, 1)
    if len(sub) < 2:
        return (f"line {lineno}: TAG needs a selector and a tag, "
                f"e.g. TAG id=ab12cd34 artist=The Beatles.")
    selector_part, assignment = sub[0].strip(), sub[1].strip()

    if "=" not in selector_part:
        return f"line {lineno}: selector must look like id=… / name=… / glob=…"
    skey, sval = selector_part.split("=", 1)
    skey, sval = skey.strip().lower(), sval.strip()
    if skey not in SELECTORS:
        return f"line {lineno}: unknown selector '{skey}'."
    if not sval:
        return f"line {lineno}: selector '{skey}=' has no value."

    if "=" not in assignment:
        return (f"line {lineno}: TAG needs a tag assignment like "
                f"artist=The Beatles (or  comment=  to clear one).")
    tname, tval = assignment.split("=", 1)
    tname, tval = tname.strip(), tval.strip()
    if not tname:
        return f"line {lineno}: TAG is missing a tag name before '='."
    if any(c.isspace() for c in tname):
        return f"line {lineno}: tag name '{tname}' may not contain spaces."

    return ScriptCommand(lineno, ACTION_TAG, skey, sval, None,
                         tag_name=tname, tag_value=tval)


def _match(entries: list[FileEntry], key: str, val: str) -> list[FileEntry]:
    if key == "id":
        return [e for e in entries if e.id == val]
    if key == "name":
        return [e for e in entries if e.current_name == val]
    if key == "glob":
        return [e for e in entries if fnmatch.fnmatch(e.current_name, val)]
    return []


def apply_to_entries(
    commands: list[ScriptCommand], entries: list[FileEntry]
) -> list[str]:
    """Stage actions on ``entries`` in place. Returns a list of problem strings."""
    problems: list[str] = []

    for cmd in commands:
        matches = _match(entries, cmd.selector_key, cmd.selector_val)
        if not matches:
            problems.append(
                f"line {cmd.lineno}: no file matches "
                f"{cmd.selector_key}={cmd.selector_val}."
            )
            continue

        spec = _COMMAND_SPECS[cmd.action]
        if not spec.allow_multi and len(matches) > 1:
            problems.append(
                f"line {cmd.lineno}: {cmd.action} matched {len(matches)} files "
                f"({cmd.selector_key}={cmd.selector_val}); use id= for a unique target."
            )
            continue

        for entry in matches:
            entry.action = cmd.action
            if cmd.action == ACTION_RENAME:
                entry.new_name = cmd.target or ""
            elif cmd.action in (ACTION_MOVE, ACTION_COPY):
                entry.new_dir = cmd.target or ""
            elif cmd.action == ACTION_TAG:
                # accumulate, so several TAG lines can target one file
                entry.meta_writes[cmd.tag_name or ""] = cmd.tag_value or ""

    return problems


def build_actions_from_script(
    text: str, entries: list[FileEntry]
) -> tuple[list[FileEntry], list[DirOp], list[str], list[str]]:
    """Parse a command file and return (staged_entries, dir_ops, parse_errors, problems).

    The returned entries are fresh copies with a clean action slate, so the
    caller's live data is untouched until the user confirms execution.
    ``dir_ops`` are directory operations (MKDIR/RMDIR/RENAMEDIR), which act on a
    folder path rather than a file entry and are validated by ``executor.plan``.
    """
    commands, parse_errors = parse_script(text)
    file_commands = [c for c in commands if c.action not in DIR_ACTIONS]
    dir_ops = [
        DirOp(kind=c.action, path=c.selector_val,
              new_name=c.target or "", lineno=c.lineno)
        for c in commands
        if c.action in DIR_ACTIONS
    ]
    working = [
        replace(e, action="", new_name="", new_dir="", status="", meta_writes={})
        for e in entries
    ]
    problems = apply_to_entries(file_commands, working)
    return working, dir_ops, parse_errors, problems


def ensure_command_file(path) -> None:
    """Create the command file with the documented header if it is missing."""
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(COMMAND_TEMPLATE, encoding="utf-8")
