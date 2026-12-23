import math
import random
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion import rot
from companion.config import Config
from companion.explode_math import offsets
from companion.gestures import (EXPLODE, HOLD, HOLD2, IDLE, PART, SPIN, Command,
                                GestureEngine)
from companion.hands import FOCAL, GRAB, OPEN, PINCH, POINT, THUMB, VSIGN, HandObs

FPS = 30
PALM = np.array([[0, -5, 0], [2.5, -3, 1], [3, 4, 0], [1, 4.5, 0], [-1, 4, 0], [-3, 3, 0.5]]) / 100


def matrix(q):
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def pose(shape, x=0.0, y=0.0, depth=0.5, turn=(0, 0, 0)):
    return dict(shape=shape, x=x, y=y, depth=depth, turn=turn)


def mix(a, b, k):
    out = dict(a)
    for n in ("x", "y", "depth"):
        out[n] = a[n] + (b[n] - a[n]) * k
    out["turn"] = [p + (q - p) * k for p, q in zip(a["turn"], b["turn"])]
    return out


class Sim:
    def __init__(self, noise=0.0, turn_noise=0.0):
        self.engine, self.t = GestureEngine(Config()), 0.0
        self.total, self.modes, self.steps = Command(), set(), []
        self.rng, self.noise, self.turn_noise = random.Random(1), noise, turn_noise
        self.last = ()

    def play(self, seconds, *hands, allow=True):
        """Each hand moves from its last pose to the given pose."""
        n = max(1, round(seconds * FPS))
        start = self.last if len(self.last) == len(hands) else hands
        for i in range(n):
            obs = []
            for a, b in zip(start, hands):
                p = mix(a, b, (i + 1) / n)
                v = [math.radians(c) + self.rng.gauss(0, self.turn_noise) for c in p["turn"]]
                palm = PALM @ matrix(rot.from_rotvec(v)).T
                x, y = (p[k] + self.rng.gauss(0, self.noise) for k in "xy")
                obs.append(HandObs(x, y, b["shape"], np.zeros((21, 2)), p["depth"],
                                   (palm * 1000, palm), 10.0, (x, y)))
            self.t += 1 / FPS
            c = self.engine.update(obs, self.t, allow)
            self.steps.append(c)
            self.total.merge(c)
            self.modes.add(self.engine.mode)
        self.last = hands
        return self

    def degrees(self):
        return [math.degrees(v) for v in rot.to_rotvec(self.total.turn)]


def see(engine, width, height):
    """The engine gets one hand from a picture of this size, as from the camera thread."""
    image = np.random.default_rng(3).uniform(.4, .6, (21, 3))
    engine.observe(image, image / 5, width, height)


def held(**kw):
    s = Sim(**kw)
    return s.play(0.2, pose(OPEN)).play(0.3, pose(GRAB))


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_wrist_turn_turns_the_model_about_the_same_axis(axis):
    turn = [0, 0, 0]
    turn[axis] = 30
    s = held().play(0.5, pose(GRAB, turn=turn)).play(0.3, pose(GRAB, turn=turn))
    d = s.degrees()
    assert d[axis] == pytest.approx(30 * 1.5, abs=5)
    assert all(abs(v) < 1 for i, v in enumerate(d) if i != axis)
    assert s.total.pan_x == s.total.pan_y == 0 and s.modes == {IDLE, HOLD}


def test_one_hold_moves_turns_and_sizes_at_the_same_time():
    end = pose(GRAB, 0.3, 0.2, 0.4, (0, 0, 40))
    s = held().play(0.7, end).play(0.3, end)
    assert s.total.pan_x == pytest.approx(0.3 * 1.4, rel=.1)
    assert s.total.pan_y == pytest.approx(0.2 * 1.4, rel=.1)
    assert s.total.zoom == pytest.approx((0.5 / 0.4) ** 1.6, rel=.1)
    assert s.degrees()[2] == pytest.approx(60, abs=6)
    assert s.total.hold


def test_depth_direction_setting():
    s = held()
    s.engine.cfg.invert_depth = True
    s.play(0.5, pose(GRAB, depth=0.4)).play(0.3, pose(GRAB, depth=0.4))
    assert s.total.zoom < 0.85


def test_open_hand_never_moves_the_model():
    s = Sim(0.003).play(1, pose(OPEN, -.3)).play(1, pose(OPEN, .4, .1, .3, (20, 30, 40)))
    assert s.total.is_empty() and s.modes == {IDLE}


def test_hand_that_appears_closed_does_not_hold():
    """For example, a hand on the mouse."""
    s = Sim().play(1, pose(GRAB)).play(1, pose(GRAB, .4))
    assert s.total.is_empty()


