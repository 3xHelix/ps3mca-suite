"""Tools > PS2 Settings, against the fake helper and the simulated card."""
import os

from PySide6.QtWidgets import QLabel, QLineEdit

from tests.harness import Case, ID_A
from ps3mca import ps2conf, virtual
from ps3mca.ps2conf import ConfFile
from ps3mca.ui.overlay import ConfirmSheet
from ps3mca.ui.ps2settings_ui import Ps2SettingsSheet, ProfileSheet


class EditorBase(Case):
    """Opening the editor and saving from it; no tests of its own."""


    def card_now(self):
        return self.world.load("hw")

    def file(self, path):
        d, _, f = path.partition("/")
        return self.card_now().saves[d].files.get(f)

    def open(self):
        self.select(self.hw)
        self.assertTrue(self.win.a["ps2set"].isEnabled())
        self.win.a["ps2set"].trigger()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        self.until(lambda: isinstance(self.win.overlay.top, Ps2SettingsSheet))
        return self.win.overlay.top

    def put_card(self, c):
        self.world.store("hw", c)
        self.select(self.hw)
        self.win.a["refresh"].trigger()
        self.settle()
        self.until(lambda: self.hw.content == "ready" and not self.studio.busy)

    def page(self, s, path):
        return next(p for p in s.pages if p.spec.path == path)

    def texts(self, w):
        return " ".join(x.text() for x in w.findChildren(QLabel))

    def save(self, s):
        s.review()
        c = self.win.overlay.top
        self.assertIsInstance(c, ConfirmSheet)
        txt = self.texts(c)
        c.b_ok.click()
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)
        return txt


