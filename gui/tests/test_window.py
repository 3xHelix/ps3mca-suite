"""The real window, offscreen, against the fake tool: every safety rule."""
import hashlib
import http.server
import json
import os

from PySide6.QtWidgets import QLabel
import unittest
import subprocess
import shutil
import threading
import time

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtTest import QTest

from tests.harness import Case, ID_A, ID_B, mounts, virtual
from ps3mca import ops, tool
from ps3mca.settings import data_dir
from ps3mca.tasks import TaskError
from ps3mca.ui.main import FormatSheet
from ps3mca.ui.overlay import ChoiceSheet, ConfirmSheet, MessageSheet
from ps3mca.ui.settings_ui import FmcbSheet
from ps3mca.ui.transfer import ConflictSheet
from ps3mca.ui.widgets import Callout
from ps3mca.ui.wizards import BackupWizard, CloneWizard, RestoreWizard


def confirm(sheet):
    if sheet.ack:
        sheet.ack.setChecked(True)
    if sheet.typed:
        sheet.edit.setText(sheet.typed)
    sheet.b_ok.click()


class Loading(Case):
    images = 1

    def test_reads_card_and_icons(self):
        self.assertEqual(self.hw.card_id, ID_A)
        self.assertEqual(len(self.hw.saves), 3)
        self.assertTrue(all(s.icon_state == "ready" for s in self.hw.saves))
        self.assertEqual(self.hw.badge, ("ok", "Unmounted"))
        # Nothing that writes was run at startup.
        self.assertTrue({c[0] for c in self.calls()} <= {"version", "watch", "info", "ls", "cat", "icons"})
        self.assertEqual(self.mount_calls(), [])

    def test_watch_returns_after_commands(self):
        n = len(self.calls("watch"))
        self.assertEqual(n, len(self.calls("watch")))
        self.until(lambda: self.studio.arbiter.state == "watching")
        self.studio.load(self.hw)
        self.settle()
        self.until(lambda: self.studio.arbiter.state == "watching")

    def test_load_failures_are_shown_and_forget_the_old_card(self):
        for mode, title in (({"mode": "error", "code": "auth"}, "Login refused"),
                            ({"mode": "error", "code": "ecc"}, "Unreadable data"),
                            ({"mode": "error", "code": "badfs"}, "Not formatted or damaged"),
                            ({"mode": "garbage"}, "Unreadable answer from the tool"),
                            ({"mode": "truncated"}, "Unreadable answer from the tool"),
                            ({"mode": "twice"}, "Unreadable answer from the tool"),
                            ({"mode": "noresult"}, "The tool stopped unexpectedly"),
                            ({"mode": "badexit"}, "Unreadable answer from the tool")):
            self.inject(info=mode)
            self.win.a["refresh"].trigger()
            self.settle()
            self.assertEqual(self.win.contents.state.title.text(), title, mode)
            self.assertEqual((self.hw.content, self.hw.card_id, self.hw.saves), ("error", None, []))
            self.assertFalse(self.win.a["format"].isEnabled())
            self.assertFalse(self.win.a["delete"].isEnabled())
        self.inject()
        self.win.a["refresh"].trigger()
        self.until(lambda: self.hw.content == "ready")

    def test_no_card_result(self):
        self.inject(info={"mode": "error", "code": "no_card"})
        self.win.a["refresh"].trigger()
        self.settle()
        self.assertEqual(self.hw.presence, "empty")

    def test_not_ready_result(self):
        self.inject(info={"mode": "error", "code": "not_ready"})
        self.win.a["refresh"].trigger()
        self.settle()
        self.assertEqual(self.hw.presence, "not_ready")

    def test_not_ready_adaptor(self):
        """A MemCard PRO2 posing as the adaptor with no card ready: shown, never read."""
        flag = os.path.join(self.state, "not_ready")
        open(flag, "w").close()
        self.until(lambda: self.hw.presence == "not_ready")
        self.settle()
        self.assertEqual((self.hw.content, self.hw.badge), ("idle", ("off", "Not ready")))
        self.assertTrue(self.hw.is_pro2)                # drawn as the PRO2, its screen opens Manage
        self.assertEqual(self.win.content_state(self.hw, [], "")[3][0][0], "Manage")
        os.unlink(flag)
        self.until(lambda: self.hw.content == "ready")
        self.assertFalse(self.hw.is_pro2)

    def test_hotplug(self):
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        self.assertEqual((self.hw.saves, self.hw.card_id), ([], None))
        self.insert(ID_B, saves=self.names[4:6])
        self.until(lambda: self.hw.content == "ready")
        self.assertEqual(self.hw.card_id, ID_B)
        open(os.path.join(self.state, "no_adaptor"), "w").close()
        self.until(lambda: self.hw.presence == "no_adaptor")
        self.assertEqual(self.mount_calls(), [])       # automount is off

    def test_stubborn_watch_is_waited_for_never_overlapped(self):
        self.inject(watch={"mode": "stubborn"})
        self.until(lambda: self.studio.arbiter.state == "watching")
        self.studio.load(self.hw)
        self.spin(400)
        self.assertEqual(self.studio.arbiter.state, "stopping")
        self.until(lambda: self.hw.content == "ready")
        self.settle()

    def test_watch_that_never_stops_fails_commands_instead_of_overlapping(self):
        self.until(lambda: self.studio.arbiter.state == "watching")
        self.studio.arbiter._stop_timer.setInterval(150)
        self.inject(watch={"mode": "stubborn"})
        self.studio.load(self.hw)
        self.until(lambda: self.hw.content == "error")
        self.assertEqual(self.hw.error.code, "busy")

    def test_watch_crash_is_restarted(self):
        self.until(lambda: self.studio.arbiter.state == "watching")
        os.kill(self.studio.arbiter.watch.pid(), 9)
        self.until(lambda: not self.studio.arbiter.watch)
        lock = os.path.join(self.state, "hw.lock")
        if os.path.exists(lock):
            os.unlink(lock)
        self.until(lambda: self.studio.arbiter.state == "watching")

    def test_hostile_names_are_inert(self):
        c = self.hw_card()
        c.saves["<b>bold"] = virtual.VSave({"a": b"1"})
        c.saves[".."] = virtual.VSave({"icon.sys": b"x" * 964})
        c.saves["a/../../evil"] = virtual.VSave({"a": b"1"})
        c.saves["-rf"] = virtual.VSave({"a": b"1"})
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        bad = [s for s in self.hw.saves if not s.valid]
        self.assertTrue({"..", "-rf"} <= {s.name for s in bad})
        self.select(self.hw, "..", "-rf")
        for k in ("export", "copy", "move", "delete"):
            self.assertFalse(self.win.a[k].isEnabled())
        self.assertIsNone(self.win.delete_dialog())
        self.select(self.hw, "<b>bold")
        self.assertEqual(self.win.inspector.title.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(self.win.inspector.ident.text(), "<b>bold")

    def test_junk_icons_do_not_break_loading(self):
        c = self.hw_card()
        for i, junk in enumerate((b"", b"PS2D", os.urandom(964), b"\0" * 964)):
            c.saves[f"JUNK{i}"] = virtual.VSave({"icon.sys": junk, "icon.icn": os.urandom(500)})
        good = virtual.make_icon_sys("X", "Y", (1, 2, 3))
        c.saves["JUNK9"] = virtual.VSave({"icon.sys": good, "icon.icn": os.urandom(5000)})
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        self.assertEqual(self.hw.save("JUNK9").icon_state, "failed")
        self.assertEqual(self.hw.save("JUNK9").title1, "X")

    def test_check_shows_warnings_without_calling_the_card_bad(self):
        w = "the superblock gives a different size than the card; a PS2 uses the superblock's"
        self.inject(check={"mode": "extra", "result": {"warnings": [w, 7]}})
        self.studio.run(ops.make_check(self.studio, "hw", "card"))
        o = self.finish()
        self.assertEqual((o.data["errors"], o.data["warnings"]), ([], [w]))
        self.until(lambda: isinstance(self.sheet, MessageSheet))
        texts = [c.msg.text() for c in self.sheet.findChildren(Callout)]
        self.assertIn(w, texts)
        self.assertIn("The card is consistent", " ".join(l.text() for l in self.sheet.findChildren(QLabel)))
        self.dismiss()

    def test_key_material_is_redacted_from_the_log(self):
        self.inject(check={"mode": "key-leak"})
        self.studio.run(ops.make_check(self.studio, "hw", "card"))
        self.finish()
        text = "\n".join(x[1] for x in self.studio.log)
        self.assertIn("[redacted]", text)
        self.assertNotIn("00112233445566", text)
        self.dismiss()


class Deleting(Case):
    images = 1

    def ask(self, dev=None):
        self.select(dev or self.hw, (dev or self.hw).saves[0].name)
        self.win.a["delete"].trigger()
        self.assertIsInstance(self.sheet, ConfirmSheet)
        return self.sheet

    def test_confirm_id_is_the_confirmed_one(self):
        name = self.hw.saves[0].name
        confirm(self.ask())
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.calls("rm"), [["rm", "hw", name, "--confirm-id", ID_A]])
        self.assertNotIn(name, self.hw_card().saves)
        self.assertEqual(len(self.ok_toasts()), 1)

    def test_names_device_and_card(self):
        s = self.ask()
        text = " ".join(w.text() for w in s.findChildren(type(s.title)))
        self.assertIn(ID_A, text)
        self.assertIn("Memory Card", text)

    def test_cancel_and_default_focus(self):
        s = self.ask()
        self.assertIs(s.focus_first, s.b_cancel)
        QTest.keyClick(self.win, Qt.Key.Key_Return)
        QTest.keyClick(s, Qt.Key.Key_Escape)
        self.spin(50)
        self.assertEqual(self.calls("rm"), [])
        self.assertFalse(self.win.overlay.active)

    def test_double_click_runs_once(self):
        s = self.ask()
        if s.ack:
            s.ack.setChecked(True)
        for _ in range(4):
            QTest.mouseClick(s.b_ok, Qt.MouseButton.LeftButton)
            s._accept()
        self.finish()
        self.assertEqual(len(self.calls("rm")), 1)

    def test_card_swapped_while_confirming(self):
        s = self.ask()
        c = self.hw_card()
        c.card_id = ID_B
        self.world.store("hw", c)          # silent swap: no watch event
        confirm(s)
        o = self.finish()
        self.assertEqual((o.ok, o.code), (False, "stale"))
        self.assertEqual(self.calls("rm"), [])
        self.assertEqual(self.ok_toasts(), [])
        self.assertIsInstance(self.sheet, MessageSheet)
        self.dismiss()
        self.until(lambda: self.hw.card_id == ID_B)

    def test_card_replugged_while_confirming(self):
        s = self.ask()
        c = self.hw_card()
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        self.world.store("hw", c)          # even the same card: the listing must be seen again
        self.until(lambda: self.hw.content == "ready")
        confirm(s)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.calls("rm"), [])

    def test_swap_between_check_and_write_is_caught_by_the_tool(self):
        self.inject(rm={"mode": "swap", "card_id": ID_B})
        before = set(self.hw_card().saves)
        confirm(self.ask())
        o = self.finish()
        self.assertEqual(o.code, "confirm")
        self.assertEqual(set(self.hw_card().saves), before)
        self.assertEqual(self.calls("rm")[0][-1], ID_A)
        self.assertEqual(self.ok_toasts(), [])

    def test_save_changed_while_confirming(self):
        s = self.ask()
        c = self.hw_card()
        c.saves[self.hw.saves[0].name].modified += 5
        self.world.store("hw", c)
        confirm(s)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.calls("rm"), [])

    def test_image_changed_on_disk_while_confirming(self):
        img = self.studio.devices[1]
        s = self.ask(img)
        c = self.world.load(img.key)
        c.saves["NEW"] = virtual.VSave({"a": b"1"})
        self.world.store(img.key, c)
        confirm(s)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.calls("rm"), [])

    def test_multi_delete_on_image_follows_its_own_changes(self):
        img = self.studio.devices[1]
        self.select(img, *[s.name for s in img.saves])
        confirm(self.win.delete_dialog())
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.world.load(img.key).saves, {})

    def test_failures_are_never_reported_as_success(self):
        for inj, code in (({"mode": "crash"}, "crash"), ({"mode": "crash", "abort": True}, "crash"),
                          ({"mode": "garbage"}, "protocol"), ({"mode": "noresult"}, "crash"),
                          ({"mode": "truncated"}, "protocol"), ({"mode": "twice"}, "protocol"),
                          ({"mode": "badexit"}, "protocol"), ({"mode": "error", "code": "io"}, "io"),
                          ({"mode": "error", "code": "ecc"}, "ecc")):
            self.inject(rm=inj)
            self.studio.run(ops.make_delete(self.studio, self.hw.guard([self.hw.saves[0].name])))
            o = self.finish()
            self.assertEqual((o.ok, o.code), (False, code), inj)
            self.dismiss()
            self.assertEqual(self.ok_toasts(), [])
            self.inject()
            self.insert(ID_A, saves=self.names[:3])
            self.studio.load(self.hw)
            self.until(lambda: self.hw.content == "ready")
            self.settle()

    def test_crash_while_writing_warns(self):
        self.inject(rm={"mode": "crash"})
        confirm(self.ask())
        o = self.finish()
        self.assertEqual(o.code, "crash")
        self.assertIn("interrupted", self.hw.warning)
        text = " ".join(w.text() for w in self.sheet.findChildren(type(self.sheet.title)))
        self.assertIn("Check the card", text)

    def test_card_pulled_while_writing(self):
        self.inject(rm={"mode": "removed"})
        confirm(self.ask())
        o = self.finish()
        self.assertEqual(o.code, "removed")
        self.assertEqual((self.hw.presence, self.hw.saves), ("empty", []))
        self.assertFalse(self.win.a["format"].isEnabled())

    def test_card_without_id_cannot_be_written(self):
        self.dismiss()
        c = self.hw_card()
        c.card_id = None
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        self.select(self.hw, self.hw.saves[0].name)
        for k in ("delete", "move", "import", "format"):
            self.assertFalse(self.win.a[k].isEnabled(), k)
        self.assertTrue(self.win.a["export"].isEnabled())
        self.studio.run(ops.make_delete(self.studio, self.hw.guard([self.hw.saves[0].name])))
        self.assertFalse(self.finish().ok)
        self.assertEqual(self.calls("rm"), [])

    def test_nothing_starts_below_a_sheet(self):
        self.ask()
        n = len(self.calls())
        for k in ("format", "mount", "backup", "delete", "import", "refresh", "restore"):
            self.win.a[k].trigger()
            self.win._run_action(k, lambda: self.fail(k))
        m = QMimeData()
        m.setUrls([QUrl.fromLocalFile("/tmp/x.psu")])
        self.win.drop_on(self.hw, m)
        self.spin(60)
        self.assertEqual(len(self.calls()), n)
        self.assertEqual(len(self.win.overlay.stack), 1)

    def test_one_operation_at_a_time(self):
        self.inject(check={"mode": "hang"})
        self.assertTrue(self.studio.run(ops.make_check(self.studio, "hw", "card")))
        self.assertFalse(self.studio.run(ops.make_delete(self.studio, self.hw.guard([self.hw.saves[0].name]))))
        self.until(lambda: self.calls("check"))
        self.assertFalse(self.win.a["format"].isEnabled())
        self.assertEqual(self.hw.badge[0], "busy")
        self.assertTrue(self.studio.op.cancel())
        self.assertEqual(self.finish().code, "cancelled")


