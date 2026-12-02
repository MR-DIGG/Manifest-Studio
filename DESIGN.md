# File Manager Tool — Design Plan

A Windows desktop app (Python + Tkinter) that tracks one or more directories, exports their
current contents to a CSV "manifest," lets that CSV be edited (by you or by Claude, following a
plain-text instruction spec), then safely executes the edits — renaming, moving, or deleting files.

## 1. Core idea / workflow

The tool runs on a simple loop with a human-or-AI edit step in the middle:

1. **Add directories** in the UI (as many as you want).
2. **Scan** → the program walks those directories and *overwrites* `manifest.csv` with the
   current state of every file (one row per file).
3. **Edit the manifest** → you (or Claude) open `manifest.csv` and fill in *what to do* per file.
   Claude reads `INSTRUCTIONS.txt` first to learn the exact format, then edits the CSV correctly.
4. **Dry-run preview** → the program reads the edited CSV, validates it, and shows exactly what
   *would* happen, flagging any conflicts. Nothing is changed yet.
5. **Execute** → the program applies the actions and records every change to an undo journal.
6. **Undo** → roll back the last executed batch if something looks wrong.

The key design choice: the manifest is the single source of truth that connects "what exists now"
(written by the scanner) with "what I want done" (filled in during editing).

## 2. Data formats

### `manifest.csv` (machine-written, human/AI-edited)

One row per file. The scanner writes the left ("current state") columns; the editor fills the
right ("desired action") columns. A stable `id` lets the program match a row back to its file even
after edits.

| Column          | Written by | Meaning |
|-----------------|------------|---------|
| `id`            | scanner    | Stable hash of the original absolute path. **Do not edit.** |
| `action`        | editor     | One of: *(blank)* = leave alone, `RENAME`, `MOVE`, `DELETE`. |
| `current_dir`   | scanner    | Folder the file currently lives in. **Do not edit.** |
| `current_name`  | scanner    | Current file name + extension. **Do not edit.** |
| `new_name`      | editor     | For `RENAME` — the new file name (with extension). |
| `new_dir`       | editor     | For `MOVE` — the destination folder. |
| `ext`           | scanner    | File extension (convenience for sorting/filtering). |
| `size_bytes`    | scanner    | Size at scan time (used to detect changes before executing). |
| `modified`      | scanner    | Last-modified timestamp at scan time (change detection). |
| `status`        | program    | Filled after execution: `ok`, `skipped`, `error: ...`. **Do not edit.** |

Blank `action` = no-op, so an unedited manifest changes nothing. This makes the default safe.

### `INSTRUCTIONS.txt` (plain text — the edit spec)

A human-readable, plain-text guide that explains every column, the allowed `action` values, the
rules (e.g. don't touch `id`/`current_*`, names must include the extension, `new_dir` must exist or
will be created, no illegal Windows characters `\ / : * ? " < > |`), and worked examples for each
action. This is the file Claude reads before editing so it matches the format exactly.

### `config.json` (app settings)

Stores the list of tracked directories and options: recursive scan on/off, include hidden files,
and the trash/backup location.

### `undo_log.json` (rollback journal)

Each executed batch appends a record of every operation (type, source, destination, trash path,
timestamp) so the last batch can be reversed.

## 3. Project structure

```
Rename bot/
  main.py              # entry point — launches the GUI
  app/
    config.py          # load/save config.json
    scanner.py         # walk directories -> write manifest.csv
    manifest.py        # read/parse/validate manifest.csv
    executor.py        # apply RENAME/MOVE/DELETE with safety
    undo.py            # roll back the last batch from undo_log.json
    models.py          # dataclasses: FileEntry, PlannedAction, etc.
  gui/
    app_window.py      # Tkinter window and event handlers
  data/
    config.json
    manifest.csv
    INSTRUCTIONS.txt
    undo_log.json
    .trash/            # deleted files are moved here, not erased
  tests/
    test_scanner.py
    test_executor.py
```

## 4. Safety design (all built in)

- **Dry-run preview** before any change: shows the full list of planned operations and stops on
  problems — name collisions, missing source files, duplicate targets, illegal characters, or files
  that were modified/size-changed since the scan (stale manifest).
- **No hard deletes:** `DELETE` moves the file into `data/.trash/` (timestamped), so it can be
  restored. Permanent purging of the trash is a separate, explicit action.
- **Undo:** every executed batch is journaled; "Undo Last" reverses renames/moves and restores
  trashed files.
- **Confirmation prompts** in the UI before executing or emptying trash.
- **Atomic-ish execution:** operations are validated as a set first; if validation fails, nothing
  runs.

## 5. GUI — a manifest-driven file browser (the main view)

The GUI's centerpiece is a **table view that reads `manifest.csv` and renders every file across all
tracked directories at once** — a faster, more efficient alternative to Windows File Explorer.
Because one combined manifest spans every directory, you see and act on files from many folders in a
single list instead of clicking through folder after folder.

- **File table (main panel):** one row per file from the combined manifest, with columns for name,
  folder, type, size, modified, and the editable `action` / `new_name` / `new_dir` fields.
  - **Sortable** by any column (click header) — e.g. all files by size or date across every folder.
  - **Filter / search box** — instant filter by name, extension, or folder.
  - **Inline editing** — set `action`, type a `new_name`, or pick a `new_dir` directly in the row,
    so you can stage renames/moves/deletes without leaving the app or opening the CSV.
  - **Multi-select + bulk actions** — select many rows and apply the same action at once.
  - Rows with a staged action are color-coded (rename/move/delete) for a clear preview at a glance.
- **Directory panel (side):** tracked folders with Add / Remove; checkboxes for recursive scan and
  include-hidden.
- **Toolbar:** `Scan & Refresh`, `Dry-run Preview`, `Execute Changes`, `Undo Last`, `Open Trash`.
- **Status bar:** counts (files shown, actions staged, applied, errors).

The table both *renders* the manifest and *writes back* to it: edits made in the grid update
`manifest.csv`, which is the same file Claude edits via `INSTRUCTIONS.txt` and the executor reads.
So the in-app grid and the AI/CSV workflow stay perfectly in sync.

## 6. Build order

1. Scaffold the structure and `config.json` handling.
2. Core engine: `scanner.py` (→ manifest) and `manifest.py` (parse/validate).
3. Executor + safety: `executor.py`, `undo.py`, trash handling, dry-run.
4. `INSTRUCTIONS.txt`.
5. Tkinter GUI wiring it all together.
6. Tests for scan + execute, and an end-to-end check on a sample folder.

## 7. Tech notes

- Pure standard library where possible (`os`, `pathlib`, `csv`, `json`, `hashlib`, `shutil`,
  `tkinter`) so it runs on a stock Python install with no dependencies.
- Python 3.10+.
