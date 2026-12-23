"""One worker thread per CAD program. Commands that wait are merged, so lag cannot grow."""
import threading

from ..gestures import Command


class Link(threading.Thread):
    name_ko = ""
    cad = True                      # False: mouse and keyboard for other programs

    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.connected = False
        self.message = ""           # for the user
        self.factor = 0.0
        self.part = ""              # name of the part in the fingers
        self.holding = False        # a hand holds a linked part
        self.axis = "auto"
        self._pending = Command()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop_event = threading.Event()

    def post(self, cmd: Command):
        if cmd.is_empty():
            return
        with self._lock:
            self._pending.merge(cmd)
        self._wake.set()

    def show(self, cursors):
        """Hand positions for programs that can draw them."""

    def take(self, timeout: float) -> Command:
        self._wake.wait(timeout)
        with self._lock:
            self._wake.clear()
            cmd, self._pending = self._pending, Command()
        return cmd

    def stop(self):
        self._stop_event.set()
        self._wake.set()

    @property
    def stopping(self) -> bool:
        return self._stop_event.is_set()
