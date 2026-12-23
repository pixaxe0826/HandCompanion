"""A hand on a mated SOLIDWORKS component. SOLIDWORKS solves the mates, not this program.

API calls and their source in the SOLIDWORKS API Help:
  IModelView.Transform                     model point -> pixel; x right, y down
  IModelDocExtension.SelectByRay           the face below the hand
  ISelectionMgr.SuspendSelectionList       keeps the selection of the user
  IAssemblyDoc.GetDragOperator             AddComponent, BeginDrag, Drag, EndDrag
  IDragOperator.TransformType              0 translation, 1 rotation
  IDragOperator.DragMode                   2 = relaxation, as in the API example
"""
import time

import numpy as np

from ..link_solver import HandTarget, exp, log, turn_matrix, unit

FACES = 2                       # swSelectType_e.swSelFACES
FLEXIBLE = 1                    # swComponentSolvingOption_e.swComponentFlexibleSolving
FULLY_CONSTRAINED = 3           # swConstrainedStatus_e
MOVE, TURN, RELAXATION = 0, 1, 2
MAX_MOVE, MAX_TURN = 0.08, 0.2  # one drag step: view heights, radians
STEP_TIME = 0.04                # seconds for the drag steps of one command


class Frame:
    """The view: directions in the model and pixels."""

    def __init__(self, view, size):
        data = np.array(view.call("Transform").call("ArrayData"), float)
        self.m, self.t = data[:9].reshape(3, 3) * data[12], data[9:12]
        self.width, self.height = size
        self.right, self.up = unit(self.m[:, 0]), -unit(self.m[:, 1])
        self.toward = np.cross(self.right, self.up)             # to the viewer
        self.ppm = float(np.linalg.norm(self.m[:, 0]))          # pixels per metre
        self.view_height = self.height / self.ppm

    def pixel(self, p):
        q = np.asarray(p, float) @ self.m + self.t              # row vectors in SOLIDWORKS
        return q[:2]

    def point(self, at, depth):
        """Model point below a view position (y up), at the depth of another point."""
        x, y = self.pixel(depth)
        dx, dy = at[0] * self.width - x, (1 - at[1]) * self.height - y
        return depth + (self.right * dx - self.up * dy) / self.ppm

    def turn(self, q):
        """Rotation in view space -> rotation matrix in the model."""
        v = np.stack([self.right, self.up, self.toward], axis=1)
        return v @ turn_matrix(q) @ v.T


def centre(box):
    return (np.array(box[:3], float) + np.array(box[3:6], float)) / 2


def component_below(doc, frame, at):
    """(component, point) or (None, None)"""
    box = doc.call("GetBox", 0)
    if not box:
        return None, None
    middle = centre(box)
    away = float(np.linalg.norm(np.array(box[3:6], float) - middle)) * 2 + 0.01
    start = frame.point(at, middle) + frame.toward * away
    manager = doc.call("SelectionManager")
    manager.call("SuspendSelectionList")
    try:
        if not doc.call("Extension").call(
                "SelectByRay", *(float(v) for v in (*start, *-frame.toward)), 1e-4, FACES,
                False, 0, 0):
            return None, None
        component = manager.call("GetSelectedObjectsComponent4", 1, -1)
        point = manager.call("GetSelectionPoint2", 1, -1)
    finally:
        manager.call("ResumeSelectionList")
    if component is None:
        return None, None
    hand = np.array([at[0] * frame.width, (1 - at[1]) * frame.height])
    if point and len(point) >= 3:
        point = np.array(point[:3], float)
        if np.linalg.norm(frame.pixel(point) - hand) < 0.05 * frame.height:
            return component, point
    box = component.call("GetBox", False, False)
    return component, frame.point(at, centre(box) if box else middle)


def movable(component):
    """(the component that moves in this assembly, message). None = hold the whole model."""
    while True:
        parent = component.call("GetParent")
        if parent is None or parent.call("Solving") == FLEXIBLE:
            break
        component = parent                          # a rigid subassembly moves as one part
    if parent is None and component.call("IsFixed"):
        return None, ""
    if not component.call("GetMates"):
        return None, ""
    if component.call("GetConstrainedStatus") == FULLY_CONSTRAINED:
        return None, "'%s' 부품은 메이트로 완전히 고정되어 있습니다." % component.call("Name2")
    return component, ""


