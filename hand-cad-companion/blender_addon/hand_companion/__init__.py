# SPDX-License-Identifier: GPL-3.0-or-later
"""Receives view commands from Hand CAD Companion and applies them in Blender.

The socket thread only puts messages in a queue. A bpy.app.timers callback reads the
queue on the main thread, as the Blender manual requires.
"""
bl_info = {
    "name": "Hand CAD Companion Link",
    "author": "Hand CAD Companion",
    "version": (2, 1, 0),
    "blender": (3, 6, 0),
    "location": "3D View > Sidebar > Hand",
    "description": "Move the view, linked parts and exploded parts by hand",
    "category": "3D View",
}

import json
import math
import os
import queue
import socket
import threading
import time

import blf
import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Euler, Matrix, Quaternion, Vector

from . import explode_math, link_graph
from .link_solver import HandTarget

PORT = 47813
# Position of a part = BASE + OFFSET * FACTOR + PULL, in the space of its parent.
BASE, OFFSET, FACTOR, PULL = "hcc_base", "hcc_offset", "hcc_factor", "hcc_pull"
KEYS = (BASE, OFFSET, FACTOR, PULL)
SHAPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}

_inbox = queue.Queue()
_server = None
_raw_factor = 0.0
_saved = None
_rest = None            # view motion that the next ticks apply (smooth between camera images)
_pivot = None           # world point that stays in place while the model turns
_part = None            # name of the part in the fingers
_grip = None            # a hand holds a linked part
_hover = {"name": "", "time": 0.0, "linked": False}
_overlay = {"hands": [], "label": "", "linked": (), "time": 0.0,
            "region": 0}
_draw_handle = None
SMOOTH = 0.35           # part of the waiting motion that one tick applies


