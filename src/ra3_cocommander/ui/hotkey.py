"""Windows global E-Stop hotkey (Ctrl+Shift+Backspace) and foreground game focus helper."""

from __future__ import annotations

import ctypes
import threading
from collections.abc import Callable
from ctypes import wintypes

MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_BACK = 0x08
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_ID = 0x5241  # 'RA'

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def is_ra3_window_focused() -> bool:
    """Returns True if the active Windows foreground window title looks like Red Alert 3."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(256)
    n = _user32.GetWindowTextW(hwnd, buf, 256)
    if n <= 0:
        return False
    title = buf.value.lower()
    return "red alert 3" in title or "ra3" in title


class GlobalEstopHotkey:
    """Registers Ctrl+Shift+Backspace system-wide on Windows and invokes callback immediately."""

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self.on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self.registered = False

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self.registered
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="ra3cc-global-estop", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)
        return self.registered

    def stop(self) -> None:
        if self._thread_id:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = 0
        self.registered = False

    def _run(self) -> None:
        self._thread_id = _kernel32.GetCurrentThreadId()
        ok = bool(
            _user32.RegisterHotKey(
                None, HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_BACK
            )
        )
        self.registered = ok
        self._ready.set()
        if not ok:
            return
        try:
            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        self.on_trigger()
                    except Exception:
                        pass
        finally:
            _user32.UnregisterHotKey(None, HOTKEY_ID)
