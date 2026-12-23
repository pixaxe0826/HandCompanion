"""Linkages with a known answer. Stand-ins replace the Blender objects."""
import math
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion import link_solver
from companion.link_graph import build
from companion.link_solver import HandTarget, exp, log

Z = np.array([0, 0, 1.0])
link_solver.BUDGET = 10             # the result must not depend on the speed of this computer


def euler(e):
    return exp(np.array([0, 0, e[2]])) @ exp(np.array([0, e[1], 0])) @ exp(np.array([e[0], 0, 0]))


class Obj(dict):
    """The transform rules of a Blender object: world = parent @ parent inverse @ basis."""

    def __init__(self, name, at=(0, 0, 0), turn=(0, 0, 0), size=(1, 1, 1), kind="MESH", parent=None,
                 scale=(1, 1, 1), locks="", body=None):
        super().__init__()
        self.name, self.type, self.parent, self.scale = name, kind, parent, scale
        self.location, self.r = np.array(at, float), euler(turn)
        self.inverse = np.linalg.inv(parent.matrix_world) if parent else np.eye(4)
        self.lock_location = ["lx" in locks, "ly" in locks, "lz" in locks]
        self.lock_rotation = ["rx" in locks, "ry" in locks, "rz" in locks]
        self.rotation_mode, self.constraints = "XYZ", []
        self.rigid_body = SimpleNamespace(type=body) if body else None
        self.rigid_body_constraint = None
        h = np.array(size) / 2
        self.bound_box = [(x, y, z) for x in (-h[0], h[0]) for y in (-h[1], h[1])
                          for z in (-h[2], h[2])]

    def __bool__(self):             # an empty dict is false, a Blender object is not
        return True

    @property
    def matrix_basis(self):
        m = np.eye(4)
        m[:3, :3], m[:3, 3] = self.r * np.array(self.scale), self.location
        return m

    @property
    def matrix_world(self):
        up = self.parent.matrix_world @ self.inverse if self.parent else np.eye(4)
        return up @ self.matrix_basis

    def at(self, local=(0, 0, 0)):
        return (self.matrix_world @ np.array([*local, 1.0]))[:3]


def joint(name, kind, a, b, at, turn=(0, 0, 0), **limits):
    e = Obj(name, at, turn, kind="EMPTY")
    values = {"%s_limit_%s_%s" % ("use", m, k): False for m in ("lin", "ang") for k in "xyz"}
    values.update({"limit_%s_%s_%s" % (m, k, s): 0.0 for m in ("lin", "ang") for k in "xyz"
                   for s in ("lower", "upper")})
    values.update(limits)
    e.rigid_body_constraint = SimpleNamespace(type=kind, object1=a, object2=b, enabled=True, **values)
    return e


def pull(objects, held, point, targets, turning=False):
    """The hand takes a part and goes along the targets: [(point, turn vector)]."""
    links = build(objects, held, point)
    assert links is not None
    links.remember()
    for p, w in targets:
        links.solver.solve(p, exp(np.array(w, float)), turning)
    for o, location, r in links.results():
        o.location, o.r = location, r
    return links


def crank_slider():
    """Crank 1, rod 3 along X. The pins turn about Z, the slider moves along X."""
    frame = Obj("Frame", (1, 0, -1), size=(8, 3, .5), body="PASSIVE")
    crank = Obj("Crank", (.5, 0, 0), size=(1, .2, .1))
    rod = Obj("Rod", (2.5, 0, 0), size=(3, .2, .1), scale=(1, 2, 1))
    slider = Obj("Slider", (4, 0, 0), size=(.5, .5, .5))
    return [frame, crank, rod, slider, joint("J0", "HINGE", frame, crank, (0, 0, 0)),
            joint("J1", "HINGE", crank, rod, (1, 0, 0)), joint("J2", "HINGE", rod, slider, (4, 0, 0)),
            joint("J3", "SLIDER", frame, slider, (4, 0, 0))]


