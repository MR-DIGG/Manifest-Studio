"""Quality Analysis viewer — a second top-level view in the app.

Pick a section, pick a view mode:

* "Quality map" — a squarified treemap of the section's video files. Each block's
  area is the file's size on disk and its colour is the computed quality tier
  (see app.quality). Two sliders trim the set to a size window; click a block to
  read its title.

* "Subtitles" — finds loose subtitle files in the section and lists the titles
  they belong to, flagging which have a matching video (sidecar) vs orphans.

The geometry (``squarify``) and the subtitle matching (``find_loose_subs``) are
pure functions so they can be unit-tested without a display.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from app import executor, manifest, paths, scanner
from app.models import FileEntry
from app.quality import compute_quality, parse_duration, parse_resolution

from . import theme

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------
VIDEO_EXTS = {
    "mp4", "mkv", "avi", "mov", "m4v", "wmv", "flv", "webm", "mpg", "mpeg",
    "ts", "m2ts", "vob", "divx", "ogm", "mts",
}
SUBTITLE_EXTS = {"srt", "sub", "ass", "ssa", "vtt", "idx", "sup", "smi", "pgs"}

# language / variant tokens stripped when deriving a title from a sub filename
_LANG_TOKENS = {
    "en", "eng", "english", "fr", "fre", "fra", "french", "es", "spa", "esp",
    "spanish", "de", "ger", "deu", "german", "it", "ita", "italian", "pt",
    "por", "ru", "rus", "ja", "jpn", "jp", "zh", "chi", "chs", "cht", "ko",
    "kor", "nl", "dut", "sv", "swe", "no", "nor", "da", "dan", "fi", "fin",
    "pl", "pol", "forced", "sdh", "cc", "hi",
}

# tier -> fill colour (good -> bad), tuned for the dark theme
QUALITY_COLORS = {
    "Reference": "#1f9e7a",
    "Pristine": "#4caf50",
    "Good": "#9ccc3c",
    "Standard": "#e0a21a",
    "Low": "#d2691e",
    "Poor": "#c0392b",
    "Unknown": "#4a5260",
}
TIER_ORDER = ["Reference", "Pristine", "Good", "Standard", "Low", "Poor", "Unknown"]

# colour modes other than quality
CODEC_COLORS = {
    "H.264": "#378add", "HEVC": "#1f9e7a", "AV1": "#a371f7",
    "MPEG-4": "#9aa0aa", "VC-1": "#d29922", "Other": "#4a5260",
}
CODEC_ORDER = ["H.264", "HEVC", "AV1", "MPEG-4", "VC-1", "Other"]

RESOLUTION_COLORS = {
    "4K": "#1f9e7a", "1080p": "#378add", "720p": "#e0a21a",
    "SD": "#c0392b", "Unknown": "#4a5260",
}
RES_ORDER = ["4K", "1080p", "720p", "SD", "Unknown"]


def codec_label(entry: FileEntry) -> str:
    c = (entry.codec or "").lower()
    if any(t in c for t in ("hevc", "h265", "x265")):
        return "HEVC"
    if "av1" in c:
        return "AV1"
    if any(t in c for t in ("h264", "avc", "x264")):
        return "H.264"
    if any(t in c for t in ("mpeg4", "divx", "xvid", "msmpeg")):
        return "MPEG-4"
    if "vc1" in c or "vc-1" in c:
        return "VC-1"
    return "Other"


def resolution_label(entry: FileEntry) -> str:
    res = parse_resolution(entry.resolution)
    if not res:
        return "Unknown"
    w = res[0]
    if w >= 3000:
        return "4K"
    if w >= 1700:
        return "1080p"
    if w >= 1200:
        return "720p"
    return "SD"


def data_rate(entry: FileEntry) -> float:
    """Average data rate in bytes/sec (file size over its running length)."""
    secs = parse_duration(entry.extra.get("duration", ""))
    if not secs:
        return 0.0
    return entry.size_bytes / secs


def _text_on(hex_color: str) -> str:
    """Black or off-white label, whichever reads better on the given fill."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return "#0b0b0b" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "#f5f5f5"


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------
def human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num} B"


