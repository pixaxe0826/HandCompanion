"""Hands as a mouse for general programs, with a recorder in place of Windows."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from companion.config import Config
from companion.gestures import Command
from companion.hands import GRAB, OPEN, PINCH, POINT, THUMB, VSIGN
from companion.targets.desktop import DesktopLink
from companion.targets.desktop_input import parse_keys
from companion.vision import Vision
from test_engine import Sim, pose

X, Y, W, H = -1920, 100, 1920, 1080             # a second monitor on the left


class Recorder:
    double_click_s = 0.5

    def __init__(self):
        self.log, self.works = [], True

    def screen(self):
        return X, Y, W, H

    def pointer_to_window(self):
        self.log.append(("to window",))

    def move(self, x, y):
        self.log.append(("move", x, y))

    def __getattr__(self, name):
        def call(*a, **k):
            self.log.append((name, *a, *k.values()) if name != "wheel" else (name, k))
            return self.works
        return call

    def of(self, *names):
        return [e for e in self.log if e[0] in names]


class Desk(Sim):
    """The engine and the link, frame by frame as in the camera thread."""

    def __init__(self, **cfg):
        super().__init__()
        self.device = Recorder()
        self.link = DesktopLink(Config(**cfg), self.device, clock=lambda: self.t)

    def play(self, seconds, *hands, **kw):
        update = self.engine.update

        def step(obs, t, allow):
            cmd = update(obs, t, allow)
            self.t = t
            self.link.post(cmd)
            self.link.show(self.engine.cursors())
            return cmd
        self.engine.update = step
        try:
            return super().play(seconds, *hands, **kw)
        finally:
            self.engine.update = update

    def pixel(self, x, y):
        u, v = self.engine._view_position((x, y))
        return pytest.approx((X + u * (W - 1), Y + (1 - v) * (H - 1)), abs=6)


def pointing(x=.2, y=.1, **cfg):
    return Desk(**cfg).play(.3, pose(OPEN)).play(.4, pose(POINT, x, y)).play(.8, pose(POINT, x, y))


def test_pointing_moves_the_mark_and_not_the_mouse():
    d = pointing()
    assert d.device.log == []                               # Skydive is not interrupted
    (u, v, shape), = d.link.cursors[1]
    assert shape == "point" and (X + u * (W - 1), Y + (1 - v) * (H - 1)) == d.pixel(.2, .1)


def test_the_mouse_follows_without_skydive():
    d = pointing(with_skydive=False)
    assert d.device.log[-1][1:] == d.pixel(.2, .1) and {e[0] for e in d.device.log} == {"move"}


def test_click_is_where_the_finger_pointed_before_it_closed():
    d = pointing()
    d.play(.1, pose(POINT, .2, .05)).play(.3, pose(PINCH, .19, .04)).play(.3, pose(OPEN, .2, .1))
    assert [e[:3] for e in d.device.of("button")] == [("button", "left", True), ("button", "left", False)]
    moves = d.device.of("move")
    assert len(moves) == 1 and moves[0][1:] == d.pixel(.2, .1)


def test_pinch_without_pointing_does_not_click():
    d = Desk().play(.3, pose(OPEN)).play(.6, pose(PINCH)).play(.3, pose(OPEN))
    assert not d.device.of("button", "move") and "검지" in d.link.message
    d.play(3.2, pose(OPEN))
    assert d.link.message == ""


def test_drag():
    d = pointing()
    d.play(.3, pose(PINCH, .2, .1)).play(.5, pose(PINCH, .05, .1)).play(.2, pose(PINCH, .05, .1))
    assert d.device.of("button") == [("button", "left", True)] and d.link.holding
    first, last = d.device.of("move")[0], d.device.of("move")[-1]
    assert (last[1] - first[1]) / H == pytest.approx(-.15 / .75, abs=.03) and last[2] == pytest.approx(first[2], abs=3)
    d.play(.3, pose(OPEN, .05, .1))
    assert d.device.log[-1] == ("button", "left", False) and not d.link.holding


@pytest.mark.parametrize("pause, clicks", [(.2, 2), (.45, 3)])
def test_second_click_is_a_double_click_at_the_same_place(pause, clicks):
    d = pointing()
    d.play(.2, pose(PINCH, .2, .1)).play(pause, pose(OPEN, .21, .1)).play(.2, pose(PINCH, .21, .1))
    d.play(.3, pose(OPEN, .2, .1))
    # A slow second click is sent as a full pair, because Windows does not join it to the first.
    assert len([e for e in d.device.of("button") if e[2]]) == clicks
    assert len(set(d.device.of("move"))) == 1


def test_hold_scrolls_and_two_hands_zoom():
    d = Desk().play(.3, pose(OPEN)).play(.3, pose(GRAB)).play(.4, pose(GRAB, 0, .2))
    total = sum(e[1].get("vertical", 0) for e in d.device.of("wheel"))
    assert -500 < total < -200 and d.device.log[0] == ("to window",)        # hand up: page goes up
    assert not d.device.of("zoom", "button", "move")
    d = Desk().play(.3, pose(OPEN, -.2), pose(OPEN, .2)).play(.4, pose(GRAB, -.2), pose(GRAB, .2))
    d.play(.6, pose(GRAB, -.35), pose(GRAB, .35))
    assert sum(e[1] for e in d.device.of("zoom")) >= 240 and not d.device.of("wheel")


def test_moving_one_hand_closer_does_not_zoom():
    d = Desk().play(.3, pose(OPEN)).play(.3, pose(GRAB)).play(.5, pose(GRAB, depth=.35))
    assert not d.device.of("zoom")


def test_signs():
    d = pointing()
    d.play(1.0, pose(VSIGN, .2, .1))
    assert [e[1] for e in d.device.of("button")] == ["right", "right"]
    d.device.log.clear()
    d.play(.3, pose(OPEN)).play(1.0, pose(THUMB))
    assert d.device.log == [("keys", ["playpause"])]


def test_two_thumbs_call_skydive_once():
    d = Desk().play(.3, pose(OPEN, -.2), pose(OPEN, .2)).play(2.5, pose(THUMB, -.2), pose(THUMB, .2))
    d.play(1.0, pose(THUMB, -.2), pose(OPEN, .2)).play(.3, pose(OPEN, -.2), pose(OPEN, .2))
    assert d.device.log == [("keys", ["ctrl", "shift", "space"])]           # and no play / pause
    d.play(1.2, pose(THUMB, -.2), pose(THUMB, .2))
    assert len(d.device.log) == 2


def test_a_short_loss_of_the_hand_does_not_repeat_a_sign():
    d = Desk().play(.3, pose(OPEN)).play(1.0, pose(THUMB)).play(.1).play(1.0, pose(THUMB))
    assert len(d.device.of("keys")) == 1


def test_clap_stops_skydive():
    d = Desk().play(.3, pose(OPEN, -.45), pose(OPEN, .45)).play(.3, pose(OPEN, -.1), pose(OPEN, .1))
    assert d.device.log == [("keys", ["esc"])] * 2


def test_button_goes_up_when_the_hand_or_the_program_goes_away():
    d = pointing().play(.3, pose(PINCH, .2, .1))
    d.play(.6)
    assert d.device.log[-1] == ("button", "left", False)
    d = pointing().play(.3, pose(PINCH, .2, .1))
    d.link.start()
    d.link.stop()
    d.link.join(2)
    assert d.device.log[-1] == ("button", "left", False)


def test_message_if_windows_refuses_the_input():
    d = pointing()
    d.device.works = False
    d.play(.3, pose(PINCH, .2, .1))
    assert "관리자" in d.link.message


def test_key_names():
    assert parse_keys("Ctrl + Shift+Space") == ["ctrl", "shift", "space"] and parse_keys("ctrl+?") == []


def test_target_and_call_in_the_camera_thread(monkeypatch):
    posts = []

    def fake(name, connected, cad=True):
        return SimpleNamespace(connected=connected, cad=cad, holding=False,
                               post=lambda c: posts.append((name, c)), show=lambda c: None)
    links = {"blender": fake("blender", True), "solidworks": fake("solidworks", False),
             "desktop": fake("desktop", True, False)}
    focus = [None]
    monkeypatch.setattr("companion.vision.foreground_program", lambda: focus[0])
    v = Vision(Config(), links)
    seen = []
    for f in (None, "desktop", None, "blender", None, "solidworks"):        # None: ChatGPT, us
        focus[0] = f
        seen.append(v.pick_target())
    assert seen == ["blender", "desktop", "desktop", "blender", "blender", "blender"]
    links["blender"].connected = False
    focus[0] = "blender"
    assert v.pick_target() is None                          # no mouse clicks into Blender
    links["blender"].connected = True
    v.engine.update = lambda *a: Command(call=True)
    import numpy as np
    v._process(SimpleNamespace(detect=lambda *a: []), np.zeros((48, 64, 3), np.uint8), 0.0, 30)
    assert [(n, c.call) for n, c in posts if c.call] == [("desktop", True)]
