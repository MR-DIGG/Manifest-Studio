"""Entry point — launch Manifest Studio.

Run with:  python main.py
           python main.py --truly-background   (how Truly starts it: minimised,
                                                 no window on screen)
           python main.py --background         (same; used when it starts
                                                 with Windows for backups)

Only one copy runs at a time: a second launch asks the running copy to show
its window and then quits, so two copies never write the same project files.

Any failure that happens *before* the window is up (a bad import, a missing
Tkinter, or an error while the window is being built) is captured to
``data/error.log`` here, because the GUI's own error logger only exists once the
window is running.
"""
from __future__ import annotations

import sys
import traceback
from datetime import datetime
from pathlib import Path

# allow running from anywhere
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _app_dir() -> Path:
    """Folder that holds data/: next to the exe when built, else the project."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _log_startup_crash(exc: BaseException) -> Path:
    """Append a launch-time traceback to data/error.log; return its path."""
    log_path = _app_dir() / "data" / "error.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== startup failure {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
            fh.write(
                "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            )
            fh.write("\n")
    except OSError:
        pass
    return log_path


def main() -> None:
    # imported here (not at module top) so import-time failures are caught too
    import tkinter as tk

    from app import paths, truly

    # --background: started with Windows (tray only, backups keep running)
    background = bool({"--truly-background", "--background"} & set(sys.argv[1:]))
    paths.ensure_data_dirs()
    if truly.running_copy():
        if not background:
            truly.ask_running_copy("/truly/v1/show")
        return
    try:
        truly.install_connection()
    except Exception:  # noqa: BLE001 - Truly being absent or odd never stops the app
        pass

    from gui.explorer import ExplorerApp
    from gui.truly_bridge import TrulyBridge

    root = tk.Tk()
    if background:
        root.withdraw()  # never flash a window on screen
    icon = paths.ASSETS_DIR / "icon.ico"
    if sys.platform.startswith("win") and icon.exists():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass
    app = ExplorerApp(root)
    TrulyBridge(root, app, background=background,
                truly_started="--truly-background" in sys.argv[1:])
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - capture ANY launch failure
        log_path = _log_startup_crash(exc)
        traceback.print_exc()
        # best-effort popup so a double-click launch shows something visible;
        # harmless if Tk itself is what failed.
        try:
            import tkinter as tk
            from tkinter import messagebox

            r = tk.Tk()
            r.withdraw()
            messagebox.showerror(
                "Manifest Studio failed to start",
                f"{exc}\n\nFull details written to:\n{log_path}",
            )
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        raise SystemExit(1)
