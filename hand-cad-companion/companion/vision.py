"""Camera thread: read, find hands, make commands, send them to the active CAD program."""
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional

import cv2
import numpy as np

from .gestures import HOLD, IDLE, PART, Command, GestureEngine
from .hands import HandDetector
from .winutil import foreground_program, seconds_since_input


@dataclass
class Snapshot:
    image: Optional[np.ndarray] = None          # mirrored RGB
    hands: List = field(default_factory=list)
    mode: str = IDLE
    progress: float = 0.0
    sign: str = ""
    fps: float = 0.0
    error: str = ""


def open_camera(source):
    if isinstance(source, str):                 # a video file, for tests
        return cv2.VideoCapture(source)
    cam = cv2.VideoCapture(source, cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY)
    cam.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cam.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cam.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cam.set(cv2.CAP_PROP_FPS, 30)
    cam.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cam


class Vision(threading.Thread):
    def __init__(self, cfg, links, source=None):
        super().__init__(daemon=True)
        self.cfg, self.links = cfg, links       # links: name -> Link
        self.source = source
        self.engine = GestureEngine(cfg)
        self.snapshot = Snapshot()
        self.paused = False                     # the camera is off during a pause
        self.reopen = False
        self.active = None
        self.finished = threading.Event()
        self._halt = threading.Event()
        self._last_focus = None

    def stop(self):
        self._halt.set()

    def pick_target(self):
        if self.cfg.target in self.links:
            return self.cfg.target
        focus = foreground_program()
        if focus:
            self._last_focus = focus
        if self._last_focus in self.links and self.links[self._last_focus].connected:
            return self._last_focus
        # Not the mouse mode here: Blender or SOLIDWORKS has the focus, but it is not ready.
        return next((k for k, link in self.links.items() if link.connected and link.cad), None)

    def run(self):
        detector = None
        try:
            detector = HandDetector()
            while not self._halt.is_set():
                if self.paused:
                    self.snapshot = Snapshot()
                    self._halt.wait(0.1)
                    continue
                self._camera_session(detector)
        except Exception as e:
            self.snapshot = Snapshot(error="손 인식을 시작할 수 없습니다: %s" % e)
        finally:
            self.finished.set()
            if detector:
                detector.close()

    def _camera_session(self, detector):
        source = self.cfg.camera if self.source is None else self.source
        cam = open_camera(source)
        is_file = isinstance(source, str)
        file_fps = cam.get(cv2.CAP_PROP_FPS) or 30
        self.engine.reset()
        self.reopen = False
        misses, frames, last, fps, start = 0, 0, time.monotonic(), 0.0, time.monotonic()
        try:
            while not (self._halt.is_set() or self.paused or self.reopen):
                ok, frame = cam.read()
                if not ok:
                    if is_file:
                        self._halt.set()
                        return
                    misses += 1
                    if misses > 10:
                        self.snapshot = Snapshot(
                            error="카메라 %s번을 열 수 없습니다. 다른 프로그램이 카메라를 "
                                  "쓰는지 확인하십시오." % source)
                        self._halt.wait(1.5)
                        return
                    self._halt.wait(0.05)
                    continue
                misses = 0
                now = time.monotonic()
                fps += 0.1 * (1 / max(now - last, 1e-3) - fps)
                last = now
                t = now
                if is_file:
                    t = start + frames / file_fps
                    if t > now:
                        self._halt.wait(t - now)
                frames += 1
                self._process(detector, frame, t, fps)
        finally:
            cam.release()
            if self.active:                         # a pause must not leave a part in the hand
                self.links[self.active].post(Command(release="open", drop=True))

    def _process(self, detector, frame, t, fps):
        h, w = frame.shape[:2]
        if w > 640:
            frame = cv2.resize(frame, (640, round(h * 640 / w)), interpolation=cv2.INTER_AREA)
            h, w = frame.shape[:2]
        rgb = cv2.cvtColor(cv2.flip(frame, 1), cv2.COLOR_BGR2RGB)
        hands = [self.engine.observe(img, world, w, h) for img, world in detector.detect(rgb, t)]
        allow = seconds_since_input() > self.cfg.input_block_s
        cmd = self.engine.update(hands, t, allow)
        if cmd.call:                                # the same sign in all programs
            cmd.call = False
            if "desktop" in self.links:
                self.links["desktop"].post(Command(call=True))
        before, self.active = self.active, self.pick_target()
        if before and before != self.active:
            self.links[before].post(Command(release="open", drop=True))
        mode = self.engine.mode
        self.engine.part_held = False
        if self.active:
            self.links[self.active].post(cmd)
            if hands:
                self.links[self.active].show(self.engine.cursors())
            link = self.links[self.active]
            self.engine.part_held = link.holding or not link.cad        # nothing to throw
            if mode == HOLD and link.holding:
                mode = PART
        self.snapshot = Snapshot(rgb, hands, mode, self.engine.progress,
                                 self.engine.sign or "", fps)