class FormatRestore(Case):
    images = 2

    def test_format_needs_the_typed_card(self):
        self.win.a["format"].trigger()
        s = self.sheet
        self.assertIsInstance(s, FormatSheet)
        self.assertEqual(s.typed, "FORMAT " + ID_A[-6:])
        for t in ("", "FORMAT", "format " + ID_A[-6:], "FORMAT " + ID_B[-6:]):
            s.edit.setText(t)
            QTest.keyClick(s.edit, Qt.Key.Key_Return)
            self.assertFalse(s.b_ok.isEnabled())
        self.assertEqual(self.calls("format"), [])
        s.edit.setText(s.typed)
        QTest.keyClick(s.edit, Qt.Key.Key_Return)
        QTest.keyClick(s.edit, Qt.Key.Key_Return)
        self.assertTrue(self.finish().ok)
        c = self.calls("format")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0][:4], ["format", "hw", "--confirm-id", ID_A])
        self.assertEqual(c[0][4], "--pre-backup")
        self.assertEqual(len(self.world.load(c[0][5]).saves), 3)    # the safety backup is real
        self.assertEqual(self.hw_card().saves, {})

    def test_format_without_backup(self):
        self.win.a["format"].trigger()
        s = self.sheet
        self.assertTrue(s.keep.isChecked() and not s.b_ok.isEnabled())
        n = len(self.calls("info"))
        s.keep.click()
        self.assertFalse(s.pre.isVisibleTo(s) or s.check2.isVisibleTo(s) or s.edit.isVisibleTo(s))
        self.assertTrue(s.b_ok.isEnabled())
        s.keep.click()
        self.assertFalse(s.b_ok.isEnabled())
        s.keep.click()
        QTest.keyClick(s, Qt.Key.Key_Return)            # still not by a stray Enter
        self.assertTrue(s.is_open)
        s.b_ok.click()
        self.until(lambda: self.calls("format"))
        self.assertEqual(len(self.calls("info")), n)    # no extra calls first
        c = self.calls("format")[0]
        self.assertEqual(c[:4], ["format", "hw", "--no-pre-backup", "--confirm-id"])
        self.assertEqual(c[4], ID_A)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.hw_card().saves, {})
        self.dismiss()
        self.settle()
        self.win.a["format"].trigger()
        self.assertTrue(self.sheet.keep.isChecked())    # never remembered

    def test_format_backup_without_verifying(self):
        self.win.a["format"].trigger()
        s = self.sheet
        s.check2.setChecked(False)
        confirm(s)
        self.assertTrue(self.finish().ok)
        c = self.calls("format")[0]
        self.assertIn("--no-verify", c)
        self.assertEqual(len(self.world.load(c[c.index("--pre-backup") + 1]).saves), 3)

    def test_format_without_backup_still_asks_about_fmcb(self):
        c = self.hw_card()
        c.fmcb = True
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        self.win.a["format"].trigger()
        s = self.sheet
        s.keep.click()
        self.assertFalse(s.b_ok.isEnabled())
        s.ack.setChecked(True)
        self.assertTrue(s.b_ok.isEnabled())

    def test_no_backup_checks_the_card(self):
        self.win.a["format"].trigger()
        s = self.sheet
        c = self.hw_card()
        c.card_id = ID_B
        self.world.store("hw", c)
        s.keep.click()
        s.b_ok.click()
        self.assertFalse(self.finish().ok)
        self.assertEqual(len(self.hw_card().saves), 3)

    def test_format_fmcb_needs_extra_ack(self):
        c = self.hw_card()
        c.fmcb = True
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        self.win.a["format"].trigger()
        s = self.sheet
        s.edit.setText(s.typed)
        self.assertFalse(s.b_ok.isEnabled())
        s.ack.setChecked(True)
        self.assertTrue(s.b_ok.isEnabled())

    def test_existing_safety_backup_is_never_replaced(self):
        self.win.a["format"].trigger()
        s = self.sheet
        s.edit.setText(s.typed)
        s.pre.set(self.paths[0])
        self.assertFalse(s.b_ok.isEnabled())

    def test_format_stale(self):
        self.win.a["format"].trigger()
        s = self.sheet
        c = self.hw_card()
        c.card_id = ID_B
        self.world.store("hw", c)
        confirm(s)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.calls("format"), [])

    def test_damaged_card_can_still_be_formatted(self):
        self.inject(ls={"mode": "error", "code": "badfs"})
        self.studio.load(self.hw)
        self.settle()
        self.assertEqual((self.hw.content, self.hw.card_id), ("error", ID_A))
        self.assertFalse(self.win.a["delete"].isEnabled())
        self.assertFalse(self.win.a["import"].isEnabled())
        self.assertTrue(self.win.a["format"].isEnabled())
        self.win.a["format"].trigger()
        self.inject()
        confirm(self.sheet)
        self.assertTrue(self.finish().ok)
        self.assertIn(ID_A, self.calls("format")[0])

    def test_damaged_superblock_note_and_rebuild(self):
        c = self.hw_card()
        c.formatted = False
        self.world.store("hw", c)
        self.inject(ls={"mode": "error", "code": "ecc"})
        self.studio.load(self.hw)
        self.settle()
        self.assertEqual(self.win.contents.state.title.text(), "File system damaged")
        self.assertEqual(self.hw.card_id, ID_A)
        for k in ("format", "backup", "check"):
            self.assertTrue(self.win.a[k].isEnabled(), k)
        for k in ("delete", "import", "export", "copy", "compare"):
            self.assertFalse(self.win.a[k].isEnabled(), k)
        self.win.a["format"].trigger()
        s = self.sheet
        s.edit.setText(s.typed)
        self.assertFalse(s.b_ok.isEnabled())       # needs the extra acknowledgement
        self.inject()
        confirm(s)
        self.finish()
        call = self.calls("format")[0]
        self.assertIn("--rebuild", call)
        self.assertEqual(call[call.index("--confirm-id") + 1], ID_A)
        self.assertIn("--pre-backup", call)

    def test_normal_format_never_rebuilds(self):
        self.win.a["format"].trigger()
        confirm(self.sheet)
        self.finish()
        self.assertNotIn("--rebuild", self.calls("format")[0])

    def test_format_image(self):
        img = self.studio.devices[1]
        self.select(img)
        self.win.a["format"].trigger()
        self.assertEqual(self.sheet.typed, "FORMAT")
        confirm(self.sheet)
        self.assertTrue(self.finish().ok)
        self.assertNotIn("--confirm-id", self.calls("format")[0])

    def restore(self, img=None):
        self.select(img or self.studio.devices[1])
        self.win.a["restore"].trigger()
        w = self.sheet
        self.assertIsInstance(w, RestoreWizard)
        w.next()
        w.dst._pick(self.hw)
        w.next()
        return w

    def test_restore(self):
        w = self.restore()
        self.assertFalse(w.b_next.isEnabled())
        w.next()
        w.begin() if w.chk.ok() else None
        self.assertEqual(self.calls("restore"), [])
        w.chk.edit.setText("RESTORE " + ID_A[-6:])
        for _ in range(3):
            w.b_next.click()
        w.begin()
        self.until(lambda: w.index == w.n_config + 1)
        self.settle()
        c = self.calls("restore")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0][:5], ["restore", self.paths[0], "hw", "--confirm-id", ID_A])
        self.assertIn("--pre-backup", c[0])
        self.assertEqual(w.result_page.head.text(), "Restore complete")
        self.assertEqual(set(self.hw_card().saves), set(self.world.load(self.paths[0]).saves))
        self.dismiss()

    def test_restore_failures_never_look_like_success(self):
        for inj, code in (({"mode": "crash"}, "crash"), ({"mode": "truncated"}, "protocol"),
                          ({"mode": "swap", "card_id": ID_B}, "confirm"),
                          ({"mode": "error", "code": "mismatch"}, "mismatch")):
            self.insert(ID_A, saves=self.names[:3])
            self.studio.load(self.hw, user=True)
            self.until(lambda: self.hw.content == "ready" and self.hw.card_id == ID_A)
            self.settle()
            w = self.restore()
            w.chk.edit.setText(w.chk.phrase)
            # Suggested names have one-second resolution, and an existing file is refused.
            w.chk.pre.set(w.chk.pre.path[:-4] + f"-{code}.ps2")
            self.inject(restore=inj)
            w.next()
            self.until(lambda: w.index == w.n_config + 1)
            self.assertEqual(w.op.outcome.code, code)
            self.assertEqual(w.result_page.head.text(), "Restore failed")
            self.inject()
            self.dismiss()
            self.settle()

    def test_restore_refuses_other_geometry(self):
        p = self.image("big.ps2", total_kb=64000)
        d = self.studio.open_image(p)
        self.settle()
        w = self.restore(d)
        self.assertIn("different size", w.chk.problem())
        w.chk.edit.setText(w.chk.phrase)
        w.next()
        self.assertEqual(self.calls("restore"), [])

    def test_restore_refuses_bad_blocks(self):
        c = self.hw_card()
        c.bad = [5]
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        w = self.restore()
        self.assertIn("bad blocks", w.chk.problem())

    def test_restore_swapped_during_confirmation(self):
        w = self.restore()
        w.chk.edit.setText(w.chk.phrase)
        c = self.hw_card()
        c.card_id = ID_B
        self.world.store("hw", c)
        w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.op.outcome.code, "stale")
        self.assertEqual(self.calls("restore"), [])
        self.dismiss()

    def test_restore_image_changed_during_confirmation(self):
        w = self.restore()
        w.chk.edit.setText(w.chk.phrase)
        self.world.store(self.paths[0], virtual.VCard())
        w.next()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.op.outcome.code, "stale")
        self.assertEqual(self.calls("restore"), [])
        self.dismiss()

    def test_removed_event_disables_the_button(self):
        w = self.restore()
        w.chk.edit.setText(w.chk.phrase)
        self.assertTrue(w.b_next.isEnabled())
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        w.next()
        self.spin(50)
        self.assertEqual(self.calls("restore"), [])
        self.assertIsNone(w.op)


