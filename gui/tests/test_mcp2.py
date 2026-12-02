"""MemCard PRO2 panel against a fake relay on this computer. Never uses the network."""
import copy
import json
import random
import unittest

from PySide6.QtNetwork import QHostAddress
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel
from PySide6.QtWebSockets import QWebSocketServer

from tests.harness import Case
from ps3mca import guard, mcp2
from ps3mca.ui.mcp2_ui import MemCardSheet, NameSheet
from ps3mca.ui.overlay import ConfirmSheet

DEV = "0123456789ab"


class Relay:
    def __init__(self):
        self.s = QWebSocketServer("t", QWebSocketServer.SslMode.NonSecureMode)
        assert self.s.listen(QHostAddress.SpecialAddress.LocalHost)
        self.s.newConnection.connect(self._new)
        self.url = f"ws://127.0.0.1:{self.s.serverPort()}"
        self.calls, self.conns, self.paths = [], [], []
        self.peer, self.silent, self.kind, self.sticky, self.refuse, self.extra = True, set(), "MCP2", set(), {}, {}
        self.state = {"currentMode": "PS2", "gameName": "FMCB", "gameID": "MemoryCard1", "currentChannel": 1,
                      "rssi": -55, "currentSize": "8MB"}
        self.conf = {"brightness": 0, "useGameIDPS1": True, "useGameIDPS2": True, "bootCardPS1": "MemoryCard1",
                     "bootCardPS2": "MemoryCard1", "cloudAutoSync": True, "isWifiEnabled": True, "useWebRTC": True,
                     "isFTPEnabled": False, "ftpUsername": "u", "flipScreen": False}
        self.cards = [{"gameID": f"MemoryCard{i}", "name": f"Card {i}", "size": 8 << 20, "mode": "PS2"} for i in range(1, 46)]

    def _new(self):
        c = self.s.nextPendingConnection()
        self.conns.append(c)
        self.paths.append(c.requestUrl().query())
        c.textMessageReceived.connect(lambda t: self._msg(c, json.loads(t)))

    def send(self, d):
        self.conns[-1].sendTextMessage(d if isinstance(d, str) else json.dumps(d))

    def _msg(self, c, d):
        if d["type"] == "check_peer":
            return self.peer and self.send({"type": "peer_connected"})
        x = d["data"]
        n, b = x["path"].rsplit("/", 1)[1], x.get("body")
        self.calls.append((x["method"], n, b))
        if n in self.silent:
            return
        r, st = {}, 200
        if n in self.refuse:
            st, r = self.refuse[n], {"error": True, "message": "no"}
        elif n == "deviceInfo":
            r = {"deviceType": self.kind}
        elif n == "version":
            r = {"version": "1.6.0"}
        elif n == "currentState":
            r = self.state
        elif n == "settings" and x["method"] == "GET":
            r = copy.deepcopy(self.conf)
        elif n == "settings":
            self.conf.update({k: v for k, v in b.items() if k != "ftpPassword" and k not in self.sticky})
            self.conf.update(self.extra)
        elif n == "query":
            all_ = self.cards if b["listMode"] == "PS2" else []
            r = {"total": len(all_), "results": all_[b["start"]:b["start"] + b["limit"]]}
        elif n == "mount":
            self.state["gameID"] = b["gameID"]
        elif n == "delete":
            self.cards = [y for y in self.cards if y["gameID"] != b["gameID"]]
        self.send({"type": "relay", "data": {"id": x["id"], "status": st, "body": r}})

    def named(self, n):
        return [c for c in self.calls if c[1] == n and (n != "settings" or c[0] == "POST")]


