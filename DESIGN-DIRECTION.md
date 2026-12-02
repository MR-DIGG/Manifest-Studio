# Manifold — Design Direction

*Living design doc. Owner: Maya (design). Status: v0.2 — azure locked, dark theme implemented in code.*

---

## 0. Decisions locked

| Decision | Choice | Notes |
|----------|--------|-------|
| Product name | **Manifold** | Styled lowercase `manifold` as a wordmark. Rationale §2. |
| Personality | **Sharp & technical** | Developer-tool energy — code-editor / terminal, precise, dense, confident. |
| Theme priority | **Dark-first** | Dark is the primary designed look. Light is a later alternate. |
| Signal accent | **Azure `#2f9bff`** | Single action colour. Hover `#1f86ef`, pressed `#1a78d6`, deep ink `#04284d` for text on fill. |

Everything below flows from these.

## 0a. What's shipped in code (v0.2)

- `gui/theme.py` — **rewritten dark-first** with the azure tokens in §4. All
  symbol names kept stable so the rest of the GUI imports unchanged; the dead
  `ROW_RENAME/MOVE/DELETE` constants were repurposed as the log/preview action
  colours. Treeview, buttons, entries, scrollbars, sidebar, checkboxes all
  restyled for dark.
- `gui/app_window.py` — window title unified to **`manifold`** (was "File
  Manager"); hardcoded light colours (command panel, activity log, directory
  listbox) now reference dark theme tokens; the **activity log is now
  colour-coded** by line marker (✓ green, ⚠ amber, ✗ red, ── muted header) —
  the "terminal" of the product.
- `assets/icon.svg`, `assets/wordmark.svg` — **new** brand marks (see §2a).

Not yet done: line-icon set to replace the remaining emoji glyphs; light theme
as alternate; PNG/ICO export of the icon for the Windows taskbar/title bar.

---

## 1. Current-state audit (post-overhaul)

What the dev actually shipped, as of this audit:

- The app is now **two stacked halves**: a **live browser** (double-click a name → rename on disk immediately; select + Delete → permanent delete) and a **command-execution panel** (one big EXECUTE button runs `data/commands.txt`, edited externally). **Section tabs** sit between them.
- The old staged-action workflow is gone. The table is **informational only** now — name, folder, type, size, modified, resolution, codec — with simple zebra striping.
- Styling lives entirely in `gui/theme.py`: light slate/indigo palette, dark sidebar, indigo accent, Segoe UI.

### What's working
- Palette is clean and modern — does **not** look like default Tkinter.
- Dark sidebar gives it a genuine "application" silhouette.
- The EXECUTE panel is well separated with its own tinted background and a large primary button — good visual hierarchy for the app's most consequential action.

### What's broken / holding it back
1. **Identity crisis.** Three names in play — folder "Rename bot," docs "File Manager Tool," window title literally "File Manager." No icon, no logo, no wordmark. Blank generic square in the taskbar. → *Resolved by naming it Manifold (§2).*
2. **Abandoned visual language.** `theme.py` still defines `ROW_RENAME` / `ROW_MOVE` / `ROW_DELETE` row colors that nothing uses anymore (leftovers from the removed staged workflow). The app lost its most distinctive feature — action-colored rows — and replaced it with nothing. The table reads flat. *(Dead constants; either remove or repurpose — see §5 action colors.)*
3. **Emoji as iconography.** Real UI icons are emoji glyphs (📁 🔍 🗑 ⟳ ✎ ▶). Reads "prototype," renders inconsistently across systems, and clashes with a sharp/technical brand.
4. **Light-only.** No dark mode. For a tool people leave open all day, that's the headline gap. *(Addressed by dark-first direction.)*

---

## 2. Brand: the name

**`manifold`** — lowercase wordmark, monospace or technical sans.

Why it fits:
- **Manifest root** — the app's source of truth is the manifest CSV; the name keeps that lineage.
- **Many-folded** — literal meaning maps to multi-directory **sections**.
- **Engineering ring** — a manifold routes many flows through one body; the app routes many folders through one command pipeline. Precise, confident, technical.
- **CLI feel** — lowercased, it reads like a command you'd type. On-brand for the personality.

Alternates considered: **Manifest** (purest but overloaded in dev tooling), **Sift** (punchier, friendlier — off-brand for "sharp/technical").

**Status:** window title now reads `manifold`. Still to unify: docs and the folder name (currently "Rename bot").

## 2a. Icon & wordmark

The mark is three azure streams entering on the left (the tracked folders),
routing through a single hollow node in the centre, and leaving as one bright
output on the right — literally a manifold. Top and bottom streams cross through
the centre (50% opacity) so the form reads as convergence, not just parallel
lines. On a near-black rounded tile (`#0d1117`) with a hairline border.

- **Scaling:** at small sizes the two crossing streams drop away, leaving the
  single line + hollow node — still legible as a favicon / 16px taskbar glyph.
