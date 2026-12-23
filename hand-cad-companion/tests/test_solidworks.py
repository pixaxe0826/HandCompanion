"""SOLIDWORKS link against a fake COM server.

The fake accepts only the member names, argument counts and types from the SOLIDWORKS API
Help. It does not prove that the real program behaves the same: check_solidworks.bat does.
"""
import math
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion import rot
from companion.config import Config
from companion.gestures import Command
from companion.link_solver import exp, log
from companion.targets.solidworks import Com, Session, SolidWorksLink
from companion.targets.sw_grip import Frame


class Fake:
    """An IDispatch look-alike. members: name -> (argument types, function)."""

    def __init__(self, log, label, members, props=None):
        self.log, self.label, self.members, self.props = log, label, members, props or {}
        self.names = list(members) + list(self.props)

    def GetIDsOfNames(self, name):
        return self.names.index(name)           # ValueError = unknown name

    def Invoke(self, dispid, lcid, flags, want, *args):
        name = self.names[dispid]
        if flags in (4, 8):
            assert name in self.props and len(args) == 1
            self.props[name] = args[0]
            self.log.append((self.label, "set " + name, args[0]))
            return None
        assert flags == 3 and want is True
        if name in self.props:
            assert not args
            return self.props[name]
        types, fn = self.members[name]
        assert [type(a) for a in args] == types, name
        self.log.append((self.label, name) + args)
        return fn(*args)


def make(kind=2):
    log = []
    view = Fake(log, "view", {"RotateAboutCenter": ([float, float], lambda *a: None),
                              "RollBy": ([float], lambda a: None),
                              "TranslateBy": ([float, float], lambda *a: None)}, {"Scale2": 1.5})
    comps = []
    for i, x in enumerate((-.1, 0, .1)):
        comps.append(Fake(log, "c%d" % i, {
            "IsSuppressed": ([], lambda: False),
            "GetBox": ([bool, bool], lambda a, b, x=x: (x - .02, -.02, -.02, x + .02, .02, .02)),
            "RemovePresentationTransform": ([], lambda: None)}, {"PresentationTransform": None}))
    comps.append(Fake(log, "sup", {"IsSuppressed": ([], lambda: True)}))
    doc = Fake(log, "doc", {"GetType": ([], lambda: kind), "GetTitle": ([], lambda: "A"),
                            "GetComponents": ([bool], lambda top: tuple(comps)),
                            "ViewZoomtofit2": ([], lambda: None),
                            "ShowNamedView2": ([str, int], lambda *a: None),
                            "GraphicsRedraw2": ([], lambda: None)},
               {"ActiveView": view, "EnablePresentation": False})
    util = Fake(log, "util", {"CreateTransform": ([list], lambda a: Fake(log, "xf", {}, {"data": a}))})
    app = Fake(log, "app", {"GetMathUtility": ([], lambda: util)}, {"ActiveDoc": doc})
    return Session(Com(app), Config(), make_array=lambda v: [float(x) for x in v]), log, doc, view, comps


def test_view_commands():
    s, log, _, view, _ = make()
    assert s.apply(Command(turn=rot.from_rotvec((.1, .2, .3)), pan_x=.4, zoom=2.0,
                           home=True)) == ""
    assert ("view", "RotateAboutCenter", pytest.approx(.1), pytest.approx(.2)) in log
    assert ("view", "RollBy", pytest.approx(.3)) in log
    assert ("doc", "ShowNamedView2", "", 7) in log
    assert ("view", "TranslateBy", pytest.approx(.1), 0.0) in log
    assert view.props["Scale2"] == 3.0
    assert ("doc", "ViewZoomtofit2") in log and log[-1] == ("doc", "GraphicsRedraw2")


def test_explode_then_assemble_restores_everything():
    s, log, doc, _, comps = make()
    assert s.apply(Command(explode=1.0)) == "" and s.factor == 1.0
    assert doc.props["EnablePresentation"] is True
    first = next(i for i, e in enumerate(log) if e[1] == "set PresentationTransform")
    assert log.index(("doc", "set EnablePresentation", True)) < first
    x = [c.props["PresentationTransform"].props["data"] for c in comps[:3]]
    assert all(len(v) == 16 and v[12] == 1 and v[:9] == [1, 0, 0, 0, 1, 0, 0, 0, 1] for v in x)
    assert x[0][9] < 0 and x[1][9] == pytest.approx(0) and x[2][9] > 0
    s.apply(Command(explode=-1.0))
    assert s.factor == 0 and doc.props["EnablePresentation"] is False
    assert sum(e[1] == "RemovePresentationTransform" for e in log) == 3


def test_part_document_gives_a_message():
    s, log, doc, _, _ = make(kind=1)
    assert "어셈블리" in s.apply(Command(explode=1.0))
    assert doc.props["EnablePresentation"] is False


def test_no_document():
    s, *_ = make()
    s.app.raw.props["ActiveDoc"] = None
    assert "문서" in s.apply(Command(pan_x=.1))


