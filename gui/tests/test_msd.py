"""The microSD browser (an MC2SIO or MX4SIO in the Sony adaptor), against the simulated tool. Never hardware."""
import base64
import glob
import json
import os
import time

from tests.harness import Case
from ps3mca import virtual
from ps3mca.ops import Operation
from ps3mca.tasks import FnTask
from ps3mca.ui.msd_ui import EditSheet, FolderSheet, MicroSdPanel, Text, entries_of, eta, name_problem
from ps3mca.ui.overlay import ConfirmSheet, MessageSheet

SD = {"OPL": {"conf_opl.cfg": "scrolling=1\r\ntheme=<OPL>\r\n", "CFG": {"SLUS_123.45.cfg": "Compatibility=1\n"}},
      "FREEMCB.CNF": "x" * 300, "DVD": {}, "LATIN.TXT": {"__b64__": base64.b64encode(b"caf\xe9\n").decode()}}


class Browse(Case):
    card = False

    def before(self):
        with open(os.path.join(self.state, "sd.json"), "w") as f:
            json.dump(SD, f)

    def sd(self):
        with open(os.path.join(self.state, "sd.json")) as f:
            return json.load(f)

    def panel(self):
        self.until(lambda: self.win._sync() or self.win.a["msd"].isEnabled(), what="msd action")
        self.win.a["msd"].trigger()
        p = self.win.msd_panel()
        self.assertIsInstance(p, MicroSdPanel)
        self.assertIs(self.win.dev, self.hw)
        self.assertIs(self.win.contents.stack.currentWidget(), p)
        self.until(lambda: p.listed and not p.op, what="first listing")
        self.idle(p)
        return p

    def idle(self, p):
        self.until(lambda: not p.op and not p._pending and not self.studio.busy, what="the panel")
        self.settle()

    def listed(self, p):
        return [e["name"] for e in p.entries]

    def pick(self, p, *names):
        p.tree.clearSelection()
        for i in range(p.tree.topLevelItemCount()):
            it = p.tree.topLevelItem(i)
            if it.data(0, 256)["name"] in names:
                it.setSelected(True)

    def go(self, p, name):
        p.enter(next(p.tree.topLevelItem(i) for i in range(p.tree.topLevelItemCount())
                     if p.tree.topLevelItem(i).data(0, 256)["name"] == name))
        self.idle(p)

    def backups(self, rel):
        return sorted(glob.glob(os.path.join(self.dir, "backups", "sd-backups", "*", rel)))

    def test_browse_and_copy(self):
        p = self.panel()
        self.assertEqual(self.listed(p), ["DVD", "OPL", "FREEMCB.CNF", "LATIN.TXT"])     # folders first
        self.assertIn("FAT32", p.card.text())
        self.assertIn("free", p.card.text())
        self.assertIn("4 KB/s", p.note.text())
        self.go(p, "OPL")
        self.assertEqual(p.path, "/OPL")
        self.assertEqual(self.listed(p), ["CFG", "conf_opl.cfg"])
        self.win.show_tab(1)
        self.win.show_tab(0)                                                    # keeps its place
        self.assertEqual(p.path, "/OPL")
        p.up()
        self.idle(p)
        self.assertEqual(p.path, "/")
        dest = os.path.join(self.dir, "out")
        os.mkdir(dest)
        self.pick(p, "OPL", "FREEMCB.CNF")
        p.copy(dest)
        self.idle(p)
        with open(os.path.join(dest, "OPL", "CFG", "SLUS_123.45.cfg")) as f:
            self.assertEqual(f.read(), "Compatibility=1\n")
        self.assertEqual(os.path.getsize(os.path.join(dest, "FREEMCB.CNF")), 300)
        self.assertIn("Copied 3 files", p.msg.text())
        p.copy(dest)                                                            # again: nothing over what is there
        self.assertIn("already in", p.msg.text())
        self.assertFalse(p.op)
        self.assertFalse([t for t in self.toasts if t[0] == "ok"])              # the panel says it, not a toast

    def test_shown_like_a_card(self):
        self.until(lambda: self.hw.presence == "sd" and self.hw.msd, what="the adapter and its details")
        self.assertEqual(self.hw.badge, ("ok", "microSD"))
        self.assertIn("FAT32", self.win.sidebar.tiles[self.hw.key].subtitle())
        self.win.sidebar.select(self.hw)
        self.assertIsInstance(self.win.content_state(self.hw, [], ""), MicroSdPanel)
        self.win._sync()
        self.assertFalse(self.win.a["format"].isEnabled())
        self.assertIn("microSD", self.win.a["format"].property("why"))
        p = self.panel()
        self.go(p, "OPL")
        os.unlink(os.path.join(self.state, "sd.json"))                         # taken out
        self.until(lambda: self.hw.presence == "empty", what="removal")
        self.assertIsNone(self.hw.msd)
        self.assertTrue(any(t[1] == "microSD adapter removed" for t in self.toasts))
        self.assertEqual((p.path, p.entries, p.listed), ("/", [], False))
        self.assertIsNot(self.win.contents.stack.currentWidget(), p)
        with open(os.path.join(self.state, "sd.json"), "w") as f:              # back in: the top folder again
            json.dump(SD, f)
        self.until(lambda: p.listed and not p.op, what="listing again")
        self.assertEqual(p.path, "/")

    def test_empty_folder(self):
        p = self.panel()
        self.go(p, "DVD")
        self.assertEqual(p.entries, [])
        self.assertIn("empty", p.msg.text())

    def test_edit_and_save(self):
        p = self.panel()
        self.go(p, "OPL")
        self.pick(p, "conf_opl.cfg")
        self.assertTrue(p.b_edit.isEnabled())
        p.edit()
        self.until(lambda: isinstance(self.sheet, EditSheet), what="the editor")
        s = self.sheet
        self.assertEqual(s.text(), "scrolling=1\ntheme=<OPL>\n")
        self.assertIn("CRLF", s.subtitle.text())
        s.save()
        self.assertIn("Nothing has changed", s.msg.text())
        self.assertTrue(s.is_open)
        s.edit.setPlainText(s.text().replace("<OPL>", "dark") + "extra=\u00e9\u00a0\n")
        s.save()
        self.assertFalse(s.is_open)
        self.idle(p)
        self.assertEqual(self.sd()["OPL"]["conf_opl.cfg"], "scrolling=1\r\ntheme=dark\r\nextra=\u00e9\u00a0\r\n")
        b = self.backups("OPL/conf_opl.cfg")
        self.assertEqual(len(b), 1)
        with open(b[0], "rb") as f:
            self.assertEqual(f.read(), b"scrolling=1\r\ntheme=<OPL>\r\n")
        self.assertIn("Saved conf_opl.cfg", p.msg.text())
        self.assertIn("sd-backups", p.msg.text())
        put = self.calls("sd-put")
        self.assertEqual(len(put), 1)
        self.assertIn("--overwrite", put[0])
        self.assertEqual(put[0][put[0].index("--confirm-id") + 1], virtual.SD_CARD_ID)
        self.assertEqual(self.listed(p), ["CFG", "conf_opl.cfg"])               # read again
        self.assertEqual(p.path, "/OPL")

    def test_edit_latin1_and_binary(self):
        p = self.panel()
        self.pick(p, "LATIN.TXT")
        p.edit()
        self.until(lambda: isinstance(self.sheet, EditSheet), what="the editor")
        s = self.sheet
        self.assertIn("Latin-1", s.subtitle.text())
        s.edit.setPlainText("caf\u00e9 \u20ac\n")                              # no euro sign in Latin-1
        s.save()
        self.assertIn("cannot hold", s.msg.text())
        s.edit.setPlainText("caf\u00e9s\n")
        s.save()
        self.idle(p)
        self.assertEqual(base64.b64decode(self.sd()["LATIN.TXT"]["__b64__"]), b"caf\xe9s\n")
        s = None
        with open(os.path.join(self.state, "sd.json"), "w") as f:              # a binary file
            json.dump({**SD, "BIN.DAT": {"__b64__": base64.b64encode(b"\x00\x01\x02").decode()}}, f)
        p.load("/")
        self.idle(p)
        self.pick(p, "BIN.DAT")
        p.edit()
        self.idle(p)
        self.assertNotIsInstance(self.sheet, EditSheet)
        self.assertIn("not a text file", p.msg.text())

    def test_editor_cancel_asks_once(self):
        p = self.panel()
        self.pick(p, "FREEMCB.CNF")
        p.edit()
        self.until(lambda: isinstance(self.sheet, EditSheet), what="the editor")
        s = self.sheet
        s.edit.setPlainText("changed\n")
        s.dismiss()
        self.assertTrue(s.is_open)
        self.assertIn("not saved", s.msg.text())
        s.dismiss()
        self.assertFalse(self.win.overlay.active)
        self.assertEqual(self.sd()["FREEMCB.CNF"], "x" * 300)

    def test_copy_from_pc(self):
        p = self.panel()
        new, rep = os.path.join(self.dir, "new.cfg"), os.path.join(self.dir, "freemcb.cnf")
        with open(new, "w") as f:
            f.write("a=1\n")
        with open(rep, "wb") as f:
            f.write(b"\xffnew")
        p.copy_in([new])                                                        # small and new: no question
        self.assertFalse(self.win.overlay.active)
        self.idle(p)
        self.assertEqual(self.sd()["new.cfg"], "a=1\n")
        self.assertIn("Copied 1 file", p.msg.text())
        self.assertFalse(self.backups("*"))
        p.copy_in([rep])                                                        # same name as FREEMCB.CNF
        s = self.sheet
        self.assertIsInstance(s, ConfirmSheet)
        self.assertIn("Replace", s.title.text())
        s.dismiss()                                                             # no: nothing happens
        self.settle()
        self.assertEqual(self.sd()["FREEMCB.CNF"], "x" * 300)
        p.copy_in([rep])
        self.sheet._accept()
        self.idle(p)
        self.assertEqual(base64.b64decode(self.sd()["FREEMCB.CNF"]["__b64__"]), b"\xffnew")    # the card's name kept
        self.assertNotIn("freemcb.cnf", self.sd())
        b = self.backups("FREEMCB.CNF")
        self.assertEqual(len(b), 1)
        self.assertEqual(os.path.getsize(b[0]), 300)
        self.assertIn("replaced are in", p.msg.text())

    def test_copy_from_pc_refused(self):
        p = self.panel()
        big = os.path.join(self.dir, "big.iso")
        with open(big, "wb") as f:
            f.truncate((8 << 20) + 1)
        p.copy_in([big])
        self.assertIn("bigger than", p.msg.text())
        bad = os.path.join(self.dir, "bad?.cfg")
        with open(bad, "w") as f:
            f.write("x")
        p.copy_in([bad])
        self.assertIn("cannot contain", p.msg.text())
        dvd = os.path.join(self.dir, "dvd")
        with open(dvd, "w") as f:
            f.write("x")
        p.copy_in([dvd])
        self.assertIn("a folder on the SD card", p.msg.text())
        mid = os.path.join(self.dir, "mid.bin")
        with open(mid, "wb") as f:
            f.write(b"\1" * (100 << 10))
        p.copy_in([mid])                                                        # over 64 KB: says how long first
        s = self.sheet
        self.assertIsInstance(s, ConfirmSheet)
        self.assertTrue(any("about" in w.text() for w in s.findChildren(type(p.msg))))
        s.dismiss()
        self.settle()
        self.assertFalse(self.calls("sd-put"))

    def test_new_folder(self):
        p = self.panel()
        p.new_folder()
        s = self.sheet
        self.assertIsInstance(s, FolderSheet)
        s.edit.setText("bad:name")
        self.assertFalse(s.b_ok.isEnabled())
        self.assertIn("cannot contain", s.why.text())
        s.edit.setText("ends.")
        self.assertFalse(s.b_ok.isEnabled())
        s.edit.setText("dvd")                                                   # already there (any case)
        s.ok()
        self.assertTrue(s.is_open)
        self.assertIn("already in", s.why.text())
        s.edit.setText("APPS")
        s.ok()
        self.assertFalse(s.is_open)
        self.idle(p)
        self.assertEqual(self.sd()["APPS"], {})
        self.assertIn("APPS", self.listed(p))
        self.assertIn("Made the folder", p.msg.text())

    def test_delete(self):
        p = self.panel()
        self.pick(p, "FREEMCB.CNF", "DVD")
        p.delete()
        s = self.sheet
        self.assertIsInstance(s, ConfirmSheet)
        s._accept()
        self.idle(p)
        self.assertNotIn("FREEMCB.CNF", self.sd())
        self.assertNotIn("DVD", self.sd())
        b = self.backups("FREEMCB.CNF")
        self.assertEqual(len(b), 1)
        with open(b[0]) as f:
            self.assertEqual(f.read(), "x" * 300)
        self.assertIn("Deleted 2 items", p.msg.text())
        self.assertEqual(self.listed(p), ["OPL", "LATIN.TXT"])
        self.pick(p, "OPL", "LATIN.TXT")                                        # a folder with things in it
        p.delete()
        self.sheet._accept()
        self.idle(p)
        self.assertIsInstance(self.sheet, MessageSheet)
        self.assertIn("not empty", p.msg.text())
        self.assertIn("OPL", self.sd())
        self.assertIn("LATIN.TXT", self.sd())                                  # nothing at all was deleted
        self.assertFalse(self.calls("sd-rm")[2:])

    def test_wrong_card_refused(self):
        p = self.panel()
        before = self.sd()
        p._cid = "0123456789abcdef"                                             # as if another card had been read
        self.hw.msd = dict(self.hw.msd, card_id=p._cid)
        self.go(p, "OPL")
        self.assertTrue(p.make_folder("NEW"))
        self.idle(p)
        self.assertIsInstance(self.sheet, MessageSheet)
        self.assertIn("not the SD card", self.sheet.subtitle.text())
        self.assertEqual(self.sd(), before)
        self.assertEqual(self.hw.msd["card_id"], virtual.SD_CARD_ID)            # read again: another card, so
        self.assertEqual(p.path, "/")                                           # from the top
        self.dismiss()
        self.pick(p, "FREEMCB.CNF")                                             # a backup that fails: nothing written
        self.inject(**{"sd-get": {"mode": "error", "code": "io"}})
        p.delete()
        self.sheet._accept()
        self.idle(p)
        self.assertIn("could not be backed up", p.msg.text())
        self.assertEqual(self.sheet.title.text(), "The SD card was not changed")
        self.assertFalse(any("interrupted" in w.text() for w in self.sheet.findChildren(type(p.msg))))
        self.assertEqual(self.sd(), before)
        self.assertFalse(self.calls("sd-rm"))

    def test_disabled_states(self):
        p = self.panel()
        p.tree.clearSelection()
        self.assertFalse(p.b_edit.isEnabled())
        self.assertEqual(p.b_edit.property("why"), "Select one file")
        self.assertFalse(p.b_del.isEnabled())
        self.assertTrue(p.b_put.isEnabled() and p.b_mkdir.isEnabled())
        self.assertFalse(p.b_up.isEnabled())
        self.pick(p, "OPL")
        self.assertEqual(p.b_edit.property("why"), "Select one file")          # a folder
        self.assertTrue(p.b_del.isEnabled())
        self.inject(**{"sd-ls": {"mode": "slow", "seconds": 1.5}})
        p.load("/")
        self.until(lambda: p.op and p.op.running)
        for b in (p.b_edit, p.b_put, p.b_mkdir, p.b_del, p.b_copy, p.b_reload):
            self.assertFalse(b.isEnabled())
        self.assertIn("Wait for the SD card", p.b_put.property("why"))
        self.idle(p)
        self.inject()

        def body(_op):
            yield FnTask("Waiting", lambda ctx: time.sleep(1.0) or {})
        self.assertTrue(self.win.run(Operation("Something else", "other", body)))
        self.until(lambda: self.studio.busy)
        p._sync()
        self.assertFalse(p.b_put.isEnabled())
        self.assertEqual(p.b_put.property("why"), "Another operation is running")
        self.until(lambda: not self.studio.busy)
        self.settle()
        p._sync()
        self.assertTrue(p.b_put.isEnabled())
        self.hw.msd = {"fs": "FAT32"}                                           # a tool that does not give the ID
        p._sync()
        self.assertFalse(p.b_mkdir.isEnabled())
        self.assertIn("ID is unknown", p.b_mkdir.property("why"))
        self.assertTrue(p.b_reload.isEnabled())


