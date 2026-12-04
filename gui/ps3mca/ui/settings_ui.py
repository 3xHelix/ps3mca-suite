"""Settings, image tools and FreeMcBoot."""

import hashlib
import json
import os
import re

from PySide6.QtCore import QObject, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QAbstractButton, QPlainTextEdit, QStackedWidget, QWidget

from .. import guard, ops, plat
from ..settings import ACCENTS, data_dir
from ..util import clean, fmt_bytes, host_filename, short_path, stamp, unique_path
from . import icons
from .overlay import ConfirmSheet, Sheet, scroll
from .theme import ALIGN_L, T
from .widgets import AA, Button, Callout, Combo, Divider, KV, Panel, ProgressBar, Segmented, Toggle, \
    focus_ring, hbox, holder, text, vbox
from .wizards import PathField, ensure_dir, readable_reason, writable_reason


class NavButton(QAbstractButton):
    def __init__(self, label, icon):
        super().__init__()
        self.setText(label)
        self.icon_name = icon
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def enterEvent(self, e):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isChecked()
        if on or self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.c(T.accent, 44) if on else QColor(T.bg3))
            p.drawRoundedRect(r, 8, 8)
        icons.paint(p, self.icon_name, QRectF(12, 11, 18, 18), T.cyan if on else T.text2)
        p.setFont(T.font(13, 600 if on else 500))
        p.setPen(QColor(T.text if on else T.text2))
        p.drawText(QRectF(42, 0, self.width(), self.height()), ALIGN_L, self.text())
        if self.hasFocus():
            focus_ring(p, r, 8)