class Mcp2(Case):
    def setUp(self):
        super().setUp()
        self.r = Relay()
        self.w = MemCardSheet(self.win, self.r.url)
        self.win.overlay.present(self.w)

    def tearDown(self):
        self.w.waiting = 0
        self.w.cli.close()
        for s in list(self.win.overlay.stack):
            s.close_now()
        self.r.s.close()
        super().tearDown()

    def online(self):
        self.w.id.setText("01:23:45:67:89:AB")
        self.w.b_conn.click()
        self.until(lambda: self.w.cli.now == "online" and len(self.w.cards) == 45 and self.w.conf)

    def pick(self, cid):
        self.w.list.setCurrentRow([c.id for c in self.w.cards].index(cid))

    def yes(self):
        s = self.win.overlay.top
        self.assertIsInstance(s, ConfirmSheet)
        if s.typed:
            s.edit.setText(s.typed)
        s.b_ok.click()

    def idle(self):
        self.until(lambda: not self.w.waiting)
        self.spin(60)

    def test_nothing_is_sent_before_connect(self):
        self.spin(100)
        self.assertEqual((self.r.conns, self.settings.mcp_device), ([], ""))
        for bad in ("", "zz", "01:23", "0123456789abcd", "01234567 9ab&x=1"):
            self.w.id.setText(bad)
            self.w.b_conn.click()
            self.spin(20)
        self.assertEqual((self.r.conns, self.settings.mcp_device), ([], ""))

    def test_lists_everything_and_reads_only(self):
        self.online()
        self.spin(100)
        self.assertEqual(self.r.paths, [f"deviceId={DEV}&role=browser"])
        self.assertTrue(all((m, n) in mcp2.READS for m, n, _ in self.r.calls), self.r.calls)
        self.assertEqual(len(self.w.cards), 45)
        self.assertEqual(self.settings.mcp_device, "")          # not remembered unless asked
        self.assertIn("in use", self.w.list.item(0).text())
        self.assertIn("starts with it", self.w.list.item(0).text())

    def test_remembers_only_when_asked(self):
        self.w.keep.setChecked(True)
        self.online()
        self.assertEqual(self.settings.mcp_device, DEV)

    def test_switch_needs_confirmation(self):
        self.online()
        self.pick("MemoryCard7")
        self.w.b["mount"].click()
        self.win.overlay.top.dismiss()
        self.spin(50)
        self.assertEqual(self.r.named("mount"), [])
        self.w.b["mount"].click()
        self.yes()
        self.idle()
        self.assertEqual(self.r.named("mount"), [("POST", "mount", {"gameID": "MemoryCard7", "listMode": "PS2"})])
        self.until(lambda: "in use" in self.w.list.item(6).text())

    def test_switching_reads_the_card_again(self):
        self.assertEqual((self.win.PRO2_SETTLE_MS, self.win.PRO2_RESCAN_MS), (3000, 1000))
        self.win.PRO2_SETTLE_MS, self.win.PRO2_RESCAN_MS = 60, 40
        self.online()
        t0 = self.hw.load_token
        self.pick("MemoryCard7")
        self.w.b["mount"].click()
        self.yes()
        self.idle()
        self.assertTrue(any("read again" in str(t) for t in self.toasts))
        self.assertEqual(self.hw.load_token, t0)                    # not before the switch has settled
        self.until(lambda: self.hw.load_token > t0)
        self.settle()
        t1 = self.hw.load_token
        for _ in range(2):                                          # two quick switches: read once
            self.w._channel("2" if _ else "3")
            self.yes()
            self.idle()
        self.until(lambda: self.hw.load_token > t1)
        self.settle()
        self.spin(300)
        self.assertEqual(self.hw.load_token, t1 + 1)

    def test_other_commands_do_not_read_again(self):
        self.win.PRO2_SETTLE_MS, self.win.PRO2_RESCAN_MS = 20, 20
        self.online()
        t0 = self.hw.load_token
        self.pick("MemoryCard7")
        self.w.b["boot"].click()
        self.yes()
        self.idle()
        self.spin(300)
        self.assertEqual(self.hw.load_token, t0)

    def test_delete_is_typed_and_never_for_the_card_in_use(self):
        self.online()
        self.pick("MemoryCard1")
        self.assertFalse(self.w.b["delete"].isEnabled())
        self.w.delete()
        self.assertIs(self.win.overlay.top, self.w)
        self.pick("MemoryCard9")
        self.w.b["delete"].click()
        s = self.win.overlay.top
        s.edit.setText("DELETE")
        self.assertFalse(s.b_ok.isEnabled())
        self.yes()
        self.idle()
        self.assertEqual(self.r.named("delete"), [("POST", "delete", {"gameID": "MemoryCard9", "listMode": "PS2"})])
        self.until(lambda: len(self.w.cards) == 44)

    def test_blocked_while_mounted(self):
        self.online()
        self.pick("MemoryCard7")
        self.studio.hw.mount = object()
        self.w.b["mount"].click()
        self.w.b_next.click()
        self.w._toggle("flipScreen", True)
        self.studio.hw.mount = None
        self.assertIs(self.win.overlay.top, self.w)
        self.assertTrue(all((m, n) in mcp2.READS for m, n, _ in self.r.calls))
        self.w.b["mount"].click()           # mounted between the question and the answer
        self.studio.hw.mount = object()
        self.yes()
        self.studio.hw.mount = None
        self.spin(50)
        self.assertEqual(self.r.named("mount"), [])

    def test_other_actions(self):
        self.online()
        self.pick("MemoryCard5")
        for k, n in (("boot", "setBootCard"), ("unlink", "unlink"), ("fetch", "refreshName"), ("scan", "scan")):
            self.w.b[k].click()
            self.yes()
            self.idle()
            self.assertEqual(len(self.r.named(n)), 1, k)
            self.pick("MemoryCard5")
        self.w.b["name"].click()
        s = self.win.overlay.top
        self.assertIsInstance(s, NameSheet)
        for bad in ("", "a/b", "..x", "é", "a:b"):
            s.edit.setText(bad)
            self.assertFalse(s.b_ok.isEnabled(), bad)
        s.edit.setText("New name")
        s.ok()
        self.yes()
        self.idle()
        self.assertEqual(self.r.named("setName")[0][2], {"gameID": "MemoryCard5", "listMode": "PS2", "name": "New name"})
        self.w.b["new"].click()
        self.win.overlay.top.edit.setText("Fresh")
        self.win.overlay.top.ok()
        self.yes()
        self.idle()
        self.assertEqual(self.r.named("create")[0][2], {"name": "Fresh", "listMode": "PS2", "size": 8})
        self.w._channel("3")
        self.yes()
        self.idle()
        self.assertEqual(self.r.named("channel")[0][2], {"channel": 3, "listMode": "PS2"})

    def test_setting_changes_one_value(self):
        self.online()
        before = dict(self.r.conf)
        self.w.which.set("set", emit=True)
        self.w.toggles["flipScreen"].click()
        self.idle()
        self.assertEqual(self.r.named("settings")[0][2], {**before, "flipScreen": True, "ftpPassword": ""})
        self.assertEqual(self.r.conf, {**before, "flipScreen": True})
        self.assertIn("done", self.w.msg.text())
        self.assertFalse(self.w.toggles["slowSDCompat"].isVisibleTo(self.w))    # this firmware has none

    def test_setting_that_does_not_stick_or_drags_another(self):
        self.online()
        self.w.which.set("set", emit=True)
        self.r.sticky = {"flipScreen"}
        self.w.toggles["flipScreen"].click()
        self.idle()
        self.assertIn("flipScreen", self.w.msg.text())
        self.assertFalse(self.w.toggles["flipScreen"].isChecked())
        self.r.sticky, self.r.extra = set(), {"isWifiEnabled": False}
        self.w.toggles["flipScreen"].click()
        self.idle()
        self.assertIn("isWifiEnabled", self.w.msg.text())

    def test_unlisted_calls_are_impossible(self):
        self.online()
        for m, n in (("POST", "update"), ("POST", "wifi/forget"), ("POST", "wifi/disconnect"), ("GET", "update"),
                     ("DELETE", "mount"), ("POST", "time/set")):
            with self.assertRaises(guard.Refused):
                self.w.cli.call(m, n, lambda *_: None)
        for k in ("isWifiEnabled", "useWebRTC", "ftpPassword", "bootCardPS2"):
            with self.assertRaises(guard.Refused):
                self.w.cli.change_setting(k, False, lambda *_: None)

    def test_refused_command(self):
        self.online()
        self.r.refuse = {"scan": 500}
        self.w.b["scan"].click()
        self.yes()
        self.idle()
        self.assertIn("no", self.w.msg.text())
        self.assertNotIn("done", self.w.msg.text())

    def test_busy_means_leave_it_alone(self):
        self.online()
        self.r.refuse = {"mount": 503}
        self.pick("MemoryCard7")
        self.w._run(lambda done: done(None, "Cloud busy!"), "Use it")
        self.assertIn("Wait a minute", self.w.msg.text())
        self.w.b["mount"].click()
        self.assertIs(self.win.overlay.top, self.w)
        self.assertIn("leave it alone", self.w.msg.text())
        self.w._toggle("flipScreen", True)
        self.assertTrue(all((m, n) in mcp2.READS for m, n, _ in self.r.calls))
        self.w.quiet = 0
        self.w.b["mount"].click()
        self.assertIsInstance(self.win.overlay.top, ConfirmSheet)

    def test_channels_are_separate_cards(self):
        self.online()
        t = [x.text() for x in self.w.findChildren(QLabel)]
        self.assertIn("MemoryCard1, channel 1", t)
        self.w._channel("3")
        s = self.win.overlay.top
        self.assertIn("card of its own", s.subtitle.text())
        s.dismiss()
        self.assertEqual(self.r.named("channel"), [])
        self.pick("MemoryCard9")
        self.w.b["delete"].click()
        self.assertIn("all eight channels", self.win.overlay.top.subtitle.text())
        self.r.send({"type": "relay", "data": {"type": "state_update", "body": {**self.r.state, "currentChannel": "x"}}})
        self.spin(50)

    def test_create_warns_about_switching(self):
        self.online()
        self.w.b["new"].click()
        self.win.overlay.top.edit.setText("Fresh")
        self.win.overlay.top.ok()
        self.assertIn("switch to it", self.win.overlay.top.title.text())

    def test_offline_in_the_middle(self):
        self.online()
        self.r.silent = {"scan"}
        self.w.b["scan"].click()
        self.yes()
        self.until(lambda: self.r.named("scan"))
        self.assertFalse(self.w.can_close())
        self.r.send({"type": "peer_disconnected"})
        self.idle()
        self.assertIn("offline", self.w.msg.text())
        self.assertEqual((self.w.cli.now, self.w.cards), ("waiting", []))
        self.assertFalse(self.w.b["scan"].isEnabled())
        self.assertTrue(self.w.can_close())

    def test_silent_card_times_out(self):
        self.online()
        old, mcp2.TIMEOUT = mcp2.TIMEOUT, 150
        try:
            self.r.silent = {"mount"}
            self.pick("MemoryCard7")
            self.w.b["mount"].click()
            self.yes()
            self.idle()
            self.assertIn("unknown whether", self.w.msg.text())
        finally:
            mcp2.TIMEOUT = old

    def test_other_devices_are_refused(self):
        self.r.kind = "MCPGC"
        self.w.id.setText(DEV)
        self.w.b_conn.click()
        self.until(lambda: "not a MemCard PRO2" in self.w.msg.text())
        self.assertEqual(self.w.cli.now, "offline")

    def test_hostile_data(self):
        self.r.cards = [{"gameID": "../x", "name": "<b>x</b>\x1b", "size": -1, "mode": 7}, {"gameID": None}, 5, "x",
                        {"gameID": "a/b", "size": True}, {"gameID": "ok", "name": ["x"], "size": 1 << 60}] + \
            [{"gameID": f"c{i}"} for i in range(39)]
        self.w.id.setText(DEV)
        self.w.b_conn.click()
        self.until(lambda: self.w.cli.now == "online" and len(self.w.cards) > 20)
        self.w.list.setCurrentRow(0)
        for k in ("mount", "delete", "name", "boot", "link"):
            self.assertFalse(self.w.b[k].isEnabled())
            getattr(self.w, {"name": "rename"}.get(k, k))()
        self.assertIs(self.win.overlay.top, self.w)
        r = random.Random(2)
        junk = ["", "[]", "{", "null", "[" * 3000, '{"type":"relay"}', '{"type":"relay","data":{"id":true}}',
                '{"type":"relay","data":{"type":"state_update","body":[1]}}', '{"type":7}',
                '{"type":"relay","data":{"type":"state_update","body":{"currentChannel":"x","gameName":5,"rssi":[]}}}']
        for _ in range(60):
            self.r.send(r.choice(junk))
        self.spin(150)
        self.assertEqual(self.w.cli.now, "online")

    def test_push_updates_the_view(self):
        self.online()
        self.r.send({"type": "relay", "data": {"type": "state_update", "body": {**self.r.state, "gameID": "MemoryCard3"}}})
        self.until(lambda: "in use" in self.w.list.item(2).text())

    def test_real_relay_is_unreachable_from_tests(self):
        c = mcp2.Client(url=mcp2.RELAY)
        said = []
        c.failed.connect(said.append)
        c.open(DEV)
        QTest.qWait(30)
        self.assertEqual((c.now, c._ws), ("offline", None))
        self.assertIn("disabled", said[0])


if __name__ == "__main__":
    unittest.main()