class NoInfo(Case):
    """sd-info fails: browsing and copying off still work."""
    card = False

    def before(self):
        with open(os.path.join(self.state, "sd.json"), "w") as f:
            json.dump(SD, f)
        self.inject(**{"sd-info": {"mode": "error", "code": "io"}})

    def test_reads_without_details(self):
        self.until(lambda: self.win._sync() or self.win.a["msd"].isEnabled(), what="msd action")
        self.win.a["msd"].trigger()
        p = self.win.msd_panel()
        self.until(lambda: p.listed and not p.op, what="first listing")
        self.assertIsNone(self.hw.msd)
        self.assertIn("OPL", [e["name"] for e in p.entries])
        self.assertIn("MX4SIO", p.card.text())
        self.assertTrue(p.b_mkdir.isEnabled())                                  # the ID is asked for at the write
        self.assertTrue(p.make_folder("NEW"))
        self.until(lambda: not p.op and not p._pending and not self.studio.busy)
        self.settle()
        self.assertIn("injected io", p.msg.text())
        self.assertFalse(self.calls("sd-mkdir"))


class NoSd(Case):
    card = False

    def test_says_why(self):
        self.until(lambda: self.hw.presence == "empty", what="an empty adaptor")
        self.win._sync()
        self.assertFalse(self.win.a["msd"].isEnabled())
        self.assertIn("No microSD adapter", self.win.a["msd"].property("why"))