def test_release_move_and_hold_again_adds_up():
    s = held().play(0.5, pose(GRAB, turn=(0, 40, 0))).play(.4, pose(GRAB, turn=(0, 40, 0)))
    first = s.degrees()[1]
    s.play(.3, pose(OPEN, turn=(0, 40, 0))).play(.5, pose(OPEN))
    assert s.degrees()[1] == pytest.approx(first, abs=1)
    s.play(.3, pose(GRAB)).play(.5, pose(GRAB, turn=(0, 40, 0))).play(.4, pose(GRAB, turn=(0, 40, 0)))
    assert s.degrees()[1] == pytest.approx(2 * first, abs=6)


def test_still_noisy_hand_keeps_the_model_still():
    s = held(noise=0.0015, turn_noise=math.radians(2)).play(5, pose(GRAB))
    assert math.hypot(s.total.pan_x, s.total.pan_y) < 0.01
    assert rot.angle(s.total.turn) < math.radians(6)


def test_throw_spins_and_a_hand_catches_it():
    s = held().play(.3, pose(GRAB, turn=(0, 45, 0))).play(.04, pose(OPEN, turn=(0, 50, 0)))
    before = s.degrees()[1]
    s.play(.5, pose(OPEN, turn=(0, 50, 0)))
    assert SPIN in s.modes and s.degrees()[1] > before + 25
    s.play(.2, pose(GRAB, turn=(0, 50, 0)))
    s.steps.clear()
    s.play(.5, pose(GRAB, turn=(0, 50, 0)))
    assert all(rot.angle(c.turn) < math.radians(.2) for c in s.steps)


def test_slow_release_does_not_spin():
    s = held().play(1.5, pose(GRAB, turn=(0, 30, 0))).play(.4, pose(GRAB, turn=(0, 30, 0)))
    s.play(1, pose(OPEN, turn=(0, 30, 0)))
    assert SPIN not in s.modes


def two(shape, half, **kw):
    return pose(shape, -half, **kw), pose(shape, half, **kw)


def test_two_hands_stretch():
    s = Sim().play(.2, *two(OPEN, .2)).play(.3, *two(GRAB, .2))
    s.play(.8, *two(GRAB, .4)).play(.3, *two(GRAB, .4))
    assert s.total.zoom == pytest.approx(2 ** 1.3, rel=.05)
    assert abs(s.total.pan_x) < 1e-6 and rot.angle(s.total.turn) < 1e-3
    assert s.modes == {IDLE, HOLD2}


def test_two_hands_turn_like_a_handle_bar():
    s = Sim().play(.2, *two(OPEN, .3)).play(.3, *two(GRAB, .3))
    c, d = .3 * math.cos(.5), .3 * math.sin(.5)
    end = pose(GRAB, -c, -d), pose(GRAB, c, d)
    s.play(.8, *end).play(.3, *end)
    v = s.degrees()
    assert v[2] == pytest.approx(math.degrees(.5), abs=4) and abs(v[0]) + abs(v[1]) < 1
    assert s.total.zoom == pytest.approx(1, abs=.03)
    # both wrists turn about the bar
    s = Sim().play(.2, *two(OPEN, .3)).play(.3, *two(GRAB, .3))
    s.play(.6, *two(GRAB, .3, turn=(30, 0, 0))).play(.3, *two(GRAB, .3, turn=(30, 0, 0)))
    assert s.degrees()[0] == pytest.approx(45, abs=6)


@pytest.mark.parametrize("width,height", [(640, 480), (640, 360), (640, 640)])
def test_handle_bar_is_correct_for_each_picture_format(width, height):
    """A real 22 cm bar turns 35 degrees about the vertical axis in front of the camera."""
    def bar(shape, degrees):
        a, k = math.radians(degrees), FOCAL * width / height    # image heights = k * X / Z
        x, z = .11 * math.cos(a), .11 * math.sin(a)
        return (pose(shape, -k * x / (.55 + z), 0, .55 + z), pose(shape, k * x / (.55 - z), 0, .55 - z))
    s = Sim()
    see(s.engine, width, height)
    s.play(.2, *bar(OPEN, 0)).play(.3, *bar(GRAB, 0))
    for degrees in range(5, 36, 5):
        s.play(.1, *bar(GRAB, degrees))
    s.play(.3, *bar(GRAB, 35))
    v = s.degrees()
    assert v[1] == pytest.approx(35, abs=3) and abs(v[0]) + abs(v[2]) < 1
    assert s.total.zoom == pytest.approx(1, abs=.03)


