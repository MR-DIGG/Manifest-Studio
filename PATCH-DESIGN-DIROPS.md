# Patch Design — Folder operations (rename / create / delete)

Adds directory-level commands to the EXECUTE command file. Until now the program
modeled **files only**: the scanner records files (`os.walk` filenames), and the
command grammar (RENAME/MOVE/COPY/DELETE/TAG) acts on file entries. A folder
could only be "renamed" by MOVE-ing every file into a new path — which requires
enumerating every file, and leaves the emptied source folders behind with no
cleanup (there is no `rmdir`/`rmtree` anywhere in the codebase).

This patch adds three commands that act on a directory **path** directly:

```
MKDIR     path=<folder>                 create a folder (and any missing parents)
RMDIR     path=<folder>                 send a folder (with contents) to the trash
RENAMEDIR path=<folder> to=<new name>   rename a folder in place
```

A single `RENAMEDIR` performs one real `shutil.move` of the directory, so the
whole subtree (season folders, episodes, sidecars, artwork) moves at once and
**no empty folder is left behind**. Operations are journaled and fully
reversible with "Undo last EXECUTE", like every other command.

---

## Grammar

The directory reference is always `path=<absolute folder path>` — never the file
selectors (`id=`/`name=`/`glob=`), because directories are not manifest entries.

| Command     | Form                                    | `to=` |
|-------------|-----------------------------------------|-------|
| `MKDIR`     | `MKDIR path=K:\TV Shows\New Folder`      | no    |
| `RMDIR`     | `RMDIR path=K:\TV Shows\Old.Scene.Junk`  | no    |
| `RENAMEDIR` | `RENAMEDIR path=K:\TV Shows\Adventure Time to=Adventure Time · 2010` | yes |

`RENAMEDIR`'s `to=` is a **leaf name**, not a path: it may not contain any of
`\ / : * ? " < > |` (same rule as a file RENAME). The folder stays in its parent.

Notes:
- Everything after `to=` is literal, so spaces and `·` are fine.
- `path=` runs to the first ` to=` (for RENAMEDIR) or to end of line (MKDIR/RMDIR).

## Why path-based, not a directory selector

Directories never enter the manifest, so there is nothing to select by id. A
literal `path=` is unambiguous, lets a bot author folder renames straight from
the section CSV's `current_dir` column, and keeps the file pipeline untouched.

---

## Model changes (`app/models.py`)

- New action constants `ACTION_MKDIR`, `ACTION_RMDIR`, `ACTION_RENAMEDIR`;
  added to `VALID_ACTIONS`; collected in `DIR_ACTIONS = {…}`.
- New dataclass `DirOp(kind, path, new_name="", lineno=0)` — the neutral carrier
  passed from the script layer to the executor (keeps `executor` from importing
  `script_runner`).
- `PlannedAction` is reused as-is: for a dir op, `src` is the folder, `dst` is
  the new folder path (or `None` for RMDIR → trash); `entry_id = "dir:<path>"`.

## Parser changes (`app/script_runner.py`)

- `DIR_ACTIONS` added to the recognized `ACTIONS` set so they aren't "unknown".
- In `parse_script`, dir actions are handled in their own branch (like TAG)
  **before** the file-command machinery, via `_parse_dir(lineno, action, rest)`
  which returns a `ScriptCommand` (carrier, `selector_key="path"`) or an error
  string. `parse_script` keeps its `(commands, errors)` signature.
- `build_actions_from_script` now splits file vs. dir commands: file commands go
  through `apply_to_entries` as before; dir commands become `DirOp`s. It returns
  **`(working, dir_ops, parse_errors, problems)`** (was a 3-tuple).
- `COMMAND_TEMPLATE` help text documents the three new commands.

## Plan/execute changes (`app/executor.py`)

- `plan(entries, trash_dir, dir_ops=None)` — after the file loop, validates each
  `DirOp` into the same `PlanResult` (shares the `dest_owner` collision map):
  - **RENAMEDIR**: new name non-empty + legal; source exists and is a dir; dst
    (`src.parent/new`) differs from src and does not already exist.
  - **MKDIR**: if the folder already exists → non-fatal warning (skip, no-op).
  - **RMDIR**: source exists and is a dir.
- `execute()` gains three branches:
  - **MKDIR** → `Path(src).mkdir(parents=True, exist_ok=True)`; journal
    `{"kind":"MKDIR","path":…}`.
  - **RMDIR** → `_to_trash(dir, …)` (shutil.move works on directories); journal
    as a `DELETE` op `{"original","trash"}` so undo restores it unchanged.
  - **RENAMEDIR** → `shutil.move(src, dst)`; journal `{"kind":"RENAMEDIR","src","dst"}`.

## Undo changes (`app/undo.py`)

- New `MKDIR` reversal: remove the created folder **only if empty** (`rmdir`).
- `RMDIR` reuses the existing `DELETE` reversal (move from trash back).
- `RENAMEDIR` reuses the existing generic `src`/`dst` move-back branch.

## GUI changes (`gui/app_window.py`)

- `execute_commands` unpacks the new `dir_ops` and passes it to `executor.plan`.
- Dir actions are not `TAG`, so they flow through the existing file-actions
  worker thread. `_migrate_tags_after_file_ops` ignores them (no manifest entry,
  so `id_to_entry.get` misses and they are skipped). No other GUI change.

## Files touched

| File | Change |
|------|--------|
| `app/models.py` | dir action constants, `DIR_ACTIONS`, `DirOp` |
| `app/script_runner.py` | parse dir commands, return `dir_ops`, help text |
| `app/executor.py` | validate + execute MKDIR/RMDIR/RENAMEDIR |
| `app/undo.py` | MKDIR reversal |
| `gui/app_window.py` | pass `dir_ops` to `plan` |
| `tests/test_script.py`, `tests/test_tags.py` | new return arity |
| `tests/test_dirops.py` | **new** — plan/execute/undo on a temp tree |

## Risks & notes

- **RMDIR is recursive but recoverable.** It trashes the whole folder (not just
  empty ones), mirroring file DELETE; Undo restores it. Cleaning up the empty
  scene-folders left by old MOVE-based renames is its main use.
- **No directory selector / globbing** — one `path=` per command, by design.
- **Reversibility** depends on the shared trash + undo journal, exactly like file
  ops; an undo after a later rescan still works because it replays real paths.
- **No new dependencies.** Pure stdlib (`shutil`, `pathlib`, `os`).
