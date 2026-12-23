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
