"""Moves a linkage when a hand pulls one part. NumPy only: the Blender add-on uses this file too.

Each group of parts that is rigid together is one body. Its state is a rigid transform from the
position at the start of the hold. The joints are exact constraints: a step goes to the hand as
near as it can inside the free motion of the joints (null-space Gauss-Newton).
"""
import math
import time
from dataclasses import dataclass, field

import numpy as np

WORLD = -1
STEPS, SETTLE = 12, 8
TIGHT = 1e-6            # permitted joint error / linkage size
DAMP = 1e-6
BUDGET = 0.02           # seconds: a large linkage goes on in the next step


def skew(v):
    return np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0.0]])


def exp(w):
    a = math.sqrt(float(w @ w))
    k = skew(w)
    if a < 1e-8:
        return np.eye(3) + k
    return np.eye(3) + math.sin(a) / a * k + (1 - math.cos(a)) / (a * a) * k @ k


def log(r):
    """Rotation vector of a rotation matrix."""
    v = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]]) / 2
    s, c = math.sqrt(float(v @ v)), (np.trace(r) - 1) / 2
    a = math.atan2(s, c)
    if s > 1e-6:
        return v * a / s
    if c > 0:
        return v
    m = (r + np.eye(3)) / 2                     # half a turn
    i = int(np.argmax(np.diag(m)))
    return m[i] / math.sqrt(max(m[i, i], 1e-12)) * math.pi


def unit(v):
    v = np.asarray(v, float)
    return v / max(float(np.linalg.norm(v)), 1e-12)


def side_axes(z):
    """Two directions p, q with p x q = z."""
    p = unit(np.cross(z, np.eye(3)[int(np.argmin(np.abs(z)))]))
    return p, np.cross(z, p)


def turn_matrix(q):
    """Quaternion (w, x, y, z) -> matrix."""
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


@dataclass
class Joint:
    """All values are in world space at the start of the hold. Limits count from there."""
    a: int                                      # body, or WORLD
    b: int
    anchor: object
    axes: object = field(default_factory=lambda: np.eye(3))     # columns; they move with a
    lock_move: tuple = (True, True, True)
    move_limits: dict = field(default_factory=dict)             # axis number -> (low, high)
    fixed_turn: bool = False
    turn_axis: object = None                    # the only free axis
    turn_limits: object = None                  # (low, high), radians
    pairs: tuple = ()                           # (direction on a, direction on b): constant angle


