"""The Backups window (File > Backups…).

Lists each backup with where it copies from, where it saves to, when it last
finished and what it is doing now.  Add a backup from a normal folder or from
a device such as a phone or recorder (MTP devices have no drive letter, so a
small device browser walks "This PC" through Windows itself).
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from app import backup

from . import theme

_open: "BackupsWindow | None" = None


def open_backups(root: tk.Misc, service: backup.BackupService) -> None:
    global _open
    if _open is not None and _open.top.winfo_exists():
        _open.top.deiconify()
        _open.top.lift()
        return
    _open = BackupsWindow(root, service)


def _when(iso: str) -> str:
    if not iso:
        return "Never"
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if d.date() == datetime.now().date():
        return d.strftime("Today %H:%M")
    return d.strftime("%d %b %Y %H:%M")


def _every_text(minutes: int) -> str:
    for m, label in backup.EVERY_CHOICES:
        if m == minutes:
            return label
    return f"Every {minutes} minutes"


class BackupsWindow:
    def __init__(self, root: tk.Misc, service: backup.BackupService) -> None:
        self.service = service
        self.store = service.store
        self.top = top = tk.Toplevel(root)
        top.title("Backups — Manifest Studio")
        top.geometry("1040x440")
        top.minsize(760, 320)
        top.configure(background=theme.BG)

        head = ttk.Frame(top, padding=(16, 12, 16, 4))
        head.pack(fill="x")
        ttk.Label(head, text="Backups", font=theme.FONT_TITLE).pack(side="left")
        ttk.Label(head, text="Copies new and changed files into a local folder. Nothing is ever deleted.",
                  style="Muted.TLabel").pack(side="left", padx=14)

        # the bottom rows go in first so they always stay visible
        opts = ttk.Frame(top, padding=(16, 0, 16, 14))
        opts.pack(fill="x", side="bottom")
        btns = ttk.Frame(top, padding=(16, 8, 16, 8))
        btns.pack(fill="x", side="bottom")
        wrap = ttk.Frame(top, padding=(16, 6))
        wrap.pack(fill="both", expand=True)
        cols = ("source", "dest", "every", "last", "status")
        self.tree = ttk.Treeview(wrap, columns=cols, style="Manifest.Treeview", selectmode="browse")
        for c, text, w in (("#0", "Name", 120), ("source", "Copies from", 230), ("dest", "Saves to", 230),
                           ("every", "How often", 110), ("last", "Last finished", 120),
                           ("status", "Now", 260)):
            self.tree.heading(c, text=text, anchor="w")
            self.tree.column(c, width=w, stretch=c in ("source", "dest", "status"))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.open_dest())

        ttk.Button(btns, text="Add a backup…", style="Accent.TButton", command=self.add).pack(side="left")
        ttk.Button(btns, text="Back up now", command=self.run_now).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="Open backup folder", command=self.open_dest).pack(side="left", padx=(8, 0))
        self.pause_btn = ttk.Button(btns, text="Pause", command=self.toggle_pause)
        self.pause_btn.pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="Remove…", command=self.remove).pack(side="left", padx=(8, 0))
        self.startup_var = tk.BooleanVar(value=backup.starts_with_windows())
        cb = ttk.Checkbutton(opts, text="Start Manifest Studio in the tray when Windows starts "
                             "(so backups keep running)",
                             variable=self.startup_var, command=self._toggle_startup)
        cb.pack(side="left")
        if backup.startup_command() is None:
            cb.state(["disabled"])

        self.refresh()
        self._tick()

    # ------------------------------------------------------------------
    def selected(self) -> backup.BackupJob | None:
        sel = self.tree.selection()
        if not sel:
            return None
        for j in self.store.load():
            if j.id == sel[0]:
                return j
        return None

    def refresh(self) -> None:
        keep = self.tree.selection()
        jobs = self.store.load()
        ids = {j.id for j in jobs}
        for iid in self.tree.get_children():
            if iid not in ids:
                self.tree.delete(iid)
        for j in jobs:
            now = self.service.status.get(j.id) or j.last_result or "Waiting"
            if not j.enabled:
                now = "Paused"
            vals = (j.source, j.dest, _every_text(j.every_minutes), _when(j.last_ok), now)
            if self.tree.exists(j.id):
                self.tree.item(j.id, text=j.name, values=vals)
            else:
                self.tree.insert("", "end", iid=j.id, text=j.name, values=vals)
        if keep and self.tree.exists(keep[0]):
            self.tree.selection_set(keep)
        elif jobs and not self.tree.selection():
            self.tree.selection_set(jobs[0].id)
        j = self.selected()
        self.pause_btn.configure(text="Resume" if j and not j.enabled else "Pause")

    def _tick(self) -> None:
        if not self.top.winfo_exists():
            return
        try:
            self.refresh()
        except tk.TclError:
            return
        self.top.after(1500, self._tick)

    # ------------------------------------------------------------------
    def add(self) -> None:
        AddBackupDialog(self.top, self._added)

    def _added(self, job: backup.BackupJob, start_with_windows: bool) -> None:
        self.store.add(job)
        if start_with_windows and backup.set_start_with_windows(True):
            self.startup_var.set(True)
        self.service.run_now(job.id)
        self.refresh()
        self.tree.selection_set(job.id)

    def run_now(self) -> None:
        j = self.selected()
        if j:
            self.service.status[j.id] = "Starting…"
            self.service.run_now(j.id)
            self.refresh()

    def open_dest(self) -> None:
        j = self.selected()
        if not j:
            return
        os.makedirs(j.dest, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(j.dest)  # noqa: S606 - opens Explorer on the folder
        else:
            subprocess.Popen(["xdg-open", j.dest])

    def toggle_pause(self) -> None:
        j = self.selected()
        if j:
            self.store.update(j.id, enabled=not j.enabled)
            if not j.enabled:  # resuming: look right away
                self.service.poke(0)
            self.refresh()

    def remove(self) -> None:
        j = self.selected()
        if not j:
            return
        if messagebox.askyesno("Remove backup",
                               f"Stop backing up “{j.name}”?\n\nFiles already saved in\n{j.dest}\n"
                               "stay where they are.", parent=self.top):
            self.store.remove(j.id)
            self.refresh()

    def _toggle_startup(self) -> None:
        if not backup.set_start_with_windows(self.startup_var.get()):
            self.startup_var.set(backup.starts_with_windows())


class AddBackupDialog:
    def __init__(self, parent: tk.Misc, on_ok) -> None:
        self.on_ok = on_ok
        self.top = top = tk.Toplevel(parent)
        top.title("Add a backup")
        top.configure(background=theme.BG)
        top.transient(parent)
        top.resizable(True, False)
        f = ttk.Frame(top, padding=16)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        self.source = tk.StringVar()
        self.name = tk.StringVar()
        self.dest = tk.StringVar()
        self._dest_auto = True
        self._name_auto = True

        ttk.Label(f, text="Back up this:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(f, textvariable=self.source, width=60).grid(row=0, column=1, sticky="we", padx=8)
        b = ttk.Frame(f)
        b.grid(row=1, column=1, sticky="w", padx=8, pady=(0, 8))
        ttk.Button(b, text="Pick a device (recorder, phone)…", command=self.pick_device).pack(side="left")
        ttk.Button(b, text="Pick a folder…", command=self.pick_folder).pack(side="left", padx=(8, 0))

        ttk.Label(f, text="Name:").grid(row=2, column=0, sticky="w", pady=4)
        ne = ttk.Entry(f, textvariable=self.name)
        ne.grid(row=2, column=1, sticky="we", padx=8)
        ne.bind("<Key>", lambda e: setattr(self, "_name_auto", False))

        ttk.Label(f, text="Save copies in:").grid(row=3, column=0, sticky="w", pady=4)
        de = ttk.Entry(f, textvariable=self.dest)
        de.grid(row=3, column=1, sticky="we", padx=8)
        de.bind("<Key>", lambda e: setattr(self, "_dest_auto", False))
        ttk.Button(f, text="Change…", command=self.pick_dest).grid(row=3, column=2)

        ttk.Label(f, text="How often:").grid(row=4, column=0, sticky="w", pady=4)
        self.every = tk.StringVar(value=_every_text(60))
        ttk.Combobox(f, textvariable=self.every, state="readonly",
                     values=[label for _m, label in backup.EVERY_CHOICES], width=20
                     ).grid(row=4, column=1, sticky="w", padx=8)
        ttk.Label(f, text="It also backs up as soon as the device is plugged in.",
                  style="Muted.TLabel").grid(row=5, column=1, sticky="w", padx=8)

        self.startup = tk.BooleanVar(value=backup.startup_command() is not None)
        cb = ttk.Checkbutton(f, text="Start Manifest Studio in the tray when Windows starts, so backups keep running",
                             variable=self.startup)
        cb.grid(row=6, column=0, columnspan=3, sticky="w", pady=(10, 0))
        if backup.startup_command() is None:
            cb.state(["disabled"])

        row = ttk.Frame(f)
        row.grid(row=7, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(row, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(row, text="Start backing up", style="Accent.TButton", command=self.ok).pack(side="right", padx=8)

        self.source.trace_add("write", lambda *_: self._source_changed())
        top.grab_set()

    def _source_changed(self) -> None:
        src = self.source.get().strip()
        if self._name_auto:
            self.name.set(backup.name_from_source(src) if src else "")
        if self._dest_auto:
            self.dest.set(backup.default_dest(self.name.get() or "Backup") if src else "")

    def pick_folder(self) -> None:
        d = filedialog.askdirectory(parent=self.top, title="Folder to back up")
        if d:
            self.source.set(os.path.normpath(d))

    def pick_device(self) -> None:
        DevicePicker(self.top, lambda path: self.source.set(path))

    def pick_dest(self) -> None:
        d = filedialog.askdirectory(parent=self.top, title="Where to save the copies")
        if d:
            self._dest_auto = False
            self.dest.set(os.path.normpath(d))

    def ok(self) -> None:
        src, dest, name = self.source.get().strip(), self.dest.get().strip(), self.name.get().strip()
        if not src:
            messagebox.showinfo("Add a backup", "Pick what to back up first.", parent=self.top)
            return
        if not dest:
            dest = backup.default_dest(name or "Backup")
        if backup.is_shell_path(dest):
            messagebox.showinfo("Add a backup", "Copies must go into a normal folder on this PC "
                                "(one with a drive letter, like C:\\).", parent=self.top)
            return
        minutes = next((m for m, label in backup.EVERY_CHOICES if label == self.every.get()), 60)
        job = backup.BackupJob(name=name or backup.name_from_source(src), source=src, dest=dest,
                               every_minutes=minutes)
        start = self.startup.get()
        self.top.destroy()
        self.on_ok(job, start)


class DevicePicker:
    """Browse "This PC" the way Explorer shows it, including MTP devices."""

    def __init__(self, parent: tk.Misc, on_pick) -> None:
        self.on_pick = on_pick
        self.top = top = tk.Toplevel(parent)
        top.title("Pick a device or folder")
        top.geometry("520x440")
        top.configure(background=theme.BG)
        top.transient(parent)
        ttk.Label(top, text="Open the device and pick the folder to back up "
                            "(for a TP-7: TP-7 MTP Device › TP-7 MTP Device).",
                  style="Muted.TLabel", wraplength=480, padding=(12, 10, 12, 4)).pack(fill="x")
        self.tree = ttk.Treeview(top, show="tree", style="Manifest.Treeview", selectmode="browse")
        self.tree.pack(fill="both", expand=True, padx=12)
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<Double-1>", lambda e: None)
        row = ttk.Frame(top, padding=12)
        row.pack(fill="x")
        self.msg = ttk.Label(row, text="", style="Muted.TLabel")
        self.msg.pack(side="left")
        ttk.Button(row, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(row, text="Back up this", style="Accent.TButton", command=self.ok).pack(side="right", padx=8)
        self.paths: dict[str, str] = {}   # tree iid -> shell path (or real path)
        self.loaded: set[str] = set()
        self.results: queue.Queue = queue.Queue()
        root_iid = self.tree.insert("", "end", text="This PC", open=True)
        self.paths[root_iid] = "This PC"
        self._load(root_iid)
        self._poll()

    def _load(self, iid: str) -> None:
        if iid in self.loaded:
            return
        self.loaded.add(iid)
        self.msg.configure(text="Looking…")
        path = self.paths[iid]

        def work() -> None:
            try:
                kids = backup.shell_children(path)
                self.results.put((iid, kids, None))
            except Exception as exc:  # noqa: BLE001
                self.results.put((iid, [], exc))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self) -> None:
        if not self.top.winfo_exists():
            return
        try:
            while True:
                iid, kids, err = self.results.get_nowait()
                for c in self.tree.get_children(iid):
                    if self.tree.item(c, "text") == "…":
                        self.tree.delete(c)
                if err is not None:
                    self.msg.configure(text="Couldn't open it (unplugged?)" if isinstance(
                        err, backup.SourceMissing) else str(err)[:80])
                    self.loaded.discard(iid)
                    continue
                for k in kids:
                    name = str(k.get("name", ""))
                    real = str(k.get("path") or "")
                    # a folder with a real path (C:\..., D:\...) is saved as that path
                    use_real = real and not backup.is_shell_path(real)
                    child = self.tree.insert(iid, "end", text=name)
                    self.paths[child] = real if use_real else f"{self.paths[iid]}\\{name}"
                    self.tree.insert(child, "end", text="…")
                self.msg.configure(text="")
        except queue.Empty:
            pass
        self.top.after(150, self._poll)

    def _on_open(self, _e=None) -> None:
        iid = self.tree.focus()
        if iid:
            self._load(iid)

    def ok(self) -> None:
        sel = self.tree.selection()
        if not sel or self.paths.get(sel[0]) == "This PC":
            self.msg.configure(text="Pick a folder first.")
            return
        path = self.paths[sel[0]]
        self.top.destroy()
        self.on_pick(path)
