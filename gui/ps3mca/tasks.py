"""Task: one asynchronous step (a tool process, a file job or a demo job)."""

import threading
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal

CODES = {
    "usage": "The tool rejected the request.",
    "no_card": "No card is inserted.",
    "not_ready": "The adaptor has no card ready.",
    "removed": "The card was removed.",
    "busy": "The card or file is in use by something else.",
    "auth": "The card did not accept the MagicGate login.",
    "ecc": "The card returned data that could not be corrected.",
    "io": "Reading or writing failed.",
    "space": "There is not enough free space.",
    "exists": "Something with that name already exists.",
    "notfound": "The save was not found.",
    "readonly": "The destination is read-only.",
    "mismatch": "The two sides do not match.",
    "badfs": "No usable PS2 file system was found.",
    "unsupported": "This is not supported.",
    "cancelled": "Cancelled.",
    "confirm": "The card is not the one you confirmed.",
    "notempty": "The folder is not empty.",
    # produced by this program
    "crash": "The tool stopped unexpectedly.",
    "protocol": "The tool gave an unreadable answer.",
    "notstarted": "The tool could not be started.",
    "refused": "Refused.",
    "stale": "The card or file changed after you confirmed. Nothing was written.",
    "internal": "Internal error.",
}


@dataclass
class Outcome:
    ok: bool
    code: str = ""
    msg: str = ""
    data: dict = field(default_factory=dict)

    @property
    def text(self):
        return self.msg or CODES.get(self.code, self.code or "Done.")


def failure(code, msg=""):
    return Outcome(False, code, msg or CODES.get(code, code))


@dataclass
class Progress:
    phase: str = ""
    done: int = 0
    total: int = 0
    cancellable: bool = False

    @property
    def fraction(self):
        return min(1.0, self.done / self.total) if self.total > 0 else 0.0


class Task(QObject):
    progressed = Signal(object)
    finished = Signal(object)          # Outcome, exactly once
    line = Signal(str, str)            # level, text

    def __init__(self, label, uses_hw=False, writes=False):
        super().__init__()
        self.label = label
        self.uses_hw = uses_hw
        self.writes = writes
        self.background = False        # icon loading: dropped when real work arrives
        self.owner = None              # the Operation that issued it
        self.kind = "command"          # command | mount | unmount
        self.state = "new"             # new queued running done
        self.progress = None
        self.cancel_requested = False
        self.outcome = None

    # A writing task that has not yet said it is cancellable must be assumed to
    # be in the middle of a flash write.
    @property
    def cancellable(self):
        if self.state in ("new", "queued"):
            return True
        if self.state != "running":
            return False
        return bool(self.progress.cancellable) if self.progress else not self.writes

    @property
    def critical(self):
        return self.state == "running" and self.writes and not self.cancellable

    def start(self):
        if self.state in ("running", "done"):
            return
        self.state = "running"
        try:
            self._start()
        except Exception as e:
            self._finish(failure("refused" if type(e).__name__ == "Refused" else "internal", str(e)))

    def request_cancel(self):
        """Ask for cancellation; False if this is not a moment where it may be asked."""
        if self.state in ("new", "queued"):
            self._finish(failure("cancelled"))
            return True
        if not self.cancellable:
            return False
        if not self.cancel_requested:
            self.cancel_requested = True
            self._cancel()
        return True

    def _start(self):
        raise NotImplementedError

    def _cancel(self):
        pass

    def _set_progress(self, p):
        if self.state == "running":
            self.progress = p
            self.progressed.emit(p)

    def _finish(self, outcome):
        if self.state == "done":
            return
        self.state = "done"
        self.outcome = outcome
        self.finished.emit(outcome)


# --- worker threads ----------------------------------------------------------

class _Bridge(QObject):
    done = Signal(object)
    tick = Signal(object)


class _Runner(QRunnable):
    def __init__(self, fn, bridge):
        super().__init__()
        self.fn, self.bridge = fn, bridge

    def run(self):
        try:
            r = self.fn()
        except BaseException as e:
            r = e
        try:
            self.bridge.done.emit(r)
        except RuntimeError:
            pass  # application is shutting down


_live = set()


def run_async(fn, callback, pool=None):
    """Run fn() on a worker; callback(result or exception) on the GUI thread."""
    bridge = _Bridge()

    def deliver(r):
        _live.discard(bridge)
        callback(r)

    bridge.done.connect(deliver, Qt.QueuedConnection)
    _live.add(bridge)
    (pool or QThreadPool.globalInstance()).start(_Runner(fn, bridge))


class TaskError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg or CODES.get(code, code))
        self.code = code


class FnTask(Task):
    """Runs fn(ctx) on a worker thread and returns its dict. ctx reports progress."""

    class Ctx:
        def __init__(self, task):
            self._task = task
            self._stop = threading.Event()
            self._last = 0.0

        def check(self):
            if self._stop.is_set():
                raise TaskError("cancelled")

        def progress(self, phase, done, total, cancellable, force=False):
            now = time.monotonic()
            # A change of cancellability must never be delayed by rate limiting.
            if force or now - self._last > 0.08 or cancellable != self._can:
                self._last, self._can = now, cancellable
                self._task._bridge.tick.emit(Progress(phase, done, total, cancellable))

        _can = None

    def __init__(self, label, fn, **kw):
        super().__init__(label, **kw)
        self._fn = fn
        self._bridge = _Bridge()
        self._bridge.tick.connect(self._set_progress, Qt.QueuedConnection)
        self._ctx = FnTask.Ctx(self)

    def _start(self):
        run_async(lambda: self._fn(self._ctx), self._deliver)

    def _cancel(self):
        self._ctx._stop.set()

    def _deliver(self, r):
        if isinstance(r, TaskError):
            self._finish(failure(r.code, str(r)))
        elif isinstance(r, BaseException):
            self._finish(failure("internal", f"{type(r).__name__}: {r}"))
        else:
            self._finish(Outcome(True, data=r or {}))
