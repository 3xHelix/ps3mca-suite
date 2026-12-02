"""The window against the real helper code and a simulated PS1 card.

The helper is built here from src/ with test/fake_usb.c in place of libusb, so it
cannot reach a USB device; that is why the guard lets it use the name `hw`."""
import os
import random
import shutil
import struct
import subprocess
import unittest

from PySide6.QtWidgets import QLabel

from tests.harness import Case, HERE
from ps3mca import ops
from ps3mca.formats import ps1
from ps3mca.ui.main import FormatSheet
from ps3mca.ui.overlay import ConfirmSheet
from ps3mca.ui.wizards import BackupWizard, RestoreWizard

ROOT = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(HERE, "fake_ps1_tool")


def mcs(name, blocks, seed=1, frames=2, title="Ｔｅｓｔ　Ｓａｖｅ"):
    h = (struct.pack("<IIH", 0x51, blocks * 8192, 0xffff if blocks == 1 else 1) + name.encode()).ljust(127, b"\0")
    x = 0
    for b in h:
        x ^= b
    head = (b"SC" + bytes([0x10 + frames, blocks]) + title.encode("shift_jis")).ljust(96, b"\0")
    return h + bytes([x]) + (head + random.Random(seed).randbytes(400)).ljust(blocks * 8192, b"\x21")


def setUpModule():
    if not shutil.which("gcc"):
        raise unittest.SkipTest("no compiler")
    flags = subprocess.check_output(["pkg-config", "--cflags", "libusb-1.0"], text=True).split()
    src = [os.path.join(ROOT, "src", f + ".c") for f in
           "tool ps3mca_backend ecc superblock ps2fs_core sha256 ps1fs file_backend".split()]
    subprocess.check_call(["gcc", "-O1", "-std=gnu11", "-pthread", "-DPS1_BUSY_US=20", *flags, *src,
                           os.path.join(ROOT, "test", "fake_usb.c"), "-o", TOOL])
    assert "libusb" not in subprocess.check_output(["ldd", TOOL], text=True)


def tearDownModule():
    if os.path.exists(TOOL):
        os.unlink(TOOL)