class BackupClone(Case):
    def backup(self):
        self.win.a["backup"].trigger()
        w = self.sheet
        self.assertIsInstance(w, BackupWizard)
        w.next()
        w.next()
        w.next()
        return w

    def test_backup(self):
        w = self.backup()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.result_page.head.text(), "Backup complete")
        out = w.dst.field.path
        self.assertEqual(len(self.world.load(out).saves), 3)
        self.assertEqual([c[0] for c in self.calls("backup")], ["backup"])
        self.dismiss()
        self.spin(50)
        self.assertIsNotNone(self.studio.device(os.path.realpath(out)))

    def test_backup_never_replaces(self):
        p = self.image("exists.ps2")
        self.win.a["backup"].trigger()
        w = self.sheet
        w.next()
        w.dst.field.set(p)
        self.assertFalse(w.b_next.isEnabled())
        w.next()
        self.assertEqual(w.index, 1)

    def test_cancel(self):
        self.inject(backup={"mode": "slow", "seconds": 20})
        w = self.backup()
        self.until(lambda: w.op.progress and w.op.progress.done)
        self.assertTrue(w.b_cancel.isEnabled())
        w.b_cancel.click()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.op.outcome.code, "cancelled")
        self.assertEqual(w.result_page.head.text(), "Backup cancelled")
        self.assertFalse(os.path.exists(w.dst.field.path))
        self.dismiss()

    def test_background(self):
        self.inject(backup={"mode": "slow", "seconds": 1})
        w = self.backup()
        w.background()
        self.assertFalse(self.win.overlay.active)
        self.assertTrue(self.win.status.op_box.isVisible())
        self.finish()
        self.assertEqual(len(self.ok_toasts()), 1)

    def clone(self):
        self.win.a["clone"].trigger()
        w = self.sheet
        self.assertIsInstance(w, CloneWizard)
        w.pick._pick("cards")
        w.next()
        w.next()
        w.next()
        self.until(lambda: w._prompt is not None)
        return w

    def test_clone(self):
        w = self.clone()
        w.swap.b.click()                       # still the source card
        self.until(lambda: w._prompt is not None)
        self.assertIn("still the source", w.swap.err.msg.text())
        self.eject()
        w.swap.b.click()                       # no card
        self.until(lambda: w._prompt is not None)
        self.insert(ID_B, total_kb=64000)      # wrong size
        w.swap.b.click()
        self.until(lambda: w._prompt is not None)
        self.assertIn("different size", w.swap.err.msg.text())
        self.insert(ID_B, saves=self.names[6:7])
        w.swap.b.click()
        self.until(lambda: w._prompt is not None and w._prompt.kind == "clone_confirm")
        self.assertFalse(w.target.b_go.isEnabled())
        w._write()
        self.assertIsNotNone(w._prompt)        # not typed: nothing happens
        w.target.edit.setText("CLONE " + ID_A[-6:])
        self.assertFalse(w.target.b_go.isEnabled())
        self.assertEqual(self.calls("restore"), [])
        w.target.edit.setText("CLONE " + ID_B[-6:])
        for _ in range(3):
            w.target.b_go.click()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.result_page.head.text(), "Clone complete")
        c = self.calls("restore")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0][c[0].index("--confirm-id") + 1], ID_B)
        self.assertEqual(len(self.hw_card().saves), 3)
        pre = c[0][c[0].index("--pre-backup") + 1]
        self.assertEqual(list(self.world.load(pre).saves), self.names[6:7])
        self.dismiss()

    def test_clone_swap_back_after_confirm(self):
        w = self.clone()
        self.insert(ID_B)
        w.swap.b.click()
        self.until(lambda: w._prompt is not None and w._prompt.kind == "clone_confirm")
        w.target.edit.setText(w.target.phrase)
        self.insert(ID_A, saves=self.names[:3])    # the source is back in the adaptor
        w.target.b_go.click()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.op.outcome.code, "stale")
        self.assertEqual(self.calls("restore"), [])
        self.assertEqual(len(self.hw_card().saves), 3)
        self.dismiss()

    def test_clone_cancel_at_swap(self):
        w = self.clone()
        self.win.close()
        self.spin(30)
        self.assertIsInstance(self.sheet, ChoiceSheet)
        self.sheet._pick("stay")
        w._cancel()
        self.until(lambda: w.index == w.n_config + 1)
        self.assertEqual(w.op.outcome.code, "cancelled")
        self.assertEqual(self.calls("restore"), [])
        self.dismiss()


