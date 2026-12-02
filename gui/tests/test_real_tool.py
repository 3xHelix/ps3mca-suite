"""Integration with the real ps3mca-cli, on image files in a temporary folder only.

Set PS3MCA_REAL_TOOL to a built ps3mca-cli, and optionally PS3MCA_REAL_IMAGE to an
image to copy. The development guard refuses `hw` for this program.
"""
import os
import shutil
import subprocess
import unittest

from tests.harness import Case, mounts, virtual
from ps3mca import guard, ops
from ps3mca.ui.overlay import ConfirmSheet
from ps3mca.ui.transfer import ConflictSheet
from ps3mca.ui.wizards import BackupWizard, RestoreWizard

REAL = os.environ.get("PS3MCA_REAL_TOOL", "")
FUSE = os.environ.get("PS3MCA_REAL_FUSE", "")
IMAGE = os.environ.get("PS3MCA_REAL_IMAGE", "")


@unittest.skipUnless(os.path.isfile(REAL), "PS3MCA_REAL_TOOL is not set")
class Real(Case):
    card = False
    start = False

    def before(self):
        os.environ["PS3MCA_TOOL"] = REAL

    def setUp(self):
        super().setUp()
        self.assertFalse(guard.is_fake(REAL))
        self.studio.start(watch=False)
        self.settle()

    def new(self, name="a.ps2", mb=8, fmt="ps2"):
        p = os.path.join(self.dir, name)
        self.studio.run(ops.make_create(self.studio, p, mb, fmt))
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        d = self.studio.open_image(p)
        self.settle()
        self.assertEqual((d.content, d.error), ("ready", None))
        return d

    def psu(self, name, kb=20):
        p = os.path.join(self.dir, name + ".psu")
        icn = virtual.make_icn("gem", (10, 200, 120), (200, 255, 220))
        with open(p, "wb") as f:
            f.write(virtual.psu_build(name, {"icon.sys": virtual.make_icon_sys("Title", name[:8], (5, 90, 160)),
                                             "icon.icn": icn, "data": os.urandom(kb * 1024)}))
        return p

    def test_hardware_is_refused(self):
        for args in (["info", "hw"], ["watch"]):
            t = self.env.task(args, "x") if args != ["watch"] else self.env.watch(None, None)
            t.start()
            self.assertEqual(t.outcome.code, "refused")
        self.studio.load(self.hw, user=True)
        self.settle()
        self.assertEqual(self.hw.error.code, "refused")

    def test_save_management(self):
        for fmt in ("ps2", "raw"):
            a, b = self.new(f"a-{fmt}.ps2", fmt=fmt), self.new(f"b-{fmt}.ps2", fmt=fmt)
            p1, p2 = self.psu("BASLUS-29001A"), self.psu("BESLES-59002B")
            self.win.start_import(a, [p1, p2])
            self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
            self.assertEqual({s.name for s in a.saves}, {"BASLUS-29001A", "BESLES-59002B"})
            s = a.save("BASLUS-29001A")
            self.assertEqual((s.title1, s.icon_state, s.region), ("Title", "ready", "NTSC-U"))
            self.win.start_transfer(a, list(a.saves), b, False)
            self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
            self.win.start_transfer(a, list(a.saves), b, False)
            c = self.sheet
            self.assertIsInstance(c, ConflictSheet)
            c.rows[0]._set("replace")
            c.rows[1]._set("rename")
            c._go()
            self.assertIsInstance(self.sheet, ConfirmSheet)
            self.sheet.ack.setChecked(True)
            self.sheet.b_ok.click()
            self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
            self.assertEqual(len(b.saves), 3)
            self.win.start_transfer(b, [x for x in b.saves if x.name.endswith("-2")], a, True)
            self.sheet.ack.setChecked(True)
            self.sheet.b_ok.click()
            self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
            self.assertEqual((len(a.saves), len(b.saves)), (3, 2))
            self.studio.run(ops.make_delete(self.studio, b.guard([x.name for x in b.saves])))
            self.assertTrue(self.finish().ok)
            self.assertEqual(b.saves, [])
            self.studio.run(ops.make_check(self.studio, a.key, "a"))
            self.assertEqual(self.finish().data["errors"], [])
            self.dismiss()
            out = os.path.join(self.dir, f"out-{fmt}")
            os.mkdir(out)
            self.select(a, "BASLUS-29001A")
            self.win.export_dialog(out)
            self.assertTrue(self.finish().ok)
            self.assertTrue(ops.same_files(p1, f"{out}/BASLUS-29001A.psu"))

    def test_failures(self):
        a = self.new()
        self.studio.run(ops.make_create(self.studio, a.key, 8, "ps2"))
        self.assertEqual(self.finish().code, "exists")
        self.dismiss()
        big = self.psu("BASLUS-29003BIG", 8100)
        self.studio.run(ops.make_import(self.studio, a.guard(), [(big, None, False)]))
        self.assertEqual(self.finish().code, "space")
        self.dismiss()
        junk = os.path.join(self.dir, "junk.ps2")
        with open(junk, "wb") as f:
            f.write(os.urandom(8650752))
        d = self.studio.open_image(junk)
        self.settle()
        self.assertEqual(d.content, "error")
        self.assertFalse(self.win.a["delete"].isEnabled())
        os.unlink(junk)
        self.studio.load(d)
        self.settle()
        self.assertEqual(d.content, "error")

    def test_backup_and_restore_wizards(self):
        a, b = self.new("a.ps2"), self.new("b.ps2")
        self.studio.run(ops.make_import(self.studio, a.guard(), [(self.psu("BASLUS-29001A"), None, False)]))
        self.assertTrue(self.finish().ok)
        self.select(a)
        self.win.a["backup"].trigger()
        w = self.sheet
        self.assertIsInstance(w, BackupWizard)
        for _ in range(3):
            w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertTrue(w.op.outcome.ok, w.op.outcome)
        out = w.dst.field.path
        self.dismiss()
        self.spin(50)
        self.settle()
        img = self.studio.device(os.path.realpath(out))
        self.select(img)
        self.win.a["restore"].trigger()
        w = self.sheet
        self.assertIsInstance(w, RestoreWizard)
        w.next()
        w.dst._pick(b)
        w.next()
        w.chk.edit.setText(w.chk.phrase)
        pre = w.chk.pre.path
        w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertTrue(w.op.outcome.ok, w.op.outcome)
        self.assertTrue(os.path.isfile(pre))
        self.dismiss()
        self.settle()
        self.assertEqual([s.name for s in b.saves], ["BASLUS-29001A"])
        self.studio.run(ops.make_verify(self.studio, a.key, b.key))
        self.assertTrue(self.finish().data["equal"])
        self.dismiss()
        conv = os.path.join(self.dir, "c.vmc")
        self.studio.run(ops.make_convert(self.studio, a.key, conv, "raw"))
        self.assertTrue(self.finish().ok)
        self.studio.run(ops.make_verify(self.studio, a.key, conv))
        self.assertTrue(self.finish().data["equal"])
        self.dismiss()
        self.studio.run(ops.make_format(self.studio, b.guard(), os.path.join(self.dir, "pre.ps2")))
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.assertEqual(b.saves, [])

    @unittest.skipUnless(os.path.isfile(IMAGE), "PS3MCA_REAL_IMAGE is not set")
    def test_a_real_card_image(self):
        p = os.path.join(self.dir, "card.ps2")
        shutil.copyfile(IMAGE, p)
        os.chmod(p, 0o600)
        d = self.studio.open_image(p)
        self.settle()
        self.assertEqual(d.content, "ready")
        self.assertTrue(d.saves)
        self.assertTrue(any(s.icon_state == "ready" for s in d.saves))
        out = os.path.join(self.dir, "b.ps2")
        self.studio.run(ops.make_backup(self.studio, d.guard(), out, "ps2", True))
        self.assertTrue(self.finish().ok)
        with open(p, "rb") as x, open(out, "rb") as y:
            self.assertEqual(x.read(), y.read())

    @unittest.skipUnless(os.path.isfile(FUSE) and os.path.exists("/dev/fuse"), "PS3MCA_REAL_FUSE is not set")
    def test_mounted_image(self):
        """A real FUSE mount of a scratch image, below the temporary folder only."""
        a = self.new("m.ps2")
        src = self.psu("BASLUS-29001A")
        self.studio.run(ops.make_import(self.studio, a.guard(), [(src, None, False)]))
        self.assertTrue(self.finish().ok)
        os.environ["PS3MCA_FUSE"], os.environ["PS3MCA_SUITE_REAL_PROBE"] = FUSE, "tmp"
        os.environ.pop("PS3MCA_FUSERMOUNT")
        self.studio.arbiter.probe = self.env.probe = mounts.MountProbe()
        mp = os.path.join(self.dir, "mp")
        try:
            for rw in (False, True):
                self.studio.run(ops.make_mount(self.studio, a.guard(), mp, rw))
                self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
                self.assertEqual(a.badge[0], "rw" if rw else "ro")
                self.assertTrue(a.mount.pid)
                self.settle()
                self.assertIn("BASLUS-29001A", [s.name for s in a.saves])
                self.assertEqual(a.save("BASLUS-29001A").icon_state, "ready")
                out = os.path.join(self.dir, f"o{rw}.psu")
                self.studio.run(ops.make_export(self.studio, a.guard(["BASLUS-29001A"]), [("BASLUS-29001A", out)]))
                self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
                self.assertTrue(ops.same_files(src, out))
                self.settle()
                new = self.psu("BESLES-59002B")
                self.studio.run(ops.make_import(self.studio, a.guard(), [(new, None, False)]))
                self.assertEqual(self.finish().code, "" if rw else "readonly")
                self.settle()
                if rw:
                    self.studio.run(ops.make_import(self.studio, a.guard(["BASLUS-29001A"]), [(src, None, True)]))
                    self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
                    self.settle()
                    self.studio.run(ops.make_delete(self.studio, a.guard(["BESLES-59002B"])))
                    self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
                    self.settle()
                    self.assertEqual([s.name for s in a.saves], ["BASLUS-29001A"])
                self.studio.run(ops.make_check(self.studio, a.key, "x"))
                self.assertEqual(self.finish().ok, not rw)      # locked against writers only
                self.dismiss()
                self.settle()
                pid = a.mount.pid
                self.studio.run(ops.make_unmount(self.studio, a))
                self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
                self.assertFalse(os.path.isdir(f"/proc/{pid}"))
                self.assertIsNone(a.mount)
                self.settle()
            self.studio.run(ops.make_check(self.studio, a.key, "x"))
            self.assertEqual(self.finish().data["errors"], [])
            self.dismiss()
        finally:
            os.environ.pop("PS3MCA_SUITE_REAL_PROBE")
            if os.path.ismount(mp):
                subprocess.run(["fusermount3", "-u", mp], check=False)


if __name__ == "__main__":
    unittest.main()
