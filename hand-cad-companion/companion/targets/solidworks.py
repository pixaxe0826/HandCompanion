"""Link to SOLIDWORKS through its COM API (Windows only).

API calls and their source in the SOLIDWORKS API Help:
  IModelView.RotateAboutCenter(XAngle, YAngle)   screen X and Y axes, radians
  IModelView.RollBy(Angle)                       about the view direction, radians
  IModelView.Scale2                              multiply by 2 to zoom in by 2
  IModelView.TranslateBy(X, Y)                   metres, graphics area axes
  IModelDoc2.ViewZoomtofit2, ShowNamedView2, GraphicsRedraw2
  IAssemblyDoc.EnablePresentation                must be True before the next call
  IComponent2.PresentationTransform              changes the display only: no mates, no geometry
  IComponent2.RemovePresentationTransform        back to the real position
  IMathUtility.CreateTransform(16 doubles)       0-8 rotation, 9-11 translation, 12 scale
sw_grip.py moves mated components.
"""
import time

from .. import rot
from ..explode_math import SNAP, clamp, effective, offsets
from ..gestures import Command
from ..winutil import client_rect
from .base import Link
from .sw_grip import grip_at

ASSEMBLY = 2                    # swDocumentTypes_e.swDocASSEMBLY
ISOMETRIC = 7                   # swStandardViews_e.swIsometricView
PAN_METRES = 0.25               # about one screen height
BUSY = {-2147418111, -2147417846}   # RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER

METHOD_OR_GET, PUT, PUTREF = 1 | 2, 4, 8


class Com:
    """Small late-bound COM wrapper.

    The usual win32com dynamic objects call a SOLIDWORKS method without arguments when you
    only read its name. Here each call is explicit: call() or put().
    """

    def __init__(self, dispatch):
        self.raw = dispatch

    def call(self, name, *args):
        args = [a.raw if isinstance(a, Com) else a for a in args]
        dispid = self.raw.GetIDsOfNames(name)
        return _wrap(self.raw.Invoke(dispid, 0, METHOD_OR_GET, True, *args))

    def put(self, name, value):
        dispid = self.raw.GetIDsOfNames(name)
        if not isinstance(value, Com):
            self.raw.Invoke(dispid, 0, PUT, False, value)
            return
        try:
            self.raw.Invoke(dispid, 0, PUT, False, value.raw)
        except Exception:
            self.raw.Invoke(dispid, 0, PUTREF, False, value.raw)


def _wrap(value):
    if isinstance(value, (tuple, list)):
        return tuple(_wrap(v) for v in value)
    return Com(value) if hasattr(value, "GetIDsOfNames") else value


def attach():
    """The running SOLIDWORKS session. Raises pythoncom.com_error if there is none."""
    import pythoncom
    import pywintypes
    unknown = pythoncom.GetActiveObject(pywintypes.IID("SldWorks.Application"))
    return Com(unknown.QueryInterface(pythoncom.IID_IDispatch))


def double_array(values):
    import pythoncom
    from win32com.client import VARIANT
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in values])


