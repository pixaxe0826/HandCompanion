"""Finds the links that the user made between Blender objects.

Links: parent/child between shapes (transform locks on the child make it a joint; without locks
the two move together) and Rigid Body Constraints (Fixed, Point, Hinge, Slider, Piston, Generic).
This file does not import bpy, so the tests can use simple stand-ins for the objects.
"""
import math

import numpy as np

from .link_solver import WORLD, Joint, LinkSolver, unit

SHAPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
REST = "hcc_rest"           # on the constraint object: its place on both parts, for the limits


def mat(m):
    return np.array([[float(v) for v in row] for row in m])


def rigid(m):
    """The matrix without scale."""
    out = np.eye(4)
    out[:3, :3] = np.stack([unit(m[:3, k]) for k in range(3)], axis=1)
    out[:3, 3] = m[:3, 3]
    return out


def driven(o):
    """A constraint puts this object in its place, so a hand cannot."""
    return any(not c.mute and c.influence > 0 and not c.type.startswith("LIMIT")
               for c in o.constraints)


def box(o):
    w = mat(o.matrix_world)
    p = np.array([w[:3, :3] @ np.array(list(c), float) + w[:3, 3] for c in o.bound_box])
    return p.min(axis=0), p.max(axis=0)


class Linkage:
    """All parts that can move with the held part."""

    def __init__(self, solver, members, parent_of, world):
        self.solver, self.members = solver, members     # members: [(object, body)]
        self.parent_of, self.world = parent_of, world
        self.body = {o.name: i for o, i in members}
        self.rests = []                         # [(constraint object, value for REST)]

    def remember(self):
        """Stores where the limits count from. Call this when the hand takes the part."""
        for empty, value in self.rests:
            empty[REST] = value

    def _moved(self, i):
        m = np.eye(4)
        if i != WORLD:
            m[:3, :3], m[:3, 3] = self.solver.r[i], self.solver.t[i]
        return m

    def results(self):
        """[(object, location, 3x3 rotation)] for the transform channels of each object."""
        out = []
        for o, i in self.members:
            up = self.body.get(self.parent_of.get(o.name), WORLD)
            if up == i:
                continue                                # it moves with its parent
            world, basis = self.world[o.name]
            space = world @ np.linalg.inv(basis)        # parent space
            new = np.linalg.inv(self._moved(up) @ space) @ self._moved(i) @ world
            scale = np.array([math.copysign(max(abs(s), 1e-12), s) for s in o.scale])
            u, _, vt = np.linalg.svd(new[:3, :3] / scale)
            out.append((o, new[:3, 3], u @ vt))
        return out


def _parent_joint(o):
    """Joint between a child and its parent from the locks of the child, or None = rigid."""
    move, turn = [bool(v) for v in o.lock_location], [bool(v) for v in o.lock_rotation]
    if all(move + turn) or not any(move + turn):
        return None
    world, basis = mat(o.matrix_world), mat(o.matrix_basis)
    space = rigid(world @ np.linalg.inv(basis))[:3, :3]
    own = rigid(world)[:3, :3]
    j = Joint(0, 0, world[:3, 3], space, tuple(move))
    free = [k for k in range(3) if not turn[k]]
    order = o.rotation_mode if o.rotation_mode in ("XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX") \
        else "XYZ"
    first, _, last = ("XYZ".index(c) for c in order)
    if not free:
        j.fixed_turn = True
    elif len(free) == 1:
        k = free[0]
        middle = np.cross(space[:, last], own[:, first])
        j.turn_axis = own[:, k] if k == first else space[:, k] if k == last else \
            middle if np.linalg.norm(middle) > 1e-6 else space[:, k]
    elif len(free) == 2:
        on_a, on_b = {0: (2, 1), 1: (2, 0), 2: (1, 0)}[turn.index(True)]
        j.pairs = ((space[:, on_a], own[:, on_b]),)
    return j


