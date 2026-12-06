# File Manager — Manifest Studio

A Windows desktop tool that tracks any number of directories, exports their
contents to a single editable CSV "manifest," and safely applies renames, moves,
and deletes — with dry-run preview, a recoverable trash, and full undo.

## Run it

Requires Python 3.10+ (Tkinter ships with the standard Windows installer).

```
python main.py
```

No third-party packages are needed.

## How it works

1. **Add directories** in the left sidebar (as many as you want).
2. **Scan & Refresh** — walks every tracked folder and writes `data/manifest.csv`
   (one row per file, across all directories combined).
3. **Stage actions** — either:
   - in the app: double-click a row's *Action*, *New name*, or *Move to* cell,
     or select rows and use the bulk buttons (Mark DELETE, Move to…, Find &
     Replace…), or
   - in the CSV directly (or via Claude), following `data/INSTRUCTIONS.txt`.
4. **Preview (dry-run)** — validates everything and lists exactly what will
   happen, flagging collisions, missing files, illegal names, and stale rows.
   Nothing changes yet.
5. **Execute** — applies the actions and journals them.
6. **Undo last** — reverses the most recent batch. Deletes go to `data/.trash/`
   and are restored on undo.

## Projects (redesign in progress)

Manifest Studio is being rebuilt as a file explorer with **projects**. A
project is a saved list of links to files that stay exactly where they are:
adding a file never moves it, and removing it never deletes it. Links survive
renames and moves (they remember the file's Windows file ID), and missing
files are flagged and can be found again or relinked by hand. Projects are
stored as one JSON file each in `data/projects/`.

Projects nest without limit: any project can sit inside another, and several
projects can be wrapped into a new parent. A parent shows its own files plus
all the files of the projects inside it.

The app now opens on the explorer window (`gui/explorer.py`):

- **Left rail:** your projects as a tree (expand to any depth), then
  Locations (drives, Home, Downloads, … and folders you pin).
- **Middle:** a breadcrumb and the file list. In a folder it is a plain file
  browser; in a project it shows every linked file, where it lives, and the
  sub-projects inside it. Missing files are marked ⚠.
- **Linking:** right-click files → *Add to project*, or drag them onto a
  project in the rail. Drag a project onto another to nest it.
- **Right-click a project** for: new project inside, rename, colour, put in a
  new project, move into, find missing files, delete.
- The old sections/commands window is still under *View → Classic window*.

Deleting a file from the live browser sends it to the **Windows Recycle Bin**.

## Truly connection

Truly (Ian's offline assistant) can work with projects through 29 commands
(`app/truly.py`, listed in `assets/truly-connection.toml`).

- The built exe writes its connection file into the sibling
  `..\Truly\connections\manifest_studio\` folder when it is missing or out of
  date, with a secret made at random on first run (kept in `data\truly.json`).
  Truly keeps a new or changed connection off until Ian turns it on.
- While running, the app listens on `127.0.0.1:7466` only, and every command
  must carry the secret. Commands from Truly show up live in an open window.
- The app lives in the Windows tray (`app/tray.py`, plain Win32 via ctypes).
  Closing the window hides it to the tray and the app keeps running; click the
  icon to open it, or right-click > Quit (or File > Exit) to really close it.
- Truly starts it with `--truly-background`: only the tray icon, nothing on
  screen. If Ian opens the window it becomes his, and Truly's request to
  close it is refused. A second launch just shows the running copy.
- Deleted projects go to a project bin (`data\projects\.bin`, kept 30 days).
  Every change Truly makes can be undone (last 20, `data\truly_undo.json`).
- Missing-file searches stop at 25 s, and a name + size match is only used when
  exactly one file fits.
- If files that were fine go missing, the app tells Truly (`files_went_missing`)
  at most once per project per day.

## Project layout

```
main.py              entry point (launches the GUI)
app/                 engine (no GUI dependency)
  paths.py           where data files live
  models.py          FileEntry + planning models
  config.py          tracked directories + options
  scanner.py         directories -> manifest
  manifest.py        CSV read/write
  executor.py        validate (dry-run) + execute
  undo.py            rollback journal
  projects.py        link-only projects (store, link health, relink)
  browse.py          folder listing, drives, pinned locations
  recycle.py         send files to the Windows Recycle Bin
gui/                 Tkinter UI
  theme.py           palette + ttk styling
  explorer.py        the main window: explorer with projects
  app_window.py      the classic sections/commands window
data/                generated at runtime
  manifest.csv, config.json, undo_log.json, INSTRUCTIONS.txt, .trash/
tests/
  test_engine.py     scan -> plan -> execute -> undo, in a temp sandbox
```

## Tests

```
python tests/test_engine.py
```

Runs an end-to-end check (scan, dry-run, rename/move/delete, collision
detection, and undo) inside a temporary folder — it never touches real files.

## Safety notes

- Blank action = do nothing, so an unedited manifest changes nothing.
- Deletes are recoverable (moved to `data/.trash/`), not erased.
- Every executed batch can be undone.
- The dry-run blocks execution if any fatal problem is found.

## Ready-to-run exe

Every change pushed to `main` is built automatically on GitHub into a single
`ManifestStudio.exe` (assets and icon bundled), started once to check it
launches, and published as the newest release. Put the exe in any folder: it
keeps its settings and history in a `data/` folder next to itself.
