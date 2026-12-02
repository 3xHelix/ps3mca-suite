"""Tools > FreeMcBoot > MemCard PRO2: prebuilt images, pinned by checksum."""
import hashlib
import http.server
import os
import threading

from tests.harness import Case
from tests.test_window import _Server
from ps3mca import fmcb, sdcard
from ps3mca.ui.overlay import ConfirmSheet
from ps3mca.ui.settings_ui import FmcbSheet, Pro2FmcbSheet
from ps3mca.ui.wizards import RestoreWizard

IMG = bytes(range(256)) * (fmcb.PRO2_SIZE // 256)
SHA = hashlib.sha256(IMG).hexdigest()


class Pro2(Case):
    images = 1

    def before(self):
        _Server.routes, _Server.hits = {"/FreeMcBoot-1966.mc2": IMG, "/FreeMcBoot-1965.mc2": IMG[:-1] + b"x"}, []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        os.environ["PS3MCA_PRO2_BASE"] = f"http://127.0.0.1:{self.srv.server_port}/"
        self.saved = fmcb.PRO2_IMAGES
        fmcb.PRO2_IMAGES = [("1.966", "FreeMcBoot-1966.mc2", SHA), ("1.965", "FreeMcBoot-1965.mc2", SHA)]
        fmcb._seen.clear()
        import shutil
        shutil.rmtree(os.path.dirname(fmcb.pro2_image_path("x")), ignore_errors=True)

    def tearDown(self):
        fmcb.PRO2_IMAGES = self.saved
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def sheet(self):
        self.win.a["fmcb"].trigger()
        self.assertIsInstance(self.win.overlay.top, FmcbSheet)
        b = next(b for b in self.win.overlay.top.findChildren(type(self.win.overlay.top.b_install))
                 if "prebuilt" in b.text().lower())
        b.click()
        s = self.win.overlay.top
        self.assertIsInstance(s, Pro2FmcbSheet)
        return s

    def get(self, s):
        s.b_get.click()
        self.until(lambda: s.fetch is None)

    def test_nothing_until_asked(self):
        s = self.sheet()
        self.assertEqual(_Server.hits, [])
        self.assertFalse(s.b_write.isEnabled())
        self.assertFalse(s.b_sd.isEnabled())

    def test_download_checked(self):
        s = self.sheet()
        self.get(s)
        self.assertEqual(_Server.hits, ["/FreeMcBoot-1966.mc2"])
        self.assertTrue(s.ready())
        self.assertTrue(s.b_write.isEnabled())
        with open(s.path(), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), SHA)

    def test_wrong_checksum_discarded(self):
        s = self.sheet()
        s.ver.setCurrentIndex(1)
        self.get(s)
        self.assertIn("does not match", s.msg.text())
        self.assertFalse(os.path.exists(s.path()))

    def test_write_opens_restore_and_refuses_sony(self):
        s = self.sheet()
        self.get(s)
        s.b_write.click()
        w = self.win.overlay.top
        self.assertIsInstance(w, RestoreWizard)
        self.assertTrue(w.whole)
        img = self.studio.device(os.path.realpath(s.path()))
        self.assertIsNotNone(img)                      # opened in Studio as the source
        w.src.dev = img                                # (the fake helper cannot read a real image file)
        self.assertIn("only boots on a MemCard PRO2", w.dst.reason_fn(self.hw))
        other = self.studio.devices[1]
        self.assertNotIn("MemCard PRO2", w.dst.reason_fn(other) or "")

    def test_add_to_an_sd_card(self):
        root = os.path.join(self.dir, "sd")
        os.makedirs(os.path.join(root, "PS2", "MemoryCard1"))
        s = self.sheet()
        self.get(s)
        for want in ("FreeMcBoot", "FreeMcBoot2"):
            s = self.win.overlay.top if isinstance(self.win.overlay.top, Pro2FmcbSheet) else self.sheet()
            s.add_to_sd(root)
            c = self.win.overlay.top
            self.assertIsInstance(c, ConfirmSheet)
            c.b_ok.click()
            self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
            p = os.path.join(root, "PS2", want, f"{want}-1.mc2")
            with open(p, "rb") as f:
                self.assertEqual(f.read(), IMG)
            with open(os.path.join(root, "PS2", want, "name.txt")) as f:
                self.assertEqual(f.read(), "FreeMcBoot 1.966")
            self.assertEqual(sdcard.describe(p).name, "FreeMcBoot 1.966")
        self.assertEqual(sorted(os.listdir(os.path.join(root, "PS2"))), ["FreeMcBoot", "FreeMcBoot2", "MemoryCard1"])
