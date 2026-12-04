"""Where tasks come from: the real tools, or the in-memory demo."""

import os
import shutil

from PySide6.QtCore import QTimer

from . import guard, hw, mounts, plat, tool, virtual
from .model import file_sig
from .mounts import LauncherLock, MountBackend, MountInfo, MountProbe, MountTask, UnmountTask
from .tasks import Outcome, Progress, Task, failure

HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.realpath(os.path.join(HERE, "..", ".."))


def find_program(setting, env, name):
    for p in (os.environ.get(env, ""), os.path.expanduser(setting)):
        if p:
            return os.path.abspath(p)
    name = plat.exe(name)
    local = os.path.join(PROJECT, name)
    return local if os.path.isfile(local) else shutil.which(name) or local


class RealEnv:
    demo = False

    def __init__(self, settings, probe=None, lock=None):
        self.settings = settings
        self.probe = probe or MountProbe()
        self.lock = lock or LauncherLock()

    @property
    def tool(self):
        return find_program(self.settings.tool_path, "PS3MCA_TOOL", "ps3mca-cli")

    @property
    def driver(self):
        return find_program(self.settings.driver_path, "PS3MCA_FUSE", "ps3mca-fuse")

    @property
    def fusermount(self):
        return os.environ.get("PS3MCA_FUSERMOUNT") or mounts.FUSERMOUNT

    def keys(self):
        return os.path.expanduser(self.settings.keys_path)

    def task(self, args, label, writes=False):
        if guard.has_hw(args[1:]):
            args = [*args, *([] if self.settings.readback or not writes else ["--no-readback"]),
                    *(["--verify-card"] if self.settings.verify_card else [])]
        return tool.ToolTask(self.tool, args, label, writes, self.keys())

    def watch(self, on_card, on_adaptor, skip=(), on_ports=None):
        return tool.WatchTask(self.tool, on_card, on_adaptor, skip=skip, on_ports=on_ports)

    def mount_task(self, source, mountpoint, rw):
        if plat.IS_WIN:
            from .tasks import FnTask, TaskError

            def no(_ctx):
                raise TaskError("unsupported", plat.NO_MOUNT)
            return FnTask("Mounting", no)
        return MountTask(self.driver, self.probe, source, mountpoint, rw,
                         self.settings.mount_ecc, self.keys())

    def unmount_task(self, mount, uses_hw):
        return UnmountTask(mount, self.probe, self.fusermount, uses_hw)

    def mount_backend(self, mount):
        return MountBackend(self.probe, mount)

    def sig(self, path):
        return file_sig(path)

    def exists(self, path):
        return os.path.lexists(path)

    def have_tool(self):
        return os.access(self.tool, os.X_OK)

    def have_driver(self):
        return os.access(self.driver, os.X_OK)


# --- demo ---------------------------------------------------------------------

class DemoTask(Task):
    def __init__(self, world, args, label, writes=False):
        super().__init__(label, uses_hw=guard.has_hw(args), writes=writes)
        self.world, self.args = world, args
        self._stop = False

    def _cancel(self):
        self._stop = True

    def _start(self):
        self._gen = virtual.run(self.world, self.args)
        QTimer.singleShot(0, self._next)

    def _next(self):
        if self.state == "done":
            return
        try:
            delay, ev = next(self._gen)
        except virtual.ToolFail as e:
            return self._finish(failure(e.code, e.msg))
        except StopIteration:
            return self._finish(failure("crash"))
        except Exception as e:
            return self._finish(failure("io", str(e)))
        QTimer.singleShot(int(delay * 1000), lambda: self._emit(ev))

    def _emit(self, ev):
        if self.state == "done":
            return
        if ev["ev"] == "progress":
            self._set_progress(tool.parse_progress(ev))
            if self._stop and ev["cancellable"]:
                return self._finish(failure("cancelled"))
            return self._next()
        self._finish(Outcome(True, data={k: v for k, v in ev.items() if k != "ev"}))


class DemoWatch(Task):
    def __init__(self, world, on_card, on_adaptor):
        super().__init__("Watching for cards", uses_hw=True)
        self.world, self._c, self._a = world, on_card, on_adaptor
        self._last = None

    @property
    def cancellable(self):
        return self.state == "running"

    def _start(self):
        self._t = QTimer(self, interval=120)
        self._t.timeout.connect(self._poll)
        self._t.start()
        QTimer.singleShot(30, self._poll)

    def _poll(self):
        if self.state != "running":
            return
        now = (self.world.adaptor, bool(self.world.adaptor and self.world.hw and self.world.hw.present))
        if now != self._last:
            self._last = now
            self._a(now[0])
            self._c(now[1], 2 if now[1] else 0)

    def _cancel(self):
        self._t.stop()
        QTimer.singleShot(20, lambda: self._finish(Outcome(True)))


