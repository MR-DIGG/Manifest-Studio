# Patch Design — Manifest Sections + Media Metadata

Two features, designed here before any code changes:

1. **Manifest sections (A, B, C…)** — independent "sheets," each with its own
   directories and its own CSV, switched via tabs at the bottom of the window.
2. **Media metadata** — the scanner records each media file's **resolution** and
   **codec**, added as two new manifest columns.

Decisions already made: one CSV file per section (`data/sections/<name>.csv`),
and media info via **stdlib image parsing + optional ffprobe** (no pip installs).

---

## Part 1 — Manifest sections

### Concept

A *section* is a fully independent working set: its own list of tracked
directories, its own scan options, and its own manifest CSV. The bottom tab strip
switches the entire view (table + sidebar directory list + options) to that
section. Adding a directory lets you pick which section it belongs to.

### On-disk layout

```
data/
  config.json            # now holds sections + which one is active
  sections/
    A.csv                # one manifest per section
    B.csv
    ...
  INSTRUCTIONS.txt
  undo_log.json          # stays global (see Undo below)
  .trash/                # stays global
```

The section name is used as the CSV filename, so names are restricted to
filename-safe characters and must be unique. (Display name == file slug — keeps
it simple and predictable.)

### `config.json` (new shape)

```json
{
  "active_section": "A",
  "read_media": true,
  "sections": [
    {"name": "A", "directories": ["C:\\...\\Videos"], "recursive": true,  "include_hidden": false},
    {"name": "B", "directories": ["C:\\...\\Photos"], "recursive": false, "include_hidden": false}
  ]
}
```

`recursive` and `include_hidden` move **into each section** (true independence).
`read_media` is a single global toggle (scan behavior, not section-specific).

### Migration (backward compatible)

`Config.load()` handles three cases:

1. New format (`sections` present) → load as-is.
2. Legacy format (`directories` present, no `sections`) → wrap those directories
   and options into a section named **A**, set `active_section = "A"`, and if
   `data/manifest.csv` exists, copy it to `data/sections/A.csv`.
3. Nothing → create one empty section **A**.

So existing setups keep working with zero user action.

### Code changes

**`app/models.py`**
- Add a `Section` dataclass: `name`, `directories: list[str]`, `recursive`,
  `include_hidden`.

**`app/config.py`**
- Replace the flat fields with `sections: list[Section]`, `active_section: str`,
  and `read_media: bool`.
- New helpers: `get_section(name)`, `active()` (returns the active Section),
  `add_section(name=None)` (auto-names next free letter A→Z→"Section N"),
  `rename_section(old, new)`, `remove_section(name)` (blocks removing the last
  one), `set_active(name)`.
- `load()` performs the migration above; `save()` writes the new shape.

**`app/paths.py`**
- Add `SECTIONS_DIR = DATA_DIR / "sections"`.
- Add `section_csv_path(name) -> Path` (sanitizes name → `<slug>.csv`).
- `ensure_data_dirs()` also creates `SECTIONS_DIR`.

**`app/manifest.py`** — unchanged. It already reads/writes an arbitrary CSV path;
the GUI just passes the active section's path.

**`app/executor.py`**, **`app/scanner.py` (merge logic)** — unchanged in their
core; they operate on an entry list + paths, which stay section-agnostic.

**`app/undo.py`**
- `append_batch()` gains an optional `section` field stored in the batch record
  (for display only). Undo remains **global**: "Undo last" reverses the most
  recent executed batch regardless of section, because the operations are real
  filesystem moves and the trash is shared. (Per-section undo is noted as a
  possible future refinement.)

### GUI changes (`gui/app_window.py`)

