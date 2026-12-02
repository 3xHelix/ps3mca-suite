"""Read-only kinds of cards in the window, against the fake helper, and the Find list."""
import os

from PySide6.QtWidgets import QLabel

from tests.harness import Case, ID_A
from ps2mc import mcp2, ops
from ps2mc.model import CardInfo
from ps2mc.ui.mcp2_ui import FindSheet


class Kinds(Case):
    images = 1

    def become(self, **kw):
        info = self.hw.info
        for k, v in kw.items():
            setattr(info, k, v)
        self.hw.changed.emit()
        self.hw.contents_changed.emit()
        self.select(self.hw)
        self.spin(30)

    def test_sony_stays_writable(self):
        self.select(self.hw)
        self.assertEqual(self.hw.info.maker_text, "Answers like a Sony card")
        for k in ("format", "import", "backup", "mount"):
            self.assertTrue(self.win.a[k].isEnabled(), k)

    def test_texts(self):
        def t(**k):
            return CardInfo({"system": "ps2", **k}).maker_text
        self.assertEqual(t(maker="mmce", mmce="8b2700"), "MemCard PRO2 (likely)")
        self.assertEqual(t(maker="mmce", mmce="010200"), "Reports itself as MemCard PRO2")
        self.assertEqual(t(maker="mmce", mmce="010100"), "Reports itself as SD2PSX")
        self.assertEqual(t(maker="mmce", mmce="01ff00"), "Memory card emulator (MMCE)")
        self.assertEqual(t(maker="third-party"), "Third-party card")
        self.assertEqual(t(maker="<b>"), "")
        self.assertEqual(t(), "")
        self.assertNotIn("genuine", " ".join(t(maker=m) for m in ("sony", "unknown", "third-party")).lower())

    def blocked(self, what):
        for k in ("format", "import", "delete", "move"):
            self.win._sel = lambda: self.hw.saves[:1]
            self.assertFalse(self.win.a[k].isEnabled(), k)
        for k in ("backup", "check", "mount"):
            self.assertTrue(self.win.a[k].isEnabled(), k)
        self.win.show_tab(1)
        self.win.details._sig = 0           # the same object was changed in place
        self.win.details.refresh()
        self.spin(40)
        t = " | ".join(x.text() for x in self.win.details.findChildren(QLabel))
        self.assertIn(what, t)
        self.assertIn("can only be read", t)
        self.win.mount_dialog()
        self.assertEqual(self.sheet.mode.value, "ro")
        self.dismiss()
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), os.path.join(self.dir, "m"), True))
        self.assertEqual(self.finish().code, "readonly")
        for c in ("import", "format", "rm", "copy", "restore"):
            self.assertEqual(self.calls(c), [])

    def test_third_party_128(self):
        self.become(maker="third-party", readonly=True, pages_per_block=32, login="retail 1")
        self.assertIn("32 pages", self.hw.info.why_readonly)
        self.blocked("Third-party card")

    def test_pro2(self):
        self.become(maker="mmce", mmce="8b2700", readonly=True, login="retail 1")
        self.assertTrue(self.hw.info.pro2)
        self.blocked("MemCard PRO2")

    def test_export_still_works(self):
        self.become(maker="third-party", readonly=True)
        self.win._sel = lambda: self.hw.saves[:1]
        self.win.export_dialog(self.dir)
        self.assertTrue(self.finish().ok)

    def test_find_reads_a_table_and_sends_nothing(self):
        p = os.path.join(self.dir, "arp")
        with open(p, "w") as f:
            f.write("IP address HW type Flags HW address Mask Device\n"
                    "10.0.0.9 0x1 0x2 aa:bb:cc:dd:ee:ff * eth0\n"
                    "10.0.0.5 0x1 0x2 cc:ba:97:01:02:03 * eth0\n10.0.0.5 0x1 0x2 cc:ba:97:01:02:03 * br0\n"
                    "10.0.0.7 0x1 0x0 00:00:00:00:00:00 * eth0\njunk\n<b> 1 2 zz\n10.0.0.8 0x1 0x2 xx:yy * e\n")
        found = mcp2.neighbours(p)
        self.assertEqual(found, [("10.0.0.5", "ccba97010203"), ("10.0.0.9", "aabbccddeeff")])
        self.assertEqual(mcp2.neighbours(os.path.join(self.dir, "none")), [])
        got = []
        s = FindSheet(found, got.append)
        self.win.overlay.present(s)
        s.ok()
        self.assertEqual(got, [])
        self.assertFalse(s.b_ok.isEnabled())
        s.list.item(1).setSelected(True)
        s.list.setCurrentRow(1)
        s.b_ok.click()
        self.assertEqual(got, ["aabbccddeeff"])
        self.assertIsNotNone(ID_A)