def test_crank_turn_moves_the_slider_all_the_way_round():
    objects = crank_slider()
    crank, rod, slider = objects[1:4]
    start = [(np.array([math.cos(a), math.sin(a), 0]), (0, 0, 0))
             for a in np.linspace(0, 2 * math.pi, 73)]
    links = build(objects, crank, (1, 0, 0))
    seen = []
    for p, w in start:
        assert links.solver.solve(p, np.eye(3))
        for o, location, r in links.results():
            o.location, o.r = location, r
        a = math.atan2(p[1], p[0])
        want = math.cos(a) + math.sqrt(9 - math.sin(a) ** 2)
        assert slider.at() == pytest.approx((want, 0, 0), abs=1e-4)
        assert rod.at((-1.5, 0, 0)) == pytest.approx(p, abs=1e-4)           # the pin stays closed
        assert objects[5].at() == pytest.approx(p, abs=1e-4)                # and its constraint too
        seen.append(want)
    assert max(seen) - min(seen) == pytest.approx(2, abs=1e-3)
    assert objects[0].at() == pytest.approx((1, 0, -1))


def test_slider_pull_turns_the_crank():
    objects = crank_slider()
    crank, rod, slider = objects[1:4]
    pull(objects, crank, (1, 0, 0), [((math.cos(a), math.sin(a), 0), (0, 0, 0)) for a in (.3, .6)])
    s = slider.at()
    pull(objects, slider, s, [(s + (-d, .3, .2), (0, 0, 0)) for d in np.linspace(.1, .8, 8)])
    assert slider.at() == pytest.approx(s - (.8, 0, 0), abs=1e-4)           # not off its axis
    pin = crank.at((.5, 0, 0))
    assert np.linalg.norm(pin) == pytest.approx(1, abs=1e-5) and pin[1] > .6
    assert np.linalg.norm(slider.at() - pin) == pytest.approx(3, abs=1e-5)


def test_part_stops_at_the_end_of_its_reach_and_comes_back():
    objects = crank_slider()
    crank, slider = objects[1], objects[3]
    pull(objects, crank, (1, 0, 0), [((math.cos(a), math.sin(a), 0), (0, 0, 0)) for a in (.4, .8)])
    s = slider.at()
    pull(objects, slider, s, [(s + (d, 0, 0), (0, 0, 0)) for d in (1, 5, 20)])
    assert slider.at()[0] == pytest.approx(4, abs=.01)
    s = slider.at()
    pull(objects, crank, crank.at((.5, 0, 0)), [((math.cos(1), math.sin(1), 0), (0, 0, 0))] * 6)
    assert slider.at()[0] < 3.7


def test_hinge_limits_hold_over_two_grabs():
    base = Obj("Base", (0, 0, -1), size=(3, 3, 1), body="PASSIVE")
    lid = Obj("Lid", (1, 0, 0), size=(2, .1, .1))
    hinge = joint("H", "HINGE", base, lid, (0, 0, 0), use_limit_ang_z=True,
                  limit_ang_z_lower=-math.pi / 2, limit_ang_z_upper=0.0)      # sign: see Bullet
    way = [(1.5 * math.cos(a), 1.5 * math.sin(a), 0) for a in np.linspace(0, 1, 9)]
    pull([base, lid, hinge], lid, (1.5, 0, 0), [(p, (0, 0, 0)) for p in way])
    assert math.atan2(*lid.at()[1::-1]) == pytest.approx(1, abs=1e-3)
    way = [(1.5 * math.cos(a), 1.5 * math.sin(a), 0) for a in np.linspace(1, 2.6, 9)]
    pull([base, lid, hinge], lid, way[0], [(p, (0, 0, 0)) for p in way])
    assert math.atan2(*lid.at()[1::-1]) == pytest.approx(math.pi / 2, abs=.01)


def test_wrist_turn_turns_a_knob():
    base = Obj("Base", size=(3, 3, 1), body="PASSIVE")
    knob = Obj("Knob", (0, 0, 1), size=(1, 1, 1))
    objects = [base, knob, joint("H", "HINGE", base, knob, (0, 0, 1))]
    pull(objects, knob, (.4, .1, 1.5), [((.4, .1, 1.5), (.3 * a, 0, a)) for a in np.linspace(.1, 1.2, 12)],
         turning=True)
    assert log(knob.r) == pytest.approx((0, 0, 1.2), abs=.03) and knob.at() == pytest.approx((0, 0, 1))


def arm():
    """Parents with locks: base - upper arm - lower arm, each turns about its local Y."""
    base = Obj("Base", (0, 0, 0), size=(2, 2, .4))
    upper = Obj("Upper", (0, 0, .2), (0, .3, 0), size=(.2, .2, 4), parent=base, locks="lx ly lz rx rz")
    tip = upper.at((0, 0, 2))
    lower = Obj("Lower", tip, (0, 1.2, 0), size=(.2, .2, 4), parent=upper, locks="lx ly lz rx rz")
    bolt = Obj("Bolt", lower.at((0, 0, 2)), size=(.1, .1, .1), parent=lower)
    return base, upper, lower, bolt


