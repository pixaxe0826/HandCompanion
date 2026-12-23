"""All programs that have no link of their own: the hands work as a mouse.

It also works together with ChatGPT Skydive, an agent that sees the screen and uses the mouse.
Skydive gives way when the user moves the mouse. So a finger that points moves only a mark on the
screen: Skydive goes on, and it can see the mark. The mouse moves when the fingers close.
"""
import math
import sys
import time
from collections import deque

from ..gestures import Command, OneEuro
from .base import Link

CLICK_AFTER_S = 1.5         # a click needs a finger that pointed not longer ago than this
RIGHT_AFTER_S = 2.5         # the V sign itself takes 0.6 s
SETTLE_S = 0.15             # the finger moves while it closes: click where it was before
SECOND_CLICK_S = 0.9
DRAG_START = 0.02           # view heights
SCROLL = 1000.0             # wheel units for a hand move of one view height
WHEEL_STEP = 30
NOTCH = 120
ZOOM_NOTCH = math.log(1.1)


class DesktopLink(Link):
    name_ko = "일반 프로그램"
    cad = False

    def __init__(self, cfg, device=None, clock=time.monotonic):
        super().__init__(cfg)
        self.clock, self.device = clock, device
        if device is None and sys.platform == "win32":
            from .desktop_input import WindowsInput
            self.device = WindowsInput()
        self.connected = self.device is not None
        self.cursors = (0.0, [])            # (time, hands) for overlay.py
        self._area = None
        self._filters = None
        self._trail = deque(maxlen=60)      # (time, u, v) of the finger that points
        self._where = (0.5, 0.5)            # the mark, or the part below the closed fingers
        self._down = self._moved = False
        self._travel = [0.0, 0.0]
        self._click = (-1e9, (0.5, 0.5))    # time and position of the last click
        self._two = False                   # two hands hold: zoom
        self._wheel = [0.0, 0.0, 0.0]       # vertical, horizontal, zoom: not sent yet
        self._expires = 0.0

    def run(self):
        """The camera thread does the work in post() and show(): there is no COM or network."""
        self._stop_event.wait()
        self._release()

    def area(self):
        return self._area

    def _say(self, text):
        self.message, self._expires = text, self.clock() + 3

    def _pixel(self, where):
        x, y, w, h = self._area
        u, v = (max(0.0, min(1.0, c)) for c in where)
        return x + u * (w - 1), y + (1 - v) * (h - 1)

    # -- hand positions ----------------------------------------------------
    def show(self, cursors):
        if not self.device:
            return
        now = self.clock()
        if now > self._expires:
            self.message = ""
        shapes = [c[2] for c in cursors]
        self._two = shapes.count("grab") == 2
        if not self._down and (self._area is None or not self._trail
                               or now - self._trail[-1][0] > CLICK_AFTER_S):
            self._area = self.device.screen()       # the monitor does not change while you point
        points = [c for c in cursors if c[2] == "point"]
        if len(points) == 1 and not self._down and self._area:
            dt = now - self._trail[-1][0] if self._trail else 1.0
            if self._filters is None or dt > 0.4:
                self._trail.clear()
                self._filters, dt = (OneEuro(1.0, 8.0), OneEuro(1.0, 8.0)), 0.03
            self._where = tuple(f(c, dt) for f, c in zip(self._filters, points[0][:2]))
            self._trail.append((now, *self._where))
            if not self.cfg.with_skydive:
                self.device.move(*self._pixel(self._where))
        marks = []
        for u, v, shape in cursors:
            if shape == "point" and len(points) == 1 or shape == "pinch" and self._down:
                marks.append((*self._where, shape))
            elif shape == "grab":
                marks.append((u, v, shape))
        self.cursors = (now, marks)

    def _pointed(self, limit):
        """Where the finger pointed just before the hand changed its shape, or None."""
        now = self.clock()
        if not self._trail or now - self._trail[-1][0] > limit:
            return None
        end = self._trail[-1][0]
        return next((s[1:] for s in reversed(self._trail) if end - s[0] >= SETTLE_S),
                    self._trail[0][1:])

    # -- commands ----------------------------------------------------------
    def post(self, cmd: Command):
        if not self.device or cmd.is_empty():
            return
        if cmd.call:
            self._call()
        if cmd.pick:
            self._press()
        if self._down and any(cmd.part[:2]):
            self._drag(*cmd.part[:2])
        if cmd.drop:
            self._release()
        if cmd.hold:
            self._wheel = [0.0, 0.0, 0.0]
            self.device.pointer_to_window()
        zoom = (math.log(cmd.zoom) if self._two else 0.0) + 0.5 * cmd.explode
        if zoom:
            self._turn_wheel(2, zoom / ZOOM_NOTCH * NOTCH)
        elif not self._two and (cmd.pan_x or cmd.pan_y):
            self._turn_wheel(0, -cmd.pan_y * SCROLL)        # the page goes with the hand
            self._turn_wheel(1, -cmd.pan_x * SCROLL)
        if cmd.fit:
            self._right_click()
        if cmd.home:
            self._check(self.device.keys(["playpause"]))
        if cmd.collapse and self.cfg.with_skydive:
            self.device.keys(["esc"])                       # two times in a second: Skydive stops
            self._check(self.device.keys(["esc"]))

    def _check(self, done):
        if not done:
            self._say("Windows가 입력을 막았습니다. 관리자 권한 창에는 손동작을 쓸 수 없습니다.")

    def _call(self):
        from .desktop_input import parse_keys
        keys = parse_keys(self.cfg.skydive_hotkey)
        if not keys:
            self._say("config.json의 skydive_hotkey를 읽을 수 없습니다.")
        elif self.cfg.with_skydive:
            self._say("Skydive를 불렀습니다.")
            self._check(self.device.keys(keys))

    def _press(self):
        now, (last, place) = self.clock(), self._click
        where = self._pointed(CLICK_AFTER_S)
        again = now - last < SECOND_CLICK_S and (where is None or math.dist(where, place) < 0.05)
        if again:
            where = place
        if where is None or not self._area:
            self._say("먼저 검지로 가리킨 뒤 집으십시오.")
            return
        self._where, self._travel, self._moved = where, [0.0, 0.0], False
        self.device.move(*self._pixel(where))
        if again and now - last > self.device.double_click_s * 0.9:
            self.device.button("left", True)        # too slow for Windows: send the first one again
            self.device.button("left", False)
        self._down = self.holding = True
        self._click = now, where
        self._trail.clear()
        self._check(self.device.button("left", True))

    def _drag(self, dx, dy):
        self._travel = [self._travel[0] + dx, self._travel[1] + dy]
        if not self._moved and math.hypot(*self._travel) < DRAG_START:
            return                                  # a click, not a drag
        self._moved = True
        _, _, w, h = self._area
        (u, v), (x, y) = self._click[1], self._travel
        self._where = max(0.0, min(1.0, u + x * h / w)), max(0.0, min(1.0, v + y))
        self.device.move(*self._pixel(self._where))

    def _release(self):
        if self._down:
            self._down = self.holding = False
            self.device.button("left", False)
            if self._moved:
                self._click = -1e9, self._where     # a click after a drag is a new click

    def _right_click(self):
        where = self._pointed(RIGHT_AFTER_S)
        if where is None or not self._area:
            self._say("먼저 검지로 가리킨 뒤 V 모양을 하십시오.")
            return
        self._where = where
        self.device.move(*self._pixel(where))
        self.device.button("right", True)
        self._check(self.device.button("right", False))

    def _turn_wheel(self, i, amount):
        """Small steps for smooth programs; zoom only in full notches."""
        step = NOTCH if i == 2 else WHEEL_STEP
        self._wheel[i] += amount
        n = int(self._wheel[i] / step) * step
        if n:
            self._wheel[i] -= n
            self._check(self.device.zoom(n) if i == 2 else
                        self.device.wheel(vertical=n) if i == 0 else self.device.wheel(horizontal=-n))