class DemoProbe:
    def __init__(self):
        self.mounts = []

    def scan(self):
        s = mounts.Scan(mounts=list(self.mounts))
        s.daemons = [(m.pid, m.source, m.mountpoint) for m in self.mounts]
        return s

    def alive(self, pid):
        return False


class DemoMount(Task):
    def __init__(self, probe, source, mountpoint, rw):
        super().__init__("Mounting", uses_hw=guard.is_hw_name(source), writes=rw)
        self.kind = "mount"
        self.probe, self.source, self.mp, self.rw = probe, source, mountpoint, rw

    def _start(self):
        QTimer.singleShot(500, self._go)

    def _go(self):
        n = 100 + len(self.probe.mounts)
        self.probe.mounts.append(MountInfo(os.path.expanduser(self.mp), not self.rw, n, (0, n), n,
                                           self.source, "nosuid,nodev," + ("rw" if self.rw else "ro")))
        self._finish(Outcome(True, data={"mountpoint": self.mp, "ro": not self.rw}))


class DemoUnmount(Task):
    def __init__(self, probe, mount, uses_hw):
        super().__init__("Unmounting", uses_hw=uses_hw, writes=True)
        self.kind = "unmount"
        self.probe, self.m = probe, mount

    def _start(self):
        self._set_progress(Progress("Writing cached data to the card", 0, 0, False))
        QTimer.singleShot(700, self._go)

    def _go(self):
        self.probe.mounts = [m for m in self.probe.mounts if m.mountpoint != self.m.mountpoint]
        self._finish(Outcome(True))


class DemoMountBackend:
    def __init__(self, env, mount):
        self.env, self.m = env, mount

    def _t(self, args, label, writes=False):
        t = DemoTask(self.env.world, args, label, writes)
        t.uses_hw = False
        return t

    def ls(self):
        return _WithFree(self.env.world, self.m.source)

    def read(self, path, limit=0):
        return _DemoRead(self.env.world, self.m.source, path)

    def export(self, name, out):
        return self._t(["export", self.m.source, name, out], "Exporting")

    def import_(self, psu, as_name=None, overwrite=False):
        if self.m.ro:
            return _Fail("readonly")
        a = ["import", self.m.source, psu] + (["--as", as_name] if as_name else [])
        a += ["--overwrite"] if overwrite else []
        c = self.env.world.load(self.m.source)
        return self._t(a + ["--confirm-id", c.card_id or ""], "Importing", True)

    def rm(self, name):
        if self.m.ro:
            return _Fail("readonly")
        c = self.env.world.load(self.m.source)
        return self._t(["rm", self.m.source, name, "--confirm-id", c.card_id or ""], "Deleting", True)


class _Fail(Task):
    def __init__(self, code):
        super().__init__("")
        self.code = code

    def _start(self):
        self._finish(failure(self.code))


class _WithFree(Task):
    def __init__(self, world, src):
        super().__init__("Reading the mounted card")
        self.w, self.src = world, src

    def _start(self):
        c = self.w.load(self.src)
        QTimer.singleShot(200, lambda: self._finish(Outcome(True, data={
            "entries": virtual.entries(c), "free_kb": c.total_kb - c.used(), "total_kb": c.total_kb})))


class _DemoRead(Task):
    def __init__(self, world, src, path):
        super().__init__("Reading")
        self.w, self.src, self.path = world, src, path

    def _start(self):
        d, _, f = self.path.partition("/")
        try:
            data = self.w.load(self.src).saves[d].files[f]
        except (KeyError, virtual.ToolFail):
            return self._finish(failure("notfound"))
        QTimer.singleShot(int(25 / self.w.speed),
                          lambda: self._finish(Outcome(True, data={"data": data})))


class DemoEnv:
    demo = True
    tool = driver = "(demo)"

    def __init__(self, settings, world=None):
        self.settings = settings
        self.world = world or virtual.demo_world()
        self.probe = DemoProbe()

        class _Lock:
            def acquire(self):
                return True

            def release(self):
                pass
        self.lock = _Lock()

    def task(self, args, label, writes=False):
        return DemoTask(self.world, args, label, writes)

    def watch(self, on_card, on_adaptor, skip=(), on_ports=None):
        return DemoWatch(self.world, on_card, on_adaptor)

    def mount_task(self, source, mountpoint, rw):
        return DemoMount(self.probe, source, mountpoint, rw)

    def unmount_task(self, mount, uses_hw):
        return DemoUnmount(self.probe, mount, uses_hw)

    def mount_backend(self, mount):
        return DemoMountBackend(self, mount)

    def sig(self, path):
        c = self.world.images.get(path)
        return None if c is None else (0, id(c), virtual.digest(c))

    def exists(self, path):
        return self.world.exists(path)

    def have_tool(self):
        return True

    have_driver = have_tool