class Session:
    """The SOLIDWORKS operations. It does not know about threads or gestures."""

    def __init__(self, app: Com, cfg, make_array=double_array, window_rect=client_rect):
        self.app, self.cfg, self.make_array = app, cfg, make_array
        self.window_rect = window_rect
        self.grip = None            # a hand holds a mated component
        self.ending = None          # a grip that SOLIDWORKS must still end
        self.raw_factor = 0.0
        self.exploded = None        # (document, [(component, offset, base transform)])

    def view(self):
        doc = self.app.call("ActiveDoc")
        return doc, doc.call("ActiveView") if doc else None

    def apply(self, cmd: Command, axis="auto") -> str:
        doc, view = self.view()
        if doc is None:
            return "SOLIDWORKS에서 문서를 여십시오."
        c, redraw, message = self.cfg, False, ""
        held = self.grip is not None
        if self.ending or cmd.grab:
            self.let_go()
        if cmd.grab and view is not None:
            message = self.take_part(doc, view, cmd.grab)
        if self.grip:
            held = True
            if cmd.carry and view is not None:
                try:
                    self.grip.follow(view, cmd.carry, cmd.carry_turn, cmd.turning)
                except RuntimeError as e:
                    message = str(e)
                    self.let_go()
        if cmd.release:
            self.let_go()
        if view is not None and not held:       # a held part moves, the view does not
            x, y, z = rot.to_rotvec(cmd.turn)
            if x or y:
                view.call("RotateAboutCenter", float(x * c.sw_rot_x_sign),
                          float(y * c.sw_rot_y_sign))
                redraw = True
            if z:
                view.call("RollBy", float(z * c.sw_rot_z_sign))
                redraw = True
            # One part cannot be pulled here, so a pinch moves the whole model.
            px, py = cmd.pan_x + cmd.part[0], cmd.pan_y + cmd.part[1]
            if px or py:
                view.call("TranslateBy", float(px * PAN_METRES * c.sw_pan_x_sign),
                          float(py * PAN_METRES * c.sw_pan_y_sign))
                redraw = True
            if cmd.zoom != 1:
                view.put("Scale2", float(view.call("Scale2")) * cmd.zoom)
                redraw = True
        if cmd.home:
            doc.call("ShowNamedView2", "", ISOMETRIC)
        if cmd.fit or cmd.home:
            doc.call("ViewZoomtofit2")
        if cmd.collapse:
            self.collapse()
        elif cmd.explode:
            message = self.explode_by(doc, cmd.explode, axis) or message
            redraw = False          # explode_by draws
        if redraw:
            doc.call("GraphicsRedraw2")
        return message

    # -- linked parts ------------------------------------------------------
    def transform(self, values):
        return self.app.call("GetMathUtility").call("CreateTransform", self.make_array(values))

    def take_part(self, doc, view, at) -> str:
        """Without a mated part below the hand, the hand holds the whole model."""
        if self.exploded or doc.call("GetType") != ASSEMBLY:
            return ""
        rect = self.window_rect(view.call("GetViewHWnd"))
        if not rect:
            return ""
        self.grip, message = grip_at(doc, view, rect[2:], at, self.transform)
        return message

    def let_go(self):
        self.ending, self.grip = self.grip or self.ending, None
        if self.ending:
            self.ending.end()               # if this fails (busy), the next command tries again
            self.ending = None

    # -- explode -----------------------------------------------------------
    @property
    def factor(self):
        return effective(self.raw_factor) if self.exploded else 0.0

    def explode_by(self, doc, delta, axis) -> str:
        if self.exploded and self.exploded[0].call("GetTitle") != doc.call("GetTitle"):
            self.collapse()                         # the user changed the document
        if not self.exploded:
            self.raw_factor = min(self.raw_factor, SNAP)
        self.raw_factor = clamp(self.raw_factor + delta)
        f = effective(self.raw_factor)
        if f == 0:
            raw = self.raw_factor
            self.collapse()
            self.raw_factor = raw
            return ""
        if not self.exploded:
            problem = self._start(doc, axis)
            if problem:
                self.raw_factor = 0.0
                return problem
        self._show(f)
        return ""

    def _start(self, doc, axis) -> str:
        if doc.call("GetType") != ASSEMBLY:
            return "분해는 SOLIDWORKS 어셈블리(.sldasm)에서만 됩니다."
        parts, boxes = [], []
        for comp in doc.call("GetComponents", True) or ():
            if comp.call("IsSuppressed"):
                continue
            box = comp.call("GetBox", False, False)
            if box:
                parts.append(comp)
                boxes.append((box[:3], box[3:6]))
        if len(parts) < 2:
            return "분해할 부품이 2개 이상 필요합니다."
        base = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        absolute = self.cfg.sw_presentation_absolute
        bases = [list(p.call("Transform2").call("ArrayData")) if absolute else base for p in parts]
        self.exploded = (doc, list(zip(parts, offsets(boxes, axis), bases)))
        doc.put("EnablePresentation", True)
        return ""

    def _show(self, f):
        doc, parts = self.exploded
        util = self.app.call("GetMathUtility")
        for comp, off, base in parts:
            data = base[:9] + [base[9 + i] + off[i] * f for i in range(3)] + [base[12], 0, 0, 0]
            comp.put("PresentationTransform", util.call("CreateTransform", self.make_array(data)))
        doc.call("GraphicsRedraw2")

    def collapse(self):
        self.raw_factor = 0.0
        if not self.exploded:
            return
        doc, parts = self.exploded
        self.exploded = None
        try:
            for comp, _, _ in parts:
                comp.call("RemovePresentationTransform")
        finally:
            # SOLIDWORKS keeps its menus locked while this property is True.
            doc.put("EnablePresentation", False)
            doc.call("GraphicsRedraw2")


class SolidWorksLink(Link):
    name_ko = "SOLIDWORKS"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.cursors = (0.0, [])        # (time, hands) for overlay.py
        self.hwnd = 0                   # window of the model view

    def show(self, cursors):
        self.cursors = (time.monotonic(), cursors)

    def area(self):
        return client_rect(self.hwnd)

    def run(self):
        try:
            import pythoncom
        except ImportError:
            self.message = "SOLIDWORKS 연결은 Windows에서만 됩니다."
            return
        pythoncom.CoInitialize()
        try:
            while not self.stopping:
                try:
                    session = Session(attach(), self.cfg)
                except pythoncom.com_error:
                    self.message = "SOLIDWORKS 실행을 기다립니다."
                    self._stop_event.wait(2.0)
                    continue
                self.take(0)
                self.connected, self.message = True, ""
                self._session(session, pythoncom.com_error)
                self.connected, self.factor, self.part, self.holding = False, 0.0, "", False
        finally:
            pythoncom.CoUninitialize()

    def _session(self, session, com_error):
        idle = expires = looked = 0.0
        while True:
            cmd = self.take(0.2)
            try:
                if self.stopping:
                    try:
                        session.let_go()
                    finally:
                        session.collapse()
                    return
                now = time.monotonic()
                if now - self.cursors[0] < 0.4 and now - looked > 0.5:
                    looked = now
                    view = session.view()[1]
                    self.hwnd = view.call("GetViewHWnd") if view else 0
                if cmd.is_empty():
                    if session.ending:
                        session.let_go()
                    idle += 0.2
                    if idle > 2.0:              # check that SOLIDWORKS still runs
                        idle = 0.0
                        session.app.call("ActiveDoc")
                    continue
                message = session.apply(cmd, self.axis)
                if message:                     # show it for some seconds
                    self.message, expires = message, now + 3
                elif now > expires:
                    self.message = ""
                self.factor = session.factor
                self.holding = session.grip is not None
                self.part = session.grip.name if self.holding else ""
            except com_error as e:
                if self.stopping:
                    return
                if e.hresult in BUSY:
                    self.message = "SOLIDWORKS가 다른 작업 중입니다."
                    if cmd.release:
                        session.ending, session.grip = session.grip or session.ending, None
                        self.part, self.holding = "", False
                    if cmd.collapse:
                        self.post(Command(collapse=True))
                        self._stop_event.wait(0.3)
                    continue
                try:
                    session.app.call("ActiveDoc")
                except com_error:
                    return                      # SOLIDWORKS closed: connect again
                self.message = "SOLIDWORKS 오류: %s" % (e.strerror or e.hresult)