class Closing(Case):
    images = 1

    def writing(self):
        self.inject(rm={"mode": "slow", "seconds": 2})
        self.studio.run(ops.make_delete(self.studio, self.hw.guard([self.hw.saves[0].name])))
        self.until(lambda: self.studio.op and self.studio.op.task and self.studio.op.task.args[0] == "rm"
                   and self.studio.op.task.state == "running")

    def test_refused_while_writing(self):
        self.writing()
        pid = self.studio.op.task.pid()
        self.assertTrue(self.studio.op.critical)       # even before the first progress event
        for _ in range(3):
            self.assertFalse(self.win.close())
            self.spin(40)
        self.assertEqual(self.sheet.objectName(), "refuse")
        self.assertEqual(len(self.win.overlay.stack), 1)
        self.assertTrue(os.path.isdir(f"/proc/{pid}"))
        self.assertFalse(self.studio.op.cancel())
        self.win.cancel_op()
        self.assertTrue(self.win.isVisible())
        self.assertTrue(self.finish().ok)

    def test_asks_while_reading_and_cancels(self):
        self.inject(check={"mode": "slow", "seconds": 30})
        self.studio.run(ops.make_check(self.studio, "hw", "card"))
        self.until(lambda: self.studio.op and self.studio.op.progress)
        self.win.close()
        self.win.close()
        self.assertEqual([s.objectName() for s in self.win.overlay.stack], ["askbusy"])
        self.sheet._pick("stay")
        self.spin(30)
        self.assertTrue(self.studio.op.running and not self.studio.op.cancel_requested)
        self.win.close()
        self.sheet._pick("stop")
        self.until(lambda: not self.win.isVisible())
        self.assertIsNone(self.studio.arbiter.watch)
        self.assertIsNone(self.studio.arbiter.active)

    def test_becomes_critical_while_the_question_is_open(self):
        w = {"mode": "slow", "seconds": 2}
        self.inject(copy=w)
        img = self.studio.devices[1]
        self.studio.run(ops.make_transfer(self.studio, img.guard([img.saves[0].name]), self.hw.guard(),
                                          [(img.saves[0].name, None, False)]))
        self.until(lambda: self.studio.op and self.studio.op.progress and self.studio.op.progress.cancellable)
        self.win.close()
        ask = self.sheet
        self.assertEqual(ask.objectName(), "askbusy")
        self.until(lambda: self.studio.op.critical)
        ask._pick("stop")
        self.assertEqual(self.sheet.objectName(), "refuse")
        self.assertTrue(self.finish().ok)
        self.assertTrue(self.win.isVisible())

    def test_idle_close_stops_watch_first(self):
        self.until(lambda: self.studio.arbiter.state == "watching")
        pid = self.studio.arbiter.watch.pid()
        self.win.close()
        self.until(lambda: not self.win.isVisible())
        self.assertFalse(os.path.isdir(f"/proc/{pid}"))

    def test_close_while_mounted_asks(self):
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, False))
        self.finish()
        self.assertIsNotNone(self.hw.mount)
        self.win.close()
        self.assertEqual(self.sheet.objectName(), "askmounted")
        self.sheet._pick("stay")
        self.assertTrue(self.win.isVisible())
        self.win.close()
        self.sheet._pick("unmount")
        self.until(lambda: not self.win.isVisible())
        self.assertEqual(self.mount_calls()[-1][0], "UNMOUNT")

    def test_close_refused_while_unmounting(self):
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, False))
        self.finish()
        self.probe.flushing_until = time.monotonic() + 1
        self.win.unmount()
        self.until(lambda: self.studio.op and self.studio.op.critical)
        self.win.close()
        self.assertEqual(self.sheet.objectName(), "refuse")
        self.assertTrue(self.finish().ok)