def test_parent_chain_with_locks_works_as_an_arm():
    base, upper, lower, bolt = arm()
    for o in (upper, lower, bolt):                  # the objects were placed in world space
        assert o.at() == pytest.approx(o.location, abs=1e-9)
    hand, goal = bolt.at(), np.array([1.5, 0, 2.5])
    links = pull([base, upper, lower, bolt], bolt, hand,
                 [(hand + (goal - hand) * k, (0, 0, 0)) for k in np.linspace(.1, 1, 10)])
    assert bolt.at() == pytest.approx(goal, abs=2e-3)
    assert base.at() == pytest.approx((0, 0, 0)) and upper.at() == pytest.approx((0, 0, .2), abs=1e-6)
    assert lower.at() == pytest.approx(upper.at((0, 0, 2)), abs=1e-5)
    assert {o.name for o, _, _ in links.results()} == {"Upper", "Lower"}    # the bolt is a rider


def test_base_of_an_arm_takes_all_parts_along():
    base, upper, lower, bolt = arm()
    before = bolt.at()
    links = pull([base, upper, lower, bolt], base, base.at(), [((1, 2, 3), (0, 0, 0))] * 8)
    assert bolt.at() == pytest.approx(before + (1, 2, 3), abs=1e-4)
    assert [o.name for o, _, _ in links.results()] == ["Base"]


def test_plain_children_move_the_whole_group():
    body = Obj("Body", size=(4, 4, 1))
    lug = Obj("Lug", (2, 0, 1), parent=body)
    nut = Obj("Nut", (2, 0, 2), parent=lug)
    pull([body, lug, nut], nut, nut.at(), [((3, 1, 2), (0, 0, 0))] * 8)
    assert body.at() == pytest.approx((1, 1, 0), abs=1e-3) and lug.at() == pytest.approx((3, 1, 1), abs=1e-3)


def test_what_a_hand_cannot_take():
    group = Obj("Root", kind="EMPTY")
    a, b = Obj("A", parent=group), Obj("B", (3, 0, 0), parent=group)
    assert build([group, a, b], a, (0, 0, 0)) is None       # an empty only makes a group
    objects = crank_slider()
    assert build(objects, objects[0], (0, 0, 0)) is None    # fixed
    follower = Obj("F")
    follower.constraints.append(SimpleNamespace(type="COPY_LOCATION", mute=False, influence=1.0, target=a))
    assert build([a, follower], follower, (0, 0, 0)) is None
    assert build([a, follower], a, (0, 0, 0)) is not None   # its follower moves in Blender


def test_target_does_not_jump_when_the_hand_changes_from_move_to_turn():
    h = HandTarget(np.zeros(3), np.ones(3))
    p, _ = h.update(np.array([1., 0, 0]), np.eye(3), False, np.ones(3), np.eye(3))
    assert p == pytest.approx((2, 1, 1))
    q, held = exp(.5 * Z), exp(.1 * Z)
    _, r = h.update(np.zeros(3), q, True, np.ones(3), held)
    assert log(r) == pytest.approx(.1 * Z)
    _, r = h.update(np.zeros(3), exp(.7 * Z), True, np.ones(3), held)
    assert log(r) == pytest.approx(.3 * Z)
    p, _ = h.update(np.array([5., 0, 0]), q, False, np.array([1., 2, 3]), held)
    assert p == pytest.approx((1, 2, 3))


def test_solver_is_fast_enough_for_the_camera():
    """A closed chain of 12 links."""
    n, ring = 12, []
    p = [np.array([4 * math.cos(2 * math.pi * i / n), 4 * math.sin(2 * math.pi * i / n), 0]) for i in range(n)]
    for i in range(n):
        ring.append(Obj("L%d" % i, (p[i] + p[(i + 1) % n]) / 2, body="PASSIVE" if i == 0 else None))
    joints = [joint("J%d" % i, "HINGE", ring[i - 1], ring[i], p[i]) for i in range(n)]
    links = build(ring + joints, ring[6], p[6])
    t = time.perf_counter()
    for k in range(10):
        assert links.solver.solve(p[6] + (.02 * k, .03 * k, 0), np.eye(3))
    assert links.solver.held_point() == pytest.approx(p[6] + (.18, .27, 0), abs=2e-3)
    print("ms per step", 100 * (time.perf_counter() - t))
    assert time.perf_counter() - t < 1.5