class Swatches(QWidget):
    changed = Signal(str)

    def __init__(self, value):
        super().__init__()
        self.value = value
        self.setFixedSize(len(ACCENTS) * 46, 44)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Accent colour")

    def _pick(self, i):
        names = list(ACCENTS)
        if 0 <= i < len(names):
            self.value = names[i]
            self.changed.emit(self.value)
            self.update()

    def mousePressEvent(self, e):
        self._pick(int(e.position().x() // 46))

    def keyPressEvent(self, e):
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        if step:
            self._pick(list(ACCENTS).index(self.value) + step)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        for i, (n, c) in enumerate(ACCENTS.items()):
            r = QRectF(i * 46 + 6, 6, 32, 32)
            if n == self.value:
                p.setPen(QPen(QColor(c), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(r.adjusted(-3, -3, 3, 3))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(r)
            if n == self.value:
                icons.paint(p, "check", r.adjusted(8, 8, -8, -8), "#04101e", 3)
        if self.hasFocus():
            focus_ring(p, self.rect(), 12)


def field(label, hint, *widgets):
    col = vbox(text(label, 13, 600), spacing=6)
    if hint:
        col.addWidget(text(hint, 12, role="faint", wrap=True))
    for w in widgets:
        if hasattr(w, "addWidget"):
            col.addLayout(w)
        elif isinstance(w, (Segmented, Swatches, Toggle)):
            col.addLayout(hbox(w, None))
        else:
            col.addWidget(w)
    return col


class SettingsSheet(Sheet):
    def __init__(self, main):
        super().__init__("Settings", "", "sliders", None, 820, 612)
        self.main, self.s, self.env = main, main.studio.settings, main.studio.env
        s = self.s
        self.mountpoint = PathField(self.env, s.mountpoint, "dir", optional=True)
        self.mode = Segmented([("ro", "Read-only", "lock"), ("rw", "Read-write", "unlock")], s.mount_mode, 36)
        self.ecc = Segmented([("auto", "Detect", None), ("ecc", "With ECC", None), ("noecc", "Without ECC", None)],
                             s.mount_ecc, 36)
        self.auto = Segmented([("off", "Off", None), ("ro", "Read-only", None), ("ask_rw", "Ask for read-write", None)],
                              s.automount, 36)
        self.autoload = Toggle("Read the contents when a card is inserted", s.autoload)
        self.notify = Toggle("Notify when a card is inserted or removed", s.notify)
        self.backup_dir = PathField(self.env, s.backup_dir, "dir", optional=True)
        self.fmt = Segmented([("ps2", "With ECC (.ps2)", None), ("raw", "Without ECC (raw)", None)], s.backup_format, 36)
        self.verify = Toggle("Verify backups by default", s.verify)
        self.verify_card = Toggle("Verify by reading the card a second time (slower)", s.verify_card)
        self.readback = Toggle("Read back everything written to a card", s.readback)
        self.accent = Swatches(s.accent)
        self.motion = Toggle("Reduce motion", s.reduce_motion)
        self.tool = PathField(self.env, s.tool_path, "open", "All files (*)", optional=True)
        self.driver = PathField(self.env, s.driver_path, "open", "All files (*)", optional=True)
        self.keys = PathField(self.env, s.keys_path, "open", "Key files (*.ini);;All files (*)", optional=True)
        for f, hint in ((self.tool, self.env.tool), (self.driver, self.env.driver),
                        (self.keys, plat.keys_hint())):
            f.edit.setPlaceholderText(f"Default: {short_path(hint)}")
        pages = [
            ("Mounting", "mount", [
                field("Mount folder", "Must be empty. The card appears here while mounted.", self.mountpoint),
                field("Default mode", "Read-write always asks before mounting.", self.mode),
                field("When a card is inserted", "Nothing is ever mounted read-write without a click.", self.auto),
                field("Image page format", "Only used when mounting image files.", self.ecc)]),
            ("Cards", "card", [
                field("Card detection", "", self.autoload, self.notify),
                field("Backup folder", "Also used for the safety backups before restore and format.", self.backup_dir),
                field("Backup format", "", self.fmt),
                field("Verification", "Normally the saved file is read back from the disk and compared with what was read "
                      "from the card; every piece from the card is already checked as it arrives.", self.verify, self.verify_card),
                field("Checking writes", "Off: writes take about half the time, but a write the card did not take is only "
                      "noticed later. The card is still checked before it is changed.", self.readback)]),
            ("Appearance", "palette", [field("Accent", "", self.accent),
                                       field("Motion", "Stops the spinning icons, shimmer and fades.", self.motion)]),
            ("Programs", "chip", [
                field("ps3mca-cli", "Reads and writes cards.", self.tool),
                field("ps3mca-fuse", "The mount driver.", self.driver),
                field("MagicGate key file", "Only its path is stored here. Its contents are never shown or logged.",
                      self.keys)]),
        ]
        nav = vbox(spacing=4)
        self.stack = QStackedWidget()
        self.nav = []
        for i, (name, icon, fields) in enumerate(pages):
            b = NavButton(name, icon)
            b.clicked.connect(lambda _=False, i=i: self.stack.setCurrentIndex(i))
            self.nav.append(b)
            nav.addWidget(b)
            lay = vbox(spacing=20, margins=(4, 4, 10, 4))
            for f in fields:
                lay.addLayout(f)
            lay.addStretch(1)
            self.stack.addWidget(scroll(holder(lay)))
        nav.addStretch(1)
        self.nav[0].setChecked(True)
        left = holder(nav)
        left.setFixedWidth(168)
        row = hbox(left, Divider(True), self.stack, spacing=18)
        row.setStretch(2, 1)
        self.body.addLayout(row, 1)
        self.note = text("", 12, role="faint")
        self.foot.addWidget(self.note)
        self.foot.addStretch(1)
        self.add_button(Button("Cancel", None, "secondary"), self.dismiss)
        self.b_save = self.add_button(Button("Save", None, "primary"), self.save)
        for f in (self.mountpoint, self.backup_dir, self.tool, self.driver, self.keys):
            f.changed.connect(self._check)
        self.focus_first = self.nav[0]

    def _check(self):
        self.b_save.setEnabled(all(f.ok() for f in (self.tool, self.driver, self.keys)) or self.env.demo)

    def save(self):
        old = (self.s.tool_path, self.s.driver_path)
        self.s.set(mountpoint=self.mountpoint.edit.text().strip() or plat.default_mountpoint(), mount_mode=self.mode.value,
                   mount_ecc=self.ecc.value, automount=self.auto.value, autoload=self.autoload.isChecked(),
                   notify=self.notify.isChecked(),
                   backup_dir=self.backup_dir.edit.text().strip() or plat.default_backup_dir(),
                   backup_format=self.fmt.value, verify=self.verify.isChecked(), verify_card=self.verify_card.isChecked(),
                   readback=self.readback.isChecked(), accent=self.accent.value,
                   reduce_motion=self.motion.isChecked(), tool_path=self.tool.edit.text().strip(),
                   driver_path=self.driver.edit.text().strip(), keys_path=self.keys.edit.text().strip())
        self.close_now()
        self.main.apply_settings(tools_changed=old != (self.s.tool_path, self.s.driver_path))


class NewImageSheet(Sheet):
    def __init__(self, main):
        super().__init__("New blank image", "Creates a formatted, empty virtual memory card.", "new", None, 560)
        self.main, env = main, main.studio.env
        self.size = Segmented([(str(m), f"{m} MB", None) for m in (8, 16, 32, 64, 128)] + [("ps1", "PS1", None)], "8", 36)
        self.size.setToolTip("PS1 images are always 128 KB")
        self.fmt = Segmented([("ps2", "With ECC (.ps2)", None), ("raw", "Without ECC (raw)", None)], "ps2", 36)
        self.field = PathField(env, os.path.join(main.studio.settings.path_of("backup_dir"), "new-card.ps2"))
        self.field.changed.connect(self._check)
        self.hint = Callout("warn", "Games expect 8 MB. Larger images work in emulators, but some games "
                            "misread their free space.")
        self.hint.hide()
        self.size.changed.connect(lambda v: (self.hint.setVisible(v not in ("8", "ps1")), main.overlay.relayout()))
        self.fmt.changed.connect(self._ext)
        self.size.changed.connect(lambda v: self._ext(self.fmt.value))
        self.body.addLayout(field("Size", "", self.size))
        self.body.addWidget(self.hint)
        self.body.addLayout(field("Format", "", self.fmt))
        self.body.addLayout(field("File", "", self.field))
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Create", "plus", "primary"), self.go)
        self.focus_first = self.size
        self._check()

    def _ext(self, v):
        root, ext = os.path.splitext(self.field.edit.text())
        if ext in (".ps2", ".vmc", ".mc2", ".bin", ".mcr"):
            self.field.set(root + (".mcr" if self.size.value == "ps1" else ".ps2" if v == "ps2" else ".vmc"))

    def _check(self):
        self.b_ok.setEnabled(self.field.ok()) if hasattr(self, "b_ok") else None

    def go(self):
        if not self.field.ok() or not self.is_open:
            return
        path = self.field.path
        op = ops.make_create(self.main.studio, path, "ps1" if self.size.value == "ps1" else int(self.size.value),
                             "raw" if self.size.value == "ps1" else self.fmt.value)
        op.finished.connect(lambda o: o.ok and self.main.open_path(path))
        if self.main.run(op, lambda: ensure_dir(self.main.studio.env, path)):
            self.close_now()


class ConvertSheet(Sheet):
    def __init__(self, main, dev):
        super().__init__("Convert image", "Writes a new file in the other format. The original is not changed.",
                         "copy", None, 560)
        self.main, self.dev = main, dev
        to = "raw" if dev.info and dev.info.format == "ps2" else "ps2"
        self.fmt = Segmented([("ps2", "With ECC (.ps2)", None), ("raw", "Without ECC (raw)", None)], to, 36)
        root = os.path.splitext(dev.key)[0]
        ext = {"ps2": ".ps2", "raw": ".vmc"}
        self.field = PathField(main.studio.env, f"{root}-{to}{ext[to]}")
        self.field.changed.connect(lambda: self.b_ok.setEnabled(self.field.ok()))
        self.fmt.changed.connect(lambda v: self.field.set(f"{root}-{v}{ext[v]}"))
        self.body.addWidget(KV([("Source", short_path(dev.key)),
                                ("Is now", {"ps2": "with ECC", "raw": "without ECC"}.get(
                                    dev.info.format if dev.info else "", "–"))]))
        self.body.addLayout(field("New format", "", self.fmt))
        self.body.addLayout(field("New file", "", self.field))
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Convert", None, "primary"), self.go)
        self.b_ok.setEnabled(self.field.ok())
        self.focus_first = self.fmt

    def go(self):
        if not self.field.ok() or not self.is_open or readable_reason(self.dev):
            return
        path = self.field.path
        op = ops.make_convert(self.main.studio, self.dev.key, path, self.fmt.value)
        op.finished.connect(lambda o: o.ok and self.main.open_path(path))
        if self.main.run(op):
            self.close_now()


class CompareSheet(Sheet):
    def __init__(self, main, dev):
        super().__init__("Compare with an image", "Compares the data of two cards or images block by block.",
                         "compare", None, 560)
        self.main, self.dev = main, dev
        self.field = PathField(main.studio.env, "", "open")
        self.field.changed.connect(lambda: self.b_ok.setEnabled(self.field.ok()))
        self.body.addWidget(KV([("First", dev.name + (f"  {dev.card_id}" if dev.card_id else ""))]))
        self.body.addLayout(field("Compare with", "", self.field))
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Compare", None, "primary"), self.go)
        self.b_ok.setEnabled(False)
        self.focus_first = self.field.edit

    def go(self):
        if not self.field.ok() or not self.is_open or readable_reason(self.dev):
            return
        op = ops.make_verify(self.main.studio, self.dev.key, self.field.path)
        op.finished.connect(lambda o: self.main.verify_result(op))
        if self.main.run(op):
            self.close_now()


# --- FreeMcBoot ------------------------------------------------------------------

HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
         "release-assets.githubusercontent.com"}
MAX_JSON, MAX_FILE = 4 << 20, 256 << 20


def url_ok(url):
    q = QUrl(url)
    if guard.testing():
        return guard.network_allowed(q.host())
    return q.scheme() == "https" and q.host() in HOSTS


class Fetch(QObject):
    """One bounded GET. Only starts from a click."""

    progress = Signal(int, int)
    done = Signal(object)        # bytes, or an error string

    def __init__(self, nam, url, limit, parent=None):
        super().__init__(parent)
        self.limit, self.buf, self._ended = limit, bytearray(), False
        if not url_ok(url):
            self.reply = None
            return
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", b"ps3mca-suite")
        req.setRawHeader(b"Accept", b"application/vnd.github+json, application/octet-stream")
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.UserVerifiedRedirectPolicy)
        req.setTransferTimeout(30000)
        self.reply = nam.get(req)
        self.reply.redirected.connect(self._redirect)
        self.reply.readyRead.connect(self._read)
        self.reply.finished.connect(self._finished)

    def _end(self, v):
        if not self._ended:
            self._ended = True
            self.done.emit(v)

    def _redirect(self, url):
        if url_ok(url.toString()):
            self.reply.redirectAllowed.emit()
        else:
            self._end("The server redirected to an unexpected address.")
            self.reply.abort()

    def _read(self):
        self.buf += bytes(self.reply.readAll().data())
        if len(self.buf) > self.limit:
            self._end("The answer is larger than announced.")
            return self.reply.abort()
        self.progress.emit(len(self.buf), self.limit)

    def _finished(self):
        if self.reply.error() != QNetworkReply.NetworkError.NoError:
            return self._end("The download failed: " + clean(self.reply.errorString(), 160))
        # A redirect that was not allowed can also end here, as a plain answer (Qt 6.8).
        code = self.reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if code is not None and not 200 <= int(code) < 300:
            return self._end("The server redirected to an unexpected address." if 300 <= int(code) < 400
                             else f"The download failed: HTTP {int(code)}")
        self._read()
        self._end(bytes(self.buf))

    def abort(self):
        if self.reply and not self._ended:
            self._ended = True
            self.reply.abort()


class Pro2FmcbSheet(Sheet):
    """Ready-made FreeMcBoot card images for the MemCard PRO2, pinned by checksum, written with Restore or added
    to a PRO2 SD card as a new card."""

    def __init__(self, main):
        from .. import fmcb
        super().__init__("Prebuilt memory card", "FreeMcBoot for use with the MemCard PRO2: no installer or signing needed.",
                         "chip", T.violet, 640)
        self.main, self.studio, self.fmcb = main, main.studio, fmcb
        self.nam = QNetworkAccessManager(self)
        self.fetch = None
        self.ver = Combo()
        for v, name, _s in fmcb.PRO2_IMAGES:
            self.ver.addItem(f"FreeMcBoot {v}" + ("  (newest)" if v == fmcb.PRO2_IMAGES[0][0] else ""), name)
        self.ver.currentIndexChanged.connect(lambda _i: self._sync())
        self.body.addWidget(Callout("warn", "These images boot on a MemCard PRO2 only. On Sony cards the boot files must "
                                    "be signed by the card itself: use “Install on the card in the adaptor”.",
                                    "MemCard PRO2 only"))
        self.body.addLayout(field("Version", "From github.com/israpps/FreeMcBoot-Installer, release mcpro2-img. Each "
                                  "download is checked against a checksum kept in this app.", self.ver))
        self.bar = ProgressBar(6)
        self.bar.hide()
        self.msg = text("", 12, role="muted", wrap=True, select=True)
        self.b_get = Button("Download", "download", "secondary")
        self.b_get.clicked.connect(self.download)
        self.b_write = Button("Write it to a card…", "restore", "primary")
        self.b_write.clicked.connect(self.write)
        self.b_sd = Button("Add it as a new card to a PRO2 SD card…", "card", "secondary")
        self.b_sd.clicked.connect(lambda: self.add_to_sd())
        self.body.addWidget(self.bar)
        self.body.addWidget(self.msg)
        self.body.addLayout(hbox(self.b_get, None, self.b_sd, self.b_write))
        self.body.addWidget(text("Write: replaces the card that is selected, after a safety backup (the MemCard PRO2 in "
                                 "the adaptor, or a card file opened from its SD card). Add: a new card folder on the SD "
                                 "card, leaving every other card alone.", 12, role="faint", wrap=True))
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)
        self._sync()

    def can_close(self):
        if self.fetch:
            self.fetch.abort()
        return True

    def _item(self):
        name = self.ver.currentData()
        return next(x for x in self.fmcb.PRO2_IMAGES if x[1] == name)

    def path(self):
        return self.fmcb.pro2_image_path(self._item()[1])

    def ready(self):
        return self.fmcb.is_pro2_image(self.path())

    def _sync(self):
        ok = self.ready()
        self.b_get.setEnabled(not ok and not self.fetch)
        self.b_write.setEnabled(ok and not self.studio.busy)
        self.b_sd.setEnabled(ok and not self.studio.busy)
        self.msg.setText(f"Downloaded and checked: {short_path(self.path())}" if ok else
                         "Not downloaded yet. Nothing is requested from the network until you press Download.")

    def download(self):
        if self.fetch or self.ready():
            return
        v, name, sha = self._item()
        base = os.environ.get("PS3MCA_PRO2_BASE", self.fmcb.PRO2_BASE) if guard.testing() else self.fmcb.PRO2_BASE
        url = base + name
        f = Fetch(self.nam, url, self.fmcb.PRO2_SIZE, self)
        if f.reply is None:
            return self.msg.setText("This address is not allowed.")
        self.fetch = f
        self.bar.show()
        self.bar.set(None)
        f.progress.connect(lambda n, t: self.bar.set(n / max(1, t)))
        f.done.connect(lambda data: self._got(data, name, sha))
        self.msg.setText(f"Downloading {name}…")
        self._sync()

    def _got(self, data, name, sha):
        self.fetch = None
        self.bar.hide()
        if isinstance(data, str):
            self._sync()
            return self.msg.setText(data)
        if len(data) != self.fmcb.PRO2_SIZE or hashlib.sha256(data).hexdigest() != sha:
            self._sync()
            return self.msg.setText("The download does not match the checksum kept in this app. It was discarded.")
        try:
            from ..mounts import write_new_file
            dest = self.fmcb.pro2_image_path(name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            write_new_file(dest, data)
        except Exception as e:
            return self.msg.setText(f"The file could not be saved: {e}")
        self._sync()

    def write(self):
        from .wizards import RestoreWizard
        if not self.ready():
            return
        img = self.studio.open_image(self.path())
        d = self.main.dev if self.main.dev is not img else None
        hw = self.studio.pro2_dev()
        target = d if d is not None and (d.sd or (d.is_hw and d.info and d.info.volatile)) else \
            hw if hw.info and hw.info.volatile and not writable_reason(hw) else None
        self.close_now()
        w = RestoreWizard(self.main, img, target)
        w.whole = True                  # a complete card image, in the console's own layout
        self.main.overlay.present(w)

    def add_to_sd(self, root=None):
        from .. import sdcard
        from ..tasks import FnTask
        if not self.ready():
            return
        if root is None:
            d = self.main.dev
            root = sdcard.root_of(os.path.dirname(os.path.dirname(os.path.dirname(d.key)))) if d and d.sd else None
        if root is None:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(self, "Choose the SD card of the MemCard PRO2")
            root = sdcard.root_of(folder) if folder else None
            if folder and not root:
                return self.msg.setText("There is no PS2 folder there: that is not the SD card of a MemCard PRO2.")
        if not root:
            return
        v = self._item()[0]
        fn = sdcard.add_card(root, self.path(), "FreeMcBoot", f"FreeMcBoot {v}")
        s = ConfirmSheet("Add a FreeMcBoot card?", "A new card on the SD card. No other card changes.",
                         [("SD card", short_path(root)), ("Card", f"FreeMcBoot {v}"), ("Folder", "PS2/FreeMcBoot…")],
                         [("info", "Only while the device is not running from this SD card. Eject the SD card "
                           "afterwards, then choose the card on the MemCard PRO2.", "MemCard PRO2")],
                         "Add", danger=False, icon="card")

        def go():
            def body(_op):
                return (yield FnTask("Copying", fn))
            self.close_now()
            self.main.run(ops.Operation("Add a FreeMcBoot card", "pro2_add", body, []))
        s.accepted.connect(go)
        self.main.overlay.present(s)


class _Download(QWidget):
    """One pinned download: a version choice, Download, Unpack and Open folder. Nothing is fetched before a click."""

    def __init__(self, sheet, title, note, items, base, tag, unpack=True):
        super().__init__()
        self.sheet, self.items, self.base, self.tag, self.can_unpack = sheet, items, base, tag, unpack
        self.fetch = None
        self.ver = Combo()
        for label, name, size, _sha in items:
            self.ver.addItem(f"{label}   ({fmt_bytes(size)})", name)
        self.ver.setVisible(len(items) > 1)
        self.ver.currentIndexChanged.connect(lambda _i: self.sync())
        self.b_get = Button("Download", "download", "secondary", size="s")
        self.b_get.clicked.connect(self.download)
        self.b_unpack = Button("Unpack", "folder", "secondary", size="s")
        self.b_unpack.clicked.connect(self.unpack)
        self.b_open = Button("Open folder", "folder", "secondary", size="s")
        self.b_open.clicked.connect(self.open_folder)
        self.bar = ProgressBar(4)
        self.bar.hide()
        self.msg = text("", 12, role="faint", wrap=True, select=True)
        lay = vbox(text(title, 13, 700), text(note, 12, role="muted", wrap=True), self.ver,
                   hbox(self.b_get, self.b_unpack, self.b_open, None, spacing=8), self.bar, self.msg, spacing=6)
        self.setLayout(lay)
        self.sync()

    def item(self):
        return next(x for x in self.items if x[1] == self.ver.currentData())

    def path(self):
        from ..fmcb import download_path
        return download_path(self.tag, self.item()[1])

    def have(self):
        p = self.path()
        return os.path.isfile(p) and os.path.getsize(p) == self.item()[2]

    def unpacked(self):
        from ..fmcb import unpacked_dir
        d = unpacked_dir(self.path())
        return d if os.path.isdir(d) else None

    def sync(self):
        have, un = self.have(), self.unpacked()
        busy = self.fetch is not None or self.sheet.studio.busy
        self.b_get.setVisible(not have)
        self.b_get.setEnabled(not busy)
        self.b_unpack.setVisible(have and not un and self.can_unpack)
        self.b_unpack.setEnabled(not busy)
        self.b_open.setVisible(have)
        if not self.fetch:
            self.msg.setText(f"Unpacked: {short_path(un)}" if un else
                             f"Downloaded and checked: {short_path(self.path())}" if have else
                             "Checked against a checksum kept in this app after downloading.")

    def download(self):
        if self.fetch or self.have():
            return
        label, name, size, sha = self.item()
        base = os.environ.get("PS3MCA_FMCB_BASE", "") + self.tag + "/" if guard.testing() and \
            os.environ.get("PS3MCA_FMCB_BASE") else self.base
        f = Fetch(self.sheet.nam, base + name, size, self)
        if f.reply is None:
            return self.msg.setText("This address is not allowed.")
        self.fetch = f
        self.bar.show()
        self.bar.set(None)
        f.progress.connect(lambda n, t: self.bar.set(n / max(1, t)))
        f.done.connect(lambda data: self._got(data, size, sha))
        self.msg.setText(f"Downloading {name}…")
        self.sync()

    def _got(self, data, size, sha):
        self.fetch = None
        self.bar.hide()
        if isinstance(data, str):
            self.sync()
            return self.msg.setText(data)
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
            self.sync()
            return self.msg.setText("The download does not match the checksum kept in this app. It was discarded.")
        try:
            from ..mounts import write_new_file
            os.makedirs(os.path.dirname(self.path()), exist_ok=True)
            write_new_file(self.path(), data)
        except Exception as e:
            return self.msg.setText(f"The file could not be saved: {e}")
        self.sync()
        if self.can_unpack:
            self.unpack()

    def unpack(self):
        from ..fmcb import seven_zip, unpack
        from ..tasks import FnTask
        if not self.have() or self.unpacked():
            return
        if not seven_zip():
            return self.msg.setText("Unpacking needs 7-Zip (7-zip.org). Or unpack it yourself with “Open folder”.")
        fn = unpack(self.path())

        def body(_op):
            return (yield FnTask("Unpacking", fn))
        op = ops.Operation(f"Unpack {self.item()[1]}", "unpack", body, [])
        op.finished.connect(lambda _o: self.sync())
        self.sheet.main.run(op)

    def open_folder(self):
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.unpacked() or os.path.dirname(self.path())))

    def abort(self):
        if self.fetch:
            self.fetch.abort()
            self.fetch = None


