"""Tools > Speed Test, against the fake helper."""
from PySide6.QtWidgets import QLabel

from tests.harness import Case
from ps3mca.ui.overlay import MessageSheet
from ps3mca.ui.speed_ui import SpeedSheet


class Speed(Case):
    images = 1

    def texts(self, w):
        return " ".join(x.text() for x in w.findChildren(QLabel))

    def start(self, write=False):
        self.select(self.hw)
        self.assertTrue(self.win.a["speed"].isEnabled())
        self.win.a["speed"].trigger()
        s = self.sheet
        self.assertIsInstance(s, SpeedSheet)
        if write:
            s.write.setChecked(True)
        s.b_ok.click()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.until(lambda: isinstance(self.win.overlay.top, MessageSheet))
        return self.texts(self.win.overlay.top)

    def test_reading(self):
        t = self.start()
        for x in ("83 KB/s", "6.00 ms per page", "about 1 min 38 s to read", "direct", "Read: 128 bytes"):
            self.assertIn(x, t)
        self.assertNotIn("Writing", t)
        self.assertFalse(self.studio.history[0].writes)

    def test_writing_confirms_the_card(self):
        t = self.start(write=True)
        self.assertIn("198.0 ms per 8 KB block", t)
        self.assertIn("about 3 min 22 s to write", t)
        self.assertIn("Card unchanged", t)
        self.assertTrue(self.studio.history[0].writes)

    def test_not_for_images_or_mounted(self):
        self.select(self.studio.devices[-1])
        self.assertFalse(self.win.a["speed"].isEnabled())

    def test_no_write_test_on_an_emulator(self):
        self.hw.info.volatile = True
        self.select(self.hw)
        self.win.a["speed"].trigger()
        s = self.sheet
        self.assertFalse(s.write.isEnabled())
        self.assertIn("cloud sync", self.texts(s))
        self.dismiss()


class Checking(Case):
    """Settings > Cards: blind writes and verifying by the file."""
    images = 1

    def args(self, cmd, writes):
        return self.studio.env.task(["x", cmd, "hw"][1:], "x", writes).args

    def test_flags_follow_the_settings(self):
        s = self.studio.settings
        self.assertNotIn("--no-readback", self.args("import", True))
        self.assertNotIn("--verify-card", self.args("backup", False))
        s.set(readback=False, verify_card=True)
        self.assertIn("--no-readback", self.args("import", True))
        self.assertNotIn("--no-readback", self.args("backup", False))      # only writes
        self.assertIn("--verify-card", self.args("backup", False))
        self.assertNotIn("--no-readback", self.studio.env.task(["import", "/tmp/a.ps2", "/tmp/b.psu"], "x", True).args)

    def test_settings_sheet_saves_them(self):
        self.win.a["settings"].trigger()
        s = self.sheet
        s.readback.setChecked(False)
        s.verify_card.setChecked(True)
        s.save()
        self.assertEqual((self.studio.settings.readback, self.studio.settings.verify_card), (False, True))

    def test_speed_says_whether_writes_were_read_back(self):
        self.studio.settings.set(readback=False)
        self.select(self.hw)
        self.win.a["speed"].trigger()
        self.sheet.write.setChecked(True)
        self.sheet.b_ok.click()
        self.assertTrue(self.finish().ok)
        self.until(lambda: isinstance(self.win.overlay.top, MessageSheet))
        self.assertIn("not read back", " ".join(x.text() for x in self.win.overlay.top.findChildren(QLabel)))