class Ps1(Case):
    card = start = False

    def before(self):
        self.img = os.path.join(self.dir, "fakecard")
        os.environ.update(PS3MCA_TOOL=TOOL, FAKE_STATE="ps1", FAKE_CARD=self.img)
        subprocess.check_call([TOOL, "create", self.img, "--size", "ps1"], stdout=subprocess.DEVNULL)
        for n, k in (("BASCUS-94163FF7-S01", 1), ("BASLUS-00594METAL", 3)):
            subprocess.check_call([TOOL, "import", self.img, self.file(n, k)], stdout=subprocess.DEVNULL)

    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("FAKE_STATE", "FAKE_CARD")])
        self.studio.start()
        self.until(lambda: self.hw.content == "ready")
        self.settle()

    def file(self, name, blocks, seed=1):
        p = os.path.join(self.dir, f"{name}-{seed}.mcs")
        with open(p, "wb") as f:
            f.write(mcs(name, blocks, seed))
        return p

    def data(self):
        with open(self.img, "rb") as f:
            return f.read()

    def pick(self, *names):
        self.win._sel = lambda: [s for s in self.hw.saves if s.name in names]

    def confirm(self):
        s = self.sheet
        self.assertIsInstance(s, ConfirmSheet)
        if s.ack:
            s.ack.setChecked(True)
        if s.typed:
            s.edit.setText(s.typed)
        s.b_ok.click()

    def backups(self):
        d = os.path.join(self.dir, "backups")
        return sorted(os.listdir(d), key=lambda n: os.stat(os.path.join(d, n)).st_mtime_ns) if os.path.isdir(d) else []

    def test_shows_the_card(self):
        self.assertTrue(self.hw.ps1)
        self.assertEqual([s.name for s in self.hw.saves], ["BASCUS-94163FF7-S01", "BASLUS-00594METAL"])
        s = self.hw.saves[1]
        self.assertEqual((s.kb, s.title1, s.icon_state, len(s.frames)), (24, "Test Save", "ready", 2))
        self.assertEqual(self.hw.free_kb, 88)
        self.assertFalse(self.hw.fmcb)
        self.assertEqual(len(self.hw.card_id), 16)
        self.win.grab()

    def test_import_several_backs_up_each_time(self):
        before = self.data()
        self.win.start_import(self.hw, [self.file("BASLUS-1A", 1), self.file("BASLUS-2B", 2)])
        self.confirm()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        self.assertEqual(len(self.hw.saves), 4)
        b = self.backups()
        self.assertEqual(len(b), 2)
        with open(os.path.join(self.dir, "backups", b[0]), "rb") as f:
            self.assertEqual(f.read(), before)

    def test_delete_and_recover(self):
        before = self.data()
        self.pick("BASLUS-00594METAL")
        self.win.delete_dialog()
        self.confirm()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        self.assertEqual(self.hw.deleted, ["BASLUS-00594METAL"])
        self.assertTrue(self.win.a["undelete"].isEnabled())
        self.win.undelete_dialog()
        self.confirm()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        self.assertEqual((self.data(), self.hw.deleted), (before, []))
        self.assertFalse(self.win.a["undelete"].isEnabled())

    def test_export(self):
        self.pick("BASLUS-00594METAL")
        self.win.export_dialog(self.dir)
        self.assertTrue(self.finish().ok)
        with open(os.path.join(self.dir, "BASLUS-00594METAL.mcs"), "rb") as f:
            self.assertEqual(f.read(), mcs("BASLUS-00594METAL", 3))

    def test_changed_contents_refuse(self):
        g = self.hw.guard(["BASLUS-00594METAL"])
        d = bytearray(self.data())
        d[70000] ^= 1
        with open(self.img, "wb") as f:
            f.write(d)
        self.studio.run(ops.make_delete(self.studio, g))
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.data(), bytes(d))
        self.settle()

    def test_move_to_an_image_and_never_to_a_ps2_one(self):
        p = os.path.join(self.dir, "b.mcr")
        self.studio.run(ops.make_create(self.studio, p, "ps1", "raw"))
        self.assertTrue(self.finish().ok)
        img = self.studio.open_image(p)
        self.settle()
        n = "BASCUS-94163FF7-S01"
        self.studio.run(ops.make_transfer(self.studio, self.hw.guard([n]), img.guard(), [(n, None, False)], move=True))
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        self.assertEqual([s.name for s in img.saves], [n])
        self.assertEqual([s.name for s in self.hw.saves], ["BASLUS-00594METAL"])
        q = os.path.join(self.dir, "p2.vmc")
        self.studio.run(ops.make_create(self.studio, q, 8, "raw"))
        self.assertTrue(self.finish().ok)
        two = self.studio.open_image(q)
        self.settle()
        before = self.data()
        n = "BASLUS-00594METAL"
        self.studio.run(ops.make_transfer(self.studio, self.hw.guard([n]), two.guard(), [(n, None, False)], move=True))
        self.assertEqual(self.finish().code, "unsupported")
        self.settle()
        self.assertEqual((self.data(), two.saves), (before, []))

    def test_backup_format_restore(self):
        before = self.data()
        self.win.a["backup"].trigger()
        w = self.sheet
        self.assertIsInstance(w, BackupWizard)
        w.src._pick(self.hw)
        w.next()
        out = w.dst.field.path
        self.assertTrue(out.endswith(".mcr"), out)
        w.next()
        w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertTrue(w.op.outcome.ok, w.op.outcome)
        self.dismiss()
        self.settle()
        with open(out, "rb") as f:
            self.assertEqual(f.read(), before)
        self.select(self.hw)
        self.win.a["format"].trigger()
        s = self.sheet
        self.assertIsInstance(s, FormatSheet)
        s.edit.setText("FORMAT 000000")
        self.assertFalse(s.b_ok.isEnabled())
        self.confirm()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        self.assertEqual(self.hw.saves, [])
        img = self.studio.device(out)
        self.select(img)
        self.win.a["restore"].trigger()
        w = self.sheet
        self.assertIsInstance(w, RestoreWizard)
        w.next()
        w.dst._pick(self.hw)
        w.next()
        w.chk.edit.setText(w.chk.phrase)
        w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertTrue(w.op.outcome.ok, w.op.outcome)
        self.dismiss()
        self.settle()
        self.assertEqual(self.data(), before)

    def test_check_and_no_rw_mount(self):
        self.win.check_card()
        self.assertTrue(self.finish().ok)
        self.dismiss()
        self.settle()
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), os.path.join(self.dir, "mnt"), True))
        self.assertEqual(self.finish().code, "readonly")
        self.settle()

    def test_parsers_survive_anything(self):
        r = random.Random(5)
        for _ in range(3000):
            b = r.randbytes(r.choice([0, 2, 100, 512, 600, 8246, 8320]))
            for f in (ps1.parse_icon, ps1.parse_single):
                try:
                    f(b if r.random() < .5 else b"SC" + b[2:])
                except ps1.Ps1Error:
                    pass

    def test_no_ps2_wording_on_a_ps1_card(self):
        def shown(w):
            out = []
            for c in w.findChildren(QLabel):
                if c.isVisibleTo(w):
                    out.append(c.text())
            return " | ".join(out)
        self.select(self.hw)
        self.win.show_tab(1)
        self.spin(50)
        t = shown(self.win.details)
        kv = " | ".join(str(r) for k in self.win.details.kv.values() for r in getattr(k, "rows", []))
        self.assertIn("PS1 native", t + kv)
        self.assertIn("Contents ID", t + kv)
        for bad in ("PS2", "Journal", "IFC", "FreeMcBoot", "Root directory", "Erase block", "Key file"):
            self.assertNotIn(bad, t + kv)
        self.win.a["format"].trigger()
        t = shown(self.sheet)
        for bad in ("PS2 native", "FreeMcBoot", "geometry"):
            self.assertNotIn(bad, t)
        self.dismiss()
