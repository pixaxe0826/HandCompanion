"""The linked-part code of the Blender add-on with small stand-ins for bpy and mathutils.

This does not prove that the real Blender behaves the same.
"""
import importlib.util
import math
import sys
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from companion import rot
from companion.gestures import Command
from companion.link_solver import exp, log, turn_matrix
from companion.targets.blender import to_message
from test_links import Obj, crank_slider


class Vector(np.ndarray):
    def __new__(cls, v=(0, 0, 0)):
        return np.array(tuple(v), float).view(cls)

    x, y, z = (property(lambda s, i=i: float(s[i])) for i in range(3))


class Matrix(np.ndarray):
    def __new__(cls, rows):
        return np.array(rows, float).view(cls)

    def __matmul__(self, o):
        out = np.asarray(self) @ np.asarray(o)
        return Vector(out) if out.ndim == 1 else Matrix(out)

    def inverted(self):
        return Matrix(np.linalg.inv(self))

    @property
    def translation(self):
        return Vector(self[:3, 3])

    def to_quaternion(self):
        return Quaternion(rot.from_rotvec(log(np.asarray(self))))

    def to_euler(self, order, compat):
        assert order == "XYZ"
        m = np.asarray(self)
        return Euler((math.atan2(m[2, 1], m[2, 2]), math.asin(-m[2, 0]), math.atan2(m[1, 0], m[0, 0])))


class Euler(tuple):
    def __new__(cls, v, order="XYZ"):
        return super().__new__(cls, v)

    def to_matrix(self):
        x, y, z = self
        return Matrix(exp(np.array([0, 0, z])) @ exp(np.array([0, y, 0])) @ exp(np.array([x, 0, 0])))


class Quaternion(tuple):
    def __new__(cls, q=(1, 0, 0, 0)):
        return super().__new__(cls, map(float, q))

    w = property(lambda s: s[0])
    angle = property(lambda s: rot.angle(s))

    def __matmul__(self, o):
        return Quaternion(rot.qmul(self, o)) if isinstance(o, Quaternion) else self.to_matrix() @ o

    def inverted(self):
        return Quaternion(rot.qconj(self))

    def normalized(self):
        return Quaternion(rot.qnorm(self))

    def slerp(self, o, k):
        assert self[0] == 1
        return Quaternion(rot.scaled(o, k))

    def to_matrix(self):
        return Matrix(turn_matrix(self))


class Part(Obj):
    """The transform channels of a Blender object around the stand-in from test_links."""

    @classmethod
    def of(cls, o):
        o.__class__ = cls
        o.delta_location, o.delta_rotation_euler = Vector(), Euler((0, 0, 0))
        o._euler = tuple(Matrix(o.r).to_euler("XYZ", None))
        return o

    @property
    def matrix_world(self):
        return Matrix(super().matrix_world)

    @property
    def rotation_euler(self):
        return self._euler

    @rotation_euler.setter
    def rotation_euler(self, e):
        self._euler, self.r = tuple(e), np.asarray(e.to_matrix())


@pytest.fixture
def blender(monkeypatch):
    pushes = []
    parts = [Part.of(o) for o in crank_slider()]

    class Objects(list):
        active = None
        get = lambda self, name: next((o for o in self if o.name == name), None)
    objects = Objects(parts)
    layer = SimpleNamespace(objects=objects, update=lambda: None)
    bpy = ModuleType("bpy")
    bpy.context = SimpleNamespace(view_layer=layer, temp_override=lambda **k: nullcontext())
    bpy.data = SimpleNamespace(objects=objects)
    bpy.ops = SimpleNamespace(ed=SimpleNamespace(undo_push=lambda message: pushes.append(message)))
    bpy.types = SimpleNamespace(Operator=object, Panel=object)
    bpy.app = SimpleNamespace(handlers=SimpleNamespace(persistent=lambda f: f))
    utils = SimpleNamespace(region_2d_to_location_3d=to_world)
    fakes = {"bpy": bpy, "bpy.app": bpy.app, "bpy.app.handlers": bpy.app.handlers, "blf": ModuleType("blf"),
             "gpu": ModuleType("gpu"), "gpu_extras": ModuleType("gpu_extras"),
             "gpu_extras.batch": SimpleNamespace(batch_for_shader=None),
             "bpy_extras": SimpleNamespace(view3d_utils=utils),
             "mathutils": SimpleNamespace(Euler=Euler, Matrix=Matrix, Quaternion=Quaternion, Vector=Vector)}
    for name, m in fakes.items():
        monkeypatch.setitem(sys.modules, name, m)
    src = ROOT / "blender_addon" / "hand_companion"
    spec = importlib.util.spec_from_file_location(
        "hcc_addon", src / "__init__.py", submodule_search_locations=[str(src), str(ROOT / "companion")])
    addon = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "hcc_addon", addon)
    spec.loader.exec_module(addon)

    region = SimpleNamespace(width=1000, height=1000, as_pointer=lambda: 1)
    r3d = SimpleNamespace(is_perspective=False, window_matrix=[[0, 0], [0, .2]], view_distance=10,
                          view_rotation=Quaternion(), view_location=Vector((0, 0, 0)))
    view = (None, SimpleNamespace(tag_redraw=lambda: None), region, r3d)
    crank = objects[1]
    monkeypatch.setattr(addon, "find_view", lambda: view)
    monkeypatch.setattr(addon, "choose_pivot", lambda v: Vector())
    monkeypatch.setattr(addon, "find_part", lambda v, at, near=0: (
        (crank, Vector(crank.at((.5, 0, 0)))) if math.dist(at, seen(crank.at((.5, 0, 0)))) < .05 else (None, None)))
    sent, moved = [], []
    monkeypatch.setattr(addon, "move_view", lambda *a: moved.append(a))
    addon._server = SimpleNamespace(client=True, send=sent.append)
    return SimpleNamespace(addon=addon, view=view, parts=parts, pushes=pushes, sent=sent, moved=moved,
                           objects=objects)


