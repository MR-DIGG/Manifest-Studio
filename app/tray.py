"""Windows system-tray icon, standard library only (ctypes + Win32).

Tkinter has no tray support, so this talks to the Windows shell directly
(``Shell_NotifyIconW``).  The icon lives on its own thread with its own hidden
message window and message loop, so it never blocks Tk.

    tray = TrayIcon("Manifest Studio", icon_path, on_open=..., on_quit=...)
    tray.start()      # returns False where there is no tray (not Windows)
    tray.stop()

Left-click or double-click calls ``on_open``.  Right-click shows a menu with
"Open Manifest Studio", any extra items, and "Quit".  ``on_device_change`` is
called when Windows says a device was plugged in or out, and ``notify()``
shows a small pop-up note next to the icon.  The callbacks run on the tray thread:
hand the work to Tk's thread (a queue polled with ``after``).
If Explorer restarts, the icon is put back.
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Callable

AVAILABLE = sys.platform == "win32"

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_APP = 0x8000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAY = WM_APP + 1
WM_NOTE = WM_APP + 2
WM_DEVICECHANGE = 0x0219
NIF_INFO = 0x10
NIIF_INFO = 0x1

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10
LR_DEFAULTSIZE = 0x40
IDI_APPLICATION = 32512
MF_STRING, MF_SEPARATOR, MF_DEFAULT = 0x0, 0x800, 0x1000
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80
CMD_OPEN, CMD_QUIT, CMD_EXTRA = 1001, 1002, 1100


class TrayIcon:
    def __init__(self, tip: str, icon_path: str | os.PathLike | None,
                 on_open: Callable[[], None], on_quit: Callable[[], None],
                 on_device_change: Callable[[], None] | None = None,
                 extra_items: list[tuple[str, Callable[[], None]]] | None = None) -> None:
        self.tip = tip[:127]
        self.on_device_change = on_device_change
        self.extra_items = list(extra_items or [])
        self._note: tuple[str, str] | None = None
        self.icon_path = os.fspath(icon_path) if icon_path else ""
        self.on_open, self.on_quit = on_open, on_quit
        self.hwnd = None
        self.ready = threading.Event()
        self.ok = False
        self._thread: threading.Thread | None = None

    # ----- public ----------------------------------------------------------
    def start(self, wait: float = 5.0) -> bool:
        """Show the icon.  True if it is in the tray."""
        if not AVAILABLE:
            return False
        self._thread = threading.Thread(target=self._run, name="TrayIcon", daemon=True)
        self._thread.start()
        self.ready.wait(wait)
        return self.ok

    def notify(self, title: str, text: str) -> None:
        """Show a pop-up note by the tray icon (safe from any thread)."""
        if AVAILABLE and self.hwnd:
            import ctypes
            self._note = (title[:63], text[:255])
            ctypes.windll.user32.PostMessageW(self.hwnd, WM_NOTE, 0, 0)

    def stop(self) -> None:
        """Take the icon out of the tray (safe to call more than once)."""
        if AVAILABLE and self.hwnd:
            import ctypes
            ctypes.windll.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            if self._thread and self._thread is not threading.current_thread():
                self._thread.join(3)

    # ----- the tray thread ---------------------------------------------------
    def _run(self) -> None:
        try:
            self._loop()
        except Exception:  # noqa: BLE001 - no tray is better than no app
            self.ok = False
        finally:
            self.ready.set()

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
                        ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                        ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                        ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
        user32.LoadIconW.restype = wintypes.HICON
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        hinst = kernel32.GetModuleHandleW(None)
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

        hicon, own_icon = None, False
        if self.icon_path and os.path.isfile(self.icon_path):
            hicon = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            own_icon = bool(hicon)
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = hicon
        nid.szTip = self.tip

        def add_icon() -> bool:
            return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

        def show_menu(hwnd) -> None:
            menu = user32.CreatePopupMenu()
            user32.AppendMenuW(menu, MF_STRING | MF_DEFAULT, CMD_OPEN, "Open Manifest Studio")
            for i, (label, _fn) in enumerate(self.extra_items):
                user32.AppendMenuW(menu, MF_STRING, CMD_EXTRA + i, label)
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "Quit")
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)  # so the menu closes when you click away
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                        pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            user32.DestroyMenu(menu)
            if cmd == CMD_OPEN:
                self._call(self.on_open)
            elif cmd == CMD_QUIT:
                self._call(self.on_quit)
            elif CMD_EXTRA <= cmd < CMD_EXTRA + len(self.extra_items):
                self._call(self.extra_items[cmd - CMD_EXTRA][1])

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._call(self.on_open)
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    show_menu(hwnd)
                return 0
            if msg == WM_DEVICECHANGE:
                if self.on_device_change:
                    self._call(self.on_device_change)
                return 1  # TRUE: never block a device change
            if msg == WM_NOTE:
                if self._note:
                    title, text = self._note
                    nid.uFlags = NIF_INFO
                    nid.szInfoTitle, nid.szInfo, nid.dwInfoFlags = title, text, NIIF_INFO
                    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
                    nid.szInfo = ""
                return 0
            if msg == taskbar_created and taskbar_created:
                add_icon()  # Explorer restarted: put the icon back
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)  # keep a reference or Windows calls freed memory
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = f"ManifestStudioTray{os.getpid()}_{id(self):x}"  # one class per icon
        if not user32.RegisterClassW(ctypes.byref(wc)):
            return
        # a hidden top-level window (a message-only window can't receive
        # TaskbarCreated, which is broadcast)
        hwnd = user32.CreateWindowExW(0, wc.lpszClassName, self.tip, 0, 0, 0, 0, 0,
                                      None, None, hinst, None)
        if not hwnd:
            return
        self.hwnd = hwnd
        nid.hWnd = hwnd
        self.ok = add_icon()
        self.ready.set()
        if not self.ok:
            user32.DestroyWindow(hwnd)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None
        if own_icon:
            user32.DestroyIcon(hicon)

    @staticmethod
    def _call(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass
