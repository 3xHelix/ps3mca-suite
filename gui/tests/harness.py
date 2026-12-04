"""Shared test setup: offscreen, private HOME, fake tool, fake mounts. Never hardware."""
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = tempfile.mkdtemp(prefix="ps3mca-suite-test-")
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
os.environ.update(QT_QPA_PLATFORM="offscreen", PS3MCA_SUITE_TESTING="1", HOME=ROOT,
                  XDG_CONFIG_HOME=ROOT + "/config", XDG_DATA_HOME=ROOT + "/data",
                  XDG_CACHE_HOME=ROOT + "/cache", XDG_RUNTIME_DIR=ROOT)
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from ps3mca import hw, mounts, virtual  # noqa: E402
from ps3mca.env import RealEnv  # noqa: E402
from ps3mca.settings import Settings  # noqa: E402
from ps3mca.studio import Studio  # noqa: E402
from ps3mca.ui.main import MainWindow  # noqa: E402
from ps3mca.ui.theme import T  # noqa: E402

T.reduce_motion = True
T.apply(app)
TOOL = os.path.join(HERE, "fake_tool.py")
ID_A, ID_B = "a1b2c3d4e5f60718", "0f1e2d3c4b5a6978"
hw.HwArbiter.RESTART_MS = 40
hw.HwArbiter.SETTLE_MS = 0


class FakeProbe:
    """Mounts as recorded by fake_fuse.py, plus whatever a test adds."""

    def __init__(self, state):
        self.state = state
        self.extra, self.daemons, self.tools = [], [], []
        self.flushing_until = 0

    def scan(self):
        s = mounts.Scan()
        try:
            with open(os.path.join(self.state, "mounts.json")) as f:
                recorded = json.load(f)
        except (OSError, ValueError):
            recorded = []
        s.mounts = [mounts.MountInfo(m["mountpoint"], m["ro"], m["id"], tuple(m["dev"]), m["pid"],
                                     m["source"], "ro" if m["ro"] else "rw") for m in recorded] + list(self.extra)
        s.daemons = [(m.pid, m.source, m.mountpoint) for m in s.mounts] + list(self.daemons)
        s.tools = list(self.tools)
        return s

    def alive(self, pid):
        return time.monotonic() < self.flushing_until


class Case(unittest.TestCase):
    images = 0
    start = True
    card = True

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=ROOT)
        self.state = os.path.join(self.dir, "state")
        os.mkdir(self.state)
        os.environ["FAKE_TOOL_STATE"] = self.state
        os.environ["PS3MCA_TOOL"] = TOOL
        os.environ["PS3MCA_FUSE"] = os.path.join(HERE, "fake_fuse.py")
        os.environ["PS3MCA_FUSERMOUNT"] = os.path.join(HERE, "fake_fusermount.py")
        self.world = virtual.DiskWorld(self.state)
        names = [s[0] for s in virtual._SPEC]
        self.names = names
        if self.card:
            self.insert(ID_A, saves=names[:3])
        self.paths = []
        for i in range(self.images):
            self.paths.append(self.image(f"img{i}.ps2", names[i + 3:i + 5]))
        self.settings = Settings(os.path.join(self.dir, "settings.json"))
        self.settings.set(backup_dir=os.path.join(self.dir, "backups"),
                          mountpoint=os.path.join(self.dir, "mnt"))
        self.probe = FakeProbe(self.state)
        self.env = RealEnv(self.settings, self.probe, mounts.LauncherLock())
        self.before()
        self.studio = Studio(self.settings, self.env)
        self.win = MainWindow(self.studio)
        self.win.resize(1280, 800)
        self.win.show()
        self.toasts = []
        add = self.win.toasts.add
        self.win.toasts.add = lambda *a, **k: (self.toasts.append(a), add(*a, **k))[1]
        if self.start:
            self.studio.start()
            for p in self.paths:
                self.studio.open_image(p)
            if self.card and not self.probe.extra and not self.probe.daemons:
                self.until(lambda: self.hw.content == "ready")
            self.settle()

    def before(self):
        pass

    def tearDown(self):
        st = self.studio
        self.inject()
        st.hw.mount = None
        for _ in range(600):
            if st.op and st.op.cancellable:
                st.op.cancel()
            if st.shutdown():
                break
            self.spin(20)
        self.assertFalse(os.path.exists(os.path.join(self.state, "OVERLAP")),
                         "two processes used the adaptor at once")
        self.win._quit_choice, self.win._closing = "leave", True
        self.win.close()
        self.win.deleteLater()
        st.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.spin(10)

    # -- helpers --
    @property
    def hw(self):
        return self.studio.hw

    def image(self, name, saves=(), total_kb=8000, **kw):
        p = os.path.join(self.dir, name)
        self.world.store(p, virtual.VCard(saves=virtual.demo_saves(list(saves)), total_kb=total_kb, **kw))
        return p

    def insert(self, card_id, saves=(), **kw):
        self.world.store("hw", virtual.VCard(card_id, saves=virtual.demo_saves(list(saves)), **kw))

    def eject(self):
        os.unlink(os.path.join(self.state, "hw.json"))

    def inject(self, **cmds):
        with open(os.path.join(self.state, "inject.tmp"), "w") as f:
            json.dump(cmds, f)
        os.replace(os.path.join(self.state, "inject.tmp"), os.path.join(self.state, "inject.json"))

    def calls(self, cmd=None):
        try:
            with open(os.path.join(self.state, "calls.log")) as f:
                c = [json.loads(x) for x in f]
        except OSError:
            c = []
        return [x for x in c if cmd is None or x[0] == cmd]

    def mount_calls(self):
        try:
            with open(os.path.join(self.state, "mounts.log")) as f:
                return [json.loads(x) for x in f]
        except OSError:
            return []

    def spin(self, ms=30):
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
            time.sleep(.002)

    def until(self, f, ms=15000, what=""):
        end = time.monotonic() + ms / 1000
        while not f():
            if time.monotonic() > end:
                self.fail(f"timed out {what}: hw={self.hw.presence}/{self.hw.content} "
                          f"arb={self.studio.arbiter.state} op={self.studio.op and self.studio.op.step}")
            self.spin(10)

    def settle(self):
        """No operation and no background reading."""
        self.until(lambda: not self.studio.busy and not self.studio._bg and not self.studio.arbiter.queue
                   and not self.studio.arbiter.active
                   and all(d.content != "loading" for d in self.studio.devices))

    def finish(self):
        self.until(lambda: not self.studio.busy)
        self.settle()
        return self.studio.history[0].outcome if self.studio.history else None

    @property
    def sheet(self):
        return self.win.overlay.top

    def dismiss(self):
        while self.win.overlay.active:
            self.sheet.close_now()

    def select(self, dev, *names):
        self.win.sidebar.select(dev)
        self.win.contents.select_names(set(names))
        return [s for s in dev.saves if s.name in names]

    def hw_card(self):
        return self.world.load("hw")

    def ok_toasts(self):
        return [t for t in self.toasts if t[0] == "ok"]