# --------------------------------------------------------------------------- network
class Server(threading.Thread):
    def __init__(self, port):
        super().__init__(daemon=True, name="hand-companion")
        self.client = None
        self.error = ""
        self.running = True
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "posix":      # a fast restart of Blender; not necessary on Windows
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.sock.bind(("127.0.0.1", port))     # this computer only
            self.sock.listen(1)
            self.sock.settimeout(0.5)
        except OSError as e:
            self.error = str(e)
            self.running = False

    def run(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._serve(conn)
            finally:
                self.client = None
                conn.close()

    def _serve(self, conn):
        conn.settimeout(0.5)
        self.client = conn
        data = b""
        while self.running:
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            data += chunk
            *lines, data = data.split(b"\n")
            for line in lines:
                try:
                    msg = json.loads(line)
                except ValueError:
                    return                          # not our client (for example, a web page)
                if not isinstance(msg, dict):
                    return
                _inbox.put(msg)
            if len(data) > 65536:
                return

    def send(self, msg):
        conn = self.client
        if conn:
            try:
                conn.sendall(json.dumps(msg).encode() + b"\n")
            except OSError:
                pass

    def stop(self):
        self.running = False
        self.sock.close()
        if self.client:
            self.client.close()


# --------------------------------------------------------------------------- view
def find_view():
    """The largest 3D viewport: (window, area, region, region_3d)."""
    best = None
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            size = area.width * area.height
            if region and (best is None or size > best[0]):
                best = (size, window, area, region, area.spaces.active.region_3d)
    return best[1:] if best else None


def view_height(r3d, point=None):
    """Height of the view, in world units, at the depth of the point."""
    m = r3d.window_matrix[1][1]
    if m <= 0:
        return r3d.view_distance
    if not r3d.is_perspective:
        return 2.0 / m
    depth = r3d.view_distance if point is None else -(r3d.view_matrix @ point).z
    return 2.0 / m * max(depth, 1e-4)


def shapes():
    return [o for o in bpy.context.view_layer.objects
            if o.type in SHAPES and o.visible_get() and o.library is None]


def world_box(o):
    pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
    return ([min(p[i] for p in pts) for i in range(3)], [max(p[i] for p in pts) for i in range(3)])


def screen(view, point):
    """World point -> view position 0..1, or None if it is behind the viewer."""
    region, r3d = view[2], view[3]
    p = view3d_utils.location_3d_to_region_2d(region, r3d, point)
    return None if p is None else (p.x / region.width, p.y / region.height)


def choose_pivot(view):
    """The centre of the model if you can see it. If not, the centre of the view."""
    found = shapes()
    found = [o for o in found if o.select_get()] or found
    r3d = view[3]
    if found:
        boxes = [world_box(o) for o in found]
        centre = Vector([(min(b[0][i] for b in boxes) + max(b[1][i] for b in boxes)) / 2
                         for i in range(3)])
        at = screen(view, centre)
        if at and 0 <= at[0] <= 1 and 0 <= at[1] <= 1:
            return centre
    return r3d.view_location.copy()


def move_view(r3d, turn, pan_x, pan_y, zoom):
    """Turn, size and move the model, as you see it, about the pivot."""
    if r3d.view_perspective == "CAMERA":
        r3d.view_perspective = "PERSP"
    pivot = _pivot if _pivot is not None else r3d.view_location.copy()
    q = r3d.view_rotation.copy()
    new = (q @ turn.inverted()).normalized()
    arm = q.inverted() @ (r3d.view_location - pivot)        # pivot -> view centre, seen by you
    r3d.view_rotation = new
    location = pivot + new @ arm
    distance = min(max(r3d.view_distance / zoom, 1e-4), 1e6)
    location = pivot + (location - pivot) * (distance / r3d.view_distance)
    h = view_height(r3d) * distance / r3d.view_distance if r3d.is_perspective else view_height(r3d)
    r3d.view_distance = distance
    r3d.view_location = location - new @ Vector((pan_x * h, pan_y * h, 0))


def add_motion(msg):
    global _rest
    turn = Quaternion(msg.get("turn", (1, 0, 0, 0)))
    zoom = float(msg.get("zoom", 1))
    old = _rest or (Quaternion(), 0.0, 0.0, 0.0)
    if zoom > 0:
        _rest = ((turn @ old[0]).normalized(), old[1] + float(msg.get("pan_x", 0)),
                 old[2] + float(msg.get("pan_y", 0)), old[3] + math.log(zoom))


def apply_motion(view, share):
    global _rest
    if _rest is None:
        return
    turn, px, py, z = _rest
    if turn.angle < 1e-4 and abs(px) + abs(py) + abs(z) < 1e-4:
        share = 1.0
    step = Quaternion().slerp(turn, share)
    move_view(view[3], step, px * share, py * share, math.exp(z * share))
    _rest = None if share >= 1 else (turn @ step.inverted(), px * (1 - share), py * (1 - share),
                                     z * (1 - share))


def fit_view(view):
    window, area, region, _ = view
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.ops.view3d.view_all(center=False)


def home_view(view):
    view[3].view_rotation = Euler((math.radians(54.7356), 0, math.radians(45))).to_quaternion()
    fit_view(view)


def find_part(view, at, near=0.12):
    """(object, point) under a view position. A near miss is good enough."""
    region, r3d = view[2], view[3]
    xy = (at[0] * region.width, at[1] * region.height)
    origin = view3d_utils.region_2d_to_origin_3d(region, r3d, xy)
    ray = view3d_utils.region_2d_to_vector_3d(region, r3d, xy)
    found = shapes()
    hit, point, _, _, o, _ = bpy.context.scene.ray_cast(
        bpy.context.evaluated_depsgraph_get(), origin, ray)
    if hit:
        o = getattr(o, "original", o)
        if o in found:
            return o, point.copy()
    best = None
    for o in found:
        lo, hi = world_box(o)
        centre = Vector([(a + b) / 2 for a, b in zip(lo, hi)])
        p = screen(view, centre)
        if p:
            d = math.hypot((p[0] - at[0]) * region.width / region.height, p[1] - at[1])
            if d < near and (best is None or d < best[0]):
                best = (d, o, centre)
    return (best[1], best[2]) if best else (None, None)


# --------------------------------------------------------------------------- hands in the view
COLORS = {"open": (0.75, 0.78, 0.82, 0.55), "grab": (0.30, 0.76, 1.0, 0.95),
          "pinch": (1.0, 0.49, 0.36, 0.95), "point": (1.0, 0.77, 0.30, 0.95),
          "v": (0.78, 0.61, 1.0, 0.95), "thumb": (0.44, 0.88, 0.54, 0.95)}


def ring(x, y, inner, outer, steps=40):
    tris = []
    for i in range(steps):
        a, b = 2 * math.pi * i / steps, 2 * math.pi * (i + 1) / steps
        p = [(x + r * math.cos(t), y + r * math.sin(t)) for r, t in
             ((inner, a), (outer, a), (outer, b), (inner, b))]
        tris += [p[0], p[1], p[2], p[0], p[2], p[3]]
    return tris


def draw_overlay():
    region = bpy.context.region
    if region.as_pointer() != _overlay["region"] or time.time() - _overlay["time"] > 0.5:
        return
    ui = bpy.context.preferences.system.ui_scale
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    for u, v, shape in _overlay["hands"]:
        x, y = u * region.width, v * region.height
        r = {"open": 22, "grab": 15, "pinch": 9, "point": 6}.get(shape, 18) * ui
        tris = ring(x, y, 0 if shape in ("grab", "point") else r - 3 * ui, r)
        shader.bind()
        shader.uniform_float("color", COLORS.get(shape, COLORS["open"]))
        batch_for_shader(shader, "TRIS", {"pos": tris}).draw(shader)
        if (shape in ("pinch", "point") or shape in _overlay["linked"]) and _overlay["label"]:
            blf.size(0, 13 * ui)
            blf.color(0, 1, 1, 1, 1)
            blf.position(0, x + 16 * ui, y + 10 * ui, 0)
            blf.draw(0, _overlay["label"])
    gpu.state.blend_set("NONE")


# --------------------------------------------------------------------------- explode
def exploded():
    return [o for o in bpy.data.objects if BASE in o]


def to_local(o, world):
    """World vector -> vector in the space of o.location."""
    m = o.matrix_world.to_3x3() @ o.matrix_basis.to_3x3().inverted_safe()
    return m.inverted_safe() @ world


def register_part(o):
    if BASE not in o:
        o[BASE], o[OFFSET], o[FACTOR], o[PULL] = list(o.location), [0.0] * 3, 0.0, [0.0] * 3


def place(o, f, pull=None):
    base, off, old = Vector(o[BASE]), Vector(o[OFFSET]), Vector(o[PULL])
    drift = o.location - (base + off * float(o[FACTOR]) + old)
    if drift.length > 1e-5 * max(1.0, o.location.length):
        base += drift                               # the user moved this part: keep that
    pull = old if pull is None else pull
    o.location = base + off * f + pull
    o[BASE], o[FACTOR], o[PULL] = list(base), f, list(pull)


def release(o):
    place(o, 0.0, Vector((0, 0, 0)))
    for key in KEYS:
        del o[key]


def start_explode(axis):
    bpy.context.view_layer.update()
    visible = shapes()
    chosen = [o for o in visible if o.select_get()]
    parts = chosen if len(chosen) > 1 else visible
    if len(parts) < 2:
        return "NEED_PARTS"
    move = {o: Vector(v) for o, v in
            zip(parts, explode_math.offsets([world_box(o) for o in parts], axis))}

    def inherited(o):
        while o.parent:
            o = o.parent
            if o in move:
                return move[o]
        return Vector((0, 0, 0))

    # A child moves with its parent, so remove the part that it inherits.
    local = {o: to_local(o, move[o] - inherited(o)) for o in parts}
    for o, v in local.items():
        register_part(o)
        o[OFFSET] = list(v)
    return ""


def explode_by(delta, axis):
    global _raw_factor
    before = explode_math.effective(_raw_factor)
    _raw_factor = explode_math.clamp(_raw_factor + delta)
    f = explode_math.effective(_raw_factor)
    if f > 0 and before == 0:
        problem = start_explode(axis)
        if problem:
            _raw_factor = 0.0
            return problem
    if f == 0:
        if before > 0:                              # both hands are together: all parts go back
            for o in exploded():
                release(o)
        return ""
    for o in exploded():
        place(o, f)
    return ""


def pull_part(view, step):
    o = bpy.data.objects.get(_part or "")
    if o is None or not any(step):
        return
    register_part(o)
    r3d = view[3]
    h = view_height(r3d, o.matrix_world.translation)
    world = r3d.view_rotation @ (Vector(step) * h)
    place(o, float(o[FACTOR]), Vector(o[PULL]) + to_local(o, world))


def collapse():
    global _raw_factor
    _raw_factor = 0.0
    for o in exploded():
        release(o)


@persistent
def before_save(*_):
    """The file always gets the assembled positions."""
    global _saved
    parts = exploded()
    _saved = [(o.name, list(o[OFFSET]), float(o[FACTOR]), list(o[PULL])) for o in parts]
    for o in parts:
        release(o)


@persistent
def after_save(*_):
    global _saved
    for name, off, f, pull in _saved or []:
        o = bpy.data.objects.get(name)
        if o:
            register_part(o)
            o[OFFSET] = off
            o.location = Vector(o[BASE]) + Vector(off) * f + Vector(pull)
            o[FACTOR], o[PULL] = f, pull
    _saved = None


@persistent
def after_load(*_):
    global _rest, _pivot, _part
    _rest = _pivot = _part = None
    collapse()


# --------------------------------------------------------------------------- linked parts
def find_linkage(o, point):
    """The parts that move with this part, or None if it has no links."""
    layer = bpy.context.view_layer
    if layer.objects.active and layer.objects.active.mode != "OBJECT":
        return None                                     # the user edits a mesh
    layer.update()
    return link_graph.build(layer.objects, o, tuple(point))


def is_linked(o):
    """For the label below an open hand. The answer stays valid for a second."""
    now = time.time()
    if _hover["name"] != o.name or now - _hover["time"] > 1:
        _hover.update(name=o.name, time=now,
                      linked=find_linkage(o, o.matrix_world.translation) is not None)
    return _hover["linked"]


def set_transform(o, location, r):
    """Location and 3x3 rotation, both with the delta values, -> transform channels."""
    o.location = Vector(location) - o.delta_location
    m = Matrix(r.tolist())
    mode = o.rotation_mode
    if mode == "QUATERNION":
        q = o.delta_rotation_quaternion.inverted() @ m.to_quaternion()
        o.rotation_quaternion = -q if q.dot(o.rotation_quaternion) < 0 else q
    elif mode == "AXIS_ANGLE":
        axis, angle = m.to_quaternion().to_axis_angle()
        o.rotation_axis_angle = (angle, *axis)
    else:
        delta = Euler(tuple(o.delta_rotation_euler), mode).to_matrix()
        o.rotation_euler = (delta.inverted() @ m).to_euler(
            mode, Euler(tuple(o.rotation_euler), mode))


class Grip:
    """A hand on a linked part. The part stays under the hand cursor as well as its links permit."""

    def __init__(self, view, linkage, name, point, at):
        self.linkage, self.name, self.point = linkage, name, Vector(point)
        self.height = view_height(view[3], self.point)
        self.now = self.goal = (at[0], at[1], 0.0, Quaternion())
        self.turning = self.fresh = self.moved = False
        self.target = HandTarget(self.hand(view), np.array(tuple(point)))
        linkage.remember()

    def hand(self, view):
        """World position of the hand: on the view ray, at the depth of the part."""
        region, r3d = view[2], view[3]
        u, v, z, _ = self.now
        push = z * self.height
        if r3d.is_perspective:
            push = min(push, 0.7 * -(r3d.view_matrix @ self.point).z)
        depth = self.point + r3d.view_rotation @ Vector((0, 0, push))
        return np.array(tuple(view3d_utils.region_2d_to_location_3d(
            region, r3d, (u * region.width, v * region.height), depth)))

    def carry(self, msg):
        self.goal = (*msg["carry"], Quaternion(msg["carry_turn"]))
        self.turning, self.fresh = bool(msg.get("turning")), True

    def step(self, view, share):
        if not self.fresh and self.now is self.goal:
            return
        rest = self.goal[3] @ self.now[3].inverted()
        left = max(abs(a - b) for a, b in zip(self.goal[:3], self.now[:3]))
        if share >= 1 or (left < 1e-4 and abs(rest.w) > 1 - 1e-8):
            self.now = self.goal
        else:
            self.now = (*(a + (b - a) * share for a, b in zip(self.now[:3], self.goal[:3])),
                        Quaternion().slerp(rest, share) @ self.now[3])
        self.fresh = False
        solver = self.linkage.solver
        v = np.array(view[3].view_rotation.to_matrix())
        turn = v @ np.array(self.now[3].to_matrix()) @ v.T
        point, turn = self.target.update(self.hand(view), turn, self.turning,
                                         solver.held_point(), solver.held_turn())
        before = solver.held_point(), solver.held_turn()
        solver.solve(point, turn, self.turning)
        if np.abs(solver.held_point() - before[0]).max() > 1e-6 * solver.size or \
                np.abs(solver.held_turn() - before[1]).max() > 1e-6:
            self.moved = True
            for o, location, r in self.linkage.results():
                set_transform(o, location, r)


def take_linked(view, at):
    """A one-hand hold starts. Without a linked part under the hand it holds the whole model."""
    global _grip, _rest
    let_go(view)
    o, point = find_part(view, at, 0.05)
    linkage = find_linkage(o, point) if o else None
    if linkage is None:
        return ""
    if exploded():
        return "EXPLODED"
    _grip, _rest = Grip(view, linkage, o.name, point, at), None
    return ""


def let_go(view):
    global _grip
    grip, _grip = _grip, None
    if grip is None or view is None:
        return
    grip.step(view, 1.0)
    if grip.moved:
        window, area, region, _ = view
        with bpy.context.temp_override(window=window, area=area, region=region):
            bpy.ops.ed.undo_push(message="Move Linked Part")


@persistent
def forget_grip(*_):
    """Undo and file load make the object references invalid."""
    global _grip
    _grip = None
    _hover["name"] = ""


# --------------------------------------------------------------------------- main loop
def handle(view, messages):
    global _part
    error = ""
    for msg in messages:
        try:
            if view:
                error = handle_view(view, msg) or error
            if msg.get("collapse"):
                collapse()
            elif msg.get("explode"):
                error = explode_by(float(msg["explode"]), msg.get("axis", "auto")) or error
            if msg.get("drop"):
                _part = None
        except Exception as e:      # one bad message must not stop the timer
            error = "%s: %s" % (type(e).__name__, e)
    parts = exploded()
    if _server:
        _server.send({"factor": explode_math.effective(_raw_factor) if parts else 0.0,
                      "parts": len(parts), "part": _part or (_grip.name if _grip else ""),
                      "holding": _grip is not None, "error": error})


def handle_view(view, msg):
    global _pivot, _part
    error = ""
    if msg.get("hold"):
        _pivot = choose_pivot(view)
    if msg.get("grab"):
        error = take_linked(view, msg["grab"])
    if _grip:                                           # the part moves, the view does not
        if msg.get("carry"):
            _grip.carry(msg)
    elif any(k in msg for k in ("turn", "pan_x", "pan_y", "zoom")):
        add_motion(msg)
    if msg.get("release"):
        let_go(view)
    if msg.get("fit"):
        fit_view(view)
    if msg.get("home"):
        home_view(view)
    if msg.get("pick") and not _grip:
        o, _ = find_part(view, msg["pick"])
        _part = o.name if o else None
        error = "" if o else "NO_PART"
    if msg.get("part"):
        pull_part(view, msg["part"])
    if msg.get("focus"):
        o, point = find_part(view, msg["focus"])
        if o:
            _pivot = point
            view[3].view_location = point
    if "hands" in msg:
        label, linked = _part or "", ()
        if _grip:
            label, linked = _grip.name, ("grab",)
        for u, v, shape in msg["hands"]:
            if shape == "point":
                o, _ = find_part(view, (u, v))
                label = o.name if o else ""
            elif shape == "open" and len(msg["hands"]) == 1:
                o, _ = find_part(view, (u, v), 0.05)
                if o and is_linked(o):                  # a hold here takes this part
                    label, linked = o.name, ("open",)
        _overlay.update(hands=msg["hands"], label=label, linked=linked, time=time.time(),
                        region=view[2].as_pointer())
    return error


def tick():
    messages = []
    while True:
        try:
            messages.append(_inbox.get_nowait())
        except queue.Empty:
            break
    busy = messages or _rest is not None or _overlay["hands"] or _grip
    view = find_view() if busy else None
    if messages:
        handle(view, messages)
    if _grip:
        try:
            if view and _server and _server.client:
                _grip.step(view, SMOOTH)
            else:                                       # the companion app stopped
                let_go(view)
        except Exception as e:                          # for example, the user deleted a part
            forget_grip()
            print("Hand CAD Companion: %s: %s" % (type(e).__name__, e))
    if view:
        apply_motion(view, SMOOTH)
        if _overlay["hands"] and time.time() - _overlay["time"] > 0.5:
            _overlay["hands"] = []
        view[1].tag_redraw()
    return 0.01 if _server and _server.client else 0.25


class HCC_OT_collapse(bpy.types.Operator):
    bl_idname = "hcc.collapse"
    bl_label = "Assemble Parts"
    bl_description = "Put all exploded parts back"

    def execute(self, context):
        collapse()
        return {"FINISHED"}


class HCC_PT_panel(bpy.types.Panel):
    bl_label = "Hand CAD Companion"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hand"

    def draw(self, context):
        col = self.layout.column()
        if _server is None or _server.error:
            col.label(text="Port %d is in use" % PORT, icon="ERROR")
        elif _server.client:
            col.label(text="Connected", icon="CHECKMARK")
        else:
            col.label(text="Waiting for the companion app", icon="TIME")
        col.operator("hcc.collapse", icon="LOOP_BACK")


CLASSES = (HCC_OT_collapse, HCC_PT_panel)
HANDLERS = (("save_pre", before_save), ("save_post", after_save), ("load_post", after_load),
            ("undo_pre", forget_grip), ("redo_pre", forget_grip), ("load_pre", forget_grip))


def register():
    global _server, _draw_handle
    for c in CLASSES:
        bpy.utils.register_class(c)
    for name, fn in HANDLERS:
        getattr(bpy.app.handlers, name).append(fn)
    _server = Server(PORT)
    _server.start()
    bpy.app.timers.register(tick, persistent=True)
    _draw_handle = bpy.types.SpaceView3D.draw_handler_add(draw_overlay, (), "WINDOW", "POST_PIXEL")


def unregister():
    global _server, _draw_handle
    if _draw_handle:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, "WINDOW")
        _draw_handle = None
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    if _server:
        _server.stop()
        _server = None
    forget_grip()
    collapse()
    for name, fn in HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if fn in handlers:
            handlers.remove(fn)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