class Grip:
    def __init__(self, doc, view, size, component, point, at, make_transform):
        self.doc, self.component, self.size = doc, component, size
        self.make_transform = make_transform
        self.name = component.call("Name2")
        frame = Frame(view, size)
        r, t = self._pose()
        self.r0 = r
        self.local = (point - t) @ r.T              # the grab point on the component
        box = component.call("GetBox", False, False)
        self.local_centre = (centre(box) - t) @ r.T if box else self.local
        self.point = point
        self.target = HandTarget(frame.point(at, point), point)
        self.kind = None                            # TransformType of the active drag
        self.stuck = None                           # (turning, point, turn) of the last target
        self.op = doc.call("GetDragOperator")
        if self.op is None or not self.op.call("AddComponent", component, False):
            raise RuntimeError("SOLIDWORKS가 '%s' 부품의 끌기를 거부했습니다." % self.name)
        self.op.put("CollisionDetectionEnabled", False)
        self.op.put("DynamicClearanceEnabled", False)
        self.op.put("UseAbsoluteTransform", False)
        self.op.put("DragMode", RELAXATION)

    def _pose(self):
        data = np.array(self.component.call("Transform2").call("ArrayData")[:12], float)
        return data[:9].reshape(3, 3), data[9:12]

    def _begin(self, kind):
        if self.kind == kind:
            return
        self.end()
        self.op.put("TransformType", kind)
        if not self.op.call("BeginDrag"):
            raise RuntimeError("SOLIDWORKS가 '%s' 부품의 끌기를 시작하지 못했습니다." % self.name)
        self.kind = kind

    def end(self):
        if self.kind is not None:
            self.op.call("EndDrag")
            self.kind = None

    def follow(self, view, carry, turn, turning):
        """Moves the component toward the hand. The mates limit the motion."""
        frame = Frame(view, self.size)
        depth = self.point + frame.toward * (carry[2] * frame.view_height)
        hand, hand_turn = frame.point(carry, depth), frame.turn(turn)
        end = time.monotonic() + STEP_TIME
        while True:
            r, t = self._pose()
            held, held_turn = self.local @ r + t, r.T @ self.r0
            point, goal = self.target.update(hand, hand_turn, turning, held, held_turn)
            if self.stuck and self.stuck[0] != turning:
                self.stuck = None
            if turning:
                spin, move = log(goal @ held_turn.T), np.zeros(3)
                if self.stuck:
                    spin = log(goal @ self.stuck[2].T)
                about = self.local_centre @ r + t   # usually near the axis of a knob or a wheel
            else:
                spin, move, about = np.zeros(3), point - held, held
                if self.stuck:
                    move = point - self.stuck[1]
            size, angle = float(np.linalg.norm(move)), float(np.linalg.norm(spin))
            top = MAX_MOVE * frame.view_height
            if size < top * 1e-3 and angle < 2e-3:
                return
            move = move * min(1.0, top / max(size, 1e-12))
            spin = spin * min(1.0, MAX_TURN / max(angle, 1e-12))
            self._begin(TURN if turning else MOVE)
            q = exp(spin).T                         # row vectors: p' = p q + shift
            self.op.call("Drag", self.make_transform(
                [*q.ravel(), *(about - about @ q + move), 1, 0, 0, 0]))
            r2, t2 = self._pose()
            step = max(float(np.linalg.norm(self.local @ r2 + t2 - held)) / frame.view_height,
                       float(np.linalg.norm(r2 - r)))
            if step < 1e-5:
                # The mates stop it, or SOLIDWORKS shows the new position only after the drag.
                # So do not ask for the same step again: wait until the hand moves.
                self.stuck = turning, point, goal
                return
            self.stuck = None
            if step < 1e-3 or time.monotonic() > end:
                return


def grip_at(doc, view, size, at, make_transform):
    """(Grip or None, message)"""
    component, point = component_below(doc, Frame(view, size), at)
    if component is None:
        return None, ""
    component, message = movable(component)
    if component is None:
        return None, message
    try:
        return Grip(doc, view, size, component, point, at, make_transform), ""
    except RuntimeError as e:
        return None, str(e)
