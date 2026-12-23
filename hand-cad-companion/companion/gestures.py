"""Hand poses -> model motion. No camera, UI or CAD code here.

A hand that holds the model moves it in all directions at the same time: position, 3-axis
rotation and depth. Two hands hold it like a handle bar (Song et al., CHI 2012). Each channel
becomes finer when the hand moves slowly (PRISM: Frees et al., ACM TOCHI 2007).
"""
import math
from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

from . import rot
from .config import Config
from .hands import (FOCAL, GRAB, GRAB_ON, OPEN, PINCH, POINT, THUMB, VSIGN, HandObs, observe,
                    turn)

IDLE, HOLD, HOLD2, EXPLODE, PART, SPIN, AIM = (
    "idle", "hold", "hold2", "explode", "part", "spin", "aim")

CONFIRM_S = 0.07            # a new shape must stay this long
START_S = 0.07              # time for the second hand to join
TWO_TO_ONE_S = 0.25         # after one of two holding hands lets go
SIGN_S = {VSIGN: 0.6, THUMB: 0.6, POINT: 0.8}
CALL, CALL_S = "call", 0.8   # two thumbs up
LOST_S = 0.30               # keep a hand this long after the camera loses it
JUMP = 0.20                 # a larger step in one frame is a tracking error
MATCH_DIST = 0.35
MAX_TURN = math.radians(35) # the same, for rotation in one frame

# PRISM limits: full speed above HIGH, at least FLOOR of the motion below it.
FLOOR = 0.2
HIGH_MOVE, HIGH_TURN, HIGH_DEPTH = 0.12, math.radians(35), 0.25     # per second

# A held part follows the turn of the wrist only while the hand turns more than it moves.
TURN_ARM = 0.2              # image heights: a turn of 1 rad counts as a move of this length
CARRY_TAU = 0.15

SPIN_MIN, SPIN_MAX, SPIN_TAU = math.radians(70), math.radians(400), 0.9
CLAP_NEAR, CLAP_FAR, CLAP_S = 0.33, 0.60, 0.7


@dataclass
class Command:
    """One step in view space: x right, y up, z toward the viewer."""
    turn: tuple = rot.IDENTITY      # rotation of the model
    pan_x: float = 0.0              # view heights
    pan_y: float = 0.0
    zoom: float = 1.0               # > 1 makes the model larger
    hold: bool = False              # a new hold starts: choose the rotation centre
    explode: float = 0.0            # change of the explode factor
    collapse: bool = False
    fit: bool = False
    home: bool = False
    focus: Optional[tuple] = None   # view position (0..1, 0..1, y up) to centre on
    pick: Optional[tuple] = None    # take the part at this view position
    part: tuple = (0.0, 0.0, 0.0)   # motion of the taken part, view heights
    drop: bool = False
    call: bool = False              # two thumbs up: call the assistant
    # One hand on a linked part. The CAD program decides: if there is a linked part at the grab
    # position, it moves that part and ignores the view motion above until the release.
    grab: Optional[tuple] = None        # view position where a one-hand hold starts
    carry: Optional[tuple] = None       # (view x, view y, view heights toward the viewer), absolute
    carry_turn: Optional[tuple] = None  # hand turn since the grab, view space
    turning: bool = False               # the hand turns more than it moves
    release: str = ""                   # "open": the hand opened; "two": a second hand joined

    def is_empty(self) -> bool:
        return self == Command()

    def merge(self, o: "Command") -> None:
        if o.turn != rot.IDENTITY:
            self.turn = rot.qnorm(rot.qmul(o.turn, self.turn))
        self.pan_x += o.pan_x
        self.pan_y += o.pan_y
        self.zoom *= o.zoom
        self.hold = self.hold or o.hold
        self.explode = 0.0 if o.collapse else self.explode + o.explode
        self.collapse = self.collapse or o.collapse
        self.fit = self.fit or o.fit
        self.home = self.home or o.home
        self.focus = o.focus or self.focus
        if o.pick:
            self.pick, self.part, self.drop = o.pick, (0.0, 0.0, 0.0), False
        self.part = tuple(a + b for a, b in zip(self.part, o.part))
        self.drop = self.drop or o.drop
        self.call = self.call or o.call
        if o.grab:
            self.grab, self.carry, self.carry_turn, self.release = o.grab, None, None, ""
        if o.carry:                                 # absolute values: the last one counts
            self.carry, self.carry_turn, self.turning = o.carry, o.carry_turn, o.turning
        self.release = o.release or self.release