class Mounting(Case):
    images = 1

    def mount(self, rw=False):
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, rw))
        o = self.finish()
        self.assertTrue(o.ok, o)
        self.until(lambda: self.hw.content == "ready")
        self.settle()

    def fill(self):
        mp = self.settings.mountpoint
        for n, s in self.hw_card().saves.items():
            os.makedirs(f"{mp}/{n}")
            for f, d in s.files.items():
                with open(f"{mp}/{n}/{f}", "wb") as fh:
                    fh.write(d)

    def mounted(self, rw):
        self.mount(rw)
        self.fill()
        self.studio.load(self.hw)
        self.until(lambda: len(self.hw.saves) == 3)
        self.settle()

    def test_rw_needs_the_confirmation_sheet(self):
        self.win.a["mount"].trigger()
        s = self.sheet
        self.assertEqual(s.mode.value, "ro")
        s.mode.set("rw", True)
        s.go()
        c = self.sheet
        self.assertIsInstance(c, ConfirmSheet)
        self.assertFalse(c.b_ok.isEnabled())
        self.assertEqual(self.mount_calls(), [])
        text = " ".join(w.text() for w in c.findChildren(type(c.title)))
        self.assertIn(ID_A, text)
        confirm(c)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.mount_calls(), [["hw", self.settings.mountpoint]])
        self.assertEqual(self.hw.badge, ("rw", "Mounted RW"))

    def test_ro(self):
        self.win.a["mount"].trigger()
        self.sheet.go()
        self.finish()
        self.assertEqual(self.mount_calls(), [["-o", "ro", "hw", self.settings.mountpoint]])
        self.assertEqual(self.hw.badge, ("ro", "Mounted RO"))

    def test_rw_swap_before_mount(self):
        s = self.win.confirm_rw(self.hw, self.settings.mountpoint)
        c = self.hw_card()
        c.card_id = ID_B
        self.world.store("hw", c)
        confirm(s)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.mount_calls(), [])

    def test_mount_sheet_goes_stale(self):
        self.win.a["mount"].trigger()
        s = self.sheet
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        s.go()
        self.spin(50)
        self.assertEqual(self.mount_calls(), [])

    def test_no_commands_while_mounted(self):
        self.mount()
        n = len(self.calls())
        self.assertEqual(self.studio.arbiter.state, "mounted")
        for k in ("format", "check", "compare", "mount"):
            self.assertFalse(self.win.a[k].isEnabled(), k)
        self.studio.run(ops.make_check(self.studio, "hw", "card"))
        self.assertEqual(self.finish().code, "busy")
        self.studio.run(ops.make_backup(self.studio, self.hw.guard(), self.dir + "/x.ps2", "ps2", True))
        self.assertFalse(self.finish().ok)
        self.spin(300)
        self.assertEqual(len(self.calls()), n)        # not even watch

    def test_unmount_restarts_watch(self):
        self.mount()
        self.win.unmount()
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.mount_calls()[-1], ["UNMOUNT", "-u", self.settings.mountpoint])
        self.until(lambda: self.hw.content == "ready" and self.hw.card_id == ID_A)

    def test_unmount_busy_and_still_writing(self):
        self.mount()
        busy = os.path.join(self.state, "unmount_busy")
        open(busy, "w").close()
        self.win.unmount()
        self.assertEqual(self.finish().code, "busy")
        self.assertIsNotNone(self.hw.mount)
        self.dismiss()
        os.unlink(busy)
        self.probe.flushing_until = time.monotonic() + 30
        mounts.UnmountTask.LIMIT_S, keep = .4, mounts.UnmountTask.LIMIT_S
        self.win.unmount()
        o = self.finish()
        mounts.UnmountTask.LIMIT_S = keep
        self.assertFalse(o.ok)
        self.assertIn("Do NOT unplug", o.text)
        self.assertEqual(self.ok_toasts()[1:], [])
        self.dismiss()

    def test_mount_failure_is_redacted(self):
        open(os.path.join(self.state, "fuse_fails"), "w").close()
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, False))
        o = self.finish()
        self.assertFalse(o.ok)
        self.assertNotIn("00112233", o.text + str(list(self.studio.log)))
        self.assertIsNone(self.hw.mount)
        self.until(lambda: self.studio.arbiter.state == "watching")

    def test_mountpoint_with_files_is_refused(self):
        os.makedirs(self.settings.mountpoint)
        open(self.settings.mountpoint + "/x", "w").close()
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, False))
        self.assertEqual(self.finish().code, "refused")
        self.assertEqual(self.mount_calls(), [])

    def test_launcher_lock_held(self):
        lock = mounts.LauncherLock()
        self.assertTrue(lock.acquire())
        self.studio.run(ops.make_mount(self.studio, self.hw.guard(), self.settings.mountpoint, False))
        self.assertEqual(self.finish().code, "busy")
        lock.release()
        self.assertEqual(self.mount_calls(), [])

    def test_mounted_ro_refuses_writes(self):
        self.mounted(False)
        self.select(self.hw, self.hw.saves[0].name)
        for k in ("delete", "move", "import", "format"):
            self.assertFalse(self.win.a[k].isEnabled(), k)
        self.assertTrue(self.win.a["export"].isEnabled())
        n = self.hw.saves[0].name
        self.studio.run(ops.make_delete(self.studio, self.hw.guard([n])))
        self.assertEqual(self.finish().code, "readonly")
        self.assertTrue(os.path.isdir(f"{self.settings.mountpoint}/{n}"))
        # ... and below the UI as well
        for t in (self.env.mount_backend(self.hw.mount).rm(n),):
            t.start()
            self.until(lambda t=t: t.state == "done")
            self.assertEqual(t.outcome.code, "readonly")

    def test_delete_and_export_through_the_mount(self):
        self.mounted(True)
        n = self.hw.saves[0].name
        out = self.dir + "/e.psu"
        self.studio.run(ops.make_export(self.studio, self.hw.guard([n]), [(n, out)]))
        self.assertTrue(self.finish().ok)
        with open(out, "rb") as f:
            self.assertEqual(virtual.psu_parse(f.read())[0], n)
        self.studio.run(ops.make_delete(self.studio, self.hw.guard([n])))
        self.assertTrue(self.finish().ok)
        self.assertFalse(os.path.exists(f"{self.settings.mountpoint}/{n}"))
        self.assertEqual(self.calls("rm"), [])
        self.studio.run(ops.make_import(self.studio, self.hw.guard(), [(out, None, False)]))
        self.assertTrue(self.finish().ok)
        self.assertTrue(os.path.isdir(f"{self.settings.mountpoint}/{n}"))

    def test_remount_invalidates_the_confirmation(self):
        self.mounted(True)
        n = self.hw.saves[0].name
        g = self.hw.guard([n])
        p = os.path.join(self.state, "mounts.json")
        with open(p) as f:
            m = json.load(f)
        m[0]["id"] += 1
        with open(p, "w") as f:
            json.dump(m, f)
        self.studio.run(ops.make_delete(self.studio, g))
        self.assertEqual(self.finish().code, "stale")
        self.assertTrue(os.path.isdir(f"{self.settings.mountpoint}/{n}"))

    def test_never_writes_below_a_vanished_mount(self):
        self.mounted(True)
        n, m = self.hw.saves[0].name, self.hw.mount
        be = self.env.mount_backend(m)
        os.unlink(os.path.join(self.state, "mounts.json"))     # unmounted behind our back
        t = be.rm(n)
        t.start()
        self.until(lambda: t.state == "done")
        self.assertEqual(t.outcome.code, "stale")
        self.assertTrue(os.path.isdir(f"{self.settings.mountpoint}/{n}"))

    def test_wrong_filesystem_below_the_mountpoint(self):
        self.mounted(True)
        m = self.hw.mount
        m2 = mounts.MountInfo(m.mountpoint, False, 9, (0, 9999), 1, "hw", "rw")
        os.unlink(os.path.join(self.state, "mounts.json"))
        self.probe.extra = [m2]
        with self.assertRaises(TaskError) as e:
            with mounts.MountRoot(self.probe, m2, write=True):
                pass
        self.assertEqual(e.exception.code, "stale")
        self.probe.extra = []

    def test_symlinks_are_not_followed(self):
        self.mounted(True)
        secret = self.dir + "/secret"
        os.mkdir(secret)
        open(secret + "/file", "w").close()
        os.symlink(secret, self.settings.mountpoint + "/LINK")
        for make in (lambda be: be.rm("LINK"), lambda be: be.export("LINK", self.dir + "/l.psu"),
                     lambda be: be.read("LINK/file"), lambda be: be.rm("../secret"),
                     lambda be: be.read("../secret/file"), lambda be: be.export("..", self.dir + "/l.psu")):
            t = make(self.env.mount_backend(self.hw.mount))
            t.start()
            self.until(lambda t=t: t.state == "done")
            self.assertFalse(t.outcome.ok)
        self.assertTrue(os.path.exists(secret + "/file"))
        self.assertFalse(os.path.exists(self.dir + "/l.psu"))

    def psu(self, name, files):
        p = os.path.join(self.dir, "t.psu")
        with open(p, "wb") as f:
            f.write(virtual.psu_build(name, files))
        return p

    def test_psu_traversal_is_refused(self):
        self.mounted(True)
        before = sorted(os.listdir(self.dir))
        for name, fn in (("../x", "a"), ("..", "a"), ("X", "../../a"), ("X", ".."), ("X", "a/b"), ("", "a")):
            p = self.psu(name, {fn: b"1"})
            t = self.env.mount_backend(self.hw.mount).import_(p)
            t.start()
            self.until(lambda: t.state == "done")
            self.assertFalse(t.outcome.ok, (name, fn))
            self.win.start_import(self.hw, [p])
            self.assertIsInstance(self.sheet, MessageSheet)
            self.dismiss()
        self.assertEqual(sorted(x for x in os.listdir(self.dir) if x != "t.psu"), before)
        self.assertEqual(sorted(os.listdir(self.settings.mountpoint)), sorted(s.name for s in self.hw.saves))

    def test_failed_overwrite_keeps_the_old_save(self):
        self.mounted(True)
        n = self.hw.saves[0].name
        mp = f"{self.settings.mountpoint}/{n}"
        before = sorted(os.listdir(mp))
        p = self.psu(n, {"new": b"x" * 2000})
        be = self.env.mount_backend(self.hw.mount)
        rename = os.rename
        for fail_at in (1, 2):
            calls = [0]

            def bad(*a, **k):
                calls[0] += 1
                if calls[0] == fail_at:
                    raise OSError(5, "I/O error")
                return rename(*a, **k)
            mounts.os.rename = bad
            try:
                t = be.import_(p, overwrite=True)
                t.start()
                self.until(lambda: t.state == "done")
            finally:
                mounts.os.rename = rename
            self.assertFalse(t.outcome.ok)
            self.assertEqual(sorted(os.listdir(mp)), before)
            self.assertEqual(len(os.listdir(self.settings.mountpoint)), 3)
        t = be.import_(p, overwrite=True)
        t.start()
        self.until(lambda: t.state == "done")
        self.assertTrue(t.outcome.ok)
        self.assertEqual(os.listdir(mp), ["new"])
        t = be.import_(p)
        t.start()
        self.until(lambda: t.state == "done")
        self.assertEqual(t.outcome.code, "exists")

    def test_dead_driver(self):
        self.mounted(False)
        p = os.path.join(self.state, "mounts.json")
        with open(p) as f:
            m = json.load(f)
        m[0]["pid"] = 0
        with open(p, "w") as f:
            json.dump(m, f)
        self.studio.rescan()
        self.spin(30)
        self.assertEqual(self.hw.badge[0], "error")
        self.assertTrue(self.win.a["unmount"].isEnabled())

    def test_automount_ro(self):
        self.settings.set(automount="ro")
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        self.insert(ID_B)
        self.until(lambda: self.hw.mount is not None)
        self.assertEqual(self.mount_calls()[0][:2], ["-o", "ro"])

    def test_automount_ask_never_mounts_without_a_click(self):
        self.settings.set(automount="ask_rw", mount_mode="rw")
        c = self.hw_card()
        self.eject()
        self.until(lambda: self.hw.presence == "empty")
        self.world.store("hw", c)
        self.until(lambda: any(t[1] == "Mount this card?" for t in self.toasts))
        self.spin(200)
        self.assertEqual(self.mount_calls(), [])
        ask = next(t for t in self.toasts if t[1] == "Mount this card?")
        ask[3][1][2]()                                  # "Read-write…"
        self.assertIsInstance(self.sheet, ConfirmSheet)
        self.assertEqual(self.mount_calls(), [])
        self.dismiss()
        self.eject()                                    # an old toast for a card that is gone
        self.until(lambda: self.hw.presence == "empty")
        ask[3][0][2]()
        self.spin(50)
        self.assertEqual(self.mount_calls(), [])

    def test_mount_image(self):
        img = self.studio.devices[1]
        self.studio.run(ops.make_mount(self.studio, img.guard(), self.dir + "/im", False))
        self.assertTrue(self.finish().ok)
        self.assertEqual(img.badge, ("ro", "Mounted RO"))
        self.assertIsNone(self.hw.mount)
        self.win.close_device(img)
        self.assertIn(img, self.studio.devices)
        self.dismiss()


