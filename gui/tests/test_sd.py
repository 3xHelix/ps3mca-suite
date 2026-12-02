"""The SD card of a MemCard PRO2, on a made-up one in a temporary folder, with the real helper."""
import os
import shutil
import subprocess
import unittest

from PySide6.QtWidgets import QLabel

from tests import test_install as ti
from tests.harness import Case, virtual
from ps3mca import ops, sdcard
from ps3mca.ui.overlay import ConfirmSheet
from ps3mca.ui.sd_ui import SdSheet

setUpModule, tearDownModule = ti.setUpModule, ti.tearDownModule


class Sd(Case):
    card = start = False

    def before(self):
        os.environ["PS3MCA_TOOL"] = ti.TOOL
        self.root = os.path.join(self.dir, "sd")
        blank = os.path.join(self.dir, "blank")
        subprocess.check_call([ti.TOOL, "create", blank, "--size", "8", "--format", "raw"], stdout=subprocess.DEVNULL)
        for cid, name, chans in (("MemoryCard1", "FMCB 1.966", (1, 2, 3)), ("SLUS-21008", "Katamari Damacy", (1,)),
                                 ("MemoryCard4", None, (1,))):
            d = os.path.join(self.root, "PS2", cid)
            os.makedirs(d)
            for n in chans:
                shutil.copy(blank, os.path.join(d, f"{cid}-{n}.mc2"))
            if name:
                with open(os.path.join(d, "name.txt"), "w") as f:
                    f.write(name)
        os.makedirs(os.path.join(self.root, "PS1"))
        self.first = os.path.join(self.root, "PS2", "MemoryCard1", "MemoryCard1-1.mc2")
        subprocess.check_call([ti.TOOL, "import", self.first, self.file("BASLUS-1")], stdout=subprocess.DEVNULL)

    def setUp(self):
        super().setUp()
        self.studio.start(watch=False)
        self.settle()

    file = ti.Base.file

    def rd(self, p):
        with open(p, "rb") as f:
            return f.read()

    def all(self):
        return {os.path.join(r, f): self.rd(os.path.join(r, f)) for r, _d, fs in os.walk(self.root) for f in fs}

    def bk(self):
        d = os.path.join(self.dir, "backups")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def show(self):
        s = self.win.open_sd(self.root)
        self.assertIsInstance(s, SdSheet)
        return s

    def pick(self, s, cid, ch):
        i = [(x.id, x.channel) for x in s.slots].index((cid, ch))
        s.list.setCurrentRow(i)
        s.list.item(i).setSelected(True)

    def dev(self, cid="MemoryCard1", ch=1):
        s = self.show()
        self.pick(s, cid, ch)
        s.b_open.click()
        self.settle()
        return self.studio.devices[-1]

    def yes(self):
        s = self.win.overlay.top
        self.assertIsInstance(s, ConfirmSheet)
        if s.ack:
            s.ack.setChecked(True)
        if s.typed:
            s.edit.setText(s.typed)
        s.b_ok.click()

    def test_lists_cards_and_channels_and_changes_nothing(self):
        before = self.all()
        s = self.show()
        self.assertEqual([(x.system, x.name, x.channel) for x in s.slots],
                         [("PS2", "FMCB 1.966", 1), ("PS2", "FMCB 1.966", 2), ("PS2", "FMCB 1.966", 3),
                          ("PS2", "MemoryCard4", 1), ("PS2", "Katamari Damacy", 1)])
        self.assertFalse(s.b_open.isEnabled())
        self.assertEqual(self.all(), before)
        for sub in ("PS2", "PS2/MemoryCard1"):
            self.assertEqual(sdcard.root_of(os.path.join(self.root, sub)), self.root)
        self.assertIsNone(sdcard.root_of(self.dir))

    def test_opens_and_names_the_channel(self):
        d = self.dev("MemoryCard1", 3)
        self.assertEqual((d.name, d.content, d.saves), ("FMCB 1.966 · channel 3", "ready", []))
        self.assertEqual([x.name for x in self.dev().saves], ["BASLUS-1"])

    def test_import_confirms_backs_up_and_touches_one_file(self):
        before = self.all()
        d = self.dev("MemoryCard1", 2)
        self.win.start_import(d, [self.file("BASLUS-7")])
        self.assertIn("channel 2", " ".join(x.text() for x in self.sheet.findChildren(QLabel)))
        self.assertEqual((self.all(), self.bk()), (before, []))
        self.yes()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        after = self.all()
        self.assertEqual([p for p in before if before[p] != after[p]], [d.key])
        self.assertEqual(set(before), set(after))
        b = self.bk()
        self.assertEqual(len(b), 1)
        self.assertTrue(b[0].startswith("pro2-MemoryCard1-2-"))
        self.assertEqual(self.rd(os.path.join(self.dir, "backups", b[0])), before[d.key])
        self.assertEqual([x.name for x in d.saves], ["BASLUS-7"])

    def test_no_backup_no_change(self):
        d = self.dev()
        before = self.all()
        with open(os.path.join(self.dir, "backups"), "w"):      # a file where the folder should be
            pass
        self.assertFalse(self.studio.run(ops.make_delete(self.studio, d.guard(["BASLUS-1"]))))
        self.settle()
        self.assertEqual(self.all(), before)
        self.assertFalse(self.studio.busy)
        self.assertTrue(any("Nothing was changed" in str(t) for t in self.toasts))

    def test_reading_makes_no_backup(self):
        d = self.dev()
        self.win._sel = lambda: d.saves
        self.win.export_dialog(self.dir)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.bk(), [])

    def test_back_up_all(self):
        before = self.all()
        s = self.show()
        s.b_all.click()
        self.yes()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        b = self.bk()
        self.assertEqual(len(b), 1)
        root = os.path.join(self.dir, "backups", b[0])
        got = {os.path.relpath(os.path.join(r, f), root): self.rd(os.path.join(r, f)) for r, _d, fs in os.walk(root) for f in fs}
        self.assertEqual(got, {os.path.relpath(p, self.root): v for p, v in before.items()})
        self.assertEqual(self.all(), before)

    def test_template(self):
        before = self.all()
        s = self.show()
        self.pick(s, "MemoryCard1", 1)
        s.b_tpl.click()
        self.yes()
        self.assertTrue(self.finish().ok)
        t = os.path.join(self.root, "PS2", "Templates", "Template_8mb.mc2")
        self.assertEqual(self.all(), {**before, t: before[self.first]})
        self.dismiss()
        s = self.show()
        self.assertEqual(len(s.slots), 5)               # the template itself is not a card
        self.pick(s, "MemoryCard1", 2)
        s.b_tpl.click()
        self.assertIn("already", s.msg.text())
        self.assertEqual(self.rd(t), before[self.first])

    def test_hostile_folder(self):
        ps2 = os.path.join(self.root, "PS2")
        os.symlink("/etc", os.path.join(ps2, "Link"))
        x = os.path.join(ps2, "X")
        os.makedirs(x)
        os.symlink(self.first, os.path.join(x, "X-1.mc2"))
        os.mkfifo(os.path.join(x, "X-2.mc2"))
        os.mkfifo(os.path.join(x, "name.txt"))
        for n, size in (("X-3.mc2", 77), ("X-9.mc2", 8 << 20), ("Y-1.mc2", 8 << 20), ("X-0.mc2", 8 << 20)):
            with open(os.path.join(x, n), "wb") as f:
                f.truncate(size)
        e = os.path.join(ps2, "Evil")
        os.makedirs(e)
        with open(os.path.join(e, "Evil-1.mc2"), "wb") as f:
            f.truncate(8 << 20)
        with open(os.path.join(e, "name.txt"), "wb") as f:
            f.write(b"<b>\x1b[31m\xff" + b"A" * 5000)
        s = self.show()
        self.assertEqual({(a.id, a.channel) for a in s.slots} - {("MemoryCard1", 1), ("MemoryCard1", 2), ("MemoryCard1", 3),
                         ("SLUS-21008", 1), ("MemoryCard4", 1)}, {("Evil", 1)})
        n = next(a.name for a in s.slots if a.id == "Evil")
        self.assertTrue(len(n) <= 81 and "\x1b" not in n)

    def pick_many(self, s, *keys):
        s.list.clearSelection()
        for k in keys:
            s.list.item([(x.id, x.channel) for x in s.slots].index(k)).setSelected(True)

    def test_open_several(self):
        s = self.show()
        self.pick_many(s, ("MemoryCard1", 1), ("MemoryCard1", 2), ("SLUS-21008", 1))
        self.assertEqual((s.b_open.text(), s.b_open.isEnabled(), s.b_pair.isEnabled(), s.b_tpl.isEnabled()),
                         ("Open 3", True, False, False))
        s.b_open.click()
        self.settle()
        self.assertEqual(sorted(d.name for d in self.studio.devices if d.sd),
                         ["FMCB 1.966 · channel 1", "FMCB 1.966 · channel 2", "Katamari Damacy · channel 1"])

    def test_copy_between_two_channels(self):
        before = self.all()
        s = self.show()
        self.pick_many(s, ("MemoryCard1", 1), ("MemoryCard1", 3))
        self.assertTrue(s.b_pair.isEnabled())
        s.b_pair.click()
        self.settle()
        t = self.win.transfer
        self.assertEqual(self.win.pages.currentIndex(), 1)
        self.assertEqual((t.left.dev.name, t.right.dev.name), ("FMCB 1.966 · channel 1", "FMCB 1.966 · channel 3"))
        self.until(lambda: t.left.dev.content == "ready" and t.right.dev.content == "ready")
        t.left.reload()
        t.left.list.selectAll()
        self.assertTrue(t.b["cr"].isEnabled())
        t.b["cr"].click()
        self.assertIn("channel 3", " ".join(x.text() for x in self.win.overlay.top.findChildren(QLabel)))
        self.yes()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        after = self.all()
        dst = t.right.dev.key
        self.assertEqual([p for p in before if before[p] != after[p]], [dst])      # only the destination changed
        self.assertEqual([x.name for x in t.right.dev.saves], ["BASLUS-1"])
        self.assertEqual([x.name for x in t.left.dev.saves], ["BASLUS-1"])
        b = self.bk()
        self.assertEqual(len(b), 1)
        self.assertTrue(b[0].startswith("pro2-MemoryCard1-3-"))
        self.assertEqual(self.rd(os.path.join(self.dir, "backups", b[0])), before[dst])

    def test_move_backs_up_both(self):
        before = self.all()
        s = self.show()
        self.pick_many(s, ("MemoryCard1", 1), ("MemoryCard1", 2))
        s.b_pair.click()
        self.settle()
        t = self.win.transfer
        self.until(lambda: t.left.dev.content == "ready" and t.right.dev.content == "ready")
        t.left.reload()
        t.left.list.selectAll()
        t.b["mr"].click()
        self.yes()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.settle()
        after = self.all()
        self.assertEqual(sorted(p for p in before if before[p] != after[p]), sorted([t.left.dev.key, t.right.dev.key]))
        self.assertEqual(([x.name for x in t.left.dev.saves], [x.name for x in t.right.dev.saves]), ([], ["BASLUS-1"]))
        self.assertEqual(sorted(x.rsplit("-", 2)[0] for x in self.bk()), ["pro2-MemoryCard1-1", "pro2-MemoryCard1-2"])

    def test_ps1_and_ps2_are_not_paired(self):
        d = os.path.join(self.root, "PS1", "MemoryCard1")
        os.makedirs(d)
        subprocess.check_call([ti.TOOL, "create", os.path.join(d, "MemoryCard1-1.mcd"), "--size", "ps1"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        s = self.show()
        self.assertIn(("PS1", 1), [(x.system, x.channel) for x in s.slots])
        s.list.clearSelection()
        s.list.item([x.system for x in s.slots].index("PS1")).setSelected(True)
        s.list.item(0).setSelected(True)
        self.assertFalse(s.b_pair.isEnabled())

    def test_a_plain_image_is_not_a_card_of_the_device(self):
        p = os.path.join(self.dir, "MemoryCard1-1.mc2")
        shutil.copy(self.first, p)
        d = self.studio.open_image(p)
        self.settle()
        self.assertIsNone(d.sd)
        self.assertEqual(virtual is not None, True)


if __name__ == "__main__":
    unittest.main()