- **Bottom tab strip** (new), packed just above the status bar — spreadsheet
  style:
  - one button per section; the active one is highlighted with the accent color;
  - a **＋** button to add a section (auto-named, immediately switches to it);
  - **double-click a tab** → rename dialog (validates unique, filename-safe);
  - **right-click a tab** → context menu: *Rename*, *Delete section* (with
    confirm; deletes its CSV; blocked if it's the last section).
- **Switching tabs** sets the active section and reloads everything from that
  section: table rows from its CSV, the sidebar directory list, and the
  recursive/include-hidden checkboxes.
- **Sidebar** now reflects the active section's directories and options; toggling
  an option saves it onto that section.
- **Add directory** flow: after the folder picker, show a small **"Add to
  section"** dialog (dropdown of sections, defaulting to the active tab) so a
  folder can be filed into any section — matching the requested behavior.
- **Scan / Preview / Execute / Undo** all act on the **active section** and its
  CSV. Execute then re-scans just that section.

**`gui/theme.py`** — add `Tab.TButton` / `TabActive.TButton` styles for the
bottom strip.

---

## Part 2 — Resolution & codec in the scanner

### New manifest columns

Two read-only columns are appended to `FIELDNAMES` (after `modified`):

| Column       | Example      | Meaning |
|--------------|--------------|---------|
| `resolution` | `1920x1080`  | Pixel dimensions for images/video. Blank for non-visual files. |
| `codec`      | `h264`, `JPEG` | Codec (video/audio) or image format. Blank if unknown. |

Both are scanner-written and **must not be edited** — added to the "DO NOT EDIT"
list in `INSTRUCTIONS.txt`, and shown as non-editable columns in the table.

### New module `app/mediainfo.py`

A single entry point: `probe(path: Path, ext: str) -> tuple[str, str]` returning
`(resolution, codec)`, never raising (returns `("", "")` on any failure).

**Images — pure stdlib** (read only the header bytes, no decode, no Pillow):
- **PNG** — signature `\x89PNG`; width/height are big-endian int32 at bytes
  16–24. codec = `PNG`.
- **GIF** — `GIF87a`/`GIF89a`; width/height little-endian int16 at bytes 6–10.
  codec = `GIF`.
- **BMP** — width int32-LE at offset 18, height at 22. codec = `BMP`.
- **JPEG** — walk the segment markers to the SOF0–SOF15 frame header; read
  height then width. codec = `JPEG`.
- **WEBP** — RIFF container; handle `VP8 ` (lossy), `VP8L` (lossless), and
  `VP8X` (extended) to extract dimensions. codec = `WEBP`.

**Video / audio — optional ffprobe** (only if `shutil.which("ffprobe")` is
found):
```
ffprobe -v error -show_entries stream=width,height,codec_name,codec_type \
        -of json <file>
```
Parse JSON; take width×height from the first **video** stream for `resolution`,
and `codec_name` from the first stream for `codec`. Audio files yield a codec
(e.g. `aac`) with blank resolution. A short timeout (~10s) guards against hangs;
any error → `("", "")`.

If ffprobe is absent, video/audio rows simply get blank resolution/codec — the
app still works fully; the activity log notes "ffprobe not found — video codec
info skipped" once per scan.

Extension sets drive which branch runs:
- `IMAGE_EXTS = {png, jpg, jpeg, gif, bmp, webp}`
- `VIDEO_EXTS = {mp4, mkv, mov, avi, webm, m4v, wmv, flv}`
- `AUDIO_EXTS = {mp3, wav, flac, aac, m4a, ogg, opus}`
- anything else → blank.

### Scanner changes (`app/scanner.py`)

- `scan_directories(..., read_media: bool = True)` — for each file whose
  extension is in a media set (and when `read_media` is on), call
  `mediainfo.probe()` and store `resolution` / `codec` on the `FileEntry`.
- **Probe caching:** extend `merge_staged_actions` (or add a small merge step) so
  that if a file's `id`, `size_bytes`, and `modified` are unchanged from the
  previous manifest, its existing `resolution`/`codec` are reused instead of
  re-probing. This keeps re-scans of large media libraries fast (ffprobe spawns a
  process per file, so this matters).

### GUI changes for media

- Add `resolution` and `codec` to the `COLUMNS` table (read-only, sortable —
  e.g. sort every video by resolution across folders).
- Add a **"Read media info"** checkbox in the sidebar bound to the global
  `read_media` config flag.

---

## Files touched (summary)

| File | Change |
|------|--------|
| `app/models.py` | add `Section`; add `resolution`/`codec` to `FIELDNAMES` + `FileEntry` |
| `app/config.py` | sections, active_section, read_media, migration, helpers |
| `app/paths.py` | `SECTIONS_DIR`, `section_csv_path()` |
| `app/mediainfo.py` | **new** — stdlib image parsing + optional ffprobe |
| `app/scanner.py` | media probing + probe caching on re-scan |
| `app/undo.py` | tag batches with section (display only) |
| `gui/app_window.py` | bottom tabs, per-section state, add-to-section dialog, media columns/toggle |
| `gui/theme.py` | tab button styles |
| `data/INSTRUCTIONS.txt` | document sections + new read-only columns |
| `tests/test_engine.py` | adjust for new columns (round-trip still passes) |
| `tests/test_sections.py` | **new** — migration + per-section scan/isolation |
| `tests/test_mediainfo.py` | **new** — image-header parsing on generated samples |

## Risks & notes

- **ffprobe cost:** per-file subprocess; mitigated by the probe cache and the
  global toggle. Without ffmpeg installed, video codec/resolution stay blank by
  design (no crash).
- **Section names = filenames:** restricted to safe characters and uniqueness,
  validated on create/rename.
- **Undo stays global** by design; called out above in case you'd prefer
  per-section undo (larger change).
- **No new pip dependencies** — image parsing is hand-rolled; ffprobe is an
  optional external binary detected at runtime.

## Suggested build order

1. `models` + `paths` (columns, Section, section paths).
2. `config` rewrite + migration, with a quick load/save test.
3. `mediainfo.py` + `test_mediainfo.py`.
4. `scanner` media + caching.
5. GUI: section state and bottom tabs, then media columns/toggle.
6. `INSTRUCTIONS.txt` + tests; full end-to-end pass.
