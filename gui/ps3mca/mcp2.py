"""MemCard PRO2 remote control, through the same relay as memcard.pro.

The card opens no port of its own: everything passes through signal.memcard.pro,
addressed by the device ID (the card's MAC) and nothing else. Nothing connects
until the user asks for it. Only the calls listed here can be sent."""

import json
import os
import re

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkRequest
from PySide6.QtWebSockets import QWebSocket

from . import guard
from .util import clean

RELAY = "wss://signal.memcard.pro"
TIMEOUT = 10000
MAX_MSG = 1 << 20
READS = {("GET", "deviceInfo"), ("GET", "version"), ("GET", "currentState"), ("GET", "settings"),
         ("POST", "query")}
WRITES = {("POST", n) for n in ("mount", "nextCard", "prevCard", "channel", "create", "delete", "setName",
                                "refreshName", "setBootCard", "link", "unlink", "scan", "restart", "settings")}
# Left out on purpose: firmware update, Wi-Fi off/forget and useWebRTC (each can cut
# the card off from here), and the FTP password.
TOGGLES = (("useGameIDPS1", "Switch card by game (PS1)"), ("useGameIDPS2", "Switch card by game (PS2)"),
           ("loadLastCardPS1", "Start with the last PS1 card"), ("loadLastCardPS2", "Start with the last PS2 card"),
           ("bootPS2Mode", "Start in PS2 mode"), ("useTemplates", "Use templates for new cards"),
           ("cloudAutoSync", "Cloud auto-sync"), ("isBootDelayed", "Delayed start"),
           ("slowSDCompat", "Slow SD card compatibility"), ("extraDrivePS1", "Extra PS1 drive strength"),
           ("flipScreen", "Flip the screen"), ("isFTPEnabled", "FTP server (local network, not encrypted)"))
EDITABLE = {k for k, _ in TOGGLES} | {"brightness"}


def device_id(s):
    """12 hex digits, however the MAC was typed, or None."""
    h = re.sub(r"[\s:.-]", "", s or "").lower()
    return h if re.fullmatch(r"[0-9a-f]{12}", h) else None


def neighbours(path="/proc/net/arp"):
    """[(ip, device ID)] this computer has already talked to. Reads a table; sends nothing."""
    out = {}
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            rows = f.read(1 << 18).splitlines()[1:]
    except OSError:
        return []
    for r in rows:
        c = r.split()
        if len(c) >= 4 and re.fullmatch(r"[0-9.]{7,15}", c[0]) and c[3] != "00:00:00:00:00:00":
            d = device_id(c[3])
            if d:
                out.setdefault(d, c[0])
    # Wi-Fi chips of the kind the one known PRO2 has come first.
    return sorted(((ip, d) for d, ip in out.items()), key=lambda x: (not x[1].startswith("ccba97"), x[0]))


class Card:
    def __init__(self, d, mode):
        self.id = d.get("gameID") if isinstance(d.get("gameID"), str) else ""
        self.name = clean(d.get("name") if isinstance(d.get("name"), str) else self.id, 80)
        self.mode = d.get("mode") if d.get("mode") in ("PS1", "PS2") else mode
        n = d.get("size")
        self.size = n if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 1 << 40 else 0

    @property
    def valid(self):
        return bool(re.fullmatch(r"[\x20-\x7e]{1,64}", self.id)) and "/" not in self.id and ".." not in self.id


