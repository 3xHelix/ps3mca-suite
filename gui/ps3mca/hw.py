"""Who may talk to the adaptor. Exactly one of: nobody, `watch`, one command, a mount.

    idle -> watching -> stopping -> command/mounting -> idle ...
    mounted: every command is refused until the mount is gone (unmount excepted)
    foreign: some other process holds the adaptor; nothing of ours is started

`watch` is always asked to stop and *waited for* before anything else starts.
Nothing here ever uses SIGKILL.
"""

import time

from PySide6.QtCore import QObject, QTimer, Signal

from .tasks import failure
from .tool import WatchTask


class HwArbiter(QObject):
    state_changed = Signal(str)
    card = Signal(bool, int, object)    # presence events from watch: present, type, USB port or None
    adaptor = Signal(bool, object, bool)  # present, USB port (None: no adaptor at all), in use by another program
    ports = Signal(list, list)          # every adaptor plugged in, by port, and its kind, when that changes
    mount_changed = Signal(object)      # MountInfo or None
    line = Signal(str, str)
    watch_failed = Signal(object)       # Outcome

    STOP_LIMIT_MS = 10000
    RESTART_MS = 350
    # A watch reports every adaptor within ~0.3 s of starting (measured with two). Stopping it sooner for
    # the first card's load would leave the other card unreported until the watch runs again.
    SETTLE_MS = 400

    def __init__(self, make_watch, probe, lock, parent=None):
        super().__init__(parent)
        self._make_watch, self.probe, self.lock = make_watch, probe, lock
        self.queue = []
        self.active = None
        self.watch = None
        self.watch_wanted = False
        self.skip = ()              # ports the watch leaves alone
        self._watch_at = 0.0
        self.holder = None          # Operation with exclusive use
        self.mount = None           # current hardware MountInfo
        self.foreign = []
        self.shutting_down = False
        self._state = "idle"
        self._backoff = 0
        self._stop_timer = QTimer(self, singleShot=True, interval=self.STOP_LIMIT_MS)
        self._stop_timer.timeout.connect(self._stop_overdue)
        self._restart = QTimer(self, singleShot=True, interval=self.RESTART_MS)
        self._restart.timeout.connect(self._maybe_watch)

    # -- state ------------------------------------------------------------
    @property
    def state(self):
        return self._state

    def _set(self, s):
        if s != self._state:
            self._state = s
            self.state_changed.emit(s)

    def _settle(self):
        if self.active:
            self._set({"mount": "mounting", "unmount": "unmounting"}.get(self.active.kind, "command"))
        elif self.watch:
            self._set("stopping" if self.watch.cancel_requested else "watching")
        elif self.mount:
            self._set("mounted")
        elif self.foreign:
            self._set("foreign")
        else:
            self._set("idle")

    def rescan(self, scan=None):
        """Adopt or drop mounts. Never signals or opens anything."""
        scan = scan or self.probe.scan()
        m = scan.hw_mount()
        own = {t.pid() for t in (self.watch, self.active) if t is not None and hasattr(t, "pid")}
        users = scan.hw_users(own)
        # A daemon still flushing after unmount, or started by the desktop launcher.
        self.foreign = [p for p in users if not (m and p == m.pid)]
        changed = (m.identity if m else None) != (self.mount.identity if self.mount else None)
        self.mount = m
        if (m or self.foreign) and self.watch and not self.watch.cancel_requested:
            self._stop_watch()
        if m or self.foreign:
            for t in [t for t in self.queue if t.kind != "unmount"]:
                self.queue.remove(t)
                t._finish(failure("busy", self.busy_reason()))
        self._settle()
        if changed:
            self.mount_changed.emit(m)
        if not m and not self.foreign and not self.active and self.watch_wanted and not self.watch:
            if not self._restart.isActive():
                self._restart.start(self.RESTART_MS)
        return scan

    def busy_reason(self):
        if self.mount:
            return f"The card is mounted at {self.mount.mountpoint}. Unmount it first."
        if self.foreign:
            return "Another program is using the card adaptor."
        return "The card adaptor is busy."

    # -- commands ----------------------------------------------------------
    def submit(self, task):
        """Queue a task. It is started when the adaptor is ours, or finished with an error."""
        assert task.state == "new" and task.uses_hw
        if self.shutting_down:
            return task._finish(failure("busy", "The program is closing."))
        if task.kind != "unmount":
            if self.mount or self.foreign:
                self.rescan()
            if self.mount or self.foreign:
                return task._finish(failure("busy", self.busy_reason()))
        task.state = "queued"
        task.finished.connect(lambda _o, t=task: self._drop(t))
        if not task.background:
            self._preempt_background()
        self.queue.append(task)
        QTimer.singleShot(0, self._pump)

    def _drop(self, task):
        if task in self.queue:
            self.queue.remove(task)

    def _preempt_background(self):
        for t in [t for t in self.queue if t.background]:
            t.request_cancel()
        if self.active and self.active.background:
            self.active.request_cancel()

    def hold(self, op):
        """Give one operation exclusive use; background work is dropped meanwhile."""
        self.holder = op
        self._preempt_background()

    def release(self, op):
        if self.holder is op:
            self.holder = None
            self._pump()
            if self.watch_wanted:
                self._restart.start(self.RESTART_MS)

    def _next(self):
        for t in self.queue:
            if self.holder is None or t.owner is self.holder:
                return t
        return None

    def _pump(self):
        if self.active or not self.queue:
            return self._settle()
        t = self._next()
        if t is None:
            return
        if t.kind != "unmount":
            scan = self.rescan()
            if t.state != "queued" or self.active:
                return
            del scan
        if self.watch:
            young = self.SETTLE_MS - int((time.monotonic() - self._watch_at) * 1000)
            if young > 0 and not self.watch.cancel_requested:
                QTimer.singleShot(young, self._pump)
                return self._settle()
            self._stop_watch()
            return self._settle()
        self._restart.stop()
        if not self.lock.acquire():
            self._drop(t)
            t._finish(failure("busy", "A desktop mount or unmount is still in progress."))
            return QTimer.singleShot(0, self._pump)
        self.queue.remove(t)
        self.active = t
        t.finished.connect(lambda o, t=t: self._task_done(t))
        self._settle()
        t.start()

    def _task_done(self, t):
        if self.active is not t:
            return
        self.active = None
        self.lock.release()
        if t.kind in ("mount", "unmount"):
            self.rescan()
        self._settle()
        QTimer.singleShot(0, self._pump)
        if self.watch_wanted:
            self._restart.start(self.RESTART_MS)

    # -- watch --------------------------------------------------------------
    def set_watch(self, wanted, skip=None):
        if skip is not None and tuple(skip) != self.skip:
            self.skip = tuple(skip)
            if self.watch:              # restarted with the new list once it has stopped
                self._stop_watch()
        self.watch_wanted = wanted
        if wanted:
            self._maybe_watch()
        else:
            self._stop_watch()

    def _maybe_watch(self):
        if (not self.watch_wanted or self.watch or self.active or self.queue or self.holder
                or self.shutting_down):
            return
        self.rescan()
        if self.mount or self.foreign:
            return
        w = self._make_watch(self._on_card, self._on_adaptor, self.skip, on_ports=self.ports.emit)
        if w is None:
            return
        self.watch = w
        self._watch_at = time.monotonic()
        w.line.connect(self.line)
        w.finished.connect(lambda o, w=w: self._watch_done(w, o))
        w.start()
        self._settle()

    def _on_card(self, present, kind, port=None):
        self._backoff = 0
        self.card.emit(present, kind, port)

    def _on_adaptor(self, present, port=None, busy=False):
        self._backoff = 0
        self.adaptor.emit(present, port, busy)

    def _stop_watch(self):
        if self.watch and not self.watch.cancel_requested:
            self._stop_timer.start()
            self.watch.request_cancel()
            self._settle()

    def _stop_overdue(self):
        if not self.watch:
            return
        self.line.emit("error", "The card watcher does not stop; hardware commands are on hold.")
        for t in list(self.queue):
            self.queue.remove(t)
            t._finish(failure("busy", "The card watcher does not stop. Unplug nothing; try again."))

    def _watch_done(self, w, outcome):
        if self.watch is not w:
            return
        expected = w.cancel_requested
        self.watch = None
        self._stop_timer.stop()
        if not expected:
            self.watch_failed.emit(outcome)
            self._backoff = min(30000, (self._backoff or 1000) * 2)
            self._restart.start(self._backoff)
        self._settle()
        if self.queue:
            self._pump()
        elif expected and self.watch_wanted and not self._restart.isActive():
            self._restart.start(self.RESTART_MS)

    # -- exit ---------------------------------------------------------------
    def shutdown(self):
        """Stop watching and drop queued work. Returns True when nothing is running."""
        self.shutting_down = True
        self.watch_wanted = False
        self._restart.stop()
        for t in list(self.queue):
            t.request_cancel()
        if self.active and not self.active.critical:
            self.active.request_cancel()
        self._stop_watch()
        return self.watch is None and self.active is None


def watch_factory(program):
    return lambda on_card, on_adaptor, skip=(), on_ports=None: WatchTask(program, on_card, on_adaptor, skip=skip,
                                                                         on_ports=on_ports)
