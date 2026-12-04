"""Main window — split into a live browser and a command-execution side.

Live side:   rename (edit the Name cell) and delete (button / Del key) happen
             IMMEDIATELY. Delete sends files to the Recycle Bin after one confirm.
Command side: one big EXECUTE button runs data/commands.txt (edited outside the
             app). That side keeps trash + undo.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import traceback
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from app import (
    executor, manifest, mediainfo, models, paths, scanner, script_runner, tags, undo,
)
from app.config import Config
from app.models import ACTION_TAG, FileEntry

from . import theme
from .quality_view import QualityView

# Columns are defined centrally in app.models (CORE_COLUMNS + EXTENDED_COLUMNS).
# The table shows whichever keys are in self._visible_cols; the Name column is
# always present and is the only editable one (double-click -> live rename).
NAME_KEY = "current_name"
# core keys read straight off the FileEntry; everything else lives in .extra
_CORE_ATTR_KEYS = {c[0] for c in models.CORE_COLUMNS}


def human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num} B"


def _make_modal(top: tk.Toplevel, parent) -> None:
    """Show a Toplevel as a reliable modal: visible & focused before grabbing."""
    top.update_idletasks()
    try:
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        top.geometry(f"+{px + max((pw - w) // 2, 0)}+{py + max((ph - h) // 3, 0)}")
    except tk.TclError:
        pass
    top.deiconify()
    top.lift()
    try:
        top.wait_visibility()
        top.grab_set()
    except tk.TclError:
        pass
    top.focus_force()


class FileManagerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Manifest Studio")
        self.root.geometry("1240x800")
        self.root.minsize(1040, 640)
        self.root.report_callback_exception = self._report_exception

        paths.ensure_data_dirs()
        self.style = theme.apply_theme(root)
        self.config = Config.load()

        self.entries: list[FileEntry] = []
        self.id_to_entry: dict[str, FileEntry] = {}
        self._sort_state: tuple[str, bool] | None = None
        self._editor: tk.Widget | None = None
        self._media_note_shown = False
        self._scanning = False
        self._scan_button: ttk.Button | None = None
        self._executing = False
        self._execute_button: tk.Button | None = None
        self._visible_cols: list[str] = list(self.config.visible_columns)
        self._col_menu_vars: list[tk.BooleanVar] = []
        self._hidden_custom_cols: set[str] = set()

        self.current_view = "files"
        self._build_menubar()
        self._build_nav()
        self._build_body()
        self._build_sidebar()
        self._build_main()
        self._build_quality_view()
        self._load_entries()
        self._sync_section_view()
        self.show_view("files")
        self.log("Ready. Double-click a Name to rename · select + Delete to remove · "
                 "EXECUTE runs commands.txt.")

    # ------------------------------------------------------------------
    # top-level view switching (Files <-> Quality Analysis)
    # ------------------------------------------------------------------
    def _build_nav(self) -> None:
        nav = tk.Frame(self.root, bg=theme.SIDEBAR,
                       highlightbackground=theme.BORDER, highlightthickness=1)
        nav.pack(side="top", fill="x")
        self._nav_btns: dict[str, tk.Button] = {}
        for key, label in (("files", "Files"), ("quality", "Quality Analysis")):
            b = tk.Button(nav, text=label, relief="flat", borderwidth=0,
                          padx=20, pady=10, cursor="hand2",
                          command=lambda k=key: self.show_view(k))
            b.pack(side="left")
            self._nav_btns[key] = b

    def _build_body(self) -> None:
        self.body = ttk.Frame(self.root, style="TFrame")
        self.body.pack(side="top", fill="both", expand=True)
        self.files_view = ttk.Frame(self.body, style="TFrame")

    def _build_quality_view(self) -> None:
        self.quality_view = QualityView(self.body, self.config)

    def show_view(self, key: str) -> None:
        self.current_view = key
        self.files_view.pack_forget()
        self.quality_view.pack_forget()
        if key == "files":
            self.files_view.pack(fill="both", expand=True)
        else:
            self.quality_view.pack(fill="both", expand=True)
            self.quality_view.refresh(self.config.names(), self.config.active_section)
        for k, b in self._nav_btns.items():
            active = k == key
            b.configure(
                bg=theme.ACCENT if active else theme.SIDEBAR,
                fg="#ffffff" if active else theme.SIDEBAR_FG,
                activebackground=theme.ACCENT_HOVER if active else theme.ELEVATED,
                activeforeground="#ffffff" if active else theme.TEXT,
                font=theme.FONT_BOLD if active else theme.FONT,
            )

    # ------------------------------------------------------------------
    # error surfacing
    # ------------------------------------------------------------------
    def _report_exception(self, exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(paths.DATA_DIR / "error.log", "a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError:
            pass
        try:
            self.log("‼ ERROR (full details in data/error.log):")
            for line in text.strip().splitlines()[-5:]:
                self.log("   " + line)
        except Exception:  # noqa: BLE001
            pass
        messagebox.showerror("Something went wrong", text[-1800:])

    # ------------------------------------------------------------------
    # menubar
    # ------------------------------------------------------------------
    def _build_menubar(self) -> None:
        menubar = tk.Menu(self.root)
        helpm = tk.Menu(menubar, tearoff=0)
        helpm.add_command(label="Open command file (external editor)…",
                          command=self.open_command_file)
        helpm.add_command(label="Reset command file to template",
                          command=self.reset_command_file)
        helpm.add_separator()
        helpm.add_command(label="Open trash folder", command=self.open_trash)
        helpm.add_command(label="How this app works",
                          command=lambda: self._open_path(paths.INSTRUCTIONS_PATH))
        menubar.add_cascade(label="Help", menu=helpm)
        self.root.config(menu=menubar)

    # ------------------------------------------------------------------
    # section helpers
    # ------------------------------------------------------------------
    def _active_csv(self) -> Path:
        return paths.section_csv_path(self.config.active_section)

    def _load_entries(self) -> None:
        self.entries = manifest.read_manifest(self._active_csv())
        self.id_to_entry = {e.id: e for e in self.entries}
        self._sync_custom_columns()

    def _sync_section_view(self) -> None:
        sec = self.config.active()
        self.var_recursive.set(sec.recursive)
        self.var_hidden.set(sec.include_hidden)
        self.var_media.set(self.config.read_media)
        self._render_tabs()
        self._refresh_directory_list()
        self.populate_table()

    # ------------------------------------------------------------------
    # sidebar
    # ------------------------------------------------------------------
    def _build_sidebar(self) -> None:
        bar = ttk.Frame(self.files_view, style="Sidebar.TFrame", width=272)
        bar.pack(side="left", fill="y")
        bar.pack_propagate(False)

        ttk.Label(bar, text="📁  Directories", style="SidebarTitle.TLabel").pack(
            anchor="w", padx=18, pady=(20, 2)
        )
        self.dir_caption = ttk.Label(
            bar, text="", style="Sidebar.TLabel", font=theme.FONT_SMALL, wraplength=230
        )
        self.dir_caption.pack(anchor="w", padx=18, pady=(0, 10))

        list_wrap = tk.Frame(bar, bg=theme.SIDEBAR)
        list_wrap.pack(fill="both", expand=False, padx=14)
        self.dir_list = tk.Listbox(
            list_wrap, height=10, bg=theme.LISTBOX_BG, fg=theme.SIDEBAR_FG,
            selectbackground=theme.ACCENT, selectforeground="#fff",
            borderwidth=0, highlightthickness=0, activestyle="none",
            font=theme.FONT_SMALL,
        )
        self.dir_list.pack(fill="both", expand=True)

        btns = ttk.Frame(bar, style="Sidebar.TFrame")
        btns.pack(fill="x", padx=14, pady=10)
        ttk.Button(btns, text="＋ Add", style="Tool.TButton", command=self.add_directory).pack(
            side="left", expand=True, fill="x", padx=(0, 4)
        )
        ttk.Button(btns, text="－ Remove", style="Tool.TButton", command=self.remove_directory).pack(
            side="left", expand=True, fill="x", padx=(4, 0)
        )

        self.var_recursive = tk.BooleanVar(value=True)
        self.var_hidden = tk.BooleanVar(value=False)
        self.var_media = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Scan subfolders (recursive)", variable=self.var_recursive,
                        command=self._save_options).pack(anchor="w", padx=18, pady=(8, 2))
        ttk.Checkbutton(bar, text="Include hidden files", variable=self.var_hidden,
                        command=self._save_options).pack(anchor="w", padx=18, pady=2)
        ttk.Checkbutton(bar, text="Read media info (resolution/codec)", variable=self.var_media,
                        command=self._save_options).pack(anchor="w", padx=18, pady=2)

        self._scan_button = ttk.Button(bar, text="⟳  Scan & Refresh",
                                       style="Accent.TButton", command=self.scan)
        self._scan_button.pack(side="bottom", fill="x", padx=14, pady=18)

    # ------------------------------------------------------------------
    # main
    # ------------------------------------------------------------------
    def _build_main(self) -> None:
        main = ttk.Frame(self.files_view, style="TFrame")
        main.pack(side="left", fill="both", expand=True)

        header = ttk.Frame(main, style="TFrame")
        header.pack(fill="x", padx=20, pady=(18, 6))
        ttk.Label(header, text="Files", style="Title.TLabel").pack(side="left")
        self.summary = ttk.Label(header, text="", style="Muted.TLabel")
        self.summary.pack(side="right")

        # live toolbar
        tools = ttk.Frame(main, style="TFrame")
        tools.pack(fill="x", padx=20, pady=(0, 8))
        ttk.Label(tools, text="🔍").pack(side="left")
        self.var_filter = tk.StringVar()
        ttk.Entry(tools, textvariable=self.var_filter, width=26).pack(side="left", padx=(4, 16))
        ttk.Button(tools, text="✎ Rename", style="Tool.TButton",
                   command=self.rename_selected).pack(side="left", padx=3)
        ttk.Button(tools, text="🗑 Delete", style="Danger.TButton",
                   command=self.delete_selected).pack(side="left", padx=3)
        ttk.Label(tools, text="(double-click a name to rename · changes apply immediately)",
                  style="Muted.TLabel").pack(side="left", padx=10)

        # table — dual scrollbars (vertical + horizontal). Every column keeps a
        # fixed width with stretch disabled: this stops the old "second column
        # snaps" bug (previously only Folder stretched, so resizing any other
        # column forced Folder to jump and absorb the slack). To read long
        # values, drag a column wider or scroll horizontally to reach overflow.
        table_wrap = ttk.Frame(main, style="Surface.TFrame")
        table_wrap.pack(fill="both", expand=True, padx=20)
        table_wrap.rowconfigure(0, weight=1)
        table_wrap.columnconfigure(0, weight=1)
        specs = self._visible_specs()
        cols = [c[0] for c in specs]
        self.tree = ttk.Treeview(table_wrap, columns=cols, show="headings",
                                 style="Manifest.Treeview", selectmode="extended")
        for field, heading, width, anchor, _ in specs:
            self.tree.heading(field, text=heading, command=lambda f=field: self.sort_by(f))
            self.tree.column(field, width=width, minwidth=48, anchor=anchor,
                             stretch=False)
        vsb = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree.tag_configure("stripe", background=theme.ROW_STRIPE)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Button-1>", lambda e: self._destroy_editor())
        self.tree.bind("<Button-3>", self._on_right_click)
        self.tree.bind("<Delete>", lambda e: self.delete_selected())

        # section tabs
        self.tab_bar = tk.Frame(main, bg=theme.BG)
        self.tab_bar.pack(fill="x", padx=20, pady=(8, 2))

        # ---- command-execution panel (the other half of the app) ----
        panel = tk.Frame(main, bg=theme.SURFACE, highlightbackground=theme.BORDER,
                         highlightthickness=1)
        panel.pack(fill="x", padx=20, pady=(8, 6))
        left = tk.Frame(panel, bg=theme.SURFACE)
        left.pack(side="left", fill="x", expand=True, padx=14, pady=10)
        tk.Label(left, text="COMMAND EXECUTION", bg=theme.SURFACE, fg=theme.ACCENT,
                 font=theme.FONT_BOLD).pack(anchor="w")
        tk.Label(left, text=f"Runs the commands in {paths.COMMAND_FILE_PATH.name} "
                            f"(edit it in an external editor — it can't be edited here).",
                 bg=theme.SURFACE, fg=theme.MUTED, font=theme.FONT_SMALL).pack(anchor="w")
        rowf = tk.Frame(left, bg=theme.SURFACE)
        rowf.pack(anchor="w", pady=(6, 0))
        ttk.Button(rowf, text="Open command file…", style="Tool.TButton",
                   command=self.open_command_file).pack(side="left", padx=(0, 6))
        ttk.Button(rowf, text="Undo last EXECUTE", style="Tool.TButton",
                   command=self.undo_last).pack(side="left", padx=6)

        big = tk.Button(panel, text="▶  EXECUTE", bg=theme.ACCENT, fg=theme.ACCENT_FG,
                        activebackground=theme.ACCENT_HOVER, activeforeground=theme.ACCENT_FG,
                        relief="flat", borderwidth=0, font=("Segoe UI Semibold", 14),
                        padx=28, pady=16, cursor="hand2", command=self.execute_commands)
        big.pack(side="right", padx=14, pady=10)
        self._execute_button = big

        # activity log
        ttk.Label(main, text="Activity", style="Muted.TLabel").pack(
            anchor="w", padx=20, pady=(4, 0)
        )
        log_wrap = ttk.Frame(main, style="TFrame")
        log_wrap.pack(fill="x", padx=20, pady=(2, 6))
        self.log_text = tk.Text(log_wrap, height=6, bg=theme.LOG_BG, fg=theme.LOG_FG,
                                borderwidth=0, font=theme.FONT_MONO_SMALL, wrap="word",
                                padx=10, pady=8)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb.set, state="disabled")
        # colour-code log lines by their leading marker (terminal rhythm)
        self.log_text.tag_configure("ok", foreground=theme.SUCCESS)
        self.log_text.tag_configure("warn", foreground=theme.WARN)
        self.log_text.tag_configure("err", foreground=theme.DANGER)
        self.log_text.tag_configure("head", foreground=theme.MUTED)
        lsb.pack(side="right", fill="y")

        self.status = ttk.Label(main, text="", style="Muted.TLabel", anchor="w")
        self.status.pack(fill="x", padx=20, pady=(0, 10))

        self.var_filter.trace_add("write", lambda *_: self.populate_table())

    # ------------------------------------------------------------------
    # section tabs
    # ------------------------------------------------------------------
    def _render_tabs(self) -> None:
        for w in self.tab_bar.winfo_children():
            w.destroy()
        tk.Label(self.tab_bar, text="Sections:", bg=theme.BG, fg=theme.MUTED,
                 font=theme.FONT_SMALL).pack(side="left", padx=(0, 8))
        for name in self.config.names():
            active = name == self.config.active_section
            b = tk.Button(
                self.tab_bar, text=name, relief="flat", borderwidth=0,
                padx=16, pady=6, cursor="hand2",
                bg=theme.ACCENT if active else theme.SURFACE,
                fg="#ffffff" if active else theme.TEXT,
                activebackground=theme.ACCENT_HOVER if active else "#eef0f7",
                activeforeground="#ffffff" if active else theme.TEXT,
                font=theme.FONT_BOLD if active else theme.FONT,
                command=lambda n=name: self.switch_section(n),
            )
            b.pack(side="left", padx=2)
            b.bind("<Double-1>", lambda e, n=name: self.rename_section(n))
            b.bind("<Button-3>", lambda e, n=name: self._tab_menu(e, n))
        tk.Button(self.tab_bar, text="＋", relief="flat", borderwidth=0, padx=12, pady=6,
                  cursor="hand2", bg=theme.SURFACE, fg=theme.ACCENT,
                  activebackground="#eef0f7", font=theme.FONT_BOLD,
                  command=self.add_section).pack(side="left", padx=6)
        tk.Label(self.tab_bar, text="(double-click to rename · right-click for more)",
                 bg=theme.BG, fg=theme.MUTED, font=theme.FONT_SMALL).pack(side="left", padx=10)

    def switch_section(self, name: str) -> None:
        if name == self.config.active_section:
            return
        self._destroy_editor()
        self.config.set_active(name)
        self.config.save()
        self._load_entries()
        self._sync_section_view()
        self.log(f"Switched to section '{name}'.")

    def add_section(self) -> None:
        sec = self.config.add_section()
        self.config.set_active(sec.name)
        self.config.save()
        manifest.write_manifest([], self._active_csv())
        self._load_entries()
        self._sync_section_view()
        self.log(f"Created section '{sec.name}'.")

    def rename_section(self, name: str) -> None:
        new = simpledialog.askstring("Rename section", f"New name for section '{name}':",
                                     initialvalue=name, parent=self.root)
        if not new or new.strip() == name:
            return
        try:
            self.config.rename_section(name, new.strip())
        except ValueError as exc:
            messagebox.showerror("Rename section", str(exc))
            return
        self.config.save()
        self._load_entries()
        self._sync_section_view()
        self.log(f"Renamed section '{name}' → '{new.strip()}'.")

    def _tab_menu(self, event, name: str) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Rename…", command=lambda: self.rename_section(name))
        menu.add_command(label="Delete section", command=lambda: self.delete_section(name))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def delete_section(self, name: str) -> None:
        if len(self.config.sections) <= 1:
            messagebox.showinfo("Delete section", "You can't delete the last section.")
            return
        if not messagebox.askyesno(
            "Delete section",
            f"Delete section '{name}'?\n\nThis only removes the section's saved "
            "directory list — your actual files are untouched.",
        ):
            return
        self.config.remove_section(name)
        self.config.save()
        self._load_entries()
        self._sync_section_view()
        self.log(f"Deleted section '{name}'.")

    # ------------------------------------------------------------------
    # directories
    # ------------------------------------------------------------------
    def _refresh_directory_list(self) -> None:
        sec = self.config.active()
        self.dir_caption.config(text=f"Folders in section '{sec.name}'")
        self.dir_list.delete(0, "end")
        for d in sec.directories:
            self.dir_list.insert("end", d)

    def add_directory(self) -> None:
        chosen = filedialog.askdirectory(title="Add a directory to track")
        if not chosen:
            return
        target = _SectionPickerDialog.ask(self.root, self.config.names(),
                                          self.config.active_section)
        if not target:
            return
        sec = self.config.get_section(target)
        if sec and sec.add_directory(chosen):
            self.config.save()
            if target == self.config.active_section:
                self._refresh_directory_list()
            self.log(f"Added to section '{target}': {chosen}")
        else:
            self.log(f"'{chosen}' is already in section '{target}'.")

    def remove_directory(self) -> None:
        sel = self.dir_list.curselection()
        if not sel:
            return
        path = self.dir_list.get(sel[0])
        self.config.active().remove_directory(path)
        self.config.save()
        self._refresh_directory_list()
        self.log(f"Removed from section '{self.config.active_section}': {path}")

    def _save_options(self) -> None:
        sec = self.config.active()
        sec.recursive = self.var_recursive.get()
        sec.include_hidden = self.var_hidden.get()
        self.config.read_media = self.var_media.get()
        self.config.save()

    # ------------------------------------------------------------------
    # scan / refresh
    # ------------------------------------------------------------------
    def scan(self) -> None:
        self._do_scan(verbose=True)

    def _refresh_current(self) -> None:
        self._do_scan(verbose=False)

    def _do_scan(self, verbose: bool) -> None:
        if self._scanning:
            return  # a scan is already running; ignore the re-entrant request
        self._destroy_editor()
        sec = self.config.active()
        if not sec.directories:
            self.entries = []
            self.id_to_entry = {}
            self.populate_table()
            if verbose:
                messagebox.showinfo("No directories",
                                    f"Section '{sec.name}' has no directories yet.")
            return

        # Snapshot everything the worker needs so it never touches Tk or shared
        # mutable state from the background thread.
        previous = list(self.entries)
        directories = list(sec.directories)
        recursive = sec.recursive
        include_hidden = sec.include_hidden
        read_media = self.config.read_media
        section_name = sec.name

        self._set_scanning(True)
        if read_media:
            self.log(f"Scanning section '{section_name}' (reading media info)…")

        def progress(files_seen: int, media_probed: int) -> None:
            # called from the worker thread -> bounce back onto the UI thread
            self.root.after(0, self._scan_progress, files_seen, media_probed)

        def worker() -> None:
            try:
                fresh = scanner.scan_directories(
                    directories, recursive=recursive, include_hidden=include_hidden,
                    read_media=read_media, previous=previous, progress=progress,
                )
                self.root.after(0, self._finish_scan, fresh, verbose, section_name,
                                directories, read_media)
            except Exception:  # noqa: BLE001 - surface, don't kill the thread silently
                err = traceback.format_exc()
                self.root.after(0, self._scan_failed, err)

        threading.Thread(target=worker, name="scan", daemon=True).start()

    def _set_scanning(self, active: bool) -> None:
        self._scanning = active
        if self._scan_button is not None:
            self._scan_button.configure(
                state="disabled" if active else "normal",
                text="⏳  Scanning…" if active else "⟳  Scan & Refresh",
            )

    def _scan_progress(self, files_seen: int, media_probed: int) -> None:
        if self._scan_button is not None and self._scanning:
            self._scan_button.configure(text=f"⏳  Scanning… ({media_probed})")

    def _scan_failed(self, err: str) -> None:
        self._set_scanning(False)
        self.log("‼ Scan failed:")
        for line in err.strip().splitlines()[-4:]:
            self.log("   " + line)

    def _finish_scan(self, fresh: list[FileEntry], verbose: bool, section_name: str,
                     directories: list[str], read_media: bool) -> None:
        self._set_scanning(False)
        self.entries = fresh
        self.id_to_entry = {e.id: e for e in fresh}
        manifest.write_manifest(fresh, self._active_csv())
        self._sync_custom_columns()
        self._rebuild_columns()
        if verbose:
            missing = [d for d in directories if not Path(d).is_dir()]
            msg = f"Scanned {len(fresh)} files in section '{section_name}'."
            if missing:
                msg += f"  ({len(missing)} directory(ies) not found)"
            self.log(msg)
            if (read_media and not mediainfo.ffprobe_available()
                    and not self._media_note_shown):
                self.log("Note: ffprobe not found — image sizes captured; "
                         "install ffmpeg for video/audio codec + resolution.")
                self._media_note_shown = True

    # ------------------------------------------------------------------
    # table
    # ------------------------------------------------------------------
    def _visible_entries(self) -> list[FileEntry]:
        q = self.var_filter.get().strip().lower()
        items = self.entries
        if q:
            items = [e for e in items
                     if q in e.current_name.lower() or q in e.current_dir.lower()
                     or q in e.ext.lower() or q in e.codec.lower()
                     or q in e.resolution.lower()]
        if self._sort_state:
            field, reverse = self._sort_state
            items = sorted(items, key=lambda e: self._sort_key(e, field), reverse=reverse)
        return items

    @staticmethod
    def _sort_key(e: FileEntry, field: str):
        if field == "size_bytes":
            return e.size_bytes
        if field in _CORE_ATTR_KEYS:
            return str(getattr(e, field, "")).lower()
        return str(e.extra.get(field, "")).lower()

    # ----- column visibility ------------------------------------------
    def _all_specs(self) -> list[tuple]:
        """Static columns plus a dynamic column per custom tag in the data."""
        custom = [(k, k, 110, "center", True)
                  for k in models.custom_tag_keys(self.entries)]
        return list(models.ALL_COLUMNS) + custom

    def _all_keys(self) -> list[str]:
        return [c[0] for c in self._all_specs()]

    def _sync_custom_columns(self) -> None:
        """Make sure any custom tag present in the data is shown as a column."""
        changed = False
        known = set(self._visible_cols)
        for key in models.custom_tag_keys(self.entries):
            if key not in known and key not in self._hidden_custom_cols:
                self._visible_cols.append(key)
                changed = True
        if changed:
            self.config.visible_columns = list(self._visible_cols)
            self.config.save()

    def _visible_specs(self) -> list[tuple]:
        """Column specs to display, in column order."""
        keys = set(self._visible_cols)
        return [c for c in self._all_specs() if c[0] in keys]

    @staticmethod
    def _cell_value(e: FileEntry, key: str) -> str:
        if key == "size_bytes":
            return human_size(e.size_bytes)
        if key == NAME_KEY:
            return e.current_name
        if key in _CORE_ATTR_KEYS:
            return str(getattr(e, key, "")) or "—"
        return e.extra.get(key, "") or "—"

    def populate_table(self) -> None:
        if not hasattr(self, "tree"):
            return
        self._destroy_editor()
        self.tree.delete(*self.tree.get_children())
        keys = [c[0] for c in self._visible_specs()]
        for i, e in enumerate(self._visible_entries()):
            values = tuple(self._cell_value(e, k) for k in keys)
            tags = ["stripe"] if i % 2 else []
            self.tree.insert("", "end", iid=e.id, values=values, tags=tags)
        self._update_summary()

    def sort_by(self, field: str) -> None:
        reverse = (self._sort_state[1] is False
                   if (self._sort_state and self._sort_state[0] == field) else False)
        self._sort_state = (field, reverse)
        self.populate_table()

    def _update_summary(self) -> None:
        shown = len(self.tree.get_children())
        self.summary.config(
            text=f"Section '{self.config.active_section}' · {len(self.entries)} files · "
                 f"{shown} shown"
        )
        self.status.config(text=f"Manifest: {self._active_csv()}")

    # ----- right-click: column chooser on headers, actions on rows ----
    def _on_right_click(self, event) -> None:
        region = self.tree.identify_region(event.x, event.y)
        if region in ("heading", "separator"):
            self._column_menu(event)
        else:
            self._row_menu(event)

    def _column_menu(self, event) -> None:
        """Checkable list of every column (incl. custom tags); toggles display."""
        menu = tk.Menu(self.root, tearoff=0)
        self._col_menu_vars = []  # keep BooleanVars alive while the menu is open
        for key, label, *_ in self._all_specs():
            var = tk.BooleanVar(value=key in self._visible_cols)
            self._col_menu_vars.append(var)
            menu.add_checkbutton(
                label=label, variable=var,
                state="disabled" if key == NAME_KEY else "normal",
                command=lambda k=key: self._toggle_column(k),
            )
        menu.add_separator()
        menu.add_command(label="Show all", command=lambda: self._set_columns(
            self._all_keys()))
        menu.add_command(label="Reset to defaults", command=lambda: self._set_columns(
            models.default_visible_keys() + models.custom_tag_keys(self.entries)))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _toggle_column(self, key: str) -> None:
        if key == NAME_KEY:
            return  # Name is the rename anchor and stays put
        cols = set(self._visible_cols)
        cols.discard(key) if key in cols else cols.add(key)
        self._set_columns(cols)

    def _set_columns(self, keys) -> None:
        order = {k: i for i, k in enumerate(self._all_keys())}
        cols = sorted((k for k in set(keys) if k in order), key=lambda k: order[k])
        if NAME_KEY not in cols:
            cols.insert(0, NAME_KEY)
        self._visible_cols = cols
        # remember custom tags the user explicitly hid, so they aren't re-shown
        custom = set(models.custom_tag_keys(self.entries))
        self._hidden_custom_cols = {k for k in custom if k not in cols}
        self.config.visible_columns = list(cols)
        self.config.save()
        self._rebuild_columns()

    def _rebuild_columns(self) -> None:
        """Reconfigure the Treeview's columns after a visibility change."""
        self._destroy_editor()
        specs = self._visible_specs()
        self.tree.configure(columns=[c[0] for c in specs])
        for key, heading, width, anchor, _ in specs:
            self.tree.heading(key, text=heading, command=lambda f=key: self.sort_by(f))
            self.tree.column(key, width=width, minwidth=48, anchor=anchor, stretch=False)
        if self._sort_state and self._sort_state[0] not in self._visible_cols:
            self._sort_state = None
        self.populate_table()

    # ------------------------------------------------------------------
    # live rename (immediate)
    # ------------------------------------------------------------------
    def _on_double_click(self, event) -> None:
        self._destroy_editor()
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        col_id = self.tree.identify_column(event.x)
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            return
        specs = self._visible_specs()
        idx = int(col_id[1:]) - 1
        if idx < 0 or idx >= len(specs):
            return
        if specs[idx][0] != NAME_KEY:  # only the Name column is editable
            return
        self._edit_name(row_id, col_id)

    def rename_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Rename", "Select a file first.")
            return
        if len(sel) > 1:
            messagebox.showinfo("Rename", "Rename one file at a time (select a single row).")
            return
        self.tree.see(sel[0])
        self._edit_name(sel[0], "#1")

    def _edit_name(self, row_id, col_id) -> None:
        entry = self.id_to_entry.get(row_id)
        if not entry:
            return
        box = self.tree.bbox(row_id, col_id)
        if not box:
            return
        x, y, w, h = box
        var = tk.StringVar(value=entry.current_name)
        ent = ttk.Entry(self.tree, textvariable=var)
        ent.place(x=x, y=y, width=w, height=h)
        ent.focus_set()
        ent.select_range(0, "end")
        self._editor = ent

        def commit(_=None):
            new_name = var.get().strip()
            self._destroy_editor()
            if not new_name or new_name == entry.current_name:
                return
            ok, msg = executor.live_rename(entry.current_path, new_name)
            if ok:
                self.log(f"✓ {entry.current_name} → {new_name}")
                self._refresh_current()
            else:
                messagebox.showerror("Rename", msg)

        ent.bind("<Return>", commit)
        ent.bind("<FocusOut>", commit)
        ent.bind("<Escape>", lambda _e: self._destroy_editor())

    def _destroy_editor(self) -> None:
        if self._editor is not None:
            try:
                self._editor.destroy()
            except tk.TclError:
                pass
            self._editor = None

    # ------------------------------------------------------------------
    # live delete (immediate, to the Windows Recycle Bin)
    # ------------------------------------------------------------------
    def _selected_entries(self) -> list[FileEntry]:
        return [self.id_to_entry[i] for i in self.tree.selection() if i in self.id_to_entry]

    def delete_selected(self) -> None:
        sel = self._selected_entries()
        if not sel:
            messagebox.showinfo("Delete", "Select one or more files first.")
            return
        names = "\n".join(f"  • {e.current_name}" for e in sel[:12])
        more = f"\n  …and {len(sel) - 12} more" if len(sel) > 12 else ""
        if not messagebox.askyesno(
            "Move to Recycle Bin",
            f"Move {len(sel)} file(s) to the Recycle Bin?\n\n{names}{more}",
            icon="warning",
        ):
            return
        deleted, errors = 0, []
        for e in sel:
            ok, msg = executor.live_delete(e.current_path)
            if ok:
                deleted += 1
            else:
                errors.append(f"{e.current_name}: {msg}")
        self.log(f"🗑 Moved {deleted} file(s) to the Recycle Bin.")
        for er in errors:
            self.log(f"  ✗ {er}")
        self._refresh_current()

    def _row_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Rename…", command=self.rename_selected)
        menu.add_command(label="Delete (Recycle Bin)", command=self.delete_selected)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------
    # command execution (the EXECUTE button)
    # ------------------------------------------------------------------
    def open_command_file(self) -> None:
        script_runner.ensure_command_file(paths.COMMAND_FILE_PATH)
        self.log(f"Command file: {paths.COMMAND_FILE_PATH}")
        self._open_path(paths.COMMAND_FILE_PATH)

    def reset_command_file(self) -> None:
        if not messagebox.askyesno(
            "Reset command file",
            "Overwrite the command file with the blank documented template?\n\n"
            "This discards its current contents.",
        ):
            return
        paths.COMMAND_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        paths.COMMAND_FILE_PATH.write_text(script_runner.COMMAND_TEMPLATE, encoding="utf-8")
        self.log("Command file reset to template.")

    def execute_commands(self) -> None:
        if self._executing:
            return  # a run is already in progress
        script_runner.ensure_command_file(paths.COMMAND_FILE_PATH)
        try:
            text = paths.COMMAND_FILE_PATH.read_text(encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("EXECUTE", f"Could not read command file:\n{exc}")
            return

        working, dir_ops, parse_errors, problems = script_runner.build_actions_from_script(
            text, self.entries
        )
        result = executor.plan(working, paths.TRASH_DIR, dir_ops=dir_ops)

        self.log(f"── EXECUTE · section '{self.config.active_section}' ──")
        self._log_capped([f"  ✗ {e}" for e in parse_errors])
        self._log_capped([f"  ✗ {p}" for p in problems])
        # Summarize the planned actions instead of logging one line each — a full
        # per-action dump on the UI thread froze the app on big runs.
        if result.actions:
            self.log(f"  ✓ {len(result.actions)} action(s) planned.")
            if len(result.actions) <= 40:
                self._log_capped(["    " + a.description for a in result.actions])
        self._log_capped([f"  ⚠ {p.name}: {p.message}" for p in result.warnings])
        self._log_capped([f"  ✗ {p.name}: {p.message}" for p in result.fatal_problems])

        if not result.actions:
            messagebox.showinfo(
                "EXECUTE",
                "No runnable commands were produced.\n\n"
                "Check the activity log for errors, and make sure the command file "
                "targets files in the active section.",
            )
            return
        if result.fatal_problems:
            messagebox.showerror(
                "EXECUTE",
                f"{len(result.fatal_problems)} blocking issue(s). Fix the command "
                "file and try again. See the activity log.",
            )
            return
        skipped = len(parse_errors) + len(problems)
        warn = f"\n\n⚠ {skipped} line(s) had problems and were skipped." if skipped else ""
        if not messagebox.askyesno(
            "EXECUTE",
            f"Run {len(result.actions)} command(s) on section "
            f"'{self.config.active_section}'?{warn}\n\n"
            "TAG writes update the manifest instantly. DELETE moves files to the "
            "trash; use 'Undo last EXECUTE' to reverse the run.",
        ):
            return

        # TAG is manifest-only and instant — apply it right here. File ops
        # (rename/move/delete) can be slow, so they go to a worker thread.
        tag_actions = [a for a in result.actions if a.kind == ACTION_TAG]
        file_actions = [a for a in result.actions if a.kind != ACTION_TAG]

        if tag_actions:
            self._apply_tag_actions(tag_actions)
        if not file_actions:
            return

        section = self.config.active_section
        self._set_executing(True)
        self.log(f"Running {len(file_actions)} file command(s)…")

        def progress(done: int, total: int, desc: str, status: str) -> None:
            # Throttle UI bounces: always surface errors, but only forward a
            # periodic progress tick. One 'after' per action flooded the Tk event
            # loop and froze the window on big runs.
            if status == "error":
                self.root.after(0, self._execute_progress, done, total, desc, "error")
            elif status == "start" and (done == 1 or done == total or done % 25 == 0):
                self.root.after(0, self._execute_progress, done, total, desc, "start")

        def worker() -> None:
            try:
                results = executor.execute(
                    file_actions, paths.TRASH_DIR, paths.UNDO_LOG_PATH,
                    section=section, progress=progress,
                )
                self.root.after(0, self._finish_execute, results, file_actions)
            except Exception:  # noqa: BLE001
                err = traceback.format_exc()
                self.root.after(0, self._execute_failed, err)

        threading.Thread(target=worker, name="execute", daemon=True).start()

    def _apply_tag_actions(self, tag_actions) -> None:
        """Apply manifest-only tag writes instantly and journal them for undo."""
        results, journal_ops = tags.apply_tag_actions(self.id_to_entry, tag_actions)
        manifest.write_manifest(self.entries, self._active_csv())
        if journal_ops:
            csv_path = str(self._active_csv())
            ops = [
                {"kind": "TAG_SET", "manifest": csv_path,
                 "id": o["id"], "key": o["key"], "old": o["old"]}
                for o in journal_ops
            ]
            undo.append_batch(
                paths.UNDO_LOG_PATH, datetime.now().strftime("%Y%m%d-%H%M%S"),
                ops, section=self.config.active_section,
            )
        ok = sum(1 for v in results.values() if v.startswith("ok"))
        errs = [f"{k}: {v}" for k, v in results.items() if not v.startswith("ok")]
        self.log(f"── Tagged {ok} file(s) in the manifest ──")
        for e in errs:
            self.log(f"  ✗ {e}")
        # surface any newly-created custom-tag column, then refresh the table
        self._sync_custom_columns()
        self._rebuild_columns()

    def _log_capped(self, lines, cap: int = 50) -> None:
        """Log up to ``cap`` lines, then a '…and N more' summary line.

        Bounds how much a single EXECUTE can write to the activity log so a huge
        command file can't stall the UI thread with thousands of inserts.
        """
        lines = list(lines)
        for line in lines[:cap]:
            self.log(line)
        if len(lines) > cap:
            self.log(f"  …and {len(lines) - cap} more")

    def _execute_progress(self, done: int, total: int, desc: str, status: str) -> None:
        if status == "error":
            self.log(f"  ✗ ({done}/{total}) {desc}")
        elif self._execute_button is not None and self._executing:
            # Progress is reflected on the button only; per-action log lines are
            # intentionally omitted so a large run doesn't flood the activity log.
            self._execute_button.configure(text=f"⏳  {done}/{total}…")

    def _set_executing(self, active: bool) -> None:
        self._executing = active
        if self._execute_button is not None:
            self._execute_button.configure(
                state="disabled" if active else "normal",
                text="⏳  Working…" if active else "▶  EXECUTE",
            )

    def _execute_failed(self, err: str) -> None:
        self._set_executing(False)
        self.log("‼ EXECUTE failed:")
        for line in err.strip().splitlines()[-4:]:
            self.log("   " + line)

    def _finish_execute(self, results: dict[str, str], actions=None) -> None:
        self._set_executing(False)
        ok = sum(1 for v in results.values() if v.startswith("ok"))
        errs = [f"{k}: {v}" for k, v in results.items() if not v.startswith("ok")]
        self.log(f"── Executed: {ok} succeeded, {len(errs)} failed ──")
        for e in errs:
            self.log(f"  ✗ {e}")
        if actions:
            self._migrate_tags_after_file_ops(actions, results)
        self._refresh_current()

    def _migrate_tags_after_file_ops(self, actions, results: dict[str, str]) -> None:
        """Move manifest-only custom tags onto a file's new id after an app
        rename/move, so tags set in an earlier pass survive the rename."""
        moved = False
        for a in actions:
            if a.kind not in (models.ACTION_RENAME, models.ACTION_MOVE):
                continue
            if not results.get(a.entry_id, "").startswith("ok") or a.dst is None:
                continue
            entry = self.id_to_entry.get(a.entry_id)
            if entry is None:
                continue
            if not any(models.is_custom_tag(k) for k in entry.extra):
                continue  # nothing to carry
            dst = Path(a.dst)
            try:
                new_id = scanner._stable_id(str(dst.resolve()))
            except OSError:
                new_id = scanner._stable_id(str(dst))
            entry.id = new_id
            entry.current_dir = str(dst.parent)
            entry.current_name = dst.name
            moved = True
        if moved:
            self.id_to_entry = {e.id: e for e in self.entries}
            manifest.write_manifest(self.entries, self._active_csv())

    def undo_last(self) -> None:
        batch = undo.last_batch(paths.UNDO_LOG_PATH)
        if not batch:
            messagebox.showinfo("Undo", "Nothing to undo. (Live renames are not journaled; restore live deletes from the Recycle Bin.)")
            return
        if not messagebox.askyesno(
            "Undo", f"Reverse the last EXECUTE of {len(batch['operations'])} operation(s)?"
        ):
            return
        count, errors = undo.undo_last(paths.UNDO_LOG_PATH)
        self.log(f"── Undo: restored {count} item(s) ──")
        for e in errors:
            self.log(f"  ✗ {e}")
        # reload from the manifest first (tag undos revert it) so the cached
        # re-scan carries forward the restored values, then refresh from disk.
        self._load_entries()
        self._refresh_current()

    # ------------------------------------------------------------------
    def open_trash(self) -> None:
        paths.ensure_data_dirs()
        self._open_path(paths.TRASH_DIR)

    def _open_path(self, path) -> None:
        target = str(path)
        try:
            if sys.platform.startswith("win"):
                os.startfile(target)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", target])
            else:
                subprocess.run(["xdg-open", target])
        except Exception as exc:  # noqa: BLE001
            messagebox.showinfo("Open", f"{target}\n\n({exc})")

    def log(self, message: str) -> None:
        stripped = message.lstrip()
        if stripped.startswith(("✓", "✔")):
            tag = "ok"
        elif stripped.startswith("⚠"):
            tag = "warn"
        elif stripped.startswith(("✗", "‼", "✘")):
            tag = "err"
        elif stripped.startswith("──"):
            tag = "head"
        else:
            tag = None
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n", (tag,) if tag else ())
        # Keep the log bounded: an unbounded Text widget grew without limit on a
        # large EXECUTE run, which froze the UI and eventually crashed the app.
        max_lines = 800
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > max_lines:
            self.log_text.delete("1.0", f"{line_count - max_lines}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


class _SectionPickerDialog:
    """Modal asking which section a new directory should go into (radio buttons)."""

    def __init__(self, parent, names: list[str], default: str) -> None:
        self.result: str | None = None
        self.top = tk.Toplevel(parent)
        self.top.title("Add to section")
        self.top.configure(bg=theme.BG)
        self.top.transient(parent)
        self.top.resizable(False, False)

        ttk.Label(self.top, text="Add this directory to which section?").pack(
            padx=20, pady=(18, 10)
        )
        self.var = tk.StringVar(
            value=default if default in names else (names[0] if names else "")
        )
        radios = ttk.Frame(self.top, style="TFrame")
        radios.pack(padx=20, pady=(0, 6), anchor="w")
        for n in names:
            ttk.Radiobutton(radios, text=f"Section {n}", value=n, variable=self.var,
                            style="Dialog.TRadiobutton").pack(anchor="w", pady=2)

        btns = ttk.Frame(self.top, style="TFrame")
        btns.pack(pady=16)
        ttk.Button(btns, text="Add", style="Accent.TButton", command=self._ok).pack(
            side="left", padx=6
        )
        ttk.Button(btns, text="Cancel", style="Tool.TButton", command=self._cancel).pack(
            side="left", padx=6
        )

        self.top.protocol("WM_DELETE_WINDOW", self._cancel)
        self.top.bind("<Escape>", lambda _e: self._cancel())
        self.top.bind("<Return>", lambda _e: self._ok())
        _make_modal(self.top, parent)

    def _ok(self) -> None:
        self.result = self.var.get() or None
        self.top.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.top.destroy()

    @classmethod
    def ask(cls, parent, names: list[str], default: str) -> str | None:
        dlg = cls(parent, names, default)
        parent.wait_window(dlg.top)
        return dlg.result
