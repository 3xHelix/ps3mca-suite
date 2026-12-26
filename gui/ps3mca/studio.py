"""Studio: the application state, without widgets."""

import hashlib
import os
import shutil
import tempfile
import time
from collections import deque

from PySide6.QtGui import QImage, QPainter
from PySide6.QtCore import QRect, QObject, QThreadPool, QTimer, Signal

from . import ident, ops, plat, sdcard, tool
from .guard import is_hw_name
from .hw import HwArbiter
from .model import CardInfo, Device, parse_entries
from .ops import Operation, OpError, Try
from .settings import cache_dir
from .tasks import Outcome, Task, TaskError, failure, run_async
from .util import clean, narrow, redact, split_card_path, image_path, NameError_

MAX_ICON = 4 << 20


class AsyncTask(Task):
    """fn() on the single icon thread (the renderer is not shared between threads)."""

    def __init__(self, label, fn, pool):
        super().__init__(label)
        self.fn, self.pool = fn, pool

    def _start(self):
        run_async(self.fn, lambda r: self._finish(
            failure("internal", str(r)) if isinstance(r, BaseException)
            else Outcome(True, data={"value": r})), self.pool)


class Studio(QObject):
    device_added = Signal(object)
    device_removed = Signal(object)
    op_started = Signal(object)
    op_changed = Signal(object)
    op_finished = Signal(object)
    log_line = Signal(str, str, float)          # level, text, time
    toast = Signal(str, str, str)               # kind, title, text
    hw_state = Signal(str)
    ask_mount = Signal(object)                  # automount "Ask for RW"
    settings_changed = Signal()
    idle = Signal()

    THUMB = 192

    def __init__(self, settings, env, parent=None):
        super().__init__(parent)
        self.settings, self.env = settings, env
        self.devices = []
        self.op = None
        self._starting = None
        self.history = deque(maxlen=200)
        self.log = deque(maxlen=5000)
        self.driver_version = ""
        self._bg = {}
        self._tasks = set()
        self._temp = None
        self._started = False
        self._icon_pool = QThreadPool(self)
        self._icon_pool.setMaxThreadCount(1)
        self._renderer = None
        self.closing = False
        self.hw = self._add(Device("hw", self))
        self.arbiter = HwArbiter(env.watch, env.probe, env.lock, self)
        self.arbiter.card.connect(self._on_card)
        self.arbiter.adaptor.connect(self._on_adaptor)
        self.arbiter.ports.connect(self._on_ports)
        self.arbiter.mount_changed.connect(self._on_hw_mount)
        self.arbiter.state_changed.connect(self._on_state)
        self.arbiter.line.connect(self.write_log)
        self.arbiter.watch_failed.connect(self._on_watch_failed)
        self._poll = QTimer(self, interval=1500)
        self._poll.timeout.connect(self.rescan)

    # -- lifecycle ----------------------------------------------------------
    def start(self, watch=True):
        """Adopts an existing mount. Never mounts or writes."""
        self._first_event = set()      # adaptors whose card was reported: the first report is no insertion
        self.rescan()
        if self.env.have_tool():
            t = self.env.task(["version"], "Version")
            t.finished.connect(self._got_version)
            self.submit(t)
            self._watching = watch
            if watch:
                self.arbiter.set_watch(True)
        else:
            self.write_log("error", "ps3mca-cli was not found. Build it or set its path in Settings.")
        self._poll.start()
        self._started = True

    def _got_version(self, o):
        if o.ok:
            v = o.data.get("version")
            self.driver_version = clean(v if isinstance(v, str) else "", 24)
            self.settings_changed.emit()

    def shutdown(self):
        """Begin closing. True once nothing of ours is running any more."""
        self.closing = True
        self._poll.stop()
        for op in list(self._bg.values()):
            op.cancel()
        done = self.arbiter.shutdown()
        if self.op or self._starting or not done or self._bg or self._tasks:
            return False
        if self._temp:
            shutil.rmtree(self._temp, ignore_errors=True)
            self._temp = None
        return True

    def temp_path(self, name):
        if not self._temp:
            base = None
            if not self.env.demo:
                base = os.path.join(cache_dir(), "tmp")
                os.makedirs(base, mode=0o700, exist_ok=True)
            self._temp = tempfile.mkdtemp(prefix="studio-", dir=base)
        p = os.path.join(self._temp, name)
        if os.path.lexists(p):
            os.unlink(p)
        return p

    def write_log(self, level, text):
        if level in ("tool", "driver"):
            text = redact(text, keep=self._ids())
        item = (level, text, time.time())
        self.log.append(item)
        self.log_line.emit(*item)

    def _ids(self):
        return {d.card_id.lower() for d in self.devices if d.card_id}

    # -- devices --------------------------------------------------------------
    def _add(self, dev):
        if dev.is_hw and self.devices:     # adaptors first
            self.devices.insert(sum(1 for d in self.devices if d.is_hw), dev)
        else:
            self.devices.append(dev)
        self.device_added.emit(dev)
        return dev

    def device(self, key):
        return next((d for d in self.devices if d.key == key), None)

    def open_image(self, path):
        path = path if self.env.demo else os.path.realpath(image_path(path))
        dev = self.device(path)
        if dev is None:
            dev = Device(path, self)
            dev.sd = None if self.env.demo else sdcard.describe(path)
            self._add(dev)
            self.settings.add_recent(path)
            self.rescan()
            self.load(dev)
        return dev

    def close_image(self, dev):
        if dev.is_hw or dev.busy or (self._starting and dev.key in self._starting.devices):
            return False
        bg = self._bg.get(dev.key)
        if bg:
            bg.cancel()
        self.devices.remove(dev)
        dev.load_token += 1
        self.device_removed.emit(dev)
        return True

    def backend_mount(self, dev):
        return self.env.mount_backend(dev.mount) if dev.mount else None

    # -- not polling an emulator ---------------------------------------------------
    # The watcher asks the adaptor for the card's state about every 2 s, and the adaptor
    # seems to ask the card. A MemCard PRO2 holds back its cloud upload while it is used,
    # so once one has been recognised it is only talked to when the user wants something.
    # With more than one adaptor, only that one is left alone (watch --skip).
    _watching = False

    @property
    def hw_devices(self):
        return [d for d in self.devices if d.is_hw]

    def adaptor_dev(self, prefer=None):
        """The adaptor meant: the one selected, else one with a readable card, else the main one."""
        if prefer is not None and prefer.is_hw and prefer in self.devices:
            return prefer
        return next((d for d in self.hw_devices if d.usable and d.content == "ready"), self.hw)

    def pro2_dev(self):
        """The adaptor that holds a MemCard PRO2, or is one."""
        return next((d for d in self.hw_devices if d.is_pro2), self.hw)

    @staticmethod
    def _quiet(dev):
        return bool(dev.info and dev.info.volatile and not dev.mount and dev.presence == "present")

    @property
    def quiet(self):
        return self._quiet(self.hw)

    def _watch_plan(self):
        """(watch wanted, ports to skip)."""
        quiet = [d for d in self.hw_devices if self._quiet(d)]
        if any(d.port is None for d in quiet):
            return False, ()            # an adaptor not known by its port: not watched at all, as before
        return True, tuple(sorted(d.port for d in quiet))

    def _watch_or_not(self):
        if not self._watching or self.closing or not self._started:
            return
        want, skip = self._watch_plan()
        if want != self.arbiter.watch_wanted or (want and skip != self.arbiter.skip):
            if not want:
                self.arbiter._restart.stop()
            self.arbiter.set_watch(want, skip)
            for d in self.hw_devices:
                d.changed.emit()

    # -- leaving an emulator alone ------------------------------------------------
    # A MemCard PRO2 uploads a card to the cloud after it was written, and did not get
    # on with it while the card was being used. So after a write nothing is sent to the
    # adaptor, not even by the watcher, until the user says that the device is done.
    _rest_dev = None

    @property
    def resting(self):
        return self.arbiter.holder is self._rest

    def _begin_rest(self, dev):
        self._rest_dev = dev
        dev.clear()
        dev.presence = "resting"
        self._hw_changed(dev)

    def end_rest(self):
        if self.resting:
            dev = self._rest_dev or self.hw
            dev.presence = "unknown"
            self.arbiter.release(self._rest)
            self._hw_changed(dev)
            self.load(dev, user=True)

    # -- hardware events --------------------------------------------------------
    def _on_state(self, s):
        self.hw_state.emit(s)
        for d in self.hw_devices:
            if s == "foreign" and not d.mount and d.presence != "foreign":
                d.clear()
                d.presence = "foreign"
                d.contents_changed.emit()
            d.changed.emit()

    _kinds = {}                         # port: "sony", "emulator", "unknown", from the watch

    def _set_where(self):
        """What tells the adaptors apart in their names: the kind, and the port if that is not enough."""
        devs = self.hw_devices
        many = len(devs) > 1
        for d in devs:
            d.adaptor = self._kinds.get(d.port, "") if d.port else ""
        for d in devs:
            same = [x for x in devs if x.adaptor == d.adaptor]
            if d.adaptor == "emulator":     # named by its kind already
                w = f"USB {d.port}" if len(same) > 1 and d.port else ""
            elif d.adaptor == "sony" and len(same) == 1:
                w = "Sony adaptor" if many else ""
            else:
                w = f"USB {d.port}" if many and d.port else ""
            if w != d.where:
                d.where = w
            d.changed.emit()

    def _dev_for(self, port, create=True):
        """The device of the adaptor on that port. The first one plugged in is the main one."""
        if port is None:
            return self.hw
        d = next((d for d in self.hw_devices if d.port == port), None)
        if d is None and self.hw.port is None and self.hw.presence in ("unknown", "no_adaptor", "empty", "not_ready") \
                and not self.hw.mount and not self.hw.busy and not any(x.port for x in self.hw_devices):
            d = self.hw
            d.port = port
        elif d is None and self.hw.presence == "no_adaptor" and not self.hw.mount and not self.hw.busy:
            d = self.hw                 # its adaptor was unplugged; this one takes its place
            d.port = port
        elif d is None and create:
            d = Device(f"hw@{port}", self)
            d.port = port
            d.presence = "no_adaptor"
            self._add(d)
        if d is not None:
            QTimer.singleShot(0, self._set_where)
        return d

    def _drop_hw(self, d):
        """An extra adaptor that was unplugged. Kept while it is mounted or in use."""
        if d is self.hw or d.mount or d.busy or (self._starting and d.key in self._starting.devices):
            return False
        bg = self._bg.get(d.key)
        if bg:
            bg.cancel()
        self.devices.remove(d)
        d.load_token += 1
        self.device_removed.emit(d)
        QTimer.singleShot(0, self._set_where)
        QTimer.singleShot(0, self, self._watch_or_not)     # its port is no longer left alone
        return True

    def _on_adaptor(self, present, port=None, busy=False):
        if port is None and not present:
            for d in self.hw_devices:
                if d.port and d.port in self.arbiter.skip:
                    continue            # left alone, not gone
                if d is not self.hw:
                    self._drop_hw(d) or self._adaptor_gone(d)
                else:
                    self._adaptor_gone(d)
            return
        dev = self._dev_for(port, create=present)
        if dev is None or (self.resting and dev is self._rest_dev):
            return
        if busy:
            if not dev.mount and dev.presence != "foreign":
                dev.clear()
                dev.presence = "foreign"
                self._hw_changed(dev)
        elif not present:
            if dev is not self.hw and self._drop_hw(dev):
                self.toast.emit("warn", "Adaptor unplugged", f"The card adaptor on {dev.where or 'USB ' + port} was disconnected.")
                return
            self._adaptor_gone(dev)
        elif dev.presence in ("no_adaptor", "foreign", "unknown"):
            dev.presence = "empty"
            self._hw_changed(dev)

    def _on_ports(self, ports, kinds=()):
        """The whole list: an adaptor not on it was unplugged, also while nothing was watching.
        It comes before the events of each adaptor, so the main device takes the Sony adaptor's
        port here, whichever adaptor happens to speak first."""
        self._kinds = {p: (kinds[i] if i < len(kinds) else "unknown") for i, p in enumerate(ports)}
        hw = self.hw
        if hw.port is None and ports and not hw.mount and not hw.busy and \
                not any(d.port for d in self.hw_devices):
            hw.port = next((p for p in ports if self._kinds[p] == "sony"), ports[0])
        QTimer.singleShot(0, self._set_where)
        for d in self.hw_devices:
            if d.port and d.port not in ports and d.presence != "no_adaptor":
                if d is self.hw or not self._drop_hw(d):
                    self._adaptor_gone(d)

    def _adaptor_gone(self, dev):
        if dev.presence != "no_adaptor":
            was = dev.presence
            dev.clear()
            dev.presence = "no_adaptor"
            self._hw_changed(dev)
            QTimer.singleShot(0, self, self._watch_or_not)
            if was == "present":
                self.toast.emit("warn", "Adaptor unplugged", "The card adaptor was disconnected.")

    def _on_card(self, present, kind, port=None):
        hw = self._dev_for(port, create=False) if port is not None else self.hw
        if hw is None or (self.resting and hw is self._rest_dev):
            return
        first = hw.key not in self._first_event
        self._first_event.add(hw.key)
        new = "present" if present else "not_ready" if kind == 3 else "sd" if kind == 4 else "empty"
        hw.answered_af = kind == 3
        swapped = present and hw.presence == "present" and kind != hw.kind
        if present:
            hw.kind = 1 if kind == 1 else 2
        if new == "empty" and hw.presence in ("no_adaptor", "foreign"):
            return      # an unplugged adaptor also has no card; one in use by another program says nothing
        if new == hw.presence and not swapped:
            if new == "present" and hw.content == "idle" and self.settings.autoload:
                self.load(hw)
            return
        was = hw.presence
        hw.clear()
        hw.presence = new
        self._hw_changed(hw)
        if new == "present":
            if not first and was in ("empty", "no_adaptor", "not_ready"):
                self.toast.emit("info", "Memory card inserted", "Reading its contents…"
                                if self.settings.autoload else "Press Refresh to read it.")
                if hw is self.hw:
                    self._automount_due = True
            if self.settings.autoload or (self._automount_due and hw is self.hw):
                self.load(hw)
        elif was == "present":
            self.toast.emit("warn", "Memory card removed", "The card was taken out of the adaptor.")
        if new == "sd":
            if not first:
                self.toast.emit("info", "microSD adapter", "In the adaptor. Its files are shown in Contents.")
            self._load_sd(hw)
        elif was == "sd" and new == "empty":
            self.toast.emit("info", "microSD adapter removed", "The adapter was taken out of the adaptor.")
        if new != "present" and hw is self.hw:
            self._automount_due = False

    def _load_sd(self, dev):
        """The microSD's size, file system and label, in the background (a second or so). What was known stays
        until the new answer (taking the adapter out clears it)."""
        if dev.key in self._bg or dev.busy or self.closing:
            return

        def body(_op):
            return (yield self.env.task(tool.build("sd-info", dev.arg), "Reading the SD card"))

        def done(op):
            self._bg.pop(dev.key, None)
            if dev.presence == "sd" and op.outcome and op.outcome.ok:
                dev.msd = op.outcome.data
            dev.changed.emit()
            dev.contents_changed.emit()
        op = ops.Operation(f"Read the SD card in {dev.name}", "sd_info", body, [dev.key], background=True)
        self._bg[dev.key] = op
        op.finished.connect(lambda _o: done(op))
        op.start(self)

    _automount_due = False
    _rest = object()

    def _automount(self):
        if plat.IS_WIN and not self.env.demo:
            self._automount_due = False
        if not self._automount_due:
            return
        self._automount_due = False
        mode = self.settings.automount
        if self.hw.mount or self.op or self.hw.content != "ready":
            return
        if mode == "ro":
            self.run(ops.make_mount(self, self.hw.guard(), self.settings.path_of("mountpoint"), False))
        elif mode == "ask_rw" and not self.hw.ps1 and not (self.hw.info and self.hw.info.mount_ro_only):
            self.ask_mount.emit(self.hw)

    def _hw_changed(self, dev=None):
        dev = dev or self.hw
        self._cancel_bg(dev.key)
        dev.changed.emit()
        dev.contents_changed.emit()

    def card_swapped(self, dev=None):
        """A command saw a different card than the one on screen."""
        dev = dev or self.hw
        dev.clear()
        dev.presence = "present"
        self._hw_changed(dev)
        QTimer.singleShot(0, lambda: self.load(dev))

    def _on_watch_failed(self, o):
        self.write_log("error", f"Card watcher: {o.text}")
        for d in self.hw_devices:
            if o.code in ("no_card", "notstarted", "io") and d.presence != "no_adaptor":
                if d is self.hw or not self._drop_hw(d):
                    d.clear()
                    d.presence = "no_adaptor"
                    self._hw_changed(d)
            elif o.code == "busy" and not d.mount:
                d.clear()
                d.presence = "foreign"
                self._hw_changed(d)

    def _hw_dev_of_source(self, source):
        """The device a hardware mount belongs to: "hw" is the main one."""
        if source and source.startswith("hw@"):
            return next((d for d in self.hw_devices if d.arg == source), None) or self._dev_for(source[3:])
        return self.hw

    def _on_hw_mount(self, m):
        if m is not None:
            self._set_mount(self._hw_dev_of_source(m.source), m)
        for d in self.hw_devices:
            if d.mount and (m is None or d.mount.identity != m.identity):
                self._set_mount(d, None)

    def _set_mount(self, dev, m):
        if (dev.mount and dev.mount.identity) == (m and m.identity):
            return
        had_id = dev.info is not None
        dev.mount = m
        dev.bump()
        dev.error = None
        if m:
            if dev.is_hw:
                dev.presence = "present"
            dev.info_stale = had_id
            if not had_id:
                dev.info = None
            self.load(dev)
        else:
            dev.info_stale = False
            if dev.is_hw:
                dev.clear()
                dev.presence = "unknown"
                dev.contents_changed.emit()
            else:
                self.load(dev)
        dev.changed.emit()

    def rescan(self, reload=True):
        busy = self.op and self.op.kind in ("mount", "unmount")
        scan = self.arbiter.probe.scan()
        if not (busy and self._uses_hw(self.op)):
            self.arbiter.rescan(scan)
        for dev in self.devices:
            if not dev.is_hw and not (busy and dev.key in self.op.devices):
                self._set_mount(dev, next((m for m in scan.mounts if m.source == dev.key), None))
                if reload and dev.mount is None and dev.content == "ready" and not dev.busy and \
                        self.env.sig(dev.key) != dev.sig and dev.key not in self._bg:
                    self.load(dev)

    # -- tasks and operations -----------------------------------------------------
    def _uses_hw(self, op):
        return any(is_hw_name(k) for k in op.devices)

    def submit(self, task, op=None):
        task.owner = op
        # A task that is garbage collected would take its process with it.
        self._tasks.add(task)
        task.finished.connect(lambda _o: self._tasks.discard(task))
        task.background = bool(op and op.background)
        if not task.background:     # icon loading would drown everything else
            task.line.connect(self.write_log)
        if task.uses_hw:
            self.arbiter.submit(task)
        else:
            QTimer.singleShot(0, task.start)

    @property
    def busy(self):
        return self.op is not None or self._starting is not None

    def run(self, op):
        """Start a foreground operation. False if one is already running."""
        if self.busy or self.closing:
            return False
        if self.resting and self._uses_hw(op):
            self.toast.emit("warn", "Let the card finish", "Press Read card when its screen shows that it is idle.")
            return False
        for k in op.written:
            d = self.device(k)
            if d and d.sd and not d.mount:
                try:
                    p = sdcard.backup_one(d.key, self.settings.path_of("backup_dir"), time.strftime("%Y%m%d-%H%M%S"))
                except (TaskError, OSError) as e:
                    self.toast.emit("error", "Nothing was changed", f"The card file could not be backed up first: {e}")
                    return False
                self.write_log("info", f"Backed up {d.name} to {p}")
        self._starting = op
        waiting = [self._bg[k] for k in op.devices if k in self._bg]
        if self._uses_hw(op):
            self.arbiter.hold(op)
        for k in op.devices:
            d = self.device(k)
            if d:
                d.busy = op
                d.changed.emit()
        for b in waiting:
            b.cancel()
        self.op_started.emit(op)
        QTimer.singleShot(0, self, lambda: self._begin_when_free(op))
        return True

    def _begin_when_free(self, op):
        # Background reads hold file locks; never start on top of them.
        if any(k in self._bg for k in op.devices):
            QTimer.singleShot(20, lambda: self._begin_when_free(op))
            return
        self._starting, self.op = None, op
        op.changed.connect(lambda: self.op_changed.emit(op))
        op.finished.connect(lambda o: self._op_done(op))
        self.write_log("op", op.title)
        op.start(self)

    def _op_done(self, op):
        o = op.outcome
        self.op = None
        rested = next((d for d in self.hw_devices if d.key in op.devices and d.info and d.info.volatile and not d.mount), None)
        rest = op.writes and op.kind not in ("mount", "unmount") and rested is not None
        if rest:        # before anything else can be started on the adaptor
            self.arbiter.hold(self._rest)
        else:
            self.arbiter.release(op)
        self.history.appendleft(op)
        op.when = time.time()
        level = "ok" if o.ok else "warn" if o.code == "cancelled" else "error"
        self.write_log(level, f"{op.title}: {'done' if o.ok else o.text}")
        for k in op.devices:
            d = self.device(k)
            if d:
                d.busy = None
                d.warning = ""
                if not o.ok and op.writes and o.code in ("crash", "protocol", "io", "removed"):
                    d.warning = ("The last operation was interrupted while it may have been writing. "
                                 "Check the card before using it.")
                d.changed.emit()
        self.op_finished.emit(op)
        if rest:
            self._begin_rest(rested)
        elif o.code == "removed":
            for d in self.hw_devices:
                if d.key in op.devices and not d.mount:
                    d.clear()
                    d.presence = "empty"
                    self._hw_changed(d)
        self.rescan(reload=False)
        if not self.closing:
            for k in op.devices:
                d = self.device(k)
                if op.kind in ("sd_browse", "sd_write"):
                    pass        # the microSD panel reads again what it needs
                elif d and not (op.kind in ("mount", "unmount") and o.ok and d.is_hw and not d.mount):
                    self.load(d)
                elif d and op.kind == "unmount" and self.settings.autoload:
                    pass  # the restarted watch reports the card and triggers a load
        self.idle.emit()

    # -- loading --------------------------------------------------------------------
    def _cancel_bg(self, key):
        op = self._bg.get(key)
        if op:
            op.cancel()

    def load(self, dev, user=False):
        if dev.busy or self.closing or dev not in self.devices or (dev.is_hw and self.resting):
            return
        if dev.is_hw and not dev.mount and dev.presence == "sd":
            return self._load_sd(dev)           # Refresh: the SD card's details again
        if dev.is_hw and not dev.mount and dev.presence in ("no_adaptor", "empty", "not_ready") and not user:
            return
        if dev.is_hw and not dev.mount and self.arbiter.foreign:
            return
        dev.load_token += 1
        self._cancel_bg(dev.key)
        dev.content = "loading"
        dev.changed.emit()
        dev.contents_changed.emit()
        token = dev.load_token
        self._start_load(dev, token)

    def _start_load(self, dev, token):
        if token != dev.load_token or self.closing or dev not in self.devices:
            return
        if dev.key in self._bg:
            QTimer.singleShot(20, lambda: self._start_load(dev, token))
            return
        if dev.busy or (self._starting and dev.key in self._starting.devices):
            dev.content = "idle"   # reloaded when the operation ends
            return
        op = Operation(f"Read {dev.name}", "load", lambda op: self._load_body(op, dev, token),
                       [dev.key], background=True)
        self._bg[dev.key] = op
        op.finished.connect(lambda o: self._load_done(dev, token, op))
        op.start(self)

    def _load_body(self, op, dev, token):
        old = (dev.card_id, tuple(s.fingerprint for s in dev.saves))
        known = {s.fingerprint: s for s in dev.saves}
        info = None
        if dev.mount:
            d = yield self.env.mount_backend(dev.mount).ls()
            free, total = d.get("free_kb"), d.get("total_kb")
        else:
            sig = None if dev.is_hw else self.env.sig(dev.key)
            # One call for both (one login, one look). If the card cannot be listed, the old way
            # says why, with the card identified if it can be: a damaged one can still be formatted.
            o = yield Try(self.env.task(tool.build("ls", dev.arg, opts=["--info"]), "Reading the card"))
            d = o.data if o.ok else {}
            if o.ok and isinstance(d.get("info"), dict) and isinstance(d.get("entries"), list):
                info = op.info = CardInfo(d["info"])
            elif not o.ok and o.code not in ("badfs", "ecc", "io", "unsupported", "usage", "protocol"):
                raise OpError(o.code, o.msg)
            else:
                info = op.info = yield from ops.read_info(self, dev.arg)
                d = yield self.env.task(tool.build("ls", dev.arg), "Reading the card")
            op.sig = sig
            free, total = info.free_kb, info.total_kb
        saves, loose = parse_entries(d.get("entries"))
        gone = [x for x in d.get("deleted") or [] if isinstance(x, dict) and x.get("recoverable") is True
                and isinstance(x.get("name"), str)] if isinstance(d.get("deleted"), list) else []
        if token != dev.load_token:
            raise OpError("cancelled")
        same_card = not (dev.is_hw and info and old[0] != info.card_id)
        if info:
            dev.info, dev.info_stale = info, False
            if not dev.is_hw:
                dev.sig = sig
        for i, s in enumerate(saves):   # keep decoded icons of unchanged saves
            k = known.get(s.fingerprint) if same_card else None
            if k and k.icon_state == "ready":
                saves[i] = k
        dev.saves, dev.loose = saves, loose
        dev.deleted = list(dict.fromkeys(x["name"] for x in gone if x["name"] not in {s.name for s in saves}))
        dev.free_kb, dev.total_kb = free, total
        dev.error = None
        if (dev.card_id, tuple(s.fingerprint for s in saves)) != old:
            dev.bump()
        dev.content = "ready"
        if dev.is_hw:
            dev.presence = "present"
        dev.changed.emit()
        dev.contents_changed.emit()
        if dev.is_hw and self._automount_due:
            QTimer.singleShot(0, self._automount)
        yield from self._load_icons(dev, token)

    def _load_done(self, dev, token, op):
        if self._bg.get(dev.key) is op:
            del self._bg[dev.key]
        o = op.outcome
        if dev.is_hw:           # after everything below has been recorded
            QTimer.singleShot(0, self, self._watch_or_not)
        if token != dev.load_token or o.ok or dev.content == "ready":
            return
        if o.code == "cancelled":
            dev.content = "idle"
        elif dev.is_hw and o.code in ("no_card", "not_ready") and not dev.mount:
            dev.clear()
            dev.presence = "empty" if o.code == "no_card" else "not_ready"
        else:
            dev.content, dev.error = "error", o
            # Nothing known about an earlier card may be shown for this one.
            dev.saves, dev.loose = [], []
            dev.free_kb = dev.total_kb = None
            # A damaged file system can still be formatted or restored, if it was identified.
            dev.info = getattr(op, "info", None) if o.code in ("badfs", "ecc") else None
            dev.sig = getattr(op, "sig", None) if dev.info else None
            dev.bump()
            self.write_log("error", f"{dev.name}: {o.text}")
        dev.changed.emit()
        dev.contents_changed.emit()

    def _cached(self, dev, save, path):
        cache = self._cache_file(dev, save, path)
        size = next((f.size for f in save.files if f.path == path), -1)
        try:
            return bool(cache) and os.path.getsize(cache) == size
        except OSError:
            return False

    def _prefetch_icons(self, dev, token):
        """The icons not cached yet, read in one `icons` call rather than two `cat`s per save:
        {card path: bytes}. Empty to fall back to `cat`, False if loading must stop."""
        if self.env.demo or not dev.is_hw or dev.mount:
            return {}
        need = []
        for s in dev.saves:
            sys_path = next((f.path for f in s.files if f.path.lower().endswith("/icon.sys")), None)
            if s.icon_state == "wait" and s.valid and not s.ps1 and sys_path and not self._cached(dev, s, sys_path):
                need.append(s.name)
        if len(need) < 2:                       # one save: a `cat` costs the same
            return {}
        self._seq = getattr(self, "_seq", 0) + 1
        out, only = self.temp_path(f"icons-{self._seq}"), self.temp_path(f"icons-{self._seq}.txt")
        try:
            os.mkdir(out, 0o700)
            with open(only, "w", encoding="utf-8") as f:
                f.write("\n".join(need) + "\n")
            o = yield Try(self.env.task(tool.build("icons", dev.arg, out, opts=["--only", only]), "Reading icons"))
            if token != dev.load_token:
                return False
            if not o.ok:
                return False if o.code in ("cancelled", "busy", "removed", "no_card", "not_ready", "notstarted", "auth") else {}
            got, root = {}, os.path.realpath(out)
            for e in o.data.get("icons") or []:
                for k in ("sys", "icon"):
                    p, f = (e.get(k + "_path"), e.get(k + "_file")) if isinstance(e, dict) else (None, None)
                    if not (isinstance(p, str) and isinstance(f, str)) or os.path.dirname(os.path.realpath(f)) != root:
                        continue
                    try:
                        with open(f, "rb") as h:
                            data = h.read(MAX_ICON + 1)
                    except OSError:
                        continue
                    if len(data) <= MAX_ICON:
                        got[p] = data
            return got
        finally:
            shutil.rmtree(out, ignore_errors=True)
            if os.path.lexists(only):
                os.unlink(only)

    def _load_icons(self, dev, token):
        pre = yield from self._prefetch_icons(dev, token)
        if pre is False:
            return
        for s in list(dev.saves):
            if token != dev.load_token or self.closing:
                return
            if s.icon_state != "wait" or not s.valid:
                if not s.valid:
                    s.icon_state = "none"
                continue
            path = next(f.path for f in s.files if f.path.lower().endswith("/icon.ps1" if s.ps1 else "/icon.sys"))
            data = yield from self._fetch(dev, s, path, pre)
            if data is False:
                return
            if s.ps1:
                icon = ident.parse_ps1_icon(data) if data else None
                if icon:
                    s.title1 = clean(narrow(icon.title), 80)
                    s.frames = [self._ps1_image(f) for f in icon.frames]
                    s.thumb = s.frames[0]
                s.icon_state = "ready" if icon else "failed"
                dev.save_changed.emit(s)
                continue
            s.iconsys = ident.parse_icon_sys(data) if data else None
            if s.iconsys is None:
                s.icon_state = "failed"
                dev.save_changed.emit(s)
                continue
            s.title1 = clean(narrow(getattr(s.iconsys, "title_line1", "") or ""), 80)
            s.title2 = clean(narrow(getattr(s.iconsys, "title_line2", "") or ""), 80)
            dev.save_changed.emit(s)
            icon = s.icon_file
            data = (yield from self._fetch(dev, s, icon, pre)) if icon else None
            if data is False:
                return
            if data:
                o = yield Try(AsyncTask("icon", lambda d=data, i=s.iconsys: self._render(d, i),
                                        self._icon_pool))
                if o.ok and o.data["value"]:
                    s.model, s.thumb = o.data["value"]
            s.icon_state = "ready" if s.model is not None else "failed"
            dev.save_changed.emit(s)

    def _ps1_image(self, rgba):
        """16x16 pixels, enlarged without smoothing and centred like the 3D icons."""
        small = QImage(rgba, 16, 16, 64, QImage.Format.Format_RGBA8888).copy()
        out = QImage(self.THUMB, self.THUMB, QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(0)
        side = max(1, int(self.THUMB * .7) // 16) * 16
        p = QPainter(out)
        o = (self.THUMB - side) // 2
        p.drawImage(QRect(o, o, side, side), small)
        p.end()
        return out

    def _render(self, data, iconsys):
        model = ident.parse_icon_model(data)
        if model is None:
            return None
        if self._renderer is None:
            self._renderer = ident.make_renderer(self.THUMB) or False
        thumb = self._renderer.render(model, iconsys, 0.0, 0.45) if self._renderer else None
        return model, thumb

    def _fetch(self, dev, save, path, pre=None):
        """Bytes of one small file; None if unreadable, False if loading must stop."""
        size = next((f.size for f in save.files if f.path == path), 0)
        try:
            split_card_path(path)
        except NameError_:
            return None
        if not 0 < size <= MAX_ICON:
            return None
        cache = self._cache_file(dev, save, path)
        if cache:
            try:
                with open(cache, "rb") as f:
                    data = f.read(MAX_ICON + 1)
                if len(data) == size:
                    return data
            except OSError:
                pass
        if pre and path in pre:
            o, data = Outcome(True), pre[path]
        elif dev.mount:
            o = yield Try(self.env.mount_backend(dev.mount).read(path, MAX_ICON))
            data = o.data.get("data") if o.ok else None
        else:
            self._seq = getattr(self, "_seq", 0) + 1
            tmp = self.temp_path(f"cat-{self._seq}")
            o = yield Try(self.env.task(tool.build("cat", dev.arg, path, tmp), "Reading an icon"))
            data = None
            try:
                if o.ok:
                    with open(tmp, "rb") as f:
                        data = f.read(MAX_ICON + 1)
            except OSError:
                pass
            finally:
                if os.path.lexists(tmp):
                    os.unlink(tmp)
        if not o.ok and o.code in ("cancelled", "busy", "removed", "no_card", "not_ready", "notstarted", "auth"):
            return False
        if data is not None and len(data) != size:
            data = None
        if data and cache:
            try:
                os.makedirs(os.path.dirname(cache), mode=0o700, exist_ok=True)
                with open(cache + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(cache + ".tmp", cache)
            except OSError:
                pass
        return data

    def _cache_file(self, dev, save, path):
        # Only for identified hardware cards: reading icons from them is slow.
        if self.env.demo or not dev.is_hw or not dev.card_id or dev.info_stale:
            return None
        h = hashlib.sha256(repr((dev.card_id, save.fingerprint, path)).encode()).hexdigest()
        return os.path.join(cache_dir(), "icons", h[:2], h)
