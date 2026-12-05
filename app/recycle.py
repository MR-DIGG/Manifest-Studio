"""Send files to the Windows Recycle Bin.

Uses the shell's own delete (SHFileOperationW with FOF_ALLOWUNDO), which is
exactly what File Explorer does, so a deleted file can be restored from the
Recycle Bin.  No third-party packages.

On other systems (used only for development and tests) there is no Recycle
Bin to talk to, so ``to_recycle_bin`` falls back to a permanent delete and
says so in its message.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

AVAILABLE = sys.platform == "win32"

_FO_DELETE = 0x0003
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400


def _shell_delete(path: str) -> int:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    op = SHFILEOPSTRUCTW()
    op.wFunc = _FO_DELETE
    op.pFrom = path + "\0"  # the API wants a double-null-terminated list
    op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result == 0 and op.fAnyOperationsAborted:
        return -1
    return result


def to_recycle_bin(path: str | os.PathLike) -> tuple[bool, str]:
    """Move one file to the Recycle Bin.  Returns (ok, message)."""
    p = Path(path)
    if not p.exists():
        return False, "File no longer exists."
    full = os.path.abspath(os.fspath(p))
    if not AVAILABLE:
        try:
            p.unlink()
        except OSError as exc:
            return False, f"Delete failed: {exc}"
        return True, f"Deleted {p.name} (no Recycle Bin on this system)"
    code = _shell_delete(full)
    if code != 0 or p.exists():
        return False, f"Could not move to the Recycle Bin (error {code})."
    return True, f"Moved {p.name} to the Recycle Bin"