@pytest.mark.parametrize("width,height", [(640, 480), (640, 360), (640, 640)])
def test_view_position_uses_the_same_share_of_each_picture(width, height):
    e = GestureEngine(Config())
    see(e, width, height)
    edge = .375 * width / height                    # the middle 75 % of the picture width
    assert e._view_position((edge, .375)) == pytest.approx((1, 1))
    assert e._view_position((-edge / 2, 0)) == pytest.approx((.25, .5))


def test_second_hand_joins_and_leaves_without_a_jump():
    a, b = pose(GRAB, -.2), pose(GRAB, .3)
    s = held().play(.4, pose(GRAB, -.2))
    s.steps.clear()
    s.last = (pose(GRAB, -.2), pose(OPEN, .3))
    s.play(.3, a, pose(OPEN, .3)).play(.4, a, b).play(.2, a, pose(OPEN, .3)).play(.5, a, pose(OPEN, .3))
    c = Command()
    for step in s.steps:
        c.merge(step)
    assert abs(c.pan_x) < .02 and abs(c.zoom - 1) < .03 and rot.angle(c.turn) < .02
    assert HOLD2 in s.modes


def test_two_pinches_explode_and_do_not_move_the_model():
    s = Sim().play(.2, *two(OPEN, .2)).play(.3, *two(PINCH, .2))
    s.play(.8, *two(PINCH, .4)).play(.3, *two(PINCH, .4))
    assert s.total.explode == pytest.approx(.4 * 2, rel=.05)
    assert s.total.zoom == 1 and s.total.turn == rot.IDENTITY and s.total.pick is None
    # one hand opens first: no part is taken
    s.play(.5, pose(OPEN, -.4), pose(PINCH, .4)).play(.5, pose(OPEN, -.4), pose(PINCH, .1))
    assert s.total.pick is None and s.modes == {IDLE, EXPLODE}


def test_pinch_takes_a_part_and_drops_it():
    s = Sim().play(.2, pose(OPEN, .1)).play(.3, pose(PINCH, .1)).play(.5, pose(PINCH, .3, .2))
    s.play(.3, pose(PINCH, .3, .2)).play(.3, pose(OPEN, .3, .2))
    assert s.total.pick[0] == pytest.approx(.5 + .1 / (4 / 3) / .75, abs=.02)
    assert s.total.part[0] == pytest.approx(.2 / .75, rel=.1)
    assert s.total.drop and s.total.turn == rot.IDENTITY and PART in s.modes


def test_one_hand_holds_the_model_and_the_other_pulls_a_part():
    s = Sim().play(.2, *two(OPEN, .3)).play(.3, pose(GRAB, -.3), pose(PINCH, .3))
    s.play(.5, pose(GRAB, -.3), pose(PINCH, .5)).play(.3, pose(GRAB, -.3), pose(PINCH, .5))
    assert s.total.part[0] > .2 and abs(s.total.pan_x) < 1e-6 and s.total.pick


@pytest.mark.parametrize("shape,field", [(VSIGN, "fit"), (THUMB, "home"), (POINT, "focus")])
def test_signs_work_one_time(shape, field):
    s = Sim().play(3, pose(shape))
    assert sum(bool(getattr(c, field)) for c in s.steps) == 1


def test_one_hand_carries_a_part_under_the_cursor():
    s = held()
    grabs = [c.grab for c in s.steps if c.grab]
    assert grabs == [(.5, .5)]
    s.play(.6, pose(GRAB, .3, .15)).play(.4, pose(GRAB, .3, .15))
    where = s.engine._view_position((.3, .15))
    assert s.total.carry[:2] == pytest.approx(where, abs=.01) and not s.total.turning
    s.play(.6, pose(GRAB)).play(.5, pose(GRAB))         # back: no drift, unlike the view motion
    assert s.total.carry == pytest.approx((.5, .5, 0), abs=.01)
    s.play(.3, pose(OPEN))
    assert [c.release for c in s.steps if c.release] == ["open"]


def test_a_wrist_turn_is_a_turn_of_the_part():
    s = held().play(.6, pose(GRAB, turn=(0, 0, 40)))
    assert s.total.turning
    s.play(.4, pose(GRAB, turn=(0, 0, 40)))
    assert math.degrees(rot.angle(s.total.carry_turn)) == pytest.approx(60, abs=4)
    s.play(.6, pose(GRAB, .3, turn=(0, 0, 40)))
    assert not s.total.turning


def test_second_hand_releases_the_part_and_two_hands_never_take_one():
    s = held()
    s.last = (pose(GRAB), pose(OPEN, .3))
    s.play(.2, pose(GRAB), pose(OPEN, .3)).play(.3, pose(GRAB), pose(GRAB, .3))
    assert [c.release for c in s.steps if c.release] == ["two"]
    s.steps.clear()
    s.play(.6, pose(GRAB), pose(OPEN, .3))              # one hand stays: it holds the model
    assert not any(c.grab or c.carry for c in s.steps)
    s = Sim().play(.2, *two(OPEN, .2)).play(.4, *two(GRAB, .2))
    assert s.total.grab is None


