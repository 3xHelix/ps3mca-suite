"""MemCard PRO2 management: the virtual cards and settings of the device."""

import time

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem

from ..mcp2 import Client, TOGGLES, device_id, neighbours
from ..util import clean, fmt_bytes
from .overlay import ConfirmSheet, Sheet, scroll
from .theme import T
from .widgets import Button, Callout, Divider, KV, Panel, Segmented, Toggle, hbox, holder, text, vbox


BUSY_S = 60      # after "Cloud busy!"; a PRO2 that was asked again and again went offline


class NameSheet(Sheet):
    """One line of text, then a callback."""

    def __init__(self, title, label, value, go, sizes=False):
        super().__init__(title, "", "card", None, 480)
        self.edit = QLineEdit(value)
        self.edit.setMaxLength(48)
        self.body.addWidget(text(label, 13, 500))
        self.body.addWidget(self.edit)
        self.size = Segmented([(str(m), f"{m} MB", None) for m in (8, 16, 32, 64)], "8", 36) if sizes else None
        if self.size:
            self.body.addWidget(self.size)
        self._go = go
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("OK", None, "primary"), self.ok)
        self.edit.textChanged.connect(self._check)
        self.edit.returnPressed.connect(self.ok)
        self.focus_first = self.edit
        self._check()

    def _valid(self):
        s = self.edit.text().strip()
        return bool(s) and all(32 <= ord(c) <= 126 and c not in '/\\:*?"<>|' for c in s) and not s.startswith(".")

    def _check(self, *_):
        self.b_ok.setEnabled(self._valid())

    def ok(self):
        if self._valid() and self.is_open:
            name, size = self.edit.text().strip(), int(self.size.value) if self.size else 0
            self.close_now()
            self._go(name, size)


class FindSheet(Sheet):
    """Devices in this computer's own network table. The user picks; nothing is tried."""

    def __init__(self, found, go):
        super().__init__("Find the card", "Devices this computer has recently exchanged data with. Nothing is sent.", "card",
                         None, 560, 420)
        self.found = found
        self.list = QListWidget()
        self.list.setFont(T.font(13, mono=True))
        for ip, d in found:
            mac = ":".join(d[i:i + 2] for i in range(0, 12, 2))
            self.list.addItem(f"{ip:<16}{mac}" + ("   similar to a PRO2" if d.startswith("ccba97") else ""))
        self.body.addWidget(self.list, 1)
        self.body.addWidget(Callout("info", "Compare with the address shown on the card or in your router. Another device's "
                                    "address would be sent to the relay if you connect with it.") if found else
                            Callout("warn", "The table is empty. Ping the card's IP address once, then try again."))
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Use this", None, "primary"), self.ok)
        self.b_ok.setEnabled(False)
        # Selected, not merely current: Qt makes a row current as soon as the list gets focus.
        self.list.itemSelectionChanged.connect(lambda: self.b_ok.setEnabled(bool(self.list.selectedItems())))
        self.go = go

    def ok(self):
        r = self.list.currentRow()
        if self.is_open and self.list.selectedItems() and 0 <= r < len(self.found):
            self.close_now()
            self.go(self.found[r][1])