def test_menus_unlock_even_if_a_component_fails():
    s, _, doc, _, comps = make()
    s.apply(Command(explode=1.0))
    comps[1].members["RemovePresentationTransform"] = ([], lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        s.collapse()
    assert doc.props["EnablePresentation"] is False


# --------------------------------------------------------------------------- mated components
class Crank:
    """A crank of 0.1 m on a hinge at the origin, axis Z, in a view from above: 5000 px/m."""

    def __init__(self, live=True, fixed=False, mates=(1,), status=2, nested=False):
        self.angle = self.shown = 0.0
        self.live, self.log, self.asked, self.busy = live, [], np.zeros(3), False
        log = self.log
        xf = lambda data: Fake(log, "xf", {}, {"ArrayData": tuple(map(float, data))})

        def pose():
            r = exp(np.array([0, 0, self.shown])).T
            return xf([*r.ravel(), 0, 0, 0, 1, 0, 0, 0])

        def box(*_):
            c = .05 * np.array([math.cos(self.shown), math.sin(self.shown), 0])
            return (*(c - .05), *(c + .05))

        def drag(x):
            d = np.array(x.props["ArrayData"])
            q, t = d[:9].reshape(3, 3), d[9:12]
            self.asked = self.asked + t
            if self.op.props["TransformType"] == 0:             # the mates let only a turn remain
                c = .05 * np.array([math.cos(self.angle), math.sin(self.angle), 0]) @ q + t
                self.angle = math.atan2(c[1], c[0])
            else:
                self.angle += log_z(q)
            if self.live:
                self.shown = self.angle
            return True

        def end():
            if self.busy:
                raise OSError("busy")
            self.shown = self.angle
            return True

        def ray(x, y, z, dx, dy, dz, r, kind, append, mark, option):
            assert (dx, dy, dz) == pytest.approx((0, 0, -1)) and z > .05 and kind == 2
            self.hit = (x, y, .01)
            return abs(x - .05) < .06 and abs(y) < .02
        top = Fake(log, "sub", {"GetParent": ([], lambda: None), "IsFixed": ([], lambda: fixed),
                                "GetMates": ([], lambda: mates), "GetConstrainedStatus": ([], lambda: status),
                                "GetBox": ([bool, bool], box)},
                   {"Name2": "Crank-1", "Transform2": None, "Solving": 0})
        top.members["Transform2"] = ([], pose)
        del top.props["Transform2"]
        top.names = list(top.members) + list(top.props)
        inner = Fake(log, "inner", {"GetParent": ([], lambda: top)})
        self.op = Fake(log, "op", {"AddComponent": ([Fake, bool], lambda c, a: c is top),
                                   "BeginDrag": ([], lambda: True), "EndDrag": ([], end),
                                   "Drag": ([Fake], drag)},
                       dict.fromkeys(("CollisionDetectionEnabled", "DynamicClearanceEnabled",
                                      "UseAbsoluteTransform", "DragMode", "TransformType")))
        manager = Fake(log, "mgr", {
            "SuspendSelectionList": ([], lambda: 0), "ResumeSelectionList": ([], lambda: None),
            "GetSelectedObjectsComponent4": ([int, int], lambda i, m: inner if nested else top),
            "GetSelectionPoint2": ([int, int], lambda i, m: self.hit)})
        ext = Fake(log, "ext", {"SelectByRay": ([float] * 7 + [int, bool, int, int], ray)})
        view = Fake(log, "view", {"GetViewHWnd": ([], lambda: 7),
                                  "RotateAboutCenter": ([float, float], lambda *a: None),
                                  "TranslateBy": ([float, float], lambda *a: None)},
                    {"Transform": xf([1, 0, 0, 0, -1, 0, 0, 0, -1, 500, 400, 0, 5000, 0, 0, 0])})
        doc = Fake(log, "doc", {"GetType": ([], lambda: 2), "GetBox": ([int], box),
                                "GetDragOperator": ([], lambda: self.op),
                                "GraphicsRedraw2": ([], lambda: None)},
                   {"ActiveView": view, "Extension": ext, "SelectionManager": manager})
        util = Fake(log, "util", {"CreateTransform": ([list], xf)})
        app = Fake(log, "app", {"GetMathUtility": ([], lambda: util)}, {"ActiveDoc": doc})
        self.session = Session(Com(app), Config(), make_array=lambda v: [float(x) for x in v],
                               window_rect=lambda hwnd: (0, 0, 1000, 800))

    def calls(self, name):
        return [e for e in self.log if e[1] == name]


def log_z(q):
    w = log(q.T)
    assert w[:2] == pytest.approx((0, 0), abs=1e-9)
    return w[2]


def seen(x, y):
    return (500 + 5000 * x) / 1000, 1 - (400 - 5000 * y) / 800


def carry(x, y, turn=rot.IDENTITY, turning=False):
    return Command(carry=(*seen(x, y), 0.0), carry_turn=turn, turning=turning,
                   turn=rot.from_rotvec((0, .1, 0)), pan_x=.1)


def test_hand_drags_a_mated_component_and_not_the_view():
    k = Crank(nested=True)                      # the face is on a part of a rigid subassembly
    assert k.session.apply(Command(hold=True, grab=seen(.08, 0))) == ""
    assert k.session.grip.name == "Crank-1"
    for a in np.linspace(.05, 1.2, 40):
        k.session.apply(carry(.08 * math.cos(a), .08 * math.sin(a)))
    for _ in range(5):
        k.session.apply(carry(.08 * math.cos(1.2), .08 * math.sin(1.2)))
    assert k.angle == pytest.approx(1.2, abs=.01)
    assert k.op.props["TransformType"] == 0 and k.op.props["DragMode"] == 2
    assert not k.calls("RotateAboutCenter") and not k.calls("TranslateBy")
    k.session.apply(Command(release="open"))
    assert k.session.grip is None and len(k.calls("BeginDrag")) == len(k.calls("EndDrag")) == 1
    assert len(k.calls("SuspendSelectionList")) == len(k.calls("ResumeSelectionList")) == 1
    k.session.apply(Command(pan_x=.1))
    assert k.calls("TranslateBy")


def test_wrist_turn_turns_a_mated_component():
    k = Crank()
    k.session.apply(Command(grab=seen(.08, 0)))
    for a in np.linspace(0, .7, 15):
        k.session.apply(carry(.08, 0, rot.from_rotvec((0, 0, a)), True))
    assert k.angle == pytest.approx(.7, abs=.01) and k.op.props["TransformType"] == 1


def test_no_runaway_if_solidworks_shows_the_position_only_after_the_drag():
    k = Crank(live=False)
    k.session.apply(Command(grab=seen(.08, 0)))
    for y in [.005, .01] + [.01] * 50:          # the hand moves 0.01 m and then it rests
        k.session.apply(carry(.08, y))
    assert k.asked[1] == pytest.approx(.01, abs=1e-6)
    k.session.apply(Command(release="open"))
    assert k.shown == pytest.approx(.2, abs=.02)


@pytest.mark.parametrize("kw, message", [({"fixed": True}, ""), ({"mates": None}, ""),
                                         ({"status": 3}, "Crank-1")])
def test_a_component_that_cannot_move_gives_a_hold_on_the_model(kw, message):
    k = Crank(**kw)
    said = k.session.apply(Command(grab=seen(.08, 0)))
    assert message in said and bool(said) == bool(message)
    k.session.apply(carry(.08, .02))
    assert k.angle == 0 and k.calls("RotateAboutCenter") and not k.calls("BeginDrag")


def test_empty_space_gives_a_hold_on_the_model():
    k = Crank()
    k.session.apply(Command(grab=seen(0, .06)))
    assert k.session.grip is None and len(k.calls("ResumeSelectionList")) == 1


def test_busy_solidworks_still_ends_the_drag_later():
    k = Crank()
    k.session.apply(Command(grab=seen(.08, 0)))
    k.session.apply(carry(.08, .01))
    k.busy = True
    with pytest.raises(OSError):
        k.session.apply(Command(release="open"))
    assert k.session.grip is None and k.session.ending
    k.busy = False
    k.session.apply(Command(pan_x=.1))
    assert k.session.ending is None and k.op.log and len(k.calls("EndDrag")) == 2


def test_view_frame_in_a_turned_view():
    r = exp(np.array([.4, -.7, 1.1]))
    m = np.stack([r[:, 0], -r[:, 1], -r[:, 2]], axis=1)         # columns: right, down, away
    data = (*m.ravel(), 500.0, 400.0, 3.0, 5000.0, 0, 0, 0)
    view = Com(Fake([], "view", {}, {"Transform": Fake([], "xf", {}, {"ArrayData": data})}))
    f = Frame(view, (1000, 800))
    assert f.toward == pytest.approx(r[:, 2]) and f.view_height == pytest.approx(.16)
    p = f.point((.7, .8), np.array([.01, .02, .03]))
    assert f.pixel(p) == pytest.approx((700, 160))
    assert (p - (.01, .02, .03)) @ f.toward == pytest.approx(0, abs=1e-12)
    assert log(f.turn(rot.from_rotvec((0, 0, .3)))) == pytest.approx(.3 * r[:, 2])


def test_worker_reports_the_held_part_and_lets_go_when_it_stops():
    k, link = Crank(), SolidWorksLink(Config())
    worker = threading.Thread(target=link._session, args=(k.session, OSError), daemon=True)
    link.show([(.5, .5, "open")])
    worker.start()

    def wait(test):
        end = time.monotonic() + 3
        while not test() and time.monotonic() < end:
            time.sleep(.005)
        assert test()
    link.post(Command(hold=True, grab=seen(.08, 0)))
    wait(lambda: link.holding and link.part == "Crank-1" and link.hwnd == 7)
    link.post(Command(release="open"))
    wait(lambda: not link.holding and link.part == "")
    link.post(Command(grab=seen(.08, 0)))
    wait(lambda: link.holding)
    link.post(carry(.08, .01))
    wait(lambda: k.angle > 0)
    link.stop()
    worker.join(3)
    assert not worker.is_alive() and len(k.calls("EndDrag")) == 1
