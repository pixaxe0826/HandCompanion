"""SOLIDWORKS link against a fake COM server.

The fake accepts only the member names, argument counts and types from the SOLIDWORKS API
Help. It does not prove that the real program behaves the same: check_solidworks.bat does.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion import rot
from companion.config import Config
from companion.gestures import Command
from companion.targets.solidworks import Com, Session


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