class FmcbSheet(Sheet):
    """FreeMcBoot: what is on the card, installing it, and the downloads it needs."""

    def __init__(self, main):
        from .. import fmcb
        super().__init__("FreeMcBoot", "Boot homebrew from a memory card on a real PlayStation 2.",
                         "chip", T.violet, 940, 640)
        self.main, self.studio = main, main.studio
        self.nam = QNetworkAccessManager(self)
        hw = self.studio.adaptor_dev(main.dev)
        has = hw.usable and hw.fmcb
        self.state = Callout("ok" if has else "info", "", None)
        self.state.set(f"FreeMcBoot is installed on the card {hw.card_id or ''}.".replace(" .", ".") if has else
                       "The card in the adaptor does not contain FreeMcBoot." if hw.usable and hw.content == "ready"
                       else "No readable card in the adaptor, so detection is not possible.",
                       "Detected" if has else "Not detected")
        self.installer = _Download(self, "USB Installer", "Needed to install FreeMcBoot on a card: here with the card "
                                   "in the adaptor, or from a USB stick on the console.",
                                   fmcb.INSTALLERS, fmcb.INSTALLER_BASE, "latest")
        self.apps = _Download(self, "Apps package", "Optional programs to copy to a USB stick or card: OPL, emulators, "
                              "cheat devices, ESR, HDD tools and more (55 MB).", [("APPS", *fmcb.APPS)],
                              fmcb.APPS_BASE, "APPS")
        self.msg = self.installer.msg          # messages about installing appear under the installer
        self.b_install = Button("Install on the card in the adaptor…", "chip", "primary")
        self.b_install.clicked.connect(lambda: self.install())
        why_not = self._why_not()
        self.b_install.setEnabled(not why_not)
        self.b_install.setToolTip(why_not)
        b_pro2 = Button("Prebuilt memory card…", "card", "secondary")
        b_pro2.clicked.connect(lambda: main.overlay.present(Pro2FmcbSheet(main)))
        card = Panel("Install on a memory card", "chip")
        card.lay.addWidget(text("Needs the USB Installer (on the right). The card signs its own boot files.", 12,
                                role="muted", wrap=True))
        card.lay.addWidget(self.b_install)
        if why_not:
            card.lay.addWidget(text(why_not, 12, role="faint", wrap=True))
        pro2 = Panel("MemCard PRO2", "card")
        pro2.lay.addWidget(text("Prebuilt memory card for use with the MemCard PRO2: a ready-made card image, no "
                                "installer or signing needed.", 12, role="muted", wrap=True))
        pro2.lay.addWidget(b_pro2)
        why = Callout("warn", "FreeMcBoot's boot files only work on the card that signed them, so copies and backups "
                      "do not boot from another card. Consoles from about 2008 (SCPH-9000x with BIOS 2.30) cannot boot "
                      "FreeMcBoot at all.", "Good to know")
        left = vbox(self.state, card, pro2, why, None, spacing=12)
        lw = holder(left)
        lw.setFixedWidth(430)
        src = text(fmcb.REPO.replace("https://", ""), 12, role="faint", mono=True)
        right = vbox(text("Downloads", 15, 700), src, self.installer, Divider(), self.apps, None, spacing=12)
        row = hbox(lw, Divider(True), holder(right), spacing=18)
        row.setStretch(2, 1)
        self.body.addLayout(row, 1)
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)

    def can_close(self):
        self.installer.abort()
        self.apps.abort()
        return True

    def _say(self, s, bad=False):
        self.installer.msg.setText(s)
        self.installer.msg.setStyleSheet(f"color: {T.err if bad else T.text2};")

    def _why_not(self):
        hw = self.studio.adaptor_dev(self.main.dev)
        w = writable_reason(hw)
        if not w and (hw.ps1 or not hw.info or hw.info.maker != "sony" or hw.info.volatile):
            w = "Only cards that answer like a Sony PS2 card. For the MemCard PRO2 use the prebuilt memory card."
        return w or ("The card already has FreeMcBoot." if hw.fmcb else "")

    def install(self, folder=None):
        from ..fmcb import LAYOUT, Package, PackageError
        why = self._why_not()
        if why:
            return self._say(why, True)
        if folder is None and self.installer.unpacked():
            folder = self.installer.unpacked()             # the downloaded USB Installer
        if folder is None:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(self, "Choose the unpacked FreeMcBoot package")
            if not folder:
                return None
        try:
            pkg = Package(folder)
        except (PackageError, OSError) as e:
            return self._say(str(e), True)
        hw, main = self.studio.adaptor_dev(self.main.dev), self.main
        clash = [n for n, _m, _f in LAYOUT if n in {s.name for s in hw.saves}]
        if clash:
            return self._say("The card already has " + ", ".join(clash) + ". Format it or delete them first.", True)
        g = hw.guard()
        pre = unique_path(os.path.join(self.studio.settings.path_of("backup_dir"), f"before-fmcb-{hw.card_id[:6]}-{stamp()}.ps2"))
        keep = Toggle("Back up first", bool(hw.saves))       # an empty card has nothing to lose
        check = Toggle("Verify the backup", self.studio.settings.verify)
        check.setVisible(keep.isChecked())
        s = ConfirmSheet("Install FreeMcBoot?", "Adds 7 folders for consoles of all regions. Nothing on the card is replaced.",
                         main._facts(hw) + [("Package", short_path(pkg.root)), ("Needs", f"{pkg.kb} KB")],
                         [("warn", "The card signs its own boot files, and everything written is read back. Do not interrupt it: if that "
                           "happens, format the card and install again.")], "Install",
                         icon="chip", danger=False, body_widgets=(holder(hbox(keep, check, None, spacing=24)),))
        keep.toggled.connect(check.setVisible)
        s.keep, s.check2 = keep, check

        def go():
            p = pre if keep.isChecked() else None
            self.close_now()
            main.run(ops.make_fmcb(self.studio, g, pkg, p, check.isChecked()),
                     lambda: p and ensure_dir(self.studio.env, p))
        s.accepted.connect(go)
        return main.overlay.present(s)