def to_world(region, r3d, xy, depth):
    """A view 10 units high. Camera at +Z of the view."""
    r = np.asarray(r3d.view_rotation.to_matrix())
    x, y = (xy[0] / region.width - .5) * 10, (xy[1] / region.height - .5) * 10
    return Vector(r @ np.array([x, y, float((r.T @ np.asarray(depth))[2])]))


def seen(p):
    return p[0] / 10 + .5, p[1] / 10 + .5


def send(b, cmd, ticks=1, **extra):
    b.addon._inbox.put({**to_message(cmd, "auto"), **extra})
    for _ in range(ticks):
        b.addon.tick()


def carry(p, turn=rot.IDENTITY, turning=False, z=0.0, **kw):
    return Command(carry=(*seen(p), z), carry_turn=turn, turning=turning, turn=rot.from_rotvec((0, .1, 0)),
                   pan_x=.1, **kw)


def test_hand_on_the_crank_drives_the_slider_and_not_the_view(blender):
    b, crank, slider = blender, blender.parts[1], blender.parts[3]
    send(b, Command(hold=True, grab=seen((1, 0))))
    assert b.sent[-1]["holding"] and b.sent[-1]["part"] == "Crank" and not b.sent[-1]["error"]
    for a in np.linspace(.1, 1.2, 12):
        send(b, carry((1.3 * math.cos(a), 1.3 * math.sin(a))), 4)       # not exactly on the circle
    for _ in range(20):
        b.addon.tick()
    pin = crank.at((.5, 0, 0))
    assert math.atan2(pin[1], pin[0]) == pytest.approx(1.2, abs=.03)
    assert np.linalg.norm(pin) == pytest.approx(1, abs=1e-5)
    assert slider.at() == pytest.approx((pin[0] + math.sqrt(9 - pin[1] ** 2), 0, 0), abs=1e-4)
    assert b.addon._rest is None and not b.moved                        # the view did not turn
    send(b, Command(release="open"))
    assert not b.sent[-1]["holding"] and b.pushes == ["Move Linked Part"]
    where = slider.at()
    send(b, Command(pan_x=.1))
    assert slider.at() == pytest.approx(where) and b.addon._grip is None


def test_empty_space_holds_the_whole_model(blender):
    b = blender
    send(b, Command(hold=True, grab=(.1, .9)))
    send(b, carry((2, 2)))
    assert not b.sent[-1]["holding"] and b.moved and not b.pushes


def test_wrist_turn_and_a_turned_view(blender):
    b, crank = blender, blender.parts[1]
    b.view[3].view_rotation = Quaternion(rot.from_rotvec((math.pi, 0, 0)))      # from below
    b.addon.find_part = lambda v, at, near=0: (crank, Vector((1, 0, 0)))
    send(b, Command(grab=(.6, .5)))
    for a in np.linspace(.05, .6, 12):
        send(b, carry((1, 0), rot.from_rotvec((0, 0, a)), True), 10)
    assert log(crank.r) == pytest.approx((0, 0, -.6), abs=.02)          # seen from below


def test_grab_while_exploded_gives_a_message(blender):
    b = blender
    b.parts[3][b.addon.BASE] = [0, 0, 0]
    b.addon.exploded = lambda: [b.parts[3]]
    send(b, Command(grab=seen((1, 0))))
    assert b.sent[-1]["error"] == "EXPLODED" and not b.sent[-1]["holding"]


def test_label_below_an_open_hand_and_no_data_change(blender):
    b = blender
    send(b, Command(), hands=[(*seen((1, 0)), "open")])
    assert b.addon._overlay["label"] == "Crank" and b.addon._overlay["linked"] == ("open",)
    assert all(not dict(o) for o in b.parts)                            # nothing written to the file
    send(b, Command(), hands=[(.1, .9, "open")])
    assert b.addon._overlay["label"] == ""


def test_lost_connection_undo_and_edit_mode(blender):
    b = blender
    send(b, Command(grab=seen((1, 0))))
    b.addon.forget_grip()                                               # undo: no write after it
    send(b, carry((0, 1)))
    assert b.parts[1].at() == pytest.approx((.5, 0, 0)) and not b.pushes
    b.addon._rest = None
    send(b, Command(grab=seen((1, 0))))
    b.addon._server.client = None
    b.addon.tick()
    assert b.addon._grip is None
    b.addon._server.client = True
    b.objects.active = SimpleNamespace(mode="EDIT")
    send(b, Command(grab=seen((1, 0))))
    assert b.addon._grip is None
