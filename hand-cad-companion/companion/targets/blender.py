"""Link to the Blender add-on: JSON lines on 127.0.0.1."""
import json
import socket
import time

from ..gestures import Command
from .base import Link

MESSAGES = {"NEED_PARTS": "분해할 부품이 2개 이상 필요합니다. 메쉬를 부품별 오브젝트로 나누십시오.",
            "NO_PART": "손가락 위치에 부품이 없습니다.",
            "EXPLODED": "링크된 부품은 조립된 상태에서만 움직입니다. 먼저 손뼉으로 조립하십시오."}


def to_message(cmd: Command, axis: str) -> dict:
    msg = {k: v for k, v in vars(cmd).items() if v != getattr(Command, k)}
    if "explode" in msg:
        msg["axis"] = axis
    return msg


class BlenderLink(Link):
    name_ko = "Blender"

    def __init__(self, cfg):
        super().__init__(cfg)
        self._cursors = None

    def show(self, cursors):
        self._cursors = cursors
        self._wake.set()

    def run(self):
        while not self.stopping:
            try:
                sock = socket.create_connection(("127.0.0.1", self.cfg.blender_port), 1.0)
            except OSError:
                self.message = "Blender 애드온을 기다립니다."
                self._stop_event.wait(1.0)
                continue
            with sock:
                self._session(sock)
            self.connected = False
            self.factor, self.part, self.holding = 0.0, "", False

    def _session(self, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.take(0)                    # drop commands from before the connection
        self.connected, self.message = True, ""
        data, expires = b"", 0.0
        while True:
            cmd = self.take(0.2)
            try:
                if self.stopping:
                    if self.factor > 0:
                        sock.sendall(b'{"collapse": true}\n')
                    return
                msg = to_message(cmd, self.axis)
                cursors, self._cursors = self._cursors, None
                if cursors is not None:
                    msg["hands"] = cursors
                if msg:
                    sock.settimeout(1.0)
                    sock.sendall(json.dumps(msg).encode() + b"\n")
                sock.settimeout(0.0)
                while True:
                    try:
                        chunk = sock.recv(4096)
                    except (BlockingIOError, InterruptedError):
                        break
                    if not chunk:
                        return
                    data += chunk
                *lines, data = data.split(b"\n")
                for line in lines:
                    s = json.loads(line)
                    self.factor = float(s.get("factor", 0))
                    error = s.get("error", "")
                    if error:                   # show it for some seconds
                        self.message, expires = MESSAGES.get(error, error), time.monotonic() + 3
                    elif time.monotonic() > expires:
                        self.message = ""
                    self.part = s.get("part", "")
                    self.holding = bool(s.get("holding"))
            except (OSError, ValueError):
                return
