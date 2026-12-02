"""Settings, image tools and FreeMcBoot."""

import hashlib
import json
import os
import re

from PySide6.QtCore import QObject, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QAbstractButton, QPlainTextEdit, QStackedWidget, QWidget

from .. import guard, ops
from ..settings import ACCENTS, data_dir
from ..util import clean, fmt_bytes, host_filename, short_path, stamp, unique_path
from . import icons
from .overlay import ConfirmSheet, Sheet, scroll
from .theme import ALIGN_L, T
from .widgets import AA, Button, Callout, Divider, KV, Panel, ProgressBar, Segmented, Toggle, \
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
                        (self.keys, "~/.config/ps2mc-fuse/ps3mca.ini, then ~/ps3mca.ini")):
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
                field("ps2mc-tool", "Reads and writes cards.", self.tool),
                field("ps2mc-fuse", "The mount driver.", self.driver),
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
        self.s.set(mountpoint=self.mountpoint.edit.text().strip() or "~/ps2card", mount_mode=self.mode.value,
                   mount_ecc=self.ecc.value, automount=self.auto.value, autoload=self.autoload.isChecked(),
                   notify=self.notify.isChecked(),
                   backup_dir=self.backup_dir.edit.text().strip() or "~/Documents/PS2 Backups",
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

API = "https://api.github.com/repos/israpps/FreeMcBoot-Installer/releases?per_page=6"
HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
         "release-assets.githubusercontent.com"}
MAX_JSON, MAX_FILE = 4 << 20, 256 << 20


def parse_releases(data):
    """[{tag, name, date, notes, assets: [{name, url, size, sha256}]}] from untrusted JSON."""
    out = []
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):
        return None
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict) or r.get("draft") is True:
            continue
        assets = []
        for a in r.get("assets") if isinstance(r.get("assets"), list) else []:
            if not isinstance(a, dict) or not isinstance(a.get("browser_download_url"), str):
                continue
            size = a.get("size")
            d = a.get("digest")
            m = re.fullmatch(r"sha256:([0-9a-f]{64})", d) if isinstance(d, str) else None
            if not isinstance(size, int) or not 0 < size <= MAX_FILE:
                continue
            assets.append({"name": host_filename(a.get("name") or "file"), "size": size,
                           "url": a["browser_download_url"], "sha256": m[1] if m else None})
        notes = r.get("body") if isinstance(r.get("body"), str) else ""
        out.append({"tag": clean(r.get("tag_name") or "?", 40), "name": clean(r.get("name") or "", 80),
                    "date": clean(str(r.get("published_at") or ""), 10), "pre": r.get("prerelease") is True,
                    "notes": "\n".join(clean(ln, 400) for ln in notes.splitlines()[:400]), "assets": assets})
    return out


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
        req.setRawHeader(b"User-Agent", b"ps2mc-studio")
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