class OneEuro:
    """1 euro filter (Casiez et al., CHI 2012): smooth when slow, fast when quick."""

    def __init__(self, min_cutoff, beta, d_cutoff=1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.x = None
        self.dx = 0.0

    @staticmethod
    def alpha(cutoff, dt):
        r = 2 * math.pi * cutoff * dt
        return r / (r + 1)

    def __call__(self, x: float, dt: float) -> float:
        if self.x is None:
            self.x = x
            return x
        dt = max(dt, 1e-3)
        self.dx += self.alpha(self.d_cutoff, dt) * ((x - self.x) / dt - self.dx)
        self.x += self.alpha(self.min_cutoff + self.beta * abs(self.dx), dt) * (x - self.x)
        return self.x


class TurnFilter:
    """The same filter for a rotation."""

    def __init__(self, min_cutoff=1.2, beta=0.9):
        self.min_cutoff, self.beta = min_cutoff, beta
        self.q = rot.IDENTITY
        self.speed = 0.0

    def __call__(self, q, dt):
        dt = max(dt, 1e-3)
        diff = rot.qmul(q, rot.qconj(self.q))
        self.speed += OneEuro.alpha(1.0, dt) * (rot.angle(diff) / dt - self.speed)
        k = OneEuro.alpha(self.min_cutoff + self.beta * self.speed, dt)
        self.q = rot.qnorm(rot.qmul(rot.scaled(diff, k), self.q))
        return self.q


def fine(delta: float, dt: float, high: float) -> float:
    """PRISM gain for a step of this size."""
    return max(FLOOR, min(1.0, abs(delta) / max(dt, 1e-3) / high))


@dataclass
class Track:
    seen: float
    x: float = 0.0
    y: float = 0.0
    depth: float = 0.5
    tip: tuple = (0.0, 0.0)
    shape: str = OPEN           # confirmed shape
    raw: str = OPEN
    raw_since: float = 0.0
    since: float = 0.0          # time of the confirmed shape
    ready: bool = False         # the hand was open: a hold can start
    visible: bool = True
    open_bend: float = 30.0     # finger bend of this person's open hand
    base: tuple = ()            # palm at the start of the rotation measurement
    bad: int = 0
    turn: TurnFilter = field(default_factory=TurnFilter)
    raw_turn: tuple = rot.IDENTITY
    filters: tuple = field(default_factory=lambda: (
        OneEuro(1.6, 6.0), OneEuro(1.6, 6.0), OneEuro(0.9, 2.5),
        OneEuro(1.6, 6.0), OneEuro(1.6, 6.0)))

    @property
    def grab_on(self) -> float:
        """A hold starts when the fingers close 20 degrees more than the usual open hand."""
        return max(32.0, min(50.0, self.open_bend + 20.0))

    def update(self, h: HandObs, t: float):
        dt = t - self.seen
        if h.shape == OPEN:
            self.open_bend = min(h.bend, self.open_bend + 6.0 * dt)
        fx, fy, fz, tx, ty = self.filters
        self.x, self.y = fx(h.x, dt), fy(h.y, dt)
        self.depth = math.exp(fz(math.log(max(h.depth, 0.05)), dt))
        self.tip = tx(h.tip[0], dt), ty(h.tip[1], dt)
        if h.palm:
            self._rotate(h.palm, dt)
        self.seen, self.visible = t, True
        if h.shape != self.raw:
            self.raw, self.raw_since = h.shape, t
        if self.raw != self.shape and t - self.raw_since >= CONFIRM_S:
            if self.raw in (GRAB, PINCH) and not self.ready:
                return                      # it came into view closed: open it first
            self.shape, self.since = self.raw, t
        if self.shape not in (GRAB, PINCH) and self.raw == self.shape:
            self.ready = True

    def _rotate(self, palm, dt):
        if not self.base:
            self.base = palm
            return
        q = turn(self.base, palm)
        if rot.angle(rot.qmul(q, rot.qconj(self.raw_turn))) > MAX_TURN:
            self.bad += 1
            if self.bad < 5:
                return                      # a wrong frame
            self.base = palm                # a real change of the estimate: go on from here
            self.turn = TurnFilter()
            q = rot.IDENTITY
        self.bad = 0
        self.raw_turn = q
        self.turn(q, dt)

    @property
    def steady(self) -> bool:
        return self.visible and self.raw == self.shape and self.bad == 0


class GestureEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.aspect = 4 / 3         # picture width / height; observe() sets the real value
        self.reset()

    def reset(self):
        self.tracks: List[Track] = []
        self.mode = IDLE
        self.progress, self.sign = 0.0, None    # a sign that is held
        self._hold = ()             # tracks that hold the model
        self._next, self._next_since = (), 0.0
        self._ref = None
        self._part = None           # track that holds a part
        self._part_ref = None
        self._pair = ()             # tracks that pull the parts apart
        self._pair_ref = None
        self._release_all = False   # both pinches must open before a one-hand pinch
        self._sign_done = False
        self._call = 0              # 1: two thumbs are up, 2: the call is done
        self._spin = None           # angular velocity, rad/s
        self.part_held = False      # the CAD program holds a part: do not throw the model
        self._carry = None          # [x, y, z, turn, move speed, turn speed, turning]
        self._history = deque(maxlen=12)
        self._open_dist = deque(maxlen=60)
        self._t = None

    # -- tracking ----------------------------------------------------------
    def _context(self, x: float, y: float):
        """(last shape, grab limit) of the hand that was near this position."""
        near = [k for k in self.tracks if math.hypot(k.x - x, k.y - y) < MATCH_DIST]
        if not near:
            return OPEN, GRAB_ON
        k = min(near, key=lambda k: math.hypot(k.x - x, k.y - y))
        return k.raw, k.grab_on

    def observe(self, image, world, width, height) -> HandObs:
        self.aspect = width / height
        return observe(image, world, width, height, self._context)

    def _track(self, hands: List[HandObs], t: float):
        for k in self.tracks:
            k.visible = False
        pairs = sorted(((math.hypot(k.x - h.x, k.y - h.y), i, j)
                        for i, k in enumerate(self.tracks) for j, h in enumerate(hands)))
        used_k, used_h = set(), set()
        for dist, i, j in pairs:
            if dist > MATCH_DIST or i in used_k or j in used_h:
                continue
            used_k.add(i)
            used_h.add(j)
            k = self.tracks[i]
            if dist > JUMP:                     # tracking error: go on without a step
                k.filters = Track(t).filters
                self._ref = self._part_ref = self._pair_ref = None
            k.update(hands[j], t)
        self.tracks = [k for k in self.tracks if t - k.seen <= LOST_S]
        for j, h in enumerate(hands):
            if j not in used_h and len(self.tracks) < 2:
                k = Track(t, raw=h.shape, raw_since=t)
                k.update(h, t)
                self.tracks.append(k)

    # -- main --------------------------------------------------------------
    def update(self, hands: List[HandObs], t: float, allow_start: bool = True) -> Command:
        dt = 1 / 30 if self._t is None else max(t - self._t, 1e-3)
        self._t = t
        self._track(hands, t)
        cmd = Command()
        self.mode = IDLE
        if any(k.shape in (GRAB, PINCH) for k in self.tracks):
            self._spin = None                   # a hand catches the model
        self._model(cmd, t, dt, allow_start)
        self._pinches(cmd, t, dt, allow_start)
        self._signs(cmd, t)
        self._clap(cmd, t)
        if self._spin is not None:
            speed = math.sqrt(sum(v * v for v in self._spin))
            if speed < math.radians(4):
                self._spin = None
            else:
                cmd.turn = rot.from_rotvec([v * dt for v in self._spin])
                self._spin = [v * math.exp(-dt / SPIN_TAU) for v in self._spin]
                if self.mode == IDLE:
                    self.mode = SPIN
        return cmd

    # -- hold the model ----------------------------------------------------
    def _model(self, cmd, t, dt, allow_start):
        grabs = tuple(k for k in self.tracks if k.shape == GRAB)
        if not grabs:
            if len(self._hold) == 1:
                self._throw(t)
            self._let_go(cmd, "open")
            self._hold, self._next, self._ref = (), (), None
            return
        if [id(k) for k in grabs] != [id(k) for k in self._hold]:
            if [id(k) for k in grabs] != [id(k) for k in self._next]:
                self._next, self._next_since = grabs, t
            if not self._hold and not allow_start:
                self._next_since = t
                return
            wait = TWO_TO_ONE_S if len(self._hold) > len(grabs) else \
                START_S if len(grabs) == 1 else 0.0
            self._ref = None
            if t - self._next_since < wait:
                return
            cmd.hold = not self._hold
            self._let_go(cmd, "two")
            if cmd.hold and len(grabs) == 1 and self.cfg.grab_parts:
                k = grabs[0]
                cmd.grab = self._view_position((k.x, k.y))
                self._carry = [*cmd.grab, 0.0, rot.IDENTITY, 0.0, 0.0, False]
            self._hold = grabs
            self._history.clear()
        self.mode = HOLD if len(grabs) == 1 else HOLD2
        if not all(k.steady for k in grabs):    # a hand opens or is hidden: freeze
            self._ref = None
            return
        now = self._pose(grabs)
        if self._ref is not None:
            self._follow(cmd, self._ref, now, dt, t)
        self._ref = now

    def _pose(self, grabs):
        """(centre x, y, log of the size value, hand turns, bar)"""
        if len(grabs) == 1:
            k = grabs[0]
            return k.x, k.y, -math.log(k.depth), (k.turn.q,), None
        a, b = sorted(grabs, key=lambda k: k.x)
        f = 1 / (FOCAL * self.aspect)           # metres per (image height x metre of depth)
        bar = np.array([b.x * b.depth * f - a.x * a.depth * f,
                        b.y * b.depth * f - a.y * a.depth * f, b.depth - a.depth])
        return ((a.x + b.x) / 2, (a.y + b.y) / 2,
                math.log(max(float(np.linalg.norm(bar)), 0.03)), (a.turn.q, b.turn.q), bar)

    def _let_go(self, cmd, why):
        if self._carry:
            cmd.release, self._carry = why, None

    def _carry_on(self, cmd, dx, dy, dz, q, dt):
        """The part stays under the hand cursor, so there is no fine motion here."""
        c = self._carry
        c[0] += dx / self.aspect / 0.75
        c[1] += dy / 0.75
        c[2] += dz
        c[3] = rot.qnorm(rot.qmul(rot.scaled(q, self.cfg.turn_gain), c[3]))
        k = 1 - math.exp(-dt / CARRY_TAU)
        c[4] += k * (math.hypot(dx, dy) / dt - c[4])
        c[5] += k * (rot.angle(q) * TURN_ARM / dt - c[5])
        if max(c[4], c[5]) > 0.05:              # a hand that rests does not change the mode
            c[6] = c[5] > c[4] * (0.7 if c[6] else 1.5)
        cmd.carry, cmd.carry_turn, cmd.turning = tuple(c[:3]), c[3], c[6]

    def _follow(self, cmd, old, new, dt, t):
        c, s = self.cfg, self.cfg.sensitivity
        dx, dy = new[0] - old[0], new[1] - old[1]
        k = c.move_gain * s * fine(math.hypot(dx, dy), dt, HIGH_MOVE)
        cmd.pan_x, cmd.pan_y = dx * k, dy * k

        turns = [rot.qnorm(rot.qmul(q, rot.qconj(p))) for p, q in zip(old[3], new[3])]
        if new[4] is None:
            q, gain = turns[0], c.turn_gain
            if self._carry:
                self._carry_on(cmd, dx, dy, old[2] - new[2], q, dt)
            ds = (new[2] - old[2]) * c.depth_gain * (-1 if c.invert_depth else 1)
            ds *= fine(new[2] - old[2], dt, HIGH_DEPTH)
        else:
            q, gain = rot.between(old[4], new[4]), 1.0
            axis = new[4] / np.linalg.norm(new[4])      # both wrists turn about the bar
            twist = sum(float(np.dot(rot.to_rotvec(v), axis)) for v in turns) / 2
            q = rot.qmul(rot.from_rotvec(axis * twist * c.turn_gain), q)
            ds = (new[2] - old[2]) * c.stretch_gain
        angle = rot.angle(q)
        q = rot.scaled(q, gain * s * fine(angle, dt, HIGH_TURN))
        cmd.turn = rot.qnorm(q)
        cmd.zoom = math.exp(max(-0.5, min(0.5, ds * s)))
        self._history.append((t, dt, rot.to_rotvec(q)))

    def _throw(self, t):
        """The model keeps the speed from just before the fingers opened."""
        if not self.cfg.inertia or self.part_held:
            return
        steps = [(d, v) for (s, d, v) in self._history if 0.10 <= t - s <= 0.28]
        span = sum(d for d, _ in steps)
        if span < 0.06:
            return
        w = [sum(v[i] for _, v in steps) / span for i in range(3)]
        speed = math.sqrt(sum(v * v for v in w))
        if speed > SPIN_MIN:
            k = min(1.0, SPIN_MAX / speed)
            self._spin = [v * k for v in w]

    # -- parts -------------------------------------------------------------
    def _view_position(self, p):
        """Camera position -> view position 0..1. The middle 75 % of the picture is enough."""
        u = 0.5 + p[0] / self.aspect / 0.75
        v = 0.5 + p[1] / 0.75
        return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))

    def _pinches(self, cmd, t, dt, allow_start):
        pinches = tuple(k for k in self.tracks if k.shape == PINCH)
        s = self.cfg.sensitivity
        if len(pinches) == 2:
            if self._part:
                cmd.drop, self._part = True, None
            self._release_all = True
            self.mode = EXPLODE
            if not all(k.steady for k in pinches):
                self._pair_ref = None
                return
            a, b = pinches
            now = math.hypot(a.x - b.x, a.y - b.y)
            if self._pair_ref is not None:
                cmd.explode = (now - self._pair_ref) * self.cfg.explode_gain * s
            self._pair_ref = now
            return
        self._pair_ref = None
        if not pinches:
            self._release_all = False
            if self._part:
                cmd.drop, self._part = True, None
            return
        k = pinches[0]
        if self._release_all:
            return
        if self._part is not k:
            if self._part or t - k.since < START_S or not allow_start:
                return
            self._part, self._part_ref = k, None
            cmd.pick = self._view_position(k.tip)
        if self.mode == IDLE:
            self.mode = PART
        if not k.steady:
            self._part_ref = None
            return
        now = (k.tip[0], k.tip[1], math.log(k.depth))
        if self._part_ref:
            d = [b - a for a, b in zip(self._part_ref, now)]
            g = 1 / 0.75 * s * fine(math.hypot(d[0], d[1]), dt, HIGH_MOVE)
            z = d[2] * fine(d[2], dt, HIGH_DEPTH) * s
            cmd.part = (d[0] * g, d[1] * g, z)
        self._part_ref = now

    # -- signs -------------------------------------------------------------
    def _signs(self, cmd, t):
        self.progress, self.sign = 0.0, None
        signs = [k for k in self.tracks if k.shape in SIGN_S]
        thumbs = sum(k.shape == THUMB for k in signs)
        if thumbs == 2:
            self._call = self._call or 1
            if self._call == 1 and all(k.visible for k in signs):
                self.sign = CALL
                self.progress = min((t - max(k.since for k in signs)) / CALL_S, 1.0)
                if self.progress >= 1.0:
                    self._call, cmd.call = 2, True
            return
        if thumbs and self._call:               # one hand goes down first: not the one-hand sign
            return
        self._call = 0
        busy = any(k.shape in (GRAB, PINCH) for k in self.tracks)
        if len(signs) != 1 or busy:
            self._sign_done = False
            return
        k = signs[0]
        if not k.visible:                       # the camera lost it for a moment
            return
        if k.shape == POINT:
            self.mode = AIM
        if self._sign_done == k.shape:
            return
        self._sign_done = False
        self.sign = k.shape
        self.progress = min((t - k.since) / SIGN_S[k.shape], 1.0)
        if self.progress >= 1.0:
            self._sign_done = k.shape
            if k.shape == VSIGN:
                cmd.fit = True
            elif k.shape == THUMB:
                cmd.home = True
            else:
                cmd.focus = self._view_position(k.tip)

    def _clap(self, cmd, t):
        """Two open hands come together fast: assemble all parts."""
        a = self.tracks
        if len(a) == 2 and all(k.shape == OPEN for k in a):
            d = math.hypot(a[0].x - a[1].x, a[0].y - a[1].y)
            self._open_dist.append((t, d))
            if d < CLAP_NEAR and any(t - s < CLAP_S and e > CLAP_FAR for s, e in self._open_dist):
                cmd.collapse = True
                self._open_dist.clear()
        elif any(k.shape != OPEN for k in a):
            self._open_dist.clear()

    # -- for the display ---------------------------------------------------
    def cursors(self):
        """[(x, y, shape)] in view positions, for the overlay in the CAD window."""
        out = []
        for k in self.tracks:
            if k.visible:
                p = k.tip if k.shape in (PINCH, POINT) else (k.x, k.y)
                out.append((*self._view_position(p), k.shape))
        return out
