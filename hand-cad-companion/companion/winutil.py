"""Windows helpers. On other systems each function returns a neutral value."""
import ctypes
import os
import sys
import threading

WINDOWS = sys.platform == "win32"
PROGRAMS = {"blender.exe": "blender", "sldworks.exe": "solidworks"}


def foreground_program():
    """'blender', 'solidworks' or None, for the window that has the focus."""
    if not WINDOWS:
        return None
    from ctypes import wintypes
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    user.GetForegroundWindow.restype = wintypes.HWND
    kernel.OpenProcess.restype = wintypes.HANDLE
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(wintypes.HWND(user.GetForegroundWindow()), ctypes.byref(pid))
    handle = kernel.OpenProcess(0x1000, False, pid.value)   # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, buf,
                                                 ctypes.byref(size)):
            return None
        return PROGRAMS.get(os.path.basename(buf.value).lower())
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def client_rect(hwnd):
    """(x, y, width, height) of the inside of a window on the screen, or None."""
    if not WINDOWS or not hwnd:
        return None
    from ctypes import wintypes
    user, handle = ctypes.windll.user32, wintypes.HWND(hwnd)
    rect, corner = wintypes.RECT(), wintypes.POINT(0, 0)
    if not user.IsWindowVisible(handle) or not user.GetClientRect(handle, ctypes.byref(rect)) \
            or not user.ClientToScreen(handle, ctypes.byref(corner)):
        return None
    if corner.x < -30000 or rect.right <= 0 or rect.bottom <= 0:       # the program is minimized
        return None
    return corner.x, corner.y, rect.right, rect.bottom


def let_clicks_through(hwnd):
    """Mouse input goes to the window below, and this window never takes the focus."""
    if not WINDOWS:
        return
    from ctypes import wintypes
    user, handle = ctypes.windll.user32, wintypes.HWND(hwnd)
    style = user.GetWindowLongW(handle, -20)            # GWL_EXSTYLE
    # LAYERED, TRANSPARENT, TOOLWINDOW, NOACTIVATE
    user.SetWindowLongW(handle, -20, ctypes.c_long(style | 0x80000 | 0x20 | 0x80 | 0x08000000))


def seconds_since_input() -> float:
    if not WINDOWS:
        return 1e9

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    info = Info(ctypes.sizeof(Info), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 1e9
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def pause_hotkey(callback):
    """Ctrl+Alt+H, in all programs."""
    if not WINDOWS:
        return

    def loop():
        from ctypes import wintypes
        user = ctypes.windll.user32
        if not user.RegisterHotKey(None, 1, 0x0002 | 0x0001 | 0x4000, ord("H")):
            return
        msg = wintypes.MSG()
        while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:
                callback()
    threading.Thread(target=loop, daemon=True).start()
