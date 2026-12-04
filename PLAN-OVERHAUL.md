# Architecture Overhaul — Live actions vs. Command execution

The app is split into two clearly separated halves:

1. **Live side** — a file browser where a small set of actions happen
   **immediately**, with no staging and no "execute" step. To start, exactly two:
   **Rename** and **Delete**.
2. **Command side** — one big **EXECUTE** button that runs whatever commands are
   written in a fixed command file. That file is **not editable inside the app**
   (a bot or you edit it in an external editor) and carries a documented header
   explaining the command system.

The old "stage actions in the manifest, preview, then execute" workflow is
removed entirely.

## Decisions (from your answers)

- **Live Delete = Windows Recycle Bin, with a confirmation dialog** (changed Dec 2026; was permanent). No trash, no undo on
  the live side.
- **Sections stay; the Isolated tab is removed.**
- **Command side stays powerful and extensible:** RENAME, MOVE, DELETE, COPY now,
  built on a structure that makes adding more commands easy.
- **Command side keeps Trash + Undo** (it is the bulk/dangerous operation, so the
  safety net matters most there). *Flagging this explicitly — say the word if you
  want the command side to be permanent too.*

## The two halves in the UI

```
┌───────────────┬─────────────────────────────────────────────┐
│  Sidebar      │  LIVE BROWSER                                │
│  directories  │  search · Delete selected                   │
│  (per section)│  ┌─────────────────────────────────────────┐│
│  Scan&Refresh │  │ Name | Folder | Type | Size | Modified  ││
│               │  │ Resolution | Codec                      ││
│               │  │  · double-click Name  -> rename now     ││
│               │  │  · select + Delete    -> delete now     ││
│               │  └─────────────────────────────────────────┘│
│               │  [ Section A ][ Section B ][ + ]            │
│               │  ───────────  COMMAND EXECUTION  ────────── │
│               │   commands.txt  ·  [ Open file ]  [ ▶ EXECUTE ] │
│               │   Undo last · Open trash                    │
│               │  Activity log …                             │
└───────────────┴─────────────────────────────────────────────┘
```

- The table columns are **informational only** now (no action/new-name/new-dir
  columns). Only the **Name** cell is editable, and editing it renames the file
  on disk right away.
- **Delete selected** (button, right-click, or the Del key) permanently deletes
  the selected files after one confirmation.
- The **EXECUTE** panel is visually separated, with the command file path, an
  *Open file* button (external editor), and the big EXECUTE button.

## Command file (`data/commands.txt`)

- Created automatically with its documented header the first time it's opened or
  executed.
- **Not editable in the app** — there is no in-app editor for it. *Open file*
  launches your OS default editor so a bot (or you) can write commands.
- Header explains the grammar; commands target files using ids/names/globs taken
  from the section's manifest CSV (`data/sections/<name>.csv`).

Command grammar (extensible):

```
RENAME <selector> to=<new file name>
MOVE   <selector> to=<destination folder>
COPY   <selector> to=<destination folder>
DELETE <selector>
```
selectors: `id=…` (recommended), `name=…`, `glob=…` (MOVE/COPY/DELETE may match
many; RENAME must match one).

## Files changed

| File | Change |
|------|--------|
| `app/models.py` | manifest columns become informational (drop action/new_name/new_dir/status from the CSV); add `COPY` action constant |
| `app/manifest.py` | tolerate/ignore non-column fields when writing |
| `app/scanner.py` | no longer carries staged actions across scans (media cache stays) |
| `app/executor.py` | add `live_rename` / `live_delete` (permanent, no journal); add COPY to plan/execute |
| `app/undo.py` | handle COPY in rollback (command side) |
| `app/script_runner.py` | add COPY; extensible command table; rewrite the documented header; command file is `commands.txt` |
| `app/paths.py` | `COMMAND_FILE_PATH = data/commands.txt` |
| `gui/app_window.py` | major rewrite: remove staging UI, isolated tab, action columns, Script menu; add live rename/delete + one EXECUTE button + Open file |
| `data/INSTRUCTIONS.txt` | rewritten to describe the two-sided model |
| `tests/` | add live-rename/delete + COPY tests |

## Removed

Staged-action manifest editing · dry-run/preview · the old per-section Execute ·
bulk *Mark DELETE / Move to / Find & Replace / Clear actions* · Isolate + the
Isolated tab · the Script dropdown menu · the action/new-name/new-dir/status
columns.