class FmcbSheet(Sheet):
    """Information, an explicit download, and installing an unpacked package on a Sony-like card."""

    def __init__(self, main):
        super().__init__("FreeMcBoot", "Boot homebrew from a memory card on a real PlayStation 2.",
                         "chip", T.violet, 900, 600)
        self.main, self.studio = main, main.studio
        self.nam = QNetworkAccessManager(self)
        self.api = os.environ.get("PS2MC_FMCB_API", API) if guard.testing() else API
        self.fetch = None
        self.releases = []
        hw = self.studio.hw
        has = hw.usable and hw.fmcb
        self.state = Callout("ok" if has else "info", "", None)
        self.state.set(f"FreeMcBoot is installed on the card {hw.card_id or ''}.".replace(" .", ".") if has else
                       "The card in the adaptor does not contain FreeMcBoot." if hw.usable and hw.content == "ready"
                       else "No readable card in the adaptor, so detection is not possible.",
                       "Detected" if has else "Not detected")
        steps = Panel("How to install it", "info")
        for i, s in enumerate((
                "Copy the official installer to a USB stick (FAT32).",
                "Start it on the console: with an existing exploit, a modchip or a boot disc.",
                "Insert this memory card in the console and choose “Install FMCB”.",
                "The console signs the boot file for this one card.")):
            n = text(str(i + 1), 13, 700, color=T.violet)
            n.setFixedWidth(18)
            n.setAlignment(Qt.AlignmentFlag.AlignTop)
            h = hbox(n, text(s, 13, role="muted", wrap=True), spacing=6)
            h.setStretch(1, 1)
            steps.lay.addLayout(h)
        why = Callout("warn", "The boot files are bound to one card by MagicGate, so copies do not boot elsewhere. From here "
                      "the card in the adaptor signs them itself. Consoles from about 2008 (SCPH-9000x with BIOS 2.30) "
                      "cannot boot FreeMcBoot at all.", "Installing from here")
        self.b_install = Button("Install on the card in the adaptor…", "chip", "primary")
        self.b_install.clicked.connect(lambda: self.install())
        why_not = self._why_not()
        self.b_install.setEnabled(not why_not)
        self.b_install.setToolTip(why_not)
        left = vbox(self.state, steps, why, self.b_install, text(why_not, 12, role="faint", wrap=True), None, spacing=12)
        lw = holder(left)
        lw.setFixedWidth(400)
        self.b_check = Button("Check for releases", "refresh", "primary")
        self.b_check.clicked.connect(self.check)
        self.src = text("github.com/israpps/FreeMcBoot-Installer", 12, role="faint", mono=True)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setFont(T.font(12))
        self.notes.setPlaceholderText("Nothing is requested from the network until you press the button.")
        self.head = text("Official installer", 13, 600)
        self.assets = vbox(spacing=6)
        self.bar = ProgressBar(6)
        self.bar.hide()
        self.msg = text("", 12, role="muted", wrap=True, select=True)
        right = vbox(hbox(self.head, None, self.b_check), self.src, self.notes, holder(self.assets), self.bar,
                     self.msg, spacing=8)
        right.setStretch(2, 1)
        row = hbox(lw, Divider(True), right, spacing=18)
        row.setStretch(2, 1)
        self.body.addLayout(row, 1)
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)

    def can_close(self):
        if self.fetch:
            self.fetch.abort()
        return True

    def _say(self, s, bad=False):
        self.msg.setText(s)
        self.msg.setStyleSheet(f"color: {T.err if bad else T.text2};")

    def _why_not(self):
        hw = self.studio.hw
        w = writable_reason(hw)
        if not w and (hw.ps1 or not hw.info or hw.info.maker != "sony" or hw.info.volatile):
            w = "Only cards that answer like a Sony PS2 card."
        return w or ("The card already has FreeMcBoot." if hw.fmcb else "")

    def install(self, folder=None):
        from ..fmcb import LAYOUT, Package, PackageError
        why = self._why_not()
        if why:
            return self._say(why, True)
        if folder is None:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(self, "Choose the unpacked FreeMcBoot package")
            if not folder:
                return None
        try:
            pkg = Package(folder)
        except (PackageError, OSError) as e:
            return self._say(str(e), True)
        hw, main = self.studio.hw, self.main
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

    def check(self):
        if self.fetch:
            return
        self._start(self.api, MAX_JSON, self._listed)
        if self.fetch:
            self._say("Asking GitHub…")
            self.bar.set(None)

    def _start(self, url, limit, cb):
        f = Fetch(self.nam, url, limit, self)
        if f.reply is None:
            return self._say("This address is not allowed.", True)
        self.fetch = f
        self.b_check.setEnabled(False)
        self.bar.show()
        f.done.connect(lambda v: self._done(v, cb))

    def _done(self, v, cb):
        self.fetch = None
        self.b_check.setEnabled(True)
        self.bar.hide()
        if isinstance(v, str):
            return self._say(v, True)
        cb(v)

    def _listed(self, data):
        rel = parse_releases(data)
        if not rel:
            return self._say("No release information could be read.", True)
        self.releases = rel
        r = rel[0]
        self.head.setText(r["name"] or r["tag"])
        self.src.setText(f"{r['tag']}   {r['date']}" + ("   pre-release" if r["pre"] else ""))
        self.notes.setPlainText(r["notes"] or "No release notes.")
        while self.assets.count():
            w = self.assets.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for a in r["assets"][:4]:
            b = Button("Download", "download", size="s")
            b.clicked.connect(lambda _=False, a=a, t=r["tag"]: self.download(a, t))
            self.assets.addWidget(holder(hbox(text(a["name"], 12, mono=True), None,
                                              text(fmt_bytes(a["size"]), 12, role="faint", mono=True), b)))
        self._say("" if r["assets"] else "This release has no downloadable files.")

    def download(self, a, tag):
        if self.fetch:
            return
        folder = os.path.join(data_dir(), "freemcboot", host_filename(tag))
        dest = os.path.join(folder, a["name"])
        if os.path.lexists(dest):
            return self._say(f"Already downloaded: {short_path(dest)}")
        self._start(a["url"], a["size"], lambda data: self._save(data, a, folder, dest))
        if self.fetch:
            self._say(f"Downloading {a['name']}…")
            self.fetch.progress.connect(lambda n, t: self.bar.set(n / max(1, t)))

    def _save(self, data, a, folder, dest):
        if len(data) != a["size"]:
            return self._say("The download is incomplete and was discarded.", True)
        sha = hashlib.sha256(data).hexdigest()
        if a["sha256"] and sha != a["sha256"]:
            return self._say("The checksum does not match the published one. The file was discarded.", True)
        try:
            from ..mounts import write_new_file
            os.makedirs(folder, exist_ok=True)
            write_new_file(dest, data)
        except Exception as e:
            return self._say(f"The file could not be saved: {e}", True)
        check = "matches the published checksum" if a["sha256"] else "the release publishes no checksum to compare with"
        self._say(f"Saved to {short_path(dest)}\n{fmt_bytes(len(data))}, SHA-256 {sha}\n({check})")