class LinkSolver:
    def __init__(self, joints, count, held, point, size):
        """held: body in the hand. point: where the hand holds it. size: length scale."""
        self.joints, self.count, self.held = joints, count, held
        self.point, self.size = np.asarray(point, float), max(float(size), 1e-9)
        self.r = [np.eye(3) for _ in range(count)]
        self.t = [np.zeros(3) for _ in range(count)]
        near = [[] for _ in range(count)]
        for j in joints:
            j.anchor, j.axes = np.asarray(j.anchor, float), np.asarray(j.axes, float)
            for i in (j.a, j.b):
                if i != WORLD:
                    near[i].append(j.anchor)
        self.centre = [np.mean(n, axis=0) if n else self.point for n in near]
        self.pairs = []
        for j in joints:
            pairs = list(j.pairs)
            if j.turn_axis is not None:
                j.turn_axis = unit(j.turn_axis)
                pairs += [(p, j.turn_axis) for p in side_axes(j.turn_axis)]
            self.pairs.append([(unit(u), unit(w), float(unit(u) @ unit(w))) for u, w in pairs])
        self.angles = [0.0] * len(joints)

    # -- state -------------------------------------------------------------
    def _body(self, i):
        return (np.eye(3), np.zeros(3)) if i == WORLD else (self.r[i], self.t[i])

    def held_point(self):
        r, t = self._body(self.held)
        return r @ self.point + t

    def held_turn(self):
        return self._body(self.held)[0]

    def _centre(self, i):
        return self.r[i] @ self.centre[i] + self.t[i]

    def _move(self, x):
        for i in range(self.count):
            v, w = x[6 * i:6 * i + 3] * self.size, x[6 * i + 3:6 * i + 6]
            d, c = exp(w), self._centre(i)
            self.r[i], self.t[i] = d @ self.r[i], d @ (self.t[i] - c) + c + v
            u, _, vt = np.linalg.svd(self.r[i])         # no rounding errors over a long hold
            self.r[i] = u @ vt

    def _angle(self, n, j, ra, rb):
        p, q = side_axes(j.turn_axis)
        now = math.atan2(float((rb @ p) @ (ra @ q)), float((rb @ p) @ (ra @ p)))
        old = self.angles[n]
        return old + (now - old + math.pi) % (2 * math.pi) - math.pi

    # -- equations ---------------------------------------------------------
    def _joints(self):
        """(J, error): one row for each direction that the joints do not permit."""
        rows, errors = [], []

        def add(a, b, va, wa, vb, wb, c):
            row = np.zeros(6 * self.count)
            if a != WORLD:
                row[6 * a:6 * a + 3], row[6 * a + 3:6 * a + 6] = va, wa
            if b != WORLD:
                row[6 * b:6 * b + 3], row[6 * b + 3:6 * b + 6] = vb, wb
            rows.append(row)
            errors.append(c)

        zero, size = np.zeros(3), self.size
        for n, j in enumerate(self.joints):
            (ra, ta), (rb, tb) = self._body(j.a), self._body(j.b)
            xa, xb = ra @ j.anchor + ta, rb @ j.anchor + tb
            arm_a = zero if j.a == WORLD else xa - self._centre(j.a)
            arm_b = zero if j.b == WORLD else xb - self._centre(j.b)
            gap = xb - xa
            for k in range(3):
                u = ra @ j.axes[:, k]
                s = float(u @ gap)
                if not j.lock_move[k]:
                    low, high = j.move_limits.get(k, (-math.inf, math.inf))
                    if low <= s <= high:
                        continue
                    s -= low if s < low else high
                add(j.a, j.b, -u, (np.cross(u, gap) - np.cross(arm_a, u)) / size,
                    u, np.cross(arm_b, u) / size, s / size)
            if j.fixed_turn:
                c = log(rb @ ra.T)
                for k in range(3):
                    add(j.a, j.b, zero, -np.eye(3)[k], zero, np.eye(3)[k], c[k])
            for u0, w0, c0 in self.pairs[n]:
                u, w = ra @ u0, rb @ w0
                d = np.cross(w, u)
                add(j.a, j.b, zero, -d, zero, d, float(u @ w) - c0)
            if j.turn_axis is not None and j.turn_limits:
                angle, (low, high) = self._angle(n, j, ra, rb), j.turn_limits
                if not low <= angle <= high:
                    z = ra @ j.turn_axis
                    add(j.a, j.b, zero, -z, zero, z, angle - (low if angle < low else high))
        return np.array(rows).reshape(-1, 6 * self.count), np.array(errors)

    def _joint_step(self):
        """(step that closes the joints, base of the motion that they permit, error)"""
        j, c = self._joints()
        n = 6 * self.count
        if not len(c):
            return np.zeros(n), np.eye(n), 0.0
        u, s, vt = np.linalg.svd(j, full_matrices=True)
        rank = int((s > max(s[0], 1.0) * 1e-5).sum())
        close = -vt[:rank].T @ ((u[:, :rank].T @ c) / s[:rank])
        return close, vt[rank:].T, float(np.abs(c).max())

    def _hand(self, point, turn):
        """((J, error) of the position, (J, error) of the turn) of the held part"""
        r, t = self._body(self.held)
        x = r @ self.point + t
        arm = x - self._centre(self.held)
        move, spin = (point - x) / self.size, log(turn @ r.T)
        for v, top in ((move, 0.25), (spin, 0.4)):
            n = float(np.linalg.norm(v))
            if n > top:
                v *= top / n
        i, j = 6 * self.held, np.zeros((6, 6 * self.count))
        j[:3, i:i + 3] = np.eye(3)
        j[:3, i + 3:i + 6] = -skew(arm) / self.size
        j[3:, i + 3:i + 6] = np.eye(3)
        return (j[:3], move), (j[3:], spin)

    @staticmethod
    def _toward(m, want):
        """(damped step, base of the motion that does not change this value)"""
        u, s, vt = np.linalg.svd(m, full_matrices=True)
        k = s / (s * s + DAMP)
        return vt[:len(s)].T @ (k * (u[:, :len(s)].T @ want)), vt[int((s > 1e-4).sum()):].T

    @staticmethod
    def _limit(x):
        top = float(np.abs(x).max()) if len(x) else 0.0
        return x * (0.5 / top) if top > 0.5 else x

    def solve(self, point, turn, turning=False) -> bool:
        """Goes toward the hand. False: the joints do not permit it, nothing moved.

        The position comes first and the turn uses the freedom that is left. With turning=True
        it is the other way round.
        """
        end = time.perf_counter() + BUDGET
        saved = list(self.r), list(self.t)
        point, turn = np.asarray(point, float), np.asarray(turn, float)
        for _ in range(STEPS):
            close, free, _ = self._joint_step()
            goals = self._hand(point, turn)
            for j, want in reversed(goals) if turning else goals:
                if not free.shape[1]:
                    break
                y, rest = self._toward(j @ free, want - j @ close)
                close, free = close + free @ y, free @ rest
            self._move(self._limit(close))
            if float(np.abs(close).max()) < 1e-6 or time.perf_counter() > end:
                break
        for _ in range(SETTLE):
            close, _, error = self._joint_step()
            if error < TIGHT / 10:
                break
            self._move(self._limit(close))
        if self._joint_step()[2] > TIGHT:
            self.r, self.t = saved
            return False
        for n, j in enumerate(self.joints):
            if j.turn_axis is not None:
                self.angles[n] = self._angle(n, j, self._body(j.a)[0], self._body(j.b)[0])
        return True


class HandTarget:
    """Hand position and turn -> target for the held part.

    A crank cannot follow both the position and the angle of the hand. The part follows what the
    hand does more of. When that changes, the other one starts again from the real part.
    """

    def __init__(self, raw_point, held_point):
        self.slip = np.asarray(held_point, float) - raw_point
        self.turning = False
        self.turn0, self.part0 = np.eye(3), None

    def update(self, raw_point, turn, turning, held_point, held_turn):
        if self.part0 is None:
            self.part0 = np.array(held_turn)
        if turning != self.turning:
            self.turning = turning
            if turning:
                self.turn0, self.part0 = np.array(turn), np.array(held_turn)
            else:
                self.slip = np.asarray(held_point, float) - raw_point
        return raw_point + self.slip, turn @ self.turn0.T @ self.part0