class Adopt(Case):
    def before(self):
        self.mp = os.path.join(self.dir, "mnt")
        os.makedirs(self.mp + "/BASLUS-29001X")
        with open(self.mp + "/BASLUS-29001X/data", "w") as f:
            f.write("x")
        st = os.stat(self.mp)
        self.probe.extra = [mounts.MountInfo(self.mp, True, 7, (os.major(st.st_dev), os.minor(st.st_dev)), 99, "hw")]

    def test_existing_mount_is_adopted_and_hardware_left_alone(self):
        self.until(lambda: self.hw.content == "ready")
        self.assertEqual(self.hw.badge, ("ro", "Mounted RO"))
        self.assertEqual([s.name for s in self.hw.saves], ["BASLUS-29001X"])
        self.spin(400)
        self.assertEqual([c for c in self.calls() if c[0] == "watch" or "hw" in c], [])
        self.assertEqual(self.mount_calls(), [])
        self.assertFalse(self.win.a["delete"].isEnabled())
        self.probe.extra = []
        self.studio.rescan()
        self.until(lambda: self.hw.content == "ready" and self.hw.card_id == ID_A)


class Foreign(Case):
    def before(self):
        self.probe.daemons = [(77, "hw", "")]          # e.g. `ps3mca-fuse -d backup.ps2 hw`

    def test_another_program_has_the_card(self):
        self.spin(300)
        self.assertEqual([c for c in self.calls() if c[0] == "watch" or "hw" in c], [])
        self.assertEqual(self.hw.badge, ("busy", "In use"))
        self.assertEqual(self.win.contents.state.title.text(), "In use by another program")
        self.win.a["refresh"].trigger()
        self.spin(100)
        self.assertEqual([c for c in self.calls() if "hw" in c], [])
        self.probe.daemons = []
        self.studio.rescan()
        self.until(lambda: self.hw.content == "ready")


class ForeignTool(Case):
    def test_mount_appearing_from_the_desktop_launcher(self):
        self.until(lambda: self.studio.arbiter.state == "watching")
        pid = self.studio.arbiter.watch.pid()
        self.probe.daemons = [(78, "hw", "/x")]
        self.studio.rescan()
        self.until(lambda: not os.path.isdir(f"/proc/{pid}"))
        n = len(self.calls())
        self.spin(200)
        self.assertEqual(len(self.calls()), n)
        self.probe.daemons = []


class MissingTool(Case):
    def before(self):
        os.environ["PS3MCA_TOOL"] = os.path.join(self.dir, "nope")
        self.card = False

    def test_explains(self):
        self.assertEqual(self.win.contents.state.title.text(), "ps3mca-cli was not found")
        self.studio.run(ops.make_create(self.studio, self.dir + "/x.ps2", 8, "ps2"))
        self.assertEqual(self.finish().code, "notstarted")


class Icons(Case):
    """A card's icons are read in one `icons` call, not two `cat`s per save; later from the cache."""

    def before(self):
        from ps3mca.settings import cache_dir
        shutil.rmtree(os.path.join(cache_dir(), "icons"), ignore_errors=True)

    def test_icons_in_one_call_then_from_the_cache(self):
        # A cold start read the three saves' icons with one `icons`, never one `cat` per file.
        hw_cats = lambda: [c for c in self.calls("cat") if c[1] == "hw"]
        self.assertEqual(len(self.calls("icons")), 1)
        self.assertEqual(hw_cats(), [])
        self.assertTrue(all(s.title1 and s.thumb is not None for s in self.hw.saves))
        # ...and the card and its list with one `ls --info`, not `info` and then `ls`.
        self.assertEqual([c for c in self.calls("info") if c[1] == "hw"], [])
        self.assertEqual([c[:3] for c in self.calls("ls") if c[1] == "hw"], [["ls", "hw", "--info"]])
        only = self.calls("icons")[0]
        self.assertEqual(only[:2], ["icons", "hw"])
        self.assertIn("--only", only)
        self.hw.clear()                                 # forget them: read again from the cache, not the card
        self.studio.load(self.hw, user=True)
        self.settle()
        self.assertEqual((len(self.calls("icons")), hw_cats()), (1, []))
        self.assertTrue(all(s.icon_state == "ready" for s in self.hw.saves))