- **Wordmark:** lowercase `manifold` in a monospace face (Cascadia Code →
  JetBrains Mono → system mono fallback), letter-spaced, in `text.primary`.
- **Files:** `assets/icon.svg` (512), `assets/wordmark.svg`. Next: export
  `.ico` (16/32/48/256) for the Windows build.

---

## 3. Visual personality — "sharp & technical"

The reference points are code editors and terminals (think the restraint of a good IDE, the density of a terminal), not consumer apps. Concretely that means:

- **Dark-first**, near-black backgrounds with cool undertones.
- **One confident signal accent**, used sparingly — it should mean "this is the action."
- **Monospace for anything data/command-shaped** (file names, paths, the command file, the activity log) and a clean technical sans for UI chrome.
- **Line icons, 1.5px stroke**, geometric — never emoji.
- **Tight, deliberate spacing**; hairline borders instead of heavy fills; information density is a feature, not a flaw.

---

## 4. Dark-first palette (v0.1 — proposed)

Cool, near-black, GitHub-dark-adjacent but our own. **Open: accent color not yet locked (§6).**

| Token | Hex | Use |
|-------|-----|-----|
| `bg.base` | `#0d1117` | App background (deepest) |
| `bg.surface` | `#161b22` | Panels, table, cards |
| `bg.elevated` | `#1c2230` | Raised elements, hover rows, the command panel |
| `bg.sidebar` | `#0a0e14` | Sidebar — slightly darker than base for depth |
| `border.subtle` | `#21262d` | Hairline dividers |
| `border.strong` | `#30363d` | Input outlines, focus rings (non-accent) |
| `text.primary` | `#e6edf3` | Primary text |
| `text.muted` | `#8b949e` | Secondary / captions / column headers |
| `text.faint` | `#586069` | Disabled, placeholder |
| `accent` | `#2f9bff` | **Azure** — primary action, single signal colour |
| `accent.hover` | `#1f86ef` | |
| `accent.pressed` | `#1a78d6` | |
| `accent.fg` | `#04284d` | Deep azure ink for text on the accent fill |
| `accent.subtle` | `#16314d` | Low-saturation tint — table selection |
| `accent.tint.fg` | `#9cd0ff` | Azure text on the subtle tint |
| `danger` | `#f85149` | Delete, destructive confirms |
| `warn` | `#d29922` | Warnings in log / preview |
| `success` | `#3fb950` | Success confirmations in log |

Light theme: deferred. Will be derived from these tokens later as a true alternate, not the reverse.

---

## 5. Components — first pass (direction, not spec)

- **Table.** Drop zebra striping for a cleaner row treatment: hairline row separators, hover-highlight via `bg.elevated`, monospace file names + paths, muted column headers in the technical sans. Selection uses a low-saturation accent tint, not a solid block.
- **Action color semantics (revived).** The old row-tint colors are dead, but the *idea* is worth keeping — just relocated. Color the **activity-log lines** and the **EXECUTE preview** by operation: rename = accent, move = warn/amber, copy = violet, delete = danger. Gives the log a scannable, terminal-like rhythm without re-tinting the whole table.
- **EXECUTE panel.** Keep the strong separation. On dark, it becomes an elevated surface with a top hairline; the EXECUTE button is the single most saturated element on screen.
- **Section tabs.** Active tab = accent underline or filled chip; inactive = muted. Reads like editor tabs.
- **Iconography.** Replace all emoji with a consistent line-icon set (folder, search, trash, refresh, pencil, play/execute, plus). 1.5px stroke, 20px grid.
- **Activity log.** Already monospace on a dark field — most on-brand element in the app. Lean into it: it's the "terminal" of the product. Color-code per §5 action semantics.

---

## 6. Open questions (need your call)

1. **Emoji → line icons.** The remaining 📁🔍🗑⟳✎▶ glyphs are the last
   "prototype" tell. Replacing them in Tkinter means shipping a small set of
   PNG/SVG icon assets (azure/muted, 20px). Worth doing — want me to proceed?
2. **Wordmark type.** Currently monospace (most CLI/technical). A geometric
   technical sans would read a touch more "product." Comfortable with mono?
3. **Light theme.** Still want it as a toggle eventually — low priority while
   dark-first is the focus, but flag when you want it.

---

## 7. Roadmap (design)

1. ✅ Audit current state · lock name, personality, theme priority.
2. ✅ Lock accent (azure) + finalize dark palette tokens.
3. ✅ Implement dark theme in `theme.py` + recolor `app_window.py` chrome.
4. ✅ App icon + wordmark.
5. ⏳ Line-icon set to replace emoji; `.ico` export for the Windows build.
6. Component spec write-up (table, tabs, buttons, inputs, log) — formalize §5.
7. Light theme derived as alternate.
