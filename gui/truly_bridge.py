"""Joins the Truly listener (a background thread) to the window.

Commands from Truly run on the listener's thread against the project files on
disk; afterwards the window is told to reload, on Tk's own thread, so changes
show up live when Ian has the app open.

The app lives in the Windows tray: closing the window hides it there and the
app keeps running; the tray icon opens it again, and its menu's Quit (or
File > Exit) really closes the app.

Background mode (``--truly-background``): only the tray icon shows, no window.
If Ian opens the window, it becomes his session and Truly's "please close" is
politely refused.
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk

from app import backup, paths, tray, truly

CHECK_FIRST_S = 60
CHECK_EVERY_S = 15 * 60


class TrulyBridge:
    def __init__(self, root: tk.Tk, app, background: bool = False,
                 truly_started: bool | None = None) -> None:
        self.root, self.app = root, app
        self.background = background
        if truly_started is None:
            truly_started = background
        # True once Ian has the window open, or when Windows started us for
        # backups: then Truly's "please close" is refused.
        self.ians = not truly_started
        self.jobs: queue.Queue[str] = queue.Queue()
        self.listener: truly.Listener | None = None
        self.status = ""
        try:
            self.listener = truly.Listener(on_changed=lambda: self.jobs.put("reload"),
                                           on_quit=self._quit_asked, on_show=self._show_asked).start()
            self.status = f"listening on {truly.HOST}:{truly.PORT}"
        except OSError as exc:  # port taken by something else: the app still works
            self.status = f"Truly link off: {exc}"
        try:
            app.store.empty_bin()
        except OSError:
            pass
        self.backups: backup.BackupService = getattr(app, "backups", None) or backup.BackupService()
        self.tray = tray.TrayIcon("Manifest Studio", paths.ASSETS_DIR / "icon.ico",
                                  on_open=lambda: self._show_asked(), on_quit=lambda: self.jobs.put("quit"),
                                  on_device_change=self.backups.poke,
                                  extra_items=[("Back up now", lambda: self.backups.run_now())])
        self.in_tray = self.tray.start()
        self.backups.on_done = self._backup_done
        self.backups.start()
        if self.in_tray:
            root.protocol("WM_DELETE_WINDOW", root.withdraw)  # X hides to the tray
        if background:
            if not self.in_tray:
                root.after(0, root.iconify)  # no tray: at least keep it off the screen
            root.bind("<Map>", self._on_map, add="+")
        root.after(200, self._poll)
        if truly.connection_file() is not None:
            root.after(CHECK_FIRST_S * 1000, self._check_missing)
        root.bind("<Destroy>", self._on_destroy, add="+")

    # ----- called on the listener thread ---------------------------------
    def _quit_asked(self) -> tuple[bool, str]:
        if self.ians:
            return False, "Ian has Manifest Studio open, so it stays open."
        self.jobs.put("quit")
        return True, "Manifest Studio is closing."

    def _show_asked(self) -> tuple[bool, str]:
        self.ians = True  # at once, so a quit arriving before the window shows is refused
        self.jobs.put("show")
        return True, "Showing the window."

    def _backup_done(self, job, result) -> None:  # backup thread
        if self.in_tray and (result.copied or result.failed):
            self.tray.notify(f"Backup: {job.name}", result.words())

    # ----- Tk thread ------------------------------------------------------
    def _on_map(self, event) -> None:
        if event.widget is self.root and self.root.state() == "normal":
            self.ians = True

    def _poll(self) -> None:
        reload_needed = False
        try:
            while True:
                job = self.jobs.get_nowait()
                if job == "reload":
                    reload_needed = True
                elif job == "show":
                    self.ians = True
                    self.root.deiconify()
                    self.root.lift()
                    self.root.focus_force()
                elif job == "quit":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        if reload_needed:
            try:
                self.app.reload()
            except tk.TclError:
                pass
        self.root.after(200, self._poll)

    def _check_missing(self) -> None:
        threading.Thread(target=self._check_worker, name="TrulyMissingCheck", daemon=True).start()
        self.root.after(CHECK_EVERY_S * 1000, self._check_missing)

    @staticmethod
    def _check_worker() -> None:
        try:
            truly.check_for_missing()
        except Exception:  # noqa: BLE001 - a check must never take the app down
            pass

    def _on_destroy(self, event) -> None:
        if event.widget is not self.root:
            return
        self.backups.stop()
        if self.in_tray:
            self.in_tray = False
            self.tray.stop()
        if self.listener:
            listener, self.listener = self.listener, None
            threading.Thread(target=listener.stop, daemon=True).start()