class MemCardSheet(Sheet):
    def __init__(self, main, url=None):
        super().__init__("MemCard PRO2", "Manage the device's virtual cards over the network.", "card", None, 1000, 660)
        self.main, self.settings = main, main.settings
        self.cli = Client(self, url)
        self.cli.state.connect(self._state)
        self.cli.failed.connect(lambda m: self._say(m, True))
        self.cli.pushed.connect(self._now)
        self.mode, self.cards, self.cur, self.conf = "PS2", [], {}, {}
        self.waiting = 0
        self.quiet = 0.0            # no changes before this moment
        self.id = QLineEdit(self.settings.mcp_device)
        self.id.setPlaceholderText("MAC address of the card")
        self.keep = Toggle("Remember it on this computer", bool(self.settings.mcp_device))
        self.b_conn = Button("Connect", "refresh", "primary")
        self.b_conn.clicked.connect(self.connect_)
        self.b_find = Button("Find…", "search", size="s", tip="Look in this computer's network table")
        self.b_find.clicked.connect(lambda: main.overlay.present(FindSheet(neighbours(), self.id.setText)))
        self.info = KV(label_w=92)
        self.note = Callout("warn", "Commands travel through memcard.pro's relay on the internet, as with the official "
                            "page; the card offers no local access. The relay asks for no password, so treat the "
                            "device ID like one.", "Not a local connection")
        self.b_prev, self.b_next = Button("Previous card", size="s"), Button("Next card", size="s")
        self.b_prev.clicked.connect(lambda: self._act("prevCard", None, "Switch to the previous card"))
        self.b_next.clicked.connect(lambda: self._act("nextCard", None, "Switch to the next card"))
        self.chan = Segmented([(str(i), str(i), None) for i in range(1, 9)], "1", 30)
        self.chan.changed.connect(self._channel)
        left = vbox(hbox(text("Device ID", 12, 600, role="muted"), None, self.b_find), self.id, self.keep, self.b_conn, self.note, self.info,
                    hbox(self.b_prev, self.b_next), text("Channel (each is a separate card)", 12, 600, role="muted"), self.chan, None, spacing=9)
        lw = holder(left)
        lw.setFixedWidth(330)
        self.which = Segmented([("PS2", "PS2 cards", None), ("PS1", "PS1 cards", None), ("set", "Settings", None)], "PS2", 34)
        self.which.changed.connect(self._which)
        self.list = QListWidget()
        self.list.setFont(T.font(13))
        self.list.currentRowChanged.connect(lambda _r: self._sync())
        self.b = {}
        row1, row2 = [], []
        for key, label, kind, fn, row in (
                ("mount", "Use this card", "primary", self.mount, row1), ("name", "Rename…", "secondary", self.rename, row1),
                ("boot", "Start with it", "secondary", self.boot, row1), ("delete", "Delete…", "danger", self.delete, row1),
                ("new", "New card…", "secondary", self.create, row2), ("link", "Link…", "secondary", self.link, row2),
                ("unlink", "Unlink", "secondary", self.unlink, row2), ("fetch", "Look up name", "secondary", self.fetch, row2),
                ("scan", "Rescan SD", "secondary", self.scan, row2)):
            b = self.b[key] = Button(label, None, kind, "s")
            b.clicked.connect(lambda _=False, f=fn: f())
            row.append(b)
        self.p_cards = holder(vbox(self.list, hbox(*row1, None), hbox(*row2, None), spacing=8))
        self.toggles = {}
        tl = vbox(spacing=10)
        for k, label in TOGGLES:
            t = self.toggles[k] = Toggle(label)
            t.toggled.connect(lambda on, k=k: self._toggle(k, on))
            tl.addWidget(t)
        self.b_restart = Button("Restart the device…", None, "danger", "s")
        self.b_restart.clicked.connect(lambda: self._act("restart", None, "Restart the device"))
        tl.addWidget(Divider())
        tl.addLayout(hbox(self.b_restart, None))
        tl.addWidget(text("Firmware updates and Wi-Fi are left to the official page: a mistake there can cut the card "
                          "off.", 12, role="faint", wrap=True))
        tl.addStretch(1)
        self.p_set = scroll(holder(tl))
        self.p_set.hide()
        self.msg = text("Nothing is sent until you press Connect.", 12, role="muted", wrap=True, select=True)
        right = vbox(self.which, self.p_cards, self.p_set, self.msg, spacing=10)
        right.setStretch(1, 1)
        right.setStretch(2, 1)
        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(lw)
        row.addWidget(Divider(True))
        row.addLayout(right, 1)
        self.body.addLayout(row, 1)
        self.add_button(Button("Open memcard.pro", "external"), lambda: QDesktopServices.openUrl(QUrl("https://memcard.pro")))
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)
        self._sync()

    def can_close(self):
        if self.waiting:
            self._say("Please wait until the device has answered.")
            return False
        self.cli.close()
        return True

    # -- state --
    def _say(self, s, bad=False):
        self.msg.setText(clean(s, 400))
        self.msg.setStyleSheet(f"color: {T.err if bad else T.text2};")

    def connect_(self):
        if self.cli.now != "offline":
            return self.cli.close()
        dev = device_id(self.id.text())
        if dev:
            self.settings.set(mcp_device=dev if self.keep.isChecked() else "")
        return self.cli.open(self.id.text())

    def _state(self, s):
        self.b_conn.setText("Connect" if s == "offline" else "Disconnect")
        if s == "online":
            self._say("Connected.")
            self.reload()
        else:
            self.cards, self.cur, self.conf = [], {}, {}
            self.info.set([])
            self._fill()
            if s != "offline":
                self._say("Connecting…" if s == "connecting" else "Waiting for the card to answer…")
        self._sync()

    def _now(self, d):
        self.cur = {**self.cur, **{k: v for k, v in d.items() if isinstance(v, (str, int, bool))}}
        c = self.cur
        ch = c.get("currentChannel")
        ch = ch if type(ch) is int and 1 <= ch <= 8 else None
        self.info.set([("Card", clean(str(c.get("gameName", "")), 60)), ("ID", clean(str(c.get("gameID", "")), 60) + (f", channel {ch}" if ch else "")),
                       ("Mode", clean(str(c.get("currentMode", "")), 8)), ("Size", clean(str(c.get("currentSize", "")), 10)),
                       ("Signal", f"{c.get('rssi')} dBm" if isinstance(c.get("rssi"), int) else "–"),
                       ("Firmware", clean(str(c.get("fw", "–")), 20))])
        n = c.get("currentChannel")
        if isinstance(n, int) and 1 <= n <= 8:
            self.chan.set(str(n))
        self._fill()
        self._sync()

    def reload(self):
        self.cli.call("GET", "version", lambda b, e: e or self._now({"fw": str(b.get("version", "–"))}))
        self.cli.call("GET", "currentState", lambda b, e: self._say(e, True) if e else self._now(b))
        self.cli.call("GET", "settings", lambda b, e: self._say(e, True) if e else self._conf(b))
        if self.mode != "set":
            self.cli.cards(self.mode, self._got)

    def _got(self, r, err):
        if err:
            return self._say(err, True)
        self.cards = [c for c in r[0] if c.mode == self.mode]
        return self._fill()

    def _conf(self, b):
        self.conf = b
        for k, t in self.toggles.items():
            t.setVisible(isinstance(b.get(k), bool))
            t.blockSignals(True)
            t.setChecked(b.get(k) is True)
            t.blockSignals(False)
        self._fill()

    def _fill(self):
        keep = self.sel().id if self.sel() else None
        self.list.blockSignals(True)
        self.list.clear()
        for c in self.cards:
            tags = [x for x, on in (("in use", self._used(c)), ("starts with it", self._boots(c))) if on]
            self.list.addItem(QListWidgetItem(f"{c.name}    {clean(c.id, 64)}    {fmt_bytes(c.size)}" +
                                              (f"    [{', '.join(tags)}]" if tags else "")))
            if c.id == keep:
                self.list.setCurrentRow(self.list.count() - 1)
        self.list.blockSignals(False)
        self._sync()

    def _used(self, c):
        return self.cur.get("gameID") == c.id and self.cur.get("currentMode") == c.mode

    def _boots(self, c):
        return self.conf.get("bootCard" + c.mode) == c.id

    def sel(self):
        r = self.list.currentRow()
        return self.cards[r] if 0 <= r < len(self.cards) else None

    def _which(self, v):
        self.mode = v
        self.p_cards.setVisible(v != "set")
        self.p_set.setVisible(v == "set")
        self.cards = []
        self._fill()
        if self.cli.now == "online":
            self.reload()

    def _sync(self):
        on = self.cli.now == "online" and not self.waiting
        c = self.sel() if on else None
        ok = bool(c and c.valid)
        for k, b in self.b.items():
            b.setEnabled(on and (k in ("new", "scan") or ok) and
                         not (k == "mount" and ok and self._used(c)) and not (k == "delete" and ok and
                                                                            (self._used(c) or self._boots(c))))
        for w in (self.b_prev, self.b_next, self.chan, self.b_restart, *self.toggles.values()):
            w.setEnabled(on)

    # -- actions --
    def _blocked(self):
        """The device may be the card in the adaptor: never change it under a mount or a write."""
        st = self.main.studio
        left = int(self.quiet - time.monotonic()) + 1
        if left > 0:
            return f"The device said it is busy. Please leave it alone for another {left} s."
        if st.resting:
            return "The device was just written to. Read the card again in the main window once its screen is idle."
        if any(d.mount for d in st.hw_devices):
            return "Unmount the card in the adaptor first: it may be this device."
        if st.busy:
            return "Another operation is running. Wait until it has finished."
        return ""

    def _act(self, name, body, what, danger=None, typed=None, facts=(), note=""):
        why = self._blocked()
        if why:
            return self._say(why, True)
        dev = self.cli.dev
        s = ConfirmSheet(what + "?", danger or note or "The console or adaptor sees this as the card being changed. "
                         "Do not do it while a game is saving.", [("Device", dev), *facts], [], "Continue",
                         typed=typed, danger=bool(danger), icon="card")
        s.accepted.connect(lambda: self._send(name, body, what, dev))
        return self.main.overlay.present(s)

    # Commands after which the device presents another card.
    SWITCHES = ("mount", "prevCard", "nextCard", "channel", "create")

    def _send(self, name, body, what, dev):
        why = self._blocked() or ("" if self.cli.dev == dev and self.cli.now == "online" else "The connection changed.")
        if why:
            return self._say(why + " Nothing was sent.", True)
        return self._run(lambda done: self.cli.call("POST", name, done, body), what, name in self.SWITCHES)

    def _run(self, start, what, switches=False):
        self.waiting += 1
        self._sync()

        def done(_b, err):
            self.waiting -= 1
            if err and "busy" in err.lower():
                self.quiet = time.monotonic() + BUSY_S
                err = "the device is busy, probably syncing. Nothing was changed. Wait a minute before trying again."
            self._say(f"{what}: {err}" if err else f"{what}: done.", bool(err))
            if switches and not err:
                self.main.pro2_switched()
            if self.cli.now == "online":
                self.reload()
            self._sync()
        start(done)

    def _body(self, c, **kw):
        return {"gameID": c.id, "listMode": c.mode, **kw}

    def mount(self):
        c = self.sel()
        return c and c.valid and self._act("mount", self._body(c), f"Use “{c.name}”")

    def boot(self):
        c = self.sel()
        return c and c.valid and self._act("setBootCard", {"name": c.id, "listMode": c.mode}, f"Always start with “{c.name}”")

    def delete(self):
        c = self.sel()
        if not c or not c.valid or self._used(c) or self._boots(c):
            return None
        return self._act("delete", self._body(c), f"Delete “{c.name}”",
                         "This is expected to erase all eight channels of the card, not only the one in use, with all saves on them. There is no way back "
                         "and this program makes no backup of it: use the card and press Back Up first.",
                         typed=f"DELETE {c.id[-9:]}", facts=[("Card", c.name), ("ID", c.id), ("Size", fmt_bytes(c.size))])

    def rename(self):
        c = self.sel()
        if c and c.valid:
            self.main.overlay.present(NameSheet("Rename", f"New name for {c.id}", c.name, lambda n, _s: self._act(
                "setName", self._body(c, name=n), f"Rename “{c.name}” to “{n}”")))

    def create(self):
        mode = self.mode
        self.main.overlay.present(NameSheet(f"New {mode} card", "Name", "", lambda n, s: self._act(
            "create", {"name": n, "listMode": mode, **({"size": s} if mode == "PS2" else {})},
            f"Create “{n}” and switch to it", "The device switches to a new card as soon as it has created it: a console or the "
            "adaptor sees the current card being pulled out."),
            mode == "PS2"))

    def link(self):
        c = self.sel()
        if c and c.valid:
            def go(n, _s):
                if not any(x.id == n for x in self.cards):
                    return self._say("There is no card with that ID in the list.", True)
                return self._act("link", self._body(c, targetGameID=n), f"Let “{c.name}” use the card {n}")
            self.main.overlay.present(NameSheet("Link", "ID of the card it should use instead", "", go))

    def unlink(self):
        c = self.sel()
        return c and c.valid and self._act("unlink", self._body(c), f"Remove the link of “{c.name}”")

    def fetch(self):
        c = self.sel()
        return c and c.valid and self._act("refreshName", self._body(c), f"Look up the name of “{c.name}”")

    def scan(self):
        self._act("scan", None, "Rescan the SD card")

    def _channel(self, v):
        n = self.cur.get("currentChannel")
        if self.cli.now != "online" or str(n) == v:
            return
        mode = self.cur.get("currentMode")
        if isinstance(n, int):
            self.chan.set(str(n))            # until the card confirms it
        if mode in ("PS1", "PS2"):
            self._act("channel", {"channel": int(v), "listMode": mode}, f"Switch to channel {v}",
                      note="Each channel is a card of its own: the console or adaptor sees the current one being pulled out and another "
                      "put in. Channels never used are blank.")

    def _toggle(self, k, on):
        t = self.toggles[k]
        t.blockSignals(True)
        t.setChecked(not on)                 # shows what the card reports, not what was asked for
        t.blockSignals(False)
        if self.cli.now != "online" or self.waiting:
            return
        why = self._blocked()
        if why:
            return self._say(why, True)
        label = dict(TOGGLES)[k]
        self._run(lambda done: self.cli.change_setting(k, on, done), label)
