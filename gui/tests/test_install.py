"""FreeMcBoot installation and writing to an emulator: the window, the real helper code and
a simulated adaptor (test/fake_usb.c instead of libusb)."""
import os
import shutil
import subprocess
import unittest

from PySide6.QtWidgets import QLabel

from tests.harness import Case, HERE, virtual
from ps3mca import fmcb, ops
from ps3mca.formats import psu
from ps3mca.ui.settings_ui import FmcbSheet

ROOT = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(HERE, "fake_ps2_tool")


def setUpModule():
    if not shutil.which("gcc"):
        raise unittest.SkipTest("no compiler")
    flags = subprocess.check_output(["pkg-config", "--cflags", "libusb-1.0"], text=True).split()
    src = [os.path.join(ROOT, "src", f + ".c") for f in
           "tool ps3mca_backend ecc superblock ps2fs_core sha256 ps1fs file_backend".split()]
    subprocess.check_call(["gcc", "-O1", "-std=gnu11", "-pthread", *flags, *src,
                           os.path.join(ROOT, "test", "fake_usb.c"), "-o", TOOL])
    assert "libusb" not in subprocess.check_output(["ldd", TOOL], text=True)


def tearDownModule():
    if os.path.exists(TOOL):
        os.unlink(TOOL)


def package(folder, skip=()):
    for _d, _m, files in fmcb.LAYOUT:
        for _n, src, signed in files:
            if src in skip:
                continue
            p = os.path.join(folder, "FMCBinst", "INSTALL", *src.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            b = bytearray((src.encode() * 200)[:1500 + len(src)])
            if signed:
                b[20:22], b[26:28] = (128).to_bytes(2, "little"), b"\0\0"
            with open(p, "wb") as f:
                f.write(b)
    return folder


class Base(Case):
    card = start = False
    kind = ""

    def before(self):
        self.img = os.path.join(self.dir, "fakecard")
        keys = os.path.join(self.dir, "keys")
        open(keys, "w").close()
        self.settings.set(keys_path=keys)
        os.environ.update(PS3MCA_TOOL=TOOL, FAKE_CARD=self.img, FAKE_KIND=self.kind)
        subprocess.check_call([TOOL, "create", self.img, "--size", "8", "--format", "ps2"], stdout=subprocess.DEVNULL)
        subprocess.check_call([TOOL, "import", self.img, self.file("BASLUS-1")], stdout=subprocess.DEVNULL)

    def setUp(self):
        super().setUp()
        for k in ("FAKE_CARD", "FAKE_KIND", "FAKE_BADSIGN", "FAKE_CUT", "FAKE_ID"):
            self.addCleanup(os.environ.pop, k, None)
        self.studio.start()
        self.until(lambda: self.hw.content == "ready")
        self.settle()

    def file(self, name):
        p = os.path.join(self.dir, name + ".psu")
        with open(p, "wb") as f:
            f.write(virtual.psu_build(name, {"icon.sys": virtual.make_icon_sys("T", name, (5, 9, 60)), "d": b"x" * 5000}))
        return p

    def data(self):
        with open(self.img, "rb") as f:
            return f.read()

    def confirm(self):
        s = self.sheet
        if s.ack:
            s.ack.setChecked(True)
        if s.typed:
            s.edit.setText(s.typed)
        s.b_ok.click()


class Install(Base):
    def open(self):
        self.w = FmcbSheet(self.win)
        self.win.overlay.present(self.w)
        return self.w

    def test_installs_and_verifies(self):
        before = self.data()
        w = self.open()
        self.assertTrue(w.b_install.isEnabled(), w.b_install.toolTip())
        w.install(package(os.path.join(self.dir, "pkg")))
        self.assertTrue(self.sheet.keep.isChecked())     # there is a save on it
        self.confirm()
        self.until(lambda: self.studio.history, 60000)
        self.settle()
        o = self.studio.history[0].outcome
        self.assertTrue(o.ok, o)
        self.assertEqual(o.data["folders"], 7)
        with open(o.data["pre_backup"], "rb") as f:
            self.assertEqual(f.read(), before)
        names = {s.name for s in self.hw.saves}
        self.assertEqual(names, {"BASLUS-1"} | {n for n, _m, _f in fmcb.LAYOUT})
        pkg = fmcb.Package(os.path.join(self.dir, "pkg"))
        for name, mode, files in fmcb.LAYOUT:
            out = os.path.join(self.dir, name + "-x.psu")
            subprocess.check_call([TOOL, "export", self.img, name, out], stdout=subprocess.DEVNULL)
            with open(out, "rb") as f:
                s = psu.parse(f.read())
            self.assertEqual(s.mode, mode)
            got = {f[0]: (bytes(f[1]), f[2]) for f in s.files}
            self.assertEqual(set(got), {n for n, _s, _x in files})
            for n, src, sig in files:
                b, m = got[n]
                self.assertEqual(m, 0x8497)
                self.assertTrue(fmcb.signed_ok(pkg.data[src], b) if sig else b == pkg.data[src], n)
        self.assertTrue(self.hw.fmcb)
        self.assertFalse(self.open().b_install.isEnabled())
        self.assertEqual(os.listdir(os.path.dirname(self.studio.temp_path("x"))), [])

    def test_a_bad_signature_writes_nothing(self):
        before = self.data()
        os.environ["FAKE_BADSIGN"] = "1"
        self.open().install(package(os.path.join(self.dir, "pkg")))
        self.confirm()
        self.until(lambda: self.studio.history, 60000)
        self.assertEqual(self.studio.history[0].outcome.code, "mismatch")
        self.settle()
        self.assertEqual(self.data(), before)

    def test_refusals(self):
        before = self.data()
        w = self.open()
        w.install(self.dir)
        self.assertIn("does not contain", w.msg.text())
        w.install(package(os.path.join(self.dir, "p2"), skip=("SYSTEM/OSDSYS.XLF",)))
        self.assertIn("incomplete", w.msg.text())
        p = package(os.path.join(self.dir, "p3"))
        x = os.path.join(p, "FMCBinst", "INSTALL", "SYSTEM", "FMCB.XLF")
        with open(x, "wb") as f:
            f.write(b"\x7fELF" * 400)
        w.install(p)
        self.assertIn("not what it should be", w.msg.text())
        self.hw.info.maker = "third-party"
        w.install(package(os.path.join(self.dir, "p4")))
        self.assertIn("Sony", w.msg.text())
        self.hw.info.maker = "sony"
        self.hw.info.volatile = True
        w.install(os.path.join(self.dir, "p4"))
        self.assertIn("Sony", w.msg.text())
        self.assertIs(self.win.overlay.top, w)
        self.assertEqual(self.data(), before)

    def test_existing_folder_is_never_replaced(self):
        subprocess.check_call([TOOL, "import", self.img, self.file("BOOT")], stdout=subprocess.DEVNULL)
        before = self.data()
        pkg = fmcb.Package(package(os.path.join(self.dir, "pkg")))
        self.studio.run(ops.make_fmcb(self.studio, self.hw.guard(), pkg, os.path.join(self.dir, "pre.ps2")))
        self.assertEqual(self.finish().code, "exists")
        self.settle()
        self.assertEqual(self.data(), before)

    def test_another_card_is_refused(self):
        g = self.hw.guard()
        os.environ["FAKE_ID"] = "1"
        before = self.data()
        pkg = fmcb.Package(package(os.path.join(self.dir, "pkg")))
        self.studio.run(ops.make_fmcb(self.studio, g, pkg, os.path.join(self.dir, "pre.ps2")))
        self.assertEqual(self.finish().code, "stale")
        self.settle()
        self.assertEqual(self.data(), before)


class Emulator(Base):
    kind = "mmce"

    def test_write_flow(self):
        self.assertEqual(self.hw.info.maker_text, "MemCard Pro2")
        self.assertTrue(self.hw.info.volatile and not self.hw.info.readonly)
        before, first = self.data(), self.hw.card_id
        self.win.start_import(self.hw, [self.file("BASLUS-2"), self.file("BASLUS-3")])
        self.confirm()
        self.until(lambda: self.studio.history, 60000)
        self.settle()
        self.assertTrue(self.studio.history[0].outcome.ok, self.studio.history[0].outcome)
        # Now nothing may reach the adaptor, whatever the user or a timer does.
        self.assertEqual((self.studio.resting, self.hw.presence, self.hw.saves), (True, "resting", []))
        self.select(self.hw)
        self.assertEqual(self.win.contents.state.title.text(), "Let the card finish")
        self.studio.load(self.hw)
        self.studio.load(self.hw, user=True)
        self.studio.rescan()
        self.assertFalse(self.studio.run(ops.make_check(self.studio, "hw", "x")))
        self.spin(600)
        self.assertEqual((self.studio.arbiter.watch, self.studio.arbiter.active, self.studio.arbiter.queue), (None, None, []))
        for k in ("import", "format", "backup", "mount", "check", "delete"):
            self.assertFalse(self.win.a[k].isEnabled(), k)
        self.win.a["refresh"].trigger()
        self.until(lambda: self.hw.content == "ready")
        self.settle()
        self.until(lambda: self.studio.arbiter.watch is None)      # an emulator is not polled
        self.assertEqual({s.name for s in self.hw.saves}, {"BASLUS-1", "BASLUS-2", "BASLUS-3"})
        self.assertNotEqual(self.hw.card_id, first)
        d = os.path.join(self.dir, "backups")
        b = sorted(os.listdir(d), key=lambda n: os.stat(os.path.join(d, n)).st_mtime_ns)
        self.assertEqual(len(b), 2)
        with open(os.path.join(d, b[0]), "rb") as f:
            self.assertEqual(f.read(), before)

    def test_switched_card_is_refused(self):
        g = self.hw.guard(["BASLUS-1"])
        subprocess.check_call([TOOL, "import", self.img, self.file("OTHER")], stdout=subprocess.DEVNULL)
        before = self.data()
        self.studio.run(ops.make_delete(self.studio, g))
        self.assertEqual(self.finish().code, "stale")
        self.settle()
        self.assertEqual(self.data(), before)

    def test_mounts_are_read_only(self):
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), os.path.join(self.dir, "m"), True))
        self.assertEqual(self.finish().code, "readonly")
        self.win.mount_dialog()
        self.assertEqual(self.sheet.mode.value, "ro")
        self.dismiss()

    def test_rest_also_after_a_failed_write_and_not_for_reading(self):
        self.win._sel = lambda: self.hw.saves[:1]
        self.win.export_dialog(self.dir)
        self.assertTrue(self.finish().ok)
        self.assertFalse(self.studio.resting)
        self.settle()
        os.environ["FAKE_CUT"] = "4"
        self.studio.run(ops.make_delete(self.studio, self.hw.guard(["BASLUS-1"])))
        self.assertEqual(self.finish().code, "removed")
        os.environ.pop("FAKE_CUT")
        self.assertTrue(self.studio.resting)
        self.studio.end_rest()
        self.until(lambda: self.hw.content in ("ready", "error"))
        self.settle()

    def test_warns_before_writing(self):
        self.win.start_import(self.hw, [self.file("BASLUS-9")])
        t = " ".join(x.text() for x in self.sheet.findChildren(QLabel))
        self.assertIn("idle", t)
        self.dismiss()


    def test_is_not_polled_until_it_is_gone(self):
        # Known by its USB port, it is left out of the watch (--skip), which goes on for other adaptors.
        a = self.studio.arbiter
        skipped = lambda: a.watch is not None and a.watch.args[:3] == ["watch", "--skip", "1-1"] and not a.active
        self.until(skipped)
        self.spin(1200)
        self.assertTrue(skipped())
        self.assertEqual((a.queue, a.watch_wanted, a.skip), ([], True, ("1-1",)))
        self.assertTrue(self.studio.quiet)
        self.studio.rescan()
        self.spin(200)
        self.assertTrue(skipped())
        os.environ["FAKE_KIND"] = ""        # a Sony card now; noticed on Refresh
        self.select(self.hw)
        self.win.a["refresh"].trigger()
        self.until(lambda: self.hw.content == "ready" and self.hw.info.maker == "sony")
        self.until(lambda: a.watch is not None and a.watch.args == ["watch"])
        self.assertFalse(self.studio.quiet)
        os.environ["FAKE_KIND"] = "mmce"
        self.win.a["refresh"].trigger()
        self.until(lambda: self.hw.info and self.hw.info.maker == "mmce" and skipped())
        os.environ["FAKE_STATE"] = "nocard"
        self.addCleanup(os.environ.pop, "FAKE_STATE", None)
        self.win.a["refresh"].trigger()
        self.until(lambda: self.hw.presence == "empty" and a.watch is not None and a.watch.args == ["watch"])

    def test_blank_card_warning(self):
        self.hw.saves = []
        self.win.start_import(self.hw, [self.file("BASLUS-9")])
        t = " ".join(x.text() for x in self.sheet.findChildren(QLabel))
        self.assertIn("look the same", t)
        self.dismiss()


class SonyNeverRests(Base):
    def test_it(self):
        self.studio.run(ops.make_delete(self.studio, self.hw.guard(["BASLUS-1"])))
        self.assertTrue(self.finish().ok)
        self.assertFalse(self.studio.resting)
        self.settle()
        self.assertEqual((self.hw.content, self.hw.saves), ("ready", []))