class Client(QObject):
    state = Signal(str)             # offline connecting waiting online
    pushed = Signal(dict)           # state update sent by the card itself
    failed = Signal(str)

    def __init__(self, parent=None, url=None):
        super().__init__(parent)
        self.url = url or (os.environ.get("PS3MCA_MCP_RELAY", "") if guard.testing() else RELAY)
        self.now = "offline"
        self.dev = None
        self._ws = None
        self._n = 0
        self._wait = {}

    def _set(self, s):
        if s != self.now:
            self.now = s
            self.state.emit(s)

    def open(self, dev):
        self.close()
        u = QUrl(self.url)
        if not self.url or not guard.network_allowed(u.host()):
            return self.failed.emit("Network access is disabled for this run.")
        self.dev = device_id(dev)
        if not self.dev:
            return self.failed.emit("That is not a device ID. It is the card's MAC address: 12 digits, 0-9 and A-F.")
        ws = self._ws = QWebSocket(parent=self)
        ws.setMaxAllowedIncomingMessageSize(MAX_MSG)
        ws.connected.connect(lambda: ws is self._ws and (self._set("waiting"), self._raw({"type": "check_peer"})))
        ws.textMessageReceived.connect(lambda t: ws is self._ws and self._message(t))
        ws.disconnected.connect(lambda: ws is self._ws and self._lost("The connection to the relay was closed."))
        ws.errorOccurred.connect(lambda _e: ws is self._ws and self._lost("The relay could not be reached."))
        self._set("connecting")
        u.setQuery(f"deviceId={self.dev}&role=browser")
        ws.open(QNetworkRequest(u))
        QTimer.singleShot(TIMEOUT * 2, self, lambda: ws is self._ws and self.now in ("connecting", "waiting") and
                          self._lost("The card did not answer. Is it powered, on Wi-Fi, and is the ID right?"))
        return None

    def close(self):
        ws, self._ws = self._ws, None
        if ws:
            ws.abort()
            ws.deleteLater()
        self._set("offline")
        self._fail_all("The connection was closed.")

    def _lost(self, why):
        self.close()
        self.failed.emit(why)

    def _fail_all(self, why):
        wait, self._wait = self._wait, {}
        for done in wait.values():
            done(None, why)

    def _raw(self, d):
        self._ws.sendTextMessage(json.dumps(d))

    def call(self, method, name, done, body=None):
        """done(body, error): exactly once. error is "" on success."""
        if (method, name) not in READS | WRITES:
            raise guard.Refused("Not an allowed call.")
        if not self._ws or self.now != "online" and not (self.now == "waiting" and name == "deviceInfo"):
            return done(None, "Not connected.")
        self._n += 1
        i = self._n
        self._wait[i] = done
        d = {"id": i, "method": method, "path": "/api/" + name}
        if body is not None:
            d["body"] = body
        self._raw({"type": "relay", "data": d})
        QTimer.singleShot(TIMEOUT, self, lambda: self._answer(i, None, "The card did not answer in time. "
                          "It is unknown whether the command was carried out." if (method, name) in WRITES
                          else "The card did not answer in time."))
        return None

    def _answer(self, i, body, err):
        done = self._wait.pop(i, None)
        if done:
            done(body, err)

    def _message(self, t):
        try:
            d = json.loads(t)
        except (ValueError, RecursionError):
            return
        if not isinstance(d, dict):
            return
        kind = d.get("type")
        if kind == "peer_connected":
            self.call("GET", "deviceInfo", self._verified)
        elif kind == "peer_disconnected":
            self._set("waiting")        # first, so that nothing new is sent by what follows
            self._fail_all("The card went offline.")
        elif kind == "relay" and isinstance(d.get("data"), dict):
            x = d["data"]
            if x.get("type") == "state_update":
                if isinstance(x.get("body"), dict):
                    self.pushed.emit(x["body"])
            elif type(x.get("id")) is int:
                ok = x.get("status") == 200
                b = x.get("body")
                why = b.get("message") if isinstance(b, dict) and isinstance(b.get("message"), str) else ""
                self._answer(x["id"], b if isinstance(b, dict) else {}, "" if ok else
                             clean(why, 120) or f"The card refused the command (status {str(x.get('status'))[:8]}).")

    def _verified(self, body, err):
        if err:
            return
        kind = body.get("deviceType")
        if kind != "MCP2":
            return self._lost(f"This is not a MemCard PRO2 ({clean(str(kind), 20)}).")
        self._set("online")

    # -- composed calls --
    def cards(self, mode, done, start=0, acc=None):
        acc = acc or []

        def got(b, err):
            if err:
                return done(None, err)
            r = b.get("results")
            r = [Card(x, mode) for x in r if isinstance(x, dict)] if isinstance(r, list) else []
            acc.extend(r)
            total = b.get("total")
            if r and isinstance(total, int) and len(acc) < min(total, 2000):
                return self.cards(mode, done, start + 20, acc)
            return done((acc, b), "")
        self.call("POST", "query", got, {"start": start, "limit": 20, "listMode": mode})

    def change_setting(self, key, value, done):
        """Read, change one value, write, read again: nothing else may differ."""
        if key not in EDITABLE:
            raise guard.Refused("This setting is not changed from here.")

        def check(before, after, err):
            if err:
                return done(None, "The setting was sent, but could not be read back: " + err)
            want = {**before, key: value}
            odd = sorted(k for k in set(want) | set(after) if want.get(k) != after.get(k))
            return done(after, "" if not odd else "After the change the card reports something else for: " +
                        clean(", ".join(odd), 160))

        def got(before, err):
            if err:
                return done(None, err)
            if type(before.get(key)) is not type(value):
                return done(before, "This firmware does not have that setting.")
            # An empty password is what the official page sends to leave it alone.
            body = {**before, key: value, "ftpPassword": ""}
            return self.call("POST", "settings", lambda b, e: done(None, e) if e else self.call(
                "GET", "settings", lambda a, e2: check(before, a, e2)), body)
        self.call("GET", "settings", got)
