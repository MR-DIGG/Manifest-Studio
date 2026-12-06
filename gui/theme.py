"""Centralised colour palette and ttk styling — Manifest Studio, dark-first (azure).

Design: see DESIGN-DIRECTION.md. Personality is "sharp & technical": near-black
cool surfaces, a single azure signal accent, monospace for data/command-shaped
text, hairline borders, deliberate density.

Symbol names are kept stable so the rest of the GUI keeps importing them; only
their *values* changed when we moved from the old light theme to dark-first.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

# ---- dark-first palette (near-black, cool) --------------------------------
BG = "#0d1117"          # app background (deepest working surface)
SURFACE = "#161b22"     # panels / table / cards
ELEVATED = "#1c2230"    # raised elements / hover rows / command panel
SIDEBAR = "#0a0e14"     # sidebar — a touch darker than base for depth
SIDEBAR_FG = "#c9d1d9"
BORDER = "#21262d"      # hairline dividers
BORDER_STRONG = "#30363d"  # input outlines / non-accent focus
TEXT = "#e6edf3"
MUTED = "#8b949e"
FAINT = "#586069"

# ---- azure signal accent --------------------------------------------------
ACCENT = "#2f9bff"          # primary action — "this is the action"
ACCENT_HOVER = "#1f86ef"
ACCENT_PRESSED = "#1a78d6"
ACCENT_FG = "#04284d"       # deep azure ink for text on the accent fill
ACCENT_SUBTLE = "#16314d"   # low-saturation azure tint (selection)
ACCENT_TINT_FG = "#9cd0ff"  # azure text on the subtle tint

# ---- semantic status (used in the log / EXECUTE preview) ------------------
DANGER = "#f85149"
DANGER_HOVER = "#e5484d"
WARN = "#d29922"
SUCCESS = "#3fb950"
VIOLET = "#a371f7"          # COPY operations

# Action-colour semantics. The old staged-row tints were retired with the
# overhaul; the *idea* now lives in the activity log + EXECUTE preview, where
# each operation type gets a colour. Kept under the historical names so any
# existing references keep resolving.
ROW_RENAME = ACCENT         # rename  -> azure
ROW_MOVE = WARN             # move    -> amber
ROW_DELETE = DANGER         # delete  -> red
ROW_COPY = VIOLET           # copy    -> violet
ROW_STRIPE = "#0f141b"      # subtle zebra stripe on dark

SELECT_BG = ACCENT_SUBTLE
LOG_BG = SIDEBAR            # activity log field — the product's "terminal"
LOG_FG = "#c9d1d9"
LISTBOX_BG = "#11151c"

FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_TITLE = ("Segoe UI Semibold", 16)
FONT_SMALL = ("Segoe UI", 9)
FONT_MONO = ("Cascadia Code", 10)       # falls back gracefully if absent
FONT_MONO_SMALL = ("Cascadia Code", 9)


def apply_theme(root: tk.Tk) -> ttk.Style:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    root.configure(bg=BG)
    root.option_add("*Font", FONT)
    # dark tk option defaults for classic widgets (Listbox, Text, menus)
    root.option_add("*background", BG)
    root.option_add("*foreground", TEXT)

    style.configure("TFrame", background=BG)
    style.configure("Surface.TFrame", background=SURFACE)
    style.configure("Sidebar.TFrame", background=SIDEBAR)

    style.configure("TLabel", background=BG, foreground=TEXT, font=FONT)
    style.configure("Surface.TLabel", background=SURFACE, foreground=TEXT)
    style.configure("Title.TLabel", background=BG, foreground=TEXT, font=FONT_TITLE)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=FONT_SMALL)
    style.configure("Sidebar.TLabel", background=SIDEBAR, foreground=SIDEBAR_FG)
    style.configure(
        "SidebarTitle.TLabel", background=SIDEBAR, foreground=TEXT, font=FONT_BOLD
    )

    style.configure("TCheckbutton", background=SIDEBAR, foreground=SIDEBAR_FG)
    style.map(
        "TCheckbutton",
        background=[("active", SIDEBAR)],
        foreground=[("active", TEXT)],
    )

    # radio buttons used on the dark dialog background
    style.configure("Dialog.TRadiobutton", background=BG, foreground=TEXT)
    style.map("Dialog.TRadiobutton", background=[("active", BG)])

    # primary button (azure)
    style.configure(
        "Accent.TButton",
        background=ACCENT,
        foreground=ACCENT_FG,
        borderwidth=0,
        focusthickness=0,
        padding=(14, 8),
        font=FONT_BOLD,
    )
    style.map(
        "Accent.TButton",
        background=[("pressed", ACCENT_PRESSED), ("active", ACCENT_HOVER),
                    ("disabled", "#1b2330")],
        foreground=[("disabled", FAINT)],
    )

    # secondary / tool button (outline on dark)
    style.configure(
        "Tool.TButton",
        background=SURFACE,
        foreground=TEXT,
        borderwidth=1,
        padding=(12, 7),
        font=FONT,
    )
    style.map(
        "Tool.TButton",
        background=[("active", ELEVATED)],
        bordercolor=[("!disabled", BORDER_STRONG)],
        foreground=[("disabled", FAINT)],
    )

    # danger button
    style.configure(
        "Danger.TButton",
        background=DANGER,
        foreground="#2b0a0a",
        borderwidth=0,
        padding=(12, 7),
        font=FONT_BOLD,
    )
    style.map("Danger.TButton", background=[("active", DANGER_HOVER)])

    # treeview (file table)
    style.configure(
        "Manifest.Treeview",
        background=SURFACE,
        fieldbackground=SURFACE,
        foreground=TEXT,
        rowheight=28,
        borderwidth=0,
        font=FONT_MONO,
    )
    style.configure(
        "Manifest.Treeview.Heading",
        background="#11151c",
        foreground=MUTED,
        font=FONT_BOLD,
        relief="flat",
        padding=(8, 6),
    )
    style.map(
        "Manifest.Treeview.Heading", background=[("active", ELEVATED)]
    )
    style.map(
        "Manifest.Treeview",
        background=[("selected", SELECT_BG)],
        foreground=[("selected", ACCENT_TINT_FG)],
    )

    style.configure(
        "TEntry",
        fieldbackground=SIDEBAR,
        foreground=TEXT,
        insertcolor=TEXT,
        bordercolor=BORDER_STRONG,
        padding=6,
    )
    style.configure("TCombobox", fieldbackground=SIDEBAR, foreground=TEXT, padding=4)
    style.map("TCombobox", fieldbackground=[("readonly", SIDEBAR)], foreground=[("readonly", TEXT)])

    # scrollbars on dark (both orientations)
    for _orient in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(
            _orient,
            background=ELEVATED,
            troughcolor=BG,
            bordercolor=BG,
            arrowcolor=MUTED,
            borderwidth=0,
        )
        style.map(
            _orient,
            background=[("active", BORDER_STRONG), ("pressed", ACCENT)],
            arrowcolor=[("active", TEXT)],
        )
    return style