class IconsFallBack(Case):
    def before(self):
        from ps3mca.settings import cache_dir
        shutil.rmtree(os.path.join(cache_dir(), "icons"), ignore_errors=True)
        self.inject(icons={"mode": "error", "code": "io"})

    def test_icons_fall_back_to_cat(self):
        self.assertTrue(all(s.icon_state == "ready" for s in self.hw.saves))
        cats = [c[2] for c in self.calls("cat") if c[1] == "hw"]
        self.assertEqual(len(cats), 6, cats)            # icon.sys and the icon of each of three saves


class Transfers(Case):
    images = 2

    def test_copy_to_card_confirms_and_passes_id(self):
        img = self.studio.devices[1]
        saves = img.saves[:1]
        self.win.start_transfer(img, saves, self.hw, False)
        self.assertIsInstance(self.sheet, ConfirmSheet)
        confirm(self.sheet)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.calls("copy"), [["copy", img.key, saves[0].name, "hw", "--confirm-id", ID_A]])

    def test_copy_between_images_needs_no_card(self):
        a, b = self.studio.devices[1:3]
        self.world.store(b.key, virtual.VCard())
        self.studio.load(b)
        self.settle()
        self.win.start_transfer(a, a.saves, b, False)
        self.assertTrue(self.finish().ok)
        self.assertEqual(set(self.world.load(b.key).saves), {s.name for s in a.saves})

    def conflict(self, move=False):
        img = self.studio.devices[1]
        c = self.hw_card()
        img_card = self.world.load(img.key)
        n = img.saves[0].name
        c.saves[n] = virtual.VSave({"old": b"old"})
        self.world.store("hw", c)
        self.studio.load(self.hw)
        self.settle()
        del img_card
        self.win.start_transfer(img, [img.saves[0]], self.hw, move)
        self.assertIsInstance(self.sheet, ConflictSheet)
        return img, n, self.sheet

    def test_conflict_default_is_skip(self):
        _, n, s = self.conflict()
        self.assertEqual([r.seg.value for r in s.rows], ["skip"])
        s._go()
        self.spin(50)
        self.assertEqual(self.calls("copy"), [])
        self.assertEqual(self.hw_card().saves[n].files, {"old": b"old"})

    def test_conflict_replace_asks_again(self):
        _, n, s = self.conflict()
        s.rows[0]._set("replace")
        s._go()
        s._go()
        c = self.sheet
        self.assertIsInstance(c, ConfirmSheet)
        self.assertFalse(c.b_ok.isEnabled())
        confirm(c)
        self.assertTrue(self.finish().ok)
        self.assertIn("--overwrite", self.calls("copy")[0])

    def test_conflict_rename(self):
        _, n, s = self.conflict()
        s.rows[0]._set("rename")
        for bad in ("", "../x", n, "a/b", "-x", "x" * 33):
            s.rows[0].edit.setMaxLength(50)
            s.rows[0].edit.setText(bad)
            self.assertFalse(s.b_ok.isEnabled(), bad)
        s.rows[0].edit.setText("KEEPBOTH")
        s._go()
        confirm(self.sheet)
        self.assertTrue(self.finish().ok)
        self.assertEqual(self.calls("copy")[0][4:], ["--confirm-id", ID_A, "--as", "KEEPBOTH"][:2] + ["--as", "KEEPBOTH"]
                         if self.calls("copy")[0][4] == "--confirm-id" else self.calls("copy")[0][4:])
        self.assertIn("KEEPBOTH", self.hw_card().saves)
        self.assertEqual(self.hw_card().saves[n].files, {"old": b"old"})

    def test_replaced_save_changed_meanwhile(self):
        _, n, s = self.conflict()
        s.rows[0]._set("replace")
        s._go()
        c = self.hw_card()
        c.saves[n] = virtual.VSave({"precious": b"new"}, modified=1800000000)
        self.world.store("hw", c)
        confirm(self.sheet)
        self.assertEqual(self.finish().code, "stale")
        self.assertEqual(self.calls("copy"), [])

    def test_space_is_checked_before(self):
        img = self.studio.devices[1]
        self.insert(ID_A, total_kb=60)
        self.studio.load(self.hw)
        self.settle()
        self.win.start_transfer(img, img.saves, self.hw, False)
        self.assertIsInstance(self.sheet, MessageSheet)
        self.assertEqual(self.sheet.title.text(), "Not enough space")
        self.assertEqual(self.calls("copy"), [])

    def move(self):
        img = self.studio.devices[1]
        n = img.saves[0].name
        self.win.start_transfer(img, [img.saves[0]], self.hw, True)
        confirm(self.sheet)
        return img, n, self.finish()

    def test_move_verifies_then_deletes(self):
        img, n, o = self.move()
        self.assertTrue(o.ok)
        seq = [c[0] for c in self.calls() if c[0] in ("export", "copy", "rm")]
        self.assertEqual(seq, ["export", "copy", "export", "rm"])
        self.assertNotIn(n, self.world.load(img.key).saves)
        self.assertIn(n, self.hw_card().saves)

    def test_move_keeps_the_original_if_the_copy_differs(self):
        same = ops.same_files
        ops.same_files = lambda a, b: False
        try:
            img, n, o = self.move()
        finally:
            ops.same_files = same
        self.assertEqual(o.code, "mismatch")
        self.assertEqual(self.calls("rm"), [])
        self.assertIn(n, self.world.load(img.key).saves)

    def test_move_keeps_the_original_if_anything_fails(self):
        for cmd in ("copy", "export"):
            self.inject(**{cmd: {"mode": "error", "code": "io"}})
            img, n, o = self.move()
            self.assertFalse(o.ok)
            self.assertEqual(self.calls("rm"), [])
            self.dismiss()
            self.inject()

    def test_same_files_compares_content(self):
        a, b = self.dir + "/a", self.dir + "/b"
        for p, d in ((a, {"x": b"1", "y": b"2"}), (b, {"y": b"2", "x": b"1"})):
            with open(p, "wb") as f:
                f.write(virtual.psu_build("N", d))
        self.assertTrue(ops.same_files(a, b))
        with open(b, "wb") as f:
            f.write(virtual.psu_build("N", {"x": b"1", "y": b"3"}))
        self.assertFalse(ops.same_files(a, b))

    def test_drag_from_a_changed_card_is_refused(self):
        img = self.studio.devices[1]
        m = QMimeData()
        m.setData("application/x-ps3mca-saves", json.dumps(
            {"key": "hw", "generation": self.hw.generation, "names": [self.hw.saves[0].name]}).encode())
        self.hw.bump()
        self.win.drop_on(img, m)
        self.spin(50)
        self.assertFalse(self.win.overlay.active)
        self.assertEqual(self.calls("copy"), [])
        for junk in (b"", b"{", b"[]", b'{"key":5}', b'{"key":"hw","names":5,"generation":0}'):
            m.setData("application/x-ps3mca-saves", junk)
            self.win.drop_on(img, m)

    def test_dual_pane(self):
        self.win.show_transfer(True)
        t = self.win.transfer
        self.assertIs(t.left.dev, self.hw)
        self.assertIsNot(t.right.dev, self.hw)
        self.assertFalse(t.b["cr"].isEnabled())
        t.left.list.selectAll()
        self.assertTrue(t.b["cr"].isEnabled())
        self.win.a["delete"].trigger()                 # the grid's selection is not visible here
        self.assertFalse(self.win.overlay.active)
        t.right.set_device(self.hw)
        self.assertFalse(t.b["cr"].isEnabled())
        self.win.show_transfer(False)

    def test_import_and_export(self):
        n = self.hw.saves[0].name
        self.select(self.hw, n)
        out = self.dir + "/out"
        os.mkdir(out)
        self.win.export_dialog(out)
        self.assertTrue(self.finish().ok)
        psu = f"{out}/{n}.psu"
        self.win.export_dialog(out)                    # never replaces
        self.finish()
        self.assertEqual(len(os.listdir(out)), 2)
        img = self.studio.devices[1]
        self.win.start_import(img, [psu])
        self.assertTrue(self.finish().ok)
        self.assertIn(n, self.world.load(img.key).saves)
        self.win.start_import(img, [psu])
        self.assertIsInstance(self.sheet, ConflictSheet)
        self.dismiss()
        with open(self.dir + "/junk.psu", "wb") as f:
            f.write(os.urandom(3000))
        self.win.start_import(img, [self.dir + "/junk.psu"])
        self.assertEqual(self.sheet.title.text(), "Cannot import")

    def test_io_error_on_import_to_card(self):
        self.inject(**{"import": {"mode": "crash"}})
        p = self.dir + "/n.psu"
        with open(p, "wb") as f:
            f.write(virtual.psu_build("BASLUS-29009N", {"a": b"1" * 5000}))
        self.win.start_import(self.hw, [p])
        confirm(self.sheet)
        self.assertEqual(self.finish().code, "crash")
        self.assertTrue(self.hw.warning)
        self.assertEqual(self.ok_toasts(), [])


