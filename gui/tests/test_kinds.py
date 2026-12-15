"""Read-only kinds of cards in the window, against the fake helper, and the Find list."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from tests.harness import Case, ID_A
from ps3mca import mcp2, ops
from ps3mca.model import CardInfo
from ps3mca.ui.mcp2_ui import FindSheet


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

    def test_pro2_looks_like_one_and_its_screen_opens_the_manager(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtTest import QTest
        from ps3mca.ui.mcp2_ui import MemCardSheet
        self.assertFalse(self.hw.is_pro2)
        self.become(maker="mmce", mmce="8b2700", volatile=True)
        self.assertTrue(self.hw.is_pro2)
        st = self.win.inspector.stage
        st.repaint()
        self.assertIsNotNone(st._screen)
        pos = st._screen.center().toPoint()
        QTest.mouseMove(st, pos)
        self.spin(20)
        self.assertTrue(st._hot)
        self.assertIn("Ctrl+Shift+P", st.toolTip())
        QTest.mouseClick(st, Qt.MouseButton.LeftButton, pos=pos)
        self.spin(50)
        self.assertIsInstance(self.win.overlay.top, MemCardSheet)
        self.dismiss()
        QTest.mouseClick(st, Qt.MouseButton.LeftButton, pos=QPointF(5, 5).toPoint())
        self.spin(30)
        self.assertFalse(self.win.overlay.active)                 # only the screen opens it

    def test_sidebar_screen_opens_the_manager_too(self):
        from PySide6.QtTest import QTest
        from ps3mca.ui.mcp2_ui import MemCardSheet
        self.become(maker="mmce", mmce="8b2700", volatile=True)
        tile = self.win.sidebar.tiles["hw"]
        tile.repaint()
        self.assertIsNotNone(tile._screen)
        pos = tile._screen.center().toPoint()
        QTest.mouseMove(tile, pos)
        self.spin(20)
        self.assertIn("Ctrl+Shift+P", tile.toolTip())
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=pos)
        self.spin(50)
        self.assertIsInstance(self.win.overlay.top, MemCardSheet)

    def test_sony_stays_writable(self):
        self.select(self.hw)
        self.assertEqual(self.hw.info.maker_text, "Answers like a Sony card")
        for k in ("format", "import", "backup", "mount"):
            self.assertTrue(self.win.a[k].isEnabled(), k)

    def test_texts(self):
        def t(**k):
            return CardInfo({"system": "ps2", **k}).maker_text
        self.assertEqual(t(maker="mmce", mmce="8b2700"), "MemCard Pro2")
        self.assertEqual(t(maker="mmce", mmce="010200"), "MemCard Pro2")
        self.assertEqual(t(maker="mmce", mmce="010100"), "Reports itself as SD2PSX")
        self.assertEqual(t(maker="mmce", mmce="01ff00"), "Memory card emulator (MMCE)")
        self.assertEqual(t(maker="mmce", mmce="bridge"), "MemCard Pro2 acting as the adaptor")
        self.assertTrue(CardInfo({"system": "ps2", "maker": "mmce", "mmce": "bridge"}).pro2)
        self.assertFalse(CardInfo({"system": "ps2", "maker": "mmce", "mmce": "0103"}).pro2)
        self.assertIn("plugged in as the adaptor", CardInfo({"system": "ps2", "maker": "mmce", "mmce": "bridge", "readonly": True}).why_readonly)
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

    def test_third_party_128_wrong_layout(self):
        self.become(maker="third-party", readonly=True, pages_per_block=32, login="retail 1")
        self.assertIn("different size", self.hw.info.why_readonly)
        self.blocked("Third-party card")

    def test_third_party_128_is_writable(self):
        self.become(maker="third-party", readonly=False, pages_per_block=32, login="retail 1")
        self.select(self.hw)
        self.assertEqual(self.hw.info.why_readonly, "")
        for k in ("format", "import", "backup", "mount"):
            self.assertTrue(self.win.a[k].isEnabled(), k)
        from ps3mca.ui.speed_ui import why_no_write
        self.assertIn("32", why_no_write(self.hw))

    def test_imports_to_32_page_cards_are_fast(self):
        from ps3mca import virtual
        for ppb, fast in ((16, False), (32, True)):
            p = self.dir + f"/n{ppb}.psu"
            with open(p, "wb") as f:
                f.write(virtual.psu_build(f"BASLUS-290{ppb}N", {"a": b"1" * 5000}))
            self.become(maker="third-party", readonly=False, pages_per_block=ppb, login="retail 1")
            n = len(self.calls("import"))
            self.win.start_import(self.hw, [p])
            if self.sheet is not None and hasattr(self.sheet, "ack"):
                if self.sheet.ack:
                    self.sheet.ack.setChecked(True)
                self.sheet.b_ok.click()
            self.finish()
            calls = self.calls("import")
            self.assertEqual(len(calls), n + 1)
            self.assertEqual("--fast" in calls[-1], fast, calls[-1])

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