def _limits(rbc, kind, k):
    """None = free, or (low, high)."""
    axis = "xyz"[k]
    if not getattr(rbc, "use_limit_%s_%s" % (kind, axis)):
        return None
    low = float(getattr(rbc, "limit_%s_%s_lower" % (kind, axis)))
    high = float(getattr(rbc, "limit_%s_%s_upper" % (kind, axis)))
    return (low, high) if low <= high else None         # low > high means free in Bullet


def _travel(empty, frame, a, b, rests):
    """(move on x, y, z; turn vector) of part b since the constraint was first used."""
    wa = np.eye(4) if a is None else rigid(mat(a.matrix_world))
    wb = np.eye(4) if b is None else rigid(mat(b.matrix_world))
    rest = empty.get(REST)
    if rest is not None and len(rest) == 32:
        ra, rb = np.array(list(rest), float).reshape(2, 4, 4)
        if np.allclose(wa @ ra, frame, atol=1e-3):
            m = np.linalg.inv(frame) @ wb @ rb
            return m[:3, 3], m[:3, :3]
    rests.append((empty, [float(v) for v in np.concatenate(
        [np.linalg.inv(wa) @ frame, np.linalg.inv(wb) @ frame]).ravel()]))
    return np.zeros(3), np.eye(3)


def _constraint_joint(empty, rests):
    """Joint from a Rigid Body Constraint, or None = rigid."""
    rbc = empty.rigid_body_constraint
    kind = rbc.type
    if kind == "FIXED":
        return None
    frame = rigid(mat(empty.matrix_world))
    j = Joint(0, 0, frame[:3, 3], frame[:3, :3])
    if kind == "POINT":
        return j
    moved, turned = _travel(empty, frame, rbc.object1, rbc.object2, rests)
    lin = [_limits(rbc, "lin", k) for k in range(3)]
    ang = [_limits(rbc, "ang", k) for k in range(3)]
    if kind == "HINGE":
        lin, free = [(0, 0)] * 3, [2]
    elif kind in ("SLIDER", "PISTON"):
        lin, free = [lin[0], (0, 0), (0, 0)], [0] if kind == "PISTON" else []
    else:
        free = [k for k in range(3) if ang[k] is None or ang[k][1] - ang[k][0] > 1e-6]
    j.lock_move = tuple(v is not None and v[1] - v[0] <= 1e-6 for v in lin)
    j.move_limits = {k: (v[0] - moved[k], v[1] - moved[k])
                     for k, v in enumerate(lin) if v is not None and not j.lock_move[k]}
    if not free:
        j.fixed_turn = True
    elif len(free) == 1:
        k = free[0]
        j.turn_axis = frame[:3, k]
        if ang[k] is not None:
            p, q = (k + 1) % 3, (k + 2) % 3
            now = math.atan2(turned[q, p], turned[p, p])
            low, high = ang[k]
            if kind != "PISTON":             # Bullet counts the turn of object 1 here
                low, high = -high, -low
            j.turn_limits = (low - now, high - now)
    elif len(free) == 2:
        locked = next(k for k in range(3) if k not in free)
        on_a, on_b = {0: (2, 1), 1: (2, 0), 2: (1, 0)}[locked]
        j.pairs = ((frame[:3, on_a], frame[:3, on_b]),)
    return j


def _rigid_constraints(objects):
    for e in objects:
        rbc = e.rigid_body_constraint
        if rbc and rbc.enabled and rbc.type != "MOTOR" and (rbc.object1 or rbc.object2):
            yield e, rbc