class Editor(EditorBase):
    def before(self):
        self.world.store("hw", virtual.VCard(ID_A, saves={**virtual.demo_saves(["BASLUS-29001AURORA"]),
                                                          **virtual.demo_homebrew()}))

    def test_reads_and_recognises_the_opl_build(self):
        s = self.open()
        opl = self.page(s, "OPL/conf_opl.cfg")
        self.assertEqual(opl.variant, "bdm3")
        self.assertEqual(opl.inputs["vmode"].w.count(), 14)
        self.assertIn("bdm_mode", opl.inputs)
        self.assertNotIn("usb_mode", opl.inputs)
        self.assertIsNone(self.page(s, "SYS-CONF/IPCONFIG.DAT").conf)
        self.assertEqual(self.studio.history[0].writes, False)

    def test_changes_only_what_was_changed(self):
        before = {p: self.file(p) for p in ("OPL/conf_opl.cfg", "OPL/conf_network.cfg", "SYS-CONF/LAUNCHELF.CNF")}
        s = self.open()
        opl, net = self.page(s, "OPL/conf_opl.cfg"), self.page(s, "OPL/conf_network.cfg")
        opl.inputs["vmode"].set("5")
        net.inputs["smb_pass"].set("hunter2")
        txt = self.save(s)
        self.assertIn("Video mode", txt)
        self.assertIn("Auto  →  EDTV 640×448p 60 Hz", txt)
        self.assertNotIn("hunter2", txt)
        self.assertIn("empty  →  set", txt)
        self.assertEqual(self.file("OPL/conf_opl.cfg"), before["OPL/conf_opl.cfg"].replace(b"vmode=0\r\n", b"vmode=5\r\n"))
        self.assertEqual(self.file("OPL/conf_network.cfg"),
                         before["OPL/conf_network.cfg"].replace(b"smb_pass=\r\n", b"smb_pass=hunter2\r\n"))
        self.assertEqual(self.file("SYS-CONF/LAUNCHELF.CNF"), before["SYS-CONF/LAUNCHELF.CNF"])
        self.assertNotIn("hunter2", " ".join(str(x) for x in self.studio.history[0].__dict__.values()))

    def test_nothing_changed_writes_nothing(self):
        s = self.open()
        s.review()
        self.assertIs(self.win.overlay.top, s)
        self.assertIn("Nothing has changed", s.msg.text())
        ule = self.page(s, "SYS-CONF/LAUNCHELF.CNF")
        self.assertEqual(ule.conf.get("JpgView_Timer"), "-1")     # odd but kept
        self.assertNotIn("JpgView_Timer", ule.inputs)

    def test_bad_input_blocks_saving(self):
        s = self.open()
        net = self.page(s, "OPL/conf_network.cfg")
        net.inputs["ps2_ip_addr"].set("300.1.1.1")
        self.assertFalse(net.inputs["ps2_ip_addr"].check())
        s.review()
        self.assertIs(self.win.overlay.top, s)
        self.assertIn("address", s.msg.text())
        self.page(s, "SYS-CONF/LAUNCHELF.CNF").inputs["LK_Select_E1"].set("")
        net.inputs["ps2_ip_addr"].set("192.168.0.20")
        s.review()
        self.assertIn("Select", s.msg.text())

    def test_card_changed_after_reading(self):
        s = self.open()
        c = self.card_now()
        c.saves["OPL"].files["conf_opl.cfg"] += b"edited=on the console\r\n"
        self.world.store("hw", c)
        self.page(s, "OPL/conf_opl.cfg").inputs["wide_screen"].set("1")
        s.review()
        self.win.overlay.top.b_ok.click()
        o = self.finish()
        self.assertFalse(o.ok)
        self.assertEqual(o.code, "mismatch")
        self.assertTrue(self.file("OPL/conf_opl.cfg").endswith(b"edited=on the console\r\n"))

    def test_creates_ipconfig(self):
        s = self.open()
        ip = self.page(s, "SYS-CONF/IPCONFIG.DAT")
        ip.create.setChecked(True)
        ip.inputs["ip"].set("10.0.0.7")
        self.save(s)
        self.assertEqual(self.file("SYS-CONF/IPCONFIG.DAT"), b"10.0.0.7 255.255.255.0 192.168.0.1")

    def test_profiles_never_store_passwords(self):
        s = self.open()
        net = self.page(s, "OPL/conf_network.cfg")
        net.inputs["smb_share"].set("GAMES")
        net.inputs["smb_pass"].set("hunter2")
        s.profiles()
        p = self.win.overlay.top
        self.assertIsInstance(p, ProfileSheet)
        p.name.setText("Home")
        p.save()
        files = os.listdir(os.path.join(self.dir, "home", ".local", "share", "ps3mca-suite", "profiles")) \
            if os.path.isdir(os.path.join(self.dir, "home")) else None
        path = p.combo.currentData()
        with open(path) as f:
            raw = f.read()
        self.assertIn("GAMES", raw)
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("ps2_ip_addr", raw)                       # per card
        p.dismiss()
        self.spin(50)
        net.inputs["smb_share"].set("OTHER")
        s.profiles()
        p = self.win.overlay.top
        p.combo.setCurrentIndex(p.combo.findText("Home"))
        p.apply()
        self.assertEqual(net.inputs["smb_share"].raw(), "GAMES")
        self.assertEqual(net.inputs["smb_pass"].raw(), "hunter2")   # left alone
        del files

    def test_unknown_opl_build_keeps_versioned_settings(self):
        c = self.card_now()
        c.saves["OPL"].files["conf_opl.cfg"] = b"scrolling=2\r\nvmode=7\r\ndefault_device=1\r\n"
        self.world.store("hw", c)
        s = self.open()
        opl = self.page(s, "OPL/conf_opl.cfg")
        self.assertIsNone(opl.variant)
        self.assertNotIn("vmode", opl.inputs)
        self.assertIn("vmode", opl.extra)
        self.assertIn("could not be recognised", self.texts(opl.widget))

    def test_not_offered_where_it_cannot_work(self):
        self.select(self.hw)
        self.hw.info.readonly = True
        self.win._sync()
        self.assertFalse(self.win.a["ps2set"].isEnabled())

    def test_freemcboot(self):
        pkg = virtual.DEMO_FMCB
        self.assertEqual(ps2conf.cnf_problems(pkg, signed=True), [])
        s = self.open()
        fm = self.page(s, "SYS-CONF/FREEMCB.CNF")
        self.assertIn("LK_Auto_E1", fm.inputs)
        self.assertIn("name_OSDSYS_ITEM_1", fm.inputs)
        self.assertNotIn("OSDSYS_left_cursor", fm.extra)          # BEL formatting, kept untouched
        for k, bad in (("LK_R1_E1", "hdd0:/x"), ("LK_R1_E1", "$CDVD"), ("OSDSYS_selected_color", "0x10,0x80"),
                       ("OSDSYS_num_displayed_items", "8"), ("path1_OSDSYS_ITEM_1", "OSDMENU"), ("LK_R1_E1", "mc?:/BOOT/caf\xe9.ELF")):
            fm.inputs[k].set(bad)
            self.assertFalse(fm.inputs[k].check(), (k, bad))
            fm.inputs[k].set(fm.inputs[k]._initial)
        fm.inputs["LK_R1_E1"].set("mc?:/APPS/OPNPS2LD.ELF")
        fm.inputs["OSDSYS_selected_color"].set("0x20,0x80,0xe0,0x80")
        self.save(s)
        new = self.file("SYS-CONF/FREEMCB.CNF")
        self.assertEqual(ps2conf.cnf_problems(new, signed=True), [])
        diff = [l for l in new.split(b"\n") if l not in pkg.split(b"\n")]
        self.assertEqual(sorted(diff), sorted([b"LK_R1_E1 = mc?:/APPS/OPNPS2LD.ELF", b"OSDSYS_selected_color = 0x20,0x80,0xE0,0x80"]), diff)
        self.assertIn(b"\x07", new)                               # BEL codes survived

    def test_freemcboot_file_that_would_hang_is_refused(self):
        c = self.card_now()
        c.saves["SYS-CONF"].files["FREEMCB.CNF"] = b"CNF_version = 1\nLK_Auto_E1 = OSDSYS\n"
        self.world.store("hw", c)
        s = self.open()
        fm = self.page(s, "SYS-CONF/FREEMCB.CNF")
        fm.extra  # nothing unknown
        conf = fm.spec.parse(b"CNF_version = 1\n# na\xefve\nLK_Auto_E1 = OSDSYS\n")
        self.assertTrue(any("hang" in p for p in fm.spec.problems(conf.to_bytes(), b"")))

    def test_round_trip_keeps_bytes(self):
        for raw in (virtual.DEMO_OPL, virtual.DEMO_NET, virtual.DEMO_ULE):
            self.assertEqual(ConfFile(raw).to_bytes(), raw)