class WithCard(Case):
    def test_not_offered_with_a_memory_card_in(self):
        self.win._sync()
        self.assertFalse(self.win.a["msd"].isEnabled())
        self.assertIn("Remove the memory card", self.win.a["msd"].property("why"))


class Parsing(Case):
    start = False
    card = False

    def test_entries_and_eta(self):
        got = entries_of({"entries": [{"name": "b", "dir": False, "size": 5, "mtime": 1}, {"name": "..", "dir": True},
                                      {"name": "a/b", "dir": False}, {"name": "A", "dir": True}, "junk",
                                      {"name": "c", "dir": False, "size": -4}]})
        self.assertEqual([(e["name"], e["size"]) for e in got], [("A", 0), ("b", 5), ("c", 0)])
        self.assertEqual(eta(4000 * 30), "about 31 s")
        self.assertEqual(eta(8 << 20), "about 35 min")

    def test_names(self):
        for n in ("conf_opl.cfg", "SLUS_123.45.cfg", "a b", "é" * 255):
            self.assertEqual(name_problem(n), "", n)
        for n in ("", ".", "..", "a/b", "a\\b", "a:b", "a*", "a?", 'a"', "a<", "a>", "a|", "a\x01", "end ", "end.",
                  "x" * 256):
            self.assertTrue(name_problem(n), n)

    def test_text(self):
        t = Text(b"a=1\r\nb=2\r\n")
        self.assertEqual((t.text, t.enc, t.eol), ("a=1\nb=2\n", "utf-8", "\r\n"))
        self.assertEqual(t.encode("a=1\nb=3\n"), b"a=1\r\nb=3\r\n")
        t = Text(b"\xef\xbb\xbfx\n")
        self.assertEqual((t.text, t.bom), ("x\n", True))
        self.assertEqual(t.encode("y\n"), b"\xef\xbb\xbfy\n")
        t = Text(b"caf\xe9\n")
        self.assertEqual((t.text, t.enc, t.eol), ("café\n", "latin-1", "\n"))
        self.assertEqual(t.encode("café!\n"), b"caf\xe9!\n")
        with self.assertRaises(UnicodeEncodeError):
            t.encode("€")
        with self.assertRaises(ValueError):
            Text(b"PK\x00\x01")

    def test_simulated_card_keeps_binary(self):
        w = virtual.DiskWorld(self.state)
        w.sd_store({"T.TXT": b"text\n", "B.BIN": b"\xff\x00\x10", "D": {"E.TXT": b"\x00"}})
        self.assertEqual(w.sd_tree(), {"T.TXT": b"text\n", "B.BIN": b"\xff\x00\x10", "D": {"E.TXT": b"\x00"}})
        with open(os.path.join(self.state, "sd.json")) as f:
            self.assertEqual(json.load(f)["T.TXT"], "text\n")