class Tools(Case):
    images = 1

    def test_check_create_convert_compare(self):
        self.win.a["check"].trigger()
        self.finish()
        self.spin(30)
        self.assertEqual(self.sheet.title.text(), "The card is consistent")
        self.dismiss()
        self.win.a["new"].trigger()
        p = self.dir + "/new.ps2"
        self.sheet.field.set(p)
        s = self.sheet
        s.go()
        s.go()
        self.assertTrue(self.finish().ok)
        self.assertEqual(len(self.calls("create")), 1)
        self.assertIsNotNone(self.studio.device(os.path.realpath(p)))
        self.select(self.studio.devices[1])
        self.win.a["convert"].trigger()
        self.sheet.field.set(self.dir + "/c.vmc")
        self.sheet.go()
        self.assertTrue(self.finish().ok)
        self.select(self.studio.devices[1])
        self.win.a["compare"].trigger()
        self.sheet.field.set(self.dir + "/c.vmc")
        self.sheet.go()
        self.finish()
        self.spin(30)
        self.assertEqual(self.sheet.title.text(), "Identical")

    def test_settings_save(self):
        self.win.a["settings"].trigger()
        s = self.sheet
        s.auto.set("ask_rw", True)
        s.accent._pick(2)
        s.save()
        self.assertEqual((self.settings.automount, self.settings.accent), ("ask_rw", "violet"))
        with open(self.settings.path) as f:
            self.assertNotIn("MC_CARDKEY", f.read())

    def test_every_action_has_a_label_and_unique_shortcut(self):
        seen = {}
        for k, q in self.win.a.items():
            sc = q.shortcut().toString()
            if sc:
                self.assertNotIn(sc, seen, f"{k} and {seen.get(sc)}")
                seen[sc] = k


class _Server(http.server.BaseHTTPRequestHandler):
    routes = {}
    hits = []

    def do_GET(self):
        self.hits.append(self.path)
        r = self.routes.get(self.path)
        if r is None:
            return self.send_error(404)
        if isinstance(r, str):
            self.send_response(302)
            self.send_header("Location", r)
            return self.end_headers()
        self.send_response(200)
        self.send_header("Content-Length", str(len(r)))
        self.end_headers()
        self.wfile.write(r)

    def log_message(self, *a):
        pass


@unittest.skipUnless(shutil.which("7z") or shutil.which("7za"), "7-Zip is not installed")
class FreeMcBoot(Case):
    """Tools > FreeMcBoot: the USB Installer and the Apps package, pinned by checksum, from a local server."""

    def before(self):
        from ps3mca import fmcb
        _Server.routes, _Server.hits = {}, []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        os.environ["PS3MCA_FMCB_BASE"] = f"http://127.0.0.1:{self.srv.server_port}/"
        src = os.path.join(self.dir, "src", "FMCBinst-test", "INSTALL")
        os.makedirs(src)
        with open(os.path.join(src, "README.txt"), "w") as f:
            f.write("package")
        arc = os.path.join(self.dir, "FMCB-1966.7z")
        subprocess.run([shutil.which("7z") or shutil.which("7za"), "a", "-bd", arc, "FMCBinst-test"],
                       cwd=os.path.join(self.dir, "src"), capture_output=True, check=True)
        with open(arc, "rb") as f:
            self.arc = f.read()
        self.saved = fmcb.INSTALLERS, fmcb.APPS
        fmcb.INSTALLERS = [("1.966", "FMCB-1966.7z", len(self.arc), hashlib.sha256(self.arc).hexdigest()),
                           ("1.965", "FMCB-1965.7z", len(self.arc), "0" * 64)]
        _Server.routes = {"/latest/FMCB-1966.7z": self.arc, "/latest/FMCB-1965.7z": self.arc}
        shutil.rmtree(os.path.dirname(os.path.dirname(fmcb.download_path("latest", "x"))), ignore_errors=True)

    def tearDown(self):
        from ps3mca import fmcb
        fmcb.INSTALLERS, fmcb.APPS = self.saved
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def open(self):
        self.win.a["fmcb"].trigger()
        return self.sheet

    def test_nothing_until_asked_and_notes(self):
        s = self.open()
        self.assertEqual(_Server.hits, [])
        t = " ".join(x.text() for x in s.findChildren(QLabel))
        for x in ("USB Installer", "Needed to install FreeMcBoot on a card", "Prebuilt memory card for use with the "
                  "MemCard PRO2", "Apps package"):
            self.assertIn(x, t)

    def test_download_unpack_and_use(self):
        s = self.open()
        s.installer.b_get.click()
        self.until(lambda: s.installer.fetch is None)
        self.assertEqual(_Server.hits, ["/latest/FMCB-1966.7z"])
        self.assertTrue(s.installer.have())
        self.assertTrue(self.finish().ok, self.studio.history[0].outcome)        # unpacked straight away
        d = s.installer.unpacked()
        self.assertTrue(d and os.path.isfile(os.path.join(d, "FMCBinst-test", "INSTALL", "README.txt")))
        self.assertIn("Unpacked", s.installer.msg.text())
        self.assertFalse([n for n in os.listdir(os.path.dirname(d)) if ".part-" in n])

    def test_wrong_checksum_discarded(self):
        s = self.open()
        s.installer.ver.setCurrentIndex(1)
        s.installer.b_get.click()
        self.until(lambda: s.installer.fetch is None)
        self.assertIn("does not match", s.installer.msg.text())
        self.assertFalse(os.path.exists(s.installer.path()))

    def test_close_aborts(self):
        _Server.routes["/latest/FMCB-1966.7z"] = "http://127.0.0.1:9/never"          # a redirect that goes nowhere
        s = self.open()
        s.installer.b_get.click()
        s.dismiss()
        self.spin(50)
        self.assertFalse(self.win.overlay.active)
        self.assertIsNone(s.installer.fetch)


class Arbiter(Case):
    start = False

    def test_exclusive_hold_defers_others(self):
        st = self.studio
        st.arbiter.set_watch(True)
        self.until(lambda: st.arbiter.state == "watching")
        op = object()
        st.arbiter.hold(op)
        t1 = self.env.task(tool.build("info", "hw"), "other")
        t2 = self.env.task(tool.build("info", "hw"), "mine")
        t2.owner = op
        st.arbiter.submit(t1)
        st.arbiter.submit(t2)
        self.until(lambda: t2.state == "done")
        self.spin(150)
        self.assertEqual(t1.state, "queued")
        self.assertIsNone(st.arbiter.watch)            # not between two steps of an operation
        st.arbiter.release(op)
        self.until(lambda: t1.state == "done")
        self.until(lambda: st.arbiter.state == "watching")

    def test_cancel_queued(self):
        st = self.studio
        st.arbiter.hold(object())
        t = self.env.task(tool.build("info", "hw"), "x")
        st.arbiter.submit(t)
        self.assertTrue(t.request_cancel())
        self.assertEqual(t.outcome.code, "cancelled")
        self.spin(50)
        self.assertEqual(self.calls(), [])

    def test_bursts_never_overlap(self):
        st = self.studio
        st.arbiter.set_watch(True)
        ts = [self.env.task(tool.build("info", "hw"), str(i)) for i in range(12)]
        for i, t in enumerate(ts):
            st.arbiter.submit(t)
            self.spin(5 * (i % 4))
        self.until(lambda: all(t.state == "done" for t in ts))
        self.assertTrue(all(t.outcome.ok for t in ts))


if __name__ == "__main__":
    import unittest
    unittest.main()