def is_video(ext: str) -> bool:
    return ext.lower().lstrip(".") in VIDEO_EXTS


def entry_quality(entry: FileEntry) -> str:
    """Stored quality tier, or computed on the fly if the row predates it."""
    q = (entry.extra.get("quality") or "").strip()
    if q:
        return q
    return compute_quality(
        entry.resolution,
        entry.extra.get("video_bitrate", ""),
        entry.codec,
        entry.extra.get("fps", ""),
        size_bytes=entry.size_bytes,
        duration=entry.extra.get("duration", ""),
        audio_bitrate=entry.extra.get("audio_bitrate", ""),
    )


def _worst(row: list[float], length: float) -> float:
    s = sum(row)
    if s <= 0 or length <= 0:
        return float("inf")
    mx, mn = max(row), min(row)
    if mn <= 0:
        return float("inf")
    return max(length * length * mx / (s * s), s * s / (length * length * mn))


def squarify(areas: list[float], x: float, y: float, w: float, h: float) -> list[tuple]:
    """Lay out ``areas`` as a squarified treemap inside the (x, y, w, h) box.

    ``areas`` must already be scaled so their sum equals ``w * h`` and are best
    passed in descending order. Returns one (x, y, w, h) rect per input area, in
    the same order.
    """
    n = len(areas)
    rects: list[tuple] = [(x, y, 0.0, 0.0)] * n
    cx, cy, cw, ch = x, y, w, h
    i = 0
    while i < n:
        vertical = cw >= ch
        length = ch if vertical else cw
        if length <= 0:
            break
        row = [areas[i]]
        j = i + 1
        while j < n and _worst(row, length) >= _worst(row + [areas[j]], length):
            row.append(areas[j])
            j += 1
        s = sum(row)
        thick = s / length if length else 0.0
        off = 0.0
        for k in range(len(row)):
            seg = (row[k] / thick) if thick else 0.0
            if vertical:
                rects[i + k] = (cx, cy + off, thick, seg)
            else:
                rects[i + k] = (cx + off, cy, seg, thick)
            off += seg
        if vertical:
            cx += thick
            cw -= thick
        else:
            cy += thick
            ch -= thick
        i += len(row)
    return rects


def _clean_title(stem: str) -> str:
    parts = re.split(r"[._ ]+", stem)
    while parts and parts[-1].lower() in _LANG_TOKENS:
        parts.pop()
    return " ".join(parts).strip() or stem


def find_loose_subs(entries: list[FileEntry]) -> list[dict]:
    """Find subtitle files and match each to a video in the same folder.

    Returns a list of dicts: {sub, video, title, matched} sorted matched-first
    then by title.
    """
    by_dir: dict[str, list[FileEntry]] = {}
    for e in entries:
        if e.ext.lower() in VIDEO_EXTS:
            by_dir.setdefault(e.current_dir, []).append(e)

    results: list[dict] = []
    for e in entries:
        if e.ext.lower() not in SUBTITLE_EXTS:
            continue
        stem = Path(e.current_name).stem
        sl = stem.lower()
        match = None
        for ve in by_dir.get(e.current_dir, []):
            vs = Path(ve.current_name).stem.lower()
            if sl == vs or sl.startswith(vs + ".") or sl.startswith(vs + " ") \
                    or sl.startswith(vs + "_"):
                match = ve
                break
        results.append({
            "sub": e, "video": match,
            "title": _clean_title(stem), "matched": match is not None,
        })
    results.sort(key=lambda r: (not r["matched"], r["title"].lower()))
    return results