def build(objects, held, point):
    """The linkage that moves when a hand takes the object `held` at the world position `point`.

    None: the object has no link, or it is fixed. Then the hand holds the whole model.
    """
    objects = list(objects)
    constraints = list(_rigid_constraints(objects))
    parts = {o.name: o for o in objects if o.type in SHAPES}
    for _, rbc in constraints:
        parts.update({o.name: o for o in (rbc.object1, rbc.object2) if o})
    parts = {n: o for n, o in parts.items() if not driven(o)}
    if held.name not in parts:
        return None

    parent_of, direct = {}, {}
    for o in objects:
        up, steps = o.parent, 0
        while up is not None and up.name not in parts:
            up, steps = up.parent, steps + 1
        if up is not None:
            parent_of[o.name], direct[o.name] = up.name, steps == 0

    # Rigid groups (union-find). WORLD is a group too.
    group = {n: n for n in parts}
    group[WORLD] = WORLD

    def find(n):
        while group[n] != n:
            n = group[n]
        return n

    def join(a, b):
        a, b = find(a), find(b)
        if a != b:
            if a == WORLD:
                a, b = b, a
            group[a] = b

    links, by_constraint, rests = [], set(), []
    for e, rbc in constraints:
        a, b = (o.name if o and o.name in parts else WORLD for o in (rbc.object1, rbc.object2))
        if a == b:
            continue
        by_constraint |= {(a, b), (b, a)}
        j = _constraint_joint(e, rests)
        if j is None:
            join(a, b)
        else:
            links.append((a, b, j))
    for n, o in parts.items():
        up = parent_of.get(n)
        body = getattr(o, "rigid_body", None)
        if body and body.type == "PASSIVE":
            join(n, WORLD)
        elif up is None and all(o.lock_location) and all(o.lock_rotation):
            join(n, WORLD)
        if up is None or (n, up) in by_constraint:
            continue
        j = _parent_joint(o) if direct[n] else None
        if j is None:
            join(up, n)
        else:
            links.append((up, n, j))

    links = [(find(a), find(b), j) for a, b, j in links]
    links = [v for v in links if v[0] != v[1]]
    mine = find(held.name)
    if mine == WORLD:
        return None
    near, grew, grounded = {mine}, True, False
    while grew:
        grew = False
        for a, b, _ in links:
            for p, q in ((a, b), (b, a)):
                if p in near and p != WORLD and q not in near:
                    near.add(q)
                    grew = True
    grounded = WORLD in near
    near.discard(WORLD)
    links = [v for v in links if v[0] in near or v[1] in near]
    names = [n for n in parts if find(n) in near]
    if len(names) == 1 and not links and not any(
            c.target is not None and c.target.name == held.name
            for o in objects for c in o.constraints if hasattr(c, "target") and not c.mute):
        return None                                     # a loose part without a link

    boxes = {n: box(parts[n]) for n in names}
    low = np.min([b[0] for b in boxes.values()], axis=0)
    high = np.max([b[1] for b in boxes.values()], axis=0)
    if links and not grounded:
        # Nobody said which part stays. Use the largest one from the top of the hierarchy.
        size = {}
        for n in names:
            if n not in parent_of:
                size[find(n)] = size.get(find(n), 0) + float(np.prod(boxes[n][1] - boxes[n][0]))
        base = max(size, key=size.get)
        if base == mine:                                # the hand holds it: all parts go along
            for g in near:
                join(g, mine)
            links, mine = [], find(mine)
            near = {mine}
        else:
            near.discard(base)
            links = [tuple(WORLD if g == base else g for g in v[:2]) + (v[2],) for v in links]
            names = [n for n in names if find(n) != base]

    number = {g: i for i, g in enumerate(sorted(near))}
    number[WORLD] = WORLD
    joints = []
    for a, b, j in links:
        j.a, j.b = number[a], number[b]
        joints.append(j)
    members = [(parts[n], number[find(n)]) for n in names]
    for e, rbc in constraints:                          # the joint goes along with its first part
        first = rbc.object1
        if first and e.name not in parent_of and first.name in parts and e.name not in parts:
            g = find(first.name)
            if g in number and g != WORLD:
                members.append((e, number[g]))
    solver = LinkSolver(joints, len(near), number[mine], point, np.linalg.norm(high - low))
    world = {o.name: (mat(o.matrix_world), mat(o.matrix_basis)) for o, _ in members}
    linkage = Linkage(solver, members, parent_of, world)
    linkage.rests = rests
    return linkage
