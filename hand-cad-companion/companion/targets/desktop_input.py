"""Mouse and keyboard output for Windows (SendInput)."""
import ctypes
import os
from ctypes import wintypes

VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "space": 0x20, "esc": 0x1B,
      "enter": 0x0D, "tab": 0x09, "playpause": 0xB3}
VK.update({"f%d" % i: 0x6F + i for i in range(1, 25)})
VK.update({c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"})
EXTENDED = {"win", "playpause"}
BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010)}
WHEEL, HWHEEL = 0x0800, 0x1000


def parse_keys(text):
    """'Ctrl+Shift+Space' -> ['ctrl', 'shift', 'space'], or [] if a name is not known."""
    names = [n.strip().lower() for n in text.split("+")]
    return names if all(n in VK for n in names) else []


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]


def _mouse(flags, data=0):
    return _Input(0, _Union(mouse=_Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(name, up=False):
    vk = VK[name]
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)
    flags = (2 if up else 0) | (1 if name in EXTENDED else 0)
    return _Input(1, _Union(key=_Key(vk, scan, flags, 0, 0)))


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD)]


class WindowsInput:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.MonitorFromWindow.restype = wintypes.HMONITOR
        self.double_click_s = self.user.GetDoubleClickTime() / 1000.0

    def _send(self, *inputs) -> bool:
        """All in one call, so other input cannot come between. False: Windows refused it."""
        array = (_Input * len(inputs))(*inputs)
        return self.user.SendInput(len(inputs), array, ctypes.sizeof(_Input)) == len(inputs)

    def move(self, x, y):
        self.user.SetCursorPos(int(round(x)), int(round(y)))

    def button(self, name, down) -> bool:
        if self.user.GetSystemMetrics(23):          # the user swapped the mouse buttons
            name = {"left": "right", "right": "left"}[name]
        return self._send(_mouse(BUTTONS[name][0 if down else 1]))

    def wheel(self, vertical=0, horizontal=0) -> bool:
        out = [_mouse(f, d) for f, d in ((WHEEL, vertical), (HWHEEL, horizontal)) if d]
        return self._send(*out) if out else True

    def zoom(self, wheel) -> bool:
        return self._send(_key("ctrl"), _mouse(WHEEL, wheel), _key("ctrl", True))

    def keys(self, names) -> bool:
        return self._send(*[_key(n) for n in names], *[_key(n, True) for n in reversed(names)])

    def screen(self):
        """(x, y, width, height) of the monitor with the active window."""
        info = _MonitorInfo(ctypes.sizeof(_MonitorInfo))
        window = wintypes.HWND(self.user.GetForegroundWindow())
        monitor = wintypes.HMONITOR(self.user.MonitorFromWindow(window, 1))     # 1: or the primary
        if not self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        r = info.monitor
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def pointer_to_window(self):
        """The wheel acts below the pointer, so put the pointer on the active window."""
        window = wintypes.HWND(self.user.GetForegroundWindow())
        pid, r, p = wintypes.DWORD(), wintypes.RECT(), wintypes.POINT()
        self.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value in (0, os.getpid()) or not self.user.GetWindowRect(window, ctypes.byref(r)):
            return
        self.user.GetCursorPos(ctypes.byref(p))
        if not (r.left <= p.x < r.right and r.top <= p.y < r.bottom):
            self.move((r.left + r.right) / 2, (r.top + r.bottom) / 2)