# ---------------------------------------------------------------------------
# the view
# ---------------------------------------------------------------------------
class QualityView(ttk.Frame):
    def __init__(self, parent, config) -> None:
        super().__init__(parent, style="TFrame")
        self.config = config
        self.entries: list[FileEntry] = []
        self.video_entries: list[FileEntry] = []
        self.mode = "map"               # "map" | "subs"
        self._hit: list[tuple] = []      # (x0, y0, x1, y1, entry, tier)
        self._redraw_job = None
        self._size_lo = 0
        self._size_hi = 0
        self._selected: FileEntry | None = None   # block clicked in the map
        self._rescanning = False

        self.section_var = tk.StringVar()
        self.min_var = tk.DoubleVar(value=0)
        self.max_var = tk.DoubleVar(value=0)
        self.color_var = tk.StringVar(value="Quality")
        self.size_var = tk.StringVar(value="File size")
        # color mode -> (key_fn, color_map, legend_order)
        self._color_modes = {
            "Quality": (entry_quality, QUALITY_COLORS, TIER_ORDER),
            "Codec": (codec_label, CODEC_COLORS, CODEC_ORDER),
            "Resolution": (resolution_label, RESOLUTION_COLORS, RES_ORDER),
        }
        # size mode -> value_fn (block area is proportional to this)
        self._size_modes = {
            "File size": lambda e: float(e.size_bytes),
            "Data rate (GB/s)": data_rate,
        }

        self._build_controls()
        self._build_map()
        self._build_subs()
        self._show_mode("map")

    # ----- construction ------------------------------------------------
    def _build_controls(self) -> None:
        bar = tk.Frame(self, bg=theme.BG)
        bar.pack(fill="x", padx=20, pady=(18, 6))

        tk.Label(bar, text="Quality Analysis", bg=theme.BG, fg=theme.TEXT,
                 font=theme.FONT_TITLE).pack(side="left")

        tk.Label(bar, text="Section", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).pack(side="left", padx=(24, 6))
        self.section_cb = ttk.Combobox(bar, textvariable=self.section_var,
                                       state="readonly", width=14)
        self.section_cb.pack(side="left")
        self.section_cb.bind("<<ComboboxSelected>>",
                             lambda _e: self.load_section(self.section_var.get()))

        # mode toggle
        modes = tk.Frame(bar, bg=theme.BG)
        modes.pack(side="left", padx=18)
        self._mode_btns: dict[str, tk.Button] = {}
        for key, label in (("map", "Quality map"), ("subs", "Subtitles")):
            b = tk.Button(modes, text=label, relief="flat", borderwidth=0,
                          padx=14, pady=6, cursor="hand2",
                          command=lambda k=key: self._show_mode(k))
            b.pack(side="left", padx=2)
            self._mode_btns[key] = b

        # rescan the selected section's directories fresh from disk
        self.rescan_btn = ttk.Button(bar, text="⟳  Rescan", style="Tool.TButton",
                                     command=self._rescan)
        self.rescan_btn.pack(side="left", padx=(18, 0))

        self.summary = tk.Label(bar, text="", bg=theme.BG, fg=theme.MUTED,
                                font=theme.FONT_SMALL)
        self.summary.pack(side="right")

        # treemap-only controls: colour / size metric dropdowns + size limiters
        self.map_controls = tk.Frame(self, bg=theme.BG)
        self.map_controls.pack(fill="x", padx=20, pady=(0, 6))

        opts = tk.Frame(self.map_controls, bg=theme.BG)
        opts.pack(fill="x", pady=(0, 6))
        tk.Label(opts, text="Color by", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).pack(side="left")
        color_cb = ttk.Combobox(opts, textvariable=self.color_var,
                                values=list(self._color_modes), state="readonly",
                                width=12)
        color_cb.pack(side="left", padx=(6, 20))
        color_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_color_change())
        tk.Label(opts, text="Size by", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).pack(side="left")
        size_cb = ttk.Combobox(opts, textvariable=self.size_var,
                               values=list(self._size_modes), state="readonly",
                               width=18)
        size_cb.pack(side="left", padx=(6, 0))
        size_cb.bind("<<ComboboxSelected>>", lambda _e: self._schedule_redraw())

        sliders = tk.Frame(self.map_controls, bg=theme.BG)
        sliders.pack(fill="x")
        tk.Label(sliders, text="Min size", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).grid(row=0, column=0, sticky="w")
        self.min_scale = ttk.Scale(sliders, orient="horizontal", from_=0, to=1,
                                   variable=self.min_var,
                                   command=lambda _v: self._on_slider("min"))
        self.min_scale.grid(row=0, column=1, sticky="ew", padx=8)
        self.min_lbl = tk.Label(sliders, text="", bg=theme.BG, fg=theme.TEXT,
                                font=theme.FONT_SMALL, width=10, anchor="w")
        self.min_lbl.grid(row=0, column=2, sticky="w")
        tk.Label(sliders, text="Max size", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).grid(row=1, column=0, sticky="w")
        self.max_scale = ttk.Scale(sliders, orient="horizontal", from_=0, to=1,
                                   variable=self.max_var,
                                   command=lambda _v: self._on_slider("max"))
        self.max_scale.grid(row=1, column=1, sticky="ew", padx=8)
        self.max_lbl = tk.Label(sliders, text="", bg=theme.BG, fg=theme.TEXT,
                                font=theme.FONT_SMALL, width=10, anchor="w")
        self.max_lbl.grid(row=1, column=2, sticky="w")
        sliders.columnconfigure(1, weight=1)

    def _build_map(self) -> None:
        self.map_body = tk.Frame(self, bg=theme.BG)

        self.canvas = tk.Canvas(self.map_body, bg=theme.SURFACE,
                                highlightthickness=1,
                                highlightbackground=theme.BORDER)
        self.canvas.pack(fill="both", expand=True, padx=20, pady=(0, 6))
        self.canvas.bind("<Configure>", lambda _e: self._schedule_redraw())
        self.canvas.bind("<Button-1>", self._on_canvas_click)

        # legend (rebuilt when the colour mode changes)
        self.legend_frame = tk.Frame(self.map_body, bg=theme.BG)
        self.legend_frame.pack(fill="x", padx=20, pady=(0, 4))
        self._render_legend()

        # info line + per-file action buttons (revealed once a block is picked)
        action_row = tk.Frame(self.map_body, bg=theme.BG)
        action_row.pack(fill="x", padx=20, pady=(2, 12))
        self.info = tk.Label(action_row, text="Click a block to read its title.",
                             bg=theme.BG, fg=theme.TEXT, font=theme.FONT,
                             anchor="w")
        self.info.pack(side="left", fill="x", expand=True)
        self.actions = tk.Frame(action_row, bg=theme.BG)
        self.actions.pack(side="right")
        self.delete_btn = ttk.Button(self.actions, text="🗑  Delete",
                                     style="Danger.TButton",
                                     command=self._delete_selected)
        self.reveal_btn = ttk.Button(self.actions, text="Reveal in folder",
                                     style="Tool.TButton",
                                     command=self._reveal_selected)

    def _build_subs(self) -> None:
        self.subs_body = tk.Frame(self, bg=theme.BG)
        self.subs_header = tk.Label(self.subs_body, text="", bg=theme.BG,
                                    fg=theme.TEXT, font=theme.FONT, anchor="w")
        self.subs_header.pack(fill="x", padx=20, pady=(0, 8))

        wrap = tk.Frame(self.subs_body, bg=theme.BG)
        wrap.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        self.subs_canvas = tk.Canvas(wrap, bg=theme.BG, highlightthickness=0)
        self.subs_canvas.pack(side="left", fill="both", expand=True)
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=self.subs_canvas.yview)
        vsb.pack(side="right", fill="y")
        self.subs_canvas.configure(yscrollcommand=vsb.set)
        self.subs_inner = tk.Frame(self.subs_canvas, bg=theme.BG)
        self._subs_window = self.subs_canvas.create_window(
            (0, 0), window=self.subs_inner, anchor="nw")
        self.subs_inner.bind(
            "<Configure>",
            lambda _e: self.subs_canvas.configure(
                scrollregion=self.subs_canvas.bbox("all")))
        self.subs_canvas.bind(
            "<Configure>",
            lambda e: self.subs_canvas.itemconfig(self._subs_window, width=e.width))
        self.subs_canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, event) -> None:
        if self.mode != "subs" or not self.winfo_ismapped():
            return
        self.subs_canvas.yview_scroll(int(-event.delta / 120), "units")

    # ----- public API --------------------------------------------------
    def refresh(self, names: list[str], active: str) -> None:
        """Update the section list and (re)load the active one."""
        self.section_cb["values"] = names
        target = active if active in names else (names[0] if names else "")
        self.section_var.set(target)
        if target:
            self.load_section(target)

    def load_section(self, name: str) -> None:
        if not name:
            return
        self._select(None)
        self.entries = manifest.read_manifest(paths.section_csv_path(name))
        self.video_entries = [e for e in self.entries
                              if is_video(e.ext) and e.size_bytes > 0]
        sizes = [e.size_bytes for e in self.video_entries]
        self._size_lo = min(sizes) if sizes else 0
        self._size_hi = max(sizes) if sizes else 0
        for sc in (self.min_scale, self.max_scale):
            sc.configure(from_=self._size_lo, to=max(self._size_hi, self._size_lo + 1))
        self.min_var.set(self._size_lo)
        self.max_var.set(self._size_hi)
        self._update_size_labels()
        if self.mode == "map":
            self._schedule_redraw()
        else:
            self._build_sub_rows()

    # ----- mode switching ----------------------------------------------
    def _show_mode(self, key: str) -> None:
        self.mode = key
        self.map_body.pack_forget()
        self.subs_body.pack_forget()
        if key == "map":
            self.map_controls.pack(fill="x", padx=20, pady=(0, 6))
            self.map_body.pack(fill="both", expand=True)
            self._schedule_redraw()
        else:
            self.map_controls.pack_forget()
            self.subs_body.pack(fill="both", expand=True)
            self._build_sub_rows()
        for k, b in self._mode_btns.items():
            active = k == key
            b.configure(
                bg=theme.ACCENT if active else theme.SURFACE,
                fg="#ffffff" if active else theme.TEXT,
                activebackground=theme.ACCENT_HOVER if active else theme.ELEVATED,
                font=theme.FONT_BOLD if active else theme.FONT,
            )

    # ----- size sliders ------------------------------------------------
    def _on_slider(self, which: str) -> None:
        lo, hi = self.min_var.get(), self.max_var.get()
        if lo > hi:
            if which == "min":
                self.max_var.set(lo)
            else:
                self.min_var.set(hi)
        self._update_size_labels()
        self._schedule_redraw()

    def _update_size_labels(self) -> None:
        self.min_lbl.configure(text=human_size(int(self.min_var.get())))
        self.max_lbl.configure(text=human_size(int(self.max_var.get())))

    # ----- treemap drawing ---------------------------------------------
    def _render_legend(self) -> None:
        for w in self.legend_frame.winfo_children():
            w.destroy()
        _fn, cmap, order = self._color_modes[self.color_var.get()]
        for key in order:
            chip = tk.Frame(self.legend_frame, bg=theme.BG)
            chip.pack(side="left", padx=(0, 12))
            tk.Label(chip, text="  ", bg=cmap[key]).pack(side="left")
            tk.Label(chip, text=key, bg=theme.BG, fg=theme.MUTED,
                     font=theme.FONT_SMALL).pack(side="left", padx=4)

    def _on_color_change(self) -> None:
        self._render_legend()
        self._schedule_redraw()

    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except (ValueError, tk.TclError):
                pass
        self._redraw_job = self.after(120, self._draw_treemap)

    def _draw_treemap(self) -> None:
        self._redraw_job = None
        c = self.canvas
        c.delete("all")
        self._hit = []
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 20 or h < 20:
            return

        color_fn, cmap, _order = self._color_modes[self.color_var.get()]
        size_fn = self._size_modes[self.size_var.get()]

        lo, hi = self.min_var.get(), self.max_var.get()
        vals = []
        for e in self.video_entries:
            if not (lo <= e.size_bytes <= hi):
                continue
            v = size_fn(e)
            if v and v > 0:
                vals.append((e, float(v)))
        vals.sort(key=lambda t: t[1], reverse=True)
        if not vals:
            c.create_text(w / 2, h / 2, text="No files in this size range.",
                          fill=theme.MUTED, font=theme.FONT)
            self._update_summary(0)
            return

        total = sum(v for _e, v in vals)
        scale = (w * h) / total if total else 0
        areas = [v * scale for _e, v in vals]
        rects = squarify(areas, 0, 0, w, h)

        for (entry, _v), (rx, ry, rw, rh) in zip(vals, rects):
            if rw <= 0.5 or rh <= 0.5:
                continue
            color = cmap.get(color_fn(entry), "#4a5260")
            x0, y0, x1, y1 = rx, ry, rx + rw, ry + rh
            c.create_rectangle(x0, y0, x1, y1, fill=color, outline=theme.BG,
                               width=1)
            self._hit.append((x0, y0, x1, y1, entry))
            if rw > 64 and rh > 24:
                label = Path(entry.current_name).stem
                c.create_text(x0 + 6, y0 + 4, text=label, anchor="nw",
                              fill=_text_on(color), font=theme.FONT_SMALL,
                              width=rw - 10)
        self._update_summary(len(vals))

    def _on_canvas_click(self, event) -> None:
        for x0, y0, x1, y1, entry in reversed(self._hit):
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                secs = parse_duration(entry.extra.get("duration", ""))
                rate = (f"    ·    {entry.size_bytes * 8 / secs / 1e6:.1f} Mbps"
                        if secs else "")
                self.info.configure(
                    text=f"{entry.current_name}    ·    {human_size(entry.size_bytes)}"
                         f"    ·    {entry.resolution or '—'} {entry.codec or ''}"
                         f"    ·    {entry_quality(entry)}{rate}")
                self._select(entry)
                return
        # click landed on empty canvas -> clear the selection
        self._select(None)

    # ----- per-file actions --------------------------------------------
    def _select(self, entry: FileEntry | None) -> None:
        """Remember the clicked file and show/hide its action buttons."""
        self._selected = entry
        if entry is None:
            self.reveal_btn.pack_forget()
            self.delete_btn.pack_forget()
            self.info.configure(text="Click a block to read its title.")
        else:
            # delete on the far right, reveal to its left
            self.delete_btn.pack(side="right", padx=(8, 0))
            self.reveal_btn.pack(side="right", padx=(8, 0))

    def _reveal_selected(self) -> None:
        e = self._selected
        if e is None:
            return
        path = e.current_path
        try:
            if os.name == "nt" and path.exists():
                # open Explorer with the file highlighted
                subprocess.Popen(["explorer", "/select,", str(path)])
            elif hasattr(os, "startfile"):
                os.startfile(str(path.parent))  # type: ignore[attr-defined]
            elif os.name == "posix":
                opener = "open" if os.uname().sysname == "Darwin" else "xdg-open"
                subprocess.Popen([opener, str(path.parent)])
        except OSError as exc:
            messagebox.showerror("Could not open folder", str(exc), parent=self)

    def _delete_selected(self) -> None:
        e = self._selected
        if e is None:
            return
        if not messagebox.askyesno(
                "Delete file",
                f"Permanently delete this file?\n\n{e.current_name}\n\n"
                "This cannot be undone.",
                icon="warning", default="no", parent=self):
            return
        ok, msg = executor.live_delete(e.current_path)
        if not ok:
            messagebox.showerror("Delete failed", msg, parent=self)
            return
        # drop it from the in-memory model and persist the trimmed manifest
        self.entries = [x for x in self.entries if x is not e]
        self.video_entries = [x for x in self.video_entries if x is not e]
        name = self.section_var.get()
        if name:
            try:
                manifest.write_manifest(self.entries, paths.section_csv_path(name))
            except OSError:
                pass
        self._select(None)
        self.info.configure(text=f"Deleted {e.current_name}")
        if self.mode == "map":
            self._schedule_redraw()
        else:
            self._build_sub_rows()

    # ----- rescan ------------------------------------------------------
    def _rescan(self) -> None:
        """Re-walk the selected section's directories fresh and reload."""
        if self._rescanning:
            return
        name = self.section_var.get()
        if not name:
            return
        sec = self.config.get_section(name)
        if sec is None or not sec.directories:
            messagebox.showinfo("Nothing to scan",
                                f"Section '{name}' has no directories yet.",
                                parent=self)
            return
        self._rescanning = True
        self.rescan_btn.configure(state="disabled", text="⏳  Scanning…")
        directories = list(sec.directories)
        recursive = sec.recursive
        include_hidden = sec.include_hidden
        read_media = self.config.read_media
        previous = list(self.entries)

        def worker() -> None:
            try:
                fresh = scanner.scan_directories(
                    directories, recursive=recursive,
                    include_hidden=include_hidden, read_media=read_media,
                    previous=previous)
                self.after(0, self._finish_rescan, name, fresh, None)
            except Exception as exc:  # noqa: BLE001 - report on the UI thread
                self.after(0, self._finish_rescan, name, None, exc)

        threading.Thread(target=worker, name="quality-rescan",
                         daemon=True).start()

    def _finish_rescan(self, name, fresh, error) -> None:
        self._rescanning = False
        self.rescan_btn.configure(state="normal", text="⟳  Rescan")
        if error is not None:
            messagebox.showerror("Scan failed", str(error), parent=self)
            return
        try:
            manifest.write_manifest(fresh, paths.section_csv_path(name))
        except OSError as exc:
            messagebox.showerror("Save failed", str(exc), parent=self)
            return
        # only reload if the user is still looking at the same section
        if self.section_var.get() == name:
            self._select(None)
            self.load_section(name)

    # ----- subtitles ---------------------------------------------------
    def _build_sub_rows(self) -> None:
        for w in self.subs_inner.winfo_children():
            w.destroy()
        subs = find_loose_subs(self.entries)
        matched = sum(1 for s in subs if s["matched"])
        orphan = len(subs) - matched
        self.subs_header.configure(
            text=f"{len(subs)} loose subtitle file(s) — {matched} matched to a "
                 f"video, {orphan} orphan")
        if not subs:
            tk.Label(self.subs_inner, text="No loose subtitle files found in "
                     "this section.", bg=theme.BG, fg=theme.MUTED,
                     font=theme.FONT).pack(anchor="w", pady=8)
            return
        for s in subs:
            row = tk.Frame(self.subs_inner, bg=theme.SURFACE,
                           highlightbackground=theme.BORDER, highlightthickness=1)
            row.pack(fill="x", pady=3, padx=2)
            dot = "#3fb950" if s["matched"] else "#d29922"
            tk.Label(row, text="●", bg=theme.SURFACE, fg=dot,
                     font=theme.FONT).pack(side="left", padx=(10, 8), pady=6)
            tk.Label(row, text=s["title"], bg=theme.SURFACE, fg=theme.TEXT,
                     font=theme.FONT_BOLD, anchor="w").pack(side="left")
            note = (f".{s['sub'].ext}  →  {Path(s['video'].current_name).name}"
                    if s["matched"] else f".{s['sub'].ext}  ·  no matching video")
            tk.Label(row, text=note, bg=theme.SURFACE, fg=theme.MUTED,
                     font=theme.FONT_SMALL, anchor="e").pack(side="right", padx=10)

    # ----- shared ------------------------------------------------------
    def _update_summary(self, shown: int) -> None:
        self.summary.configure(
            text=f"{len(self.video_entries)} video file(s) · {shown} shown")