def test_part_mode_can_be_off_and_a_held_part_is_not_thrown():
    s = Sim()
    s.engine.cfg.grab_parts = False
    s.play(.2, pose(OPEN)).play(.5, pose(GRAB)).play(.3, pose(OPEN))
    assert s.total.grab is None and s.total.carry is None and not s.total.release
    s = held()
    s.engine.part_held = True
    s.play(.3, pose(GRAB, turn=(0, 45, 0))).play(.4, pose(OPEN, turn=(0, 50, 0)))
    assert SPIN not in s.modes


def test_merged_commands_keep_the_last_hand_position():
    a = Command(grab=(.1, .1), carry=(.2, .2, 0), carry_turn=rot.IDENTITY)
    a.merge(Command(carry=(.3, .3, 0), carry_turn=rot.IDENTITY, turning=True))
    a.merge(Command(release="open"))
    assert a.carry == (.3, .3, 0) and a.turning and a.release == "open"
    a.merge(Command(grab=(.5, .5)))
    assert a.grab == (.5, .5) and a.carry is None and not a.release


def test_clap_assembles():
    s = Sim().play(.4, *two(OPEN, .4)).play(.3, *two(OPEN, .1))
    assert sum(c.collapse for c in s.steps) == 1
    s = Sim().play(.4, *two(OPEN, .4)).play(3, *two(OPEN, .1))
    assert not s.total.collapse


def test_mouse_use_blocks_start_but_not_a_running_hold():
    s = Sim().play(.2, pose(OPEN)).play(1, pose(GRAB, .4), allow=False)
    assert s.total.is_empty()
    s = held().play(.5, pose(GRAB, .4), allow=False)
    assert s.total.pan_x > .3


def test_lost_hand_and_wrong_frames_do_not_kick_the_model():
    s = held().play(.1).play(.3, pose(GRAB))
    assert abs(s.total.pan_x) < .01 and rot.angle(s.total.turn) < .01
    s.play(1 / FPS, pose(GRAB, turn=(0, 120, 0)))       # the model takes left for right
    s.last = (pose(GRAB),)
    s.play(.3, pose(GRAB))
    assert rot.angle(s.total.turn) < .02
    s.last = (pose(GRAB, .28),)
    s.play(.3, pose(GRAB, .28))
    assert abs(s.total.pan_x) < .1


def cube(x, y, z, r=.5, h=None):
    h = r if h is None else h
    return (x - r, y - r, z - h), (x + r, y + r, z + h)


def moved(boxes, off):
    return [tuple(tuple(c + d for c, d in zip(corner, o)) for corner in b)
            for b, o in zip(boxes, off)]


def test_explode_stack_uses_its_axis_and_clears_all_parts():
    bolts = [cube(1.4 * math.cos(i * math.pi / 3), 1.4 * math.sin(i * math.pi / 3), 1.95, .12, .3)
             for i in range(6)]
    boxes = [cube(0, 0, 0, 2, .25), cube(0, 0, .45, 1.1, .17), cube(0, 0, 1.1, 1.6, .45),
             cube(0, 0, 1.2, .35, 1.8), cube(0, 0, 1.7, 1.7, .12)] + bolts
    off = offsets(boxes)
    assert all(o[0] == o[1] == 0 for o in off)          # along Z only
    assert len({o[2] for o in off[5:]}) == 1            # the bolts stay together
    m = moved(boxes, off)
    for i, a in enumerate(m):
        for b in m[i + 1:]:
            assert not all(min(a[1][k], b[1][k]) - max(a[0][k], b[0][k]) > 1e-9 for k in range(3))


def test_explode_grid_goes_out_in_all_directions():
    grid = [cube(x, y, z, .49) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    off = offsets(grid)
    assert all(all(abs(v) > .5 for v in o) for o in off)
    assert len({tuple(v > 0 for v in o) for o in off}) == 8


def test_explode_nested_parts_separate():
    off = offsets([cube(0, 0, 0, 1), cube(0, 0, 0, .5), cube(0, 0, 0, .2)])
    assert len({tuple(v) for v in off}) == 3


def test_explode_selected_axis_and_large_assembly():
    off = offsets([cube(0, 0, 0), cube(0, 0, 0), cube(3, 1, 0)], "y")
    assert all(o[0] == o[2] == 0 for o in off)
    rng = random.Random(2)
    many = [cube(rng.random() * 20, rng.random() * 20, rng.random() * 20, .4) for _ in range(1500)]
    assert len(offsets(many)) == 1500
