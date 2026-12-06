"""Tray icon check (app/tray.py).  Only does something on Windows.

Run from the project root with:  python tests/test_tray.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import paths, tray  # noqa: E402


def test_tray_icon() -> None:
    if not tray.AVAILABLE:
        print("- tray icon check skipped (not Windows)")
        return
    t = tray.TrayIcon("Manifest Studio test", paths.ASSETS_DIR / "icon.ico",
                      on_open=lambda: None, on_quit=lambda: None)
    assert t.start(), "the icon did not go into the tray"
    assert t.hwnd
    time.sleep(1)
    t.stop()
    assert t.hwnd is None and not t._thread.is_alive()
    # a second icon after the first is gone still works (class names don't clash)
    t2 = tray.TrayIcon("again", None, on_open=lambda: None, on_quit=lambda: None)
    assert t2.start()
    t2.stop()
    print("✓ the tray icon appears and goes away cleanly")


if __name__ == "__main__":
    test_tray_icon()
    print("All tray tests passed.")
