"""Backup, Restore and Clone wizards: source, destination, verify, progress, result."""

import os
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFileDialog, QLineEdit, QSizePolicy, \
    QStackedWidget, QWidget

from .. import ops
from ..util import clean, fmt_kb, fmt_span, host_filename, short_path, stamp
from . import icons
from .overlay import Sheet, scroll
from .status import progress_text
from .theme import ALIGN_L, T, restyle
from .widgets import AA, KV, Button, Callout, Check, Divider, IconLabel, Panel, ProgressBar, \
    Segmented, Toggle, badge_color, caption, focus_ring, hbox, holder, paint_card, paint_pill, text, vbox

IMAGES = "Memory card images (*.ps2 *.mc2 *.vmc *.bin *.mcd *.mcr *.gme *.mem *.vgs *.psm);;All files (*)"


def pick_open(parent, title, folder, filt=IMAGES, many=False):
    f = QFileDialog.getOpenFileNames if many else QFileDialog.getOpenFileName
    return f(parent, title, folder, filt)[0]


def pick_save(parent, title, path, filt=IMAGES):
    # We never overwrite: the path field refuses existing files.
    return QFileDialog.getSaveFileName(parent, title, path, filt, "",
                                       QFileDialog.Option.DontConfirmOverwrite)[0]


def hash_text(v):
    v = clean(v, 64)
    return "\n".join(v[i:i + 32] for i in range(0, len(v), 32))


class Choice(QAbstractButton):
    """A selectable row: illustration, title, description."""

    def __init__(self, title, desc, icon=None, dev=None, reason=""):
        super().__init__()
        self.t, self.d, self.icon_name, self.dev, self.reason = title, desc, icon, dev, reason
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setEnabled(not reason)
        self.setFixedHeight(70)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)

    def sizeHint(self):
        return QSize(400, 70)

    def enterEvent(self, e):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        on, hot, en = self.isChecked(), self.underMouse(), self.isEnabled()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(T.c(T.accent, 210) if on else QColor("#35507e" if hot and en else T.line2 if en else T.line),
                      1.4 if on else 1))
        p.setBrush(T.c(T.accent, 34) if on else QColor(T.bg3 if hot and en else T.bg2))
        p.drawRoundedRect(r, 10, 10)
        tint = T.accent if en else T.text3
        if self.dev is not None:
            paint_card(p, QRectF(18, 11, 35, 47), tint, dim=not en, image=not self.dev.is_hw)
        elif self.icon_name:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.c(tint, 30))
            p.drawRoundedRect(QRectF(15, 14, 42, 42), 10, 10)
            icons.paint(p, self.icon_name, QRectF(25, 24, 22, 22), T.cyan if en else T.text3)
        w = r.width() - 70 - 130
        f = T.font(13, 600)
        p.setFont(f)
        p.setPen(QColor(T.text if en else T.text3))
        p.drawText(QRectF(72, 14, w, 20), ALIGN_L,
                   QFontMetrics(f).elidedText(self.t, Qt.TextElideMode.ElideMiddle, int(w)))
        mono = self.dev is not None and not self.reason
        f = T.font(12, mono=mono)
        p.setFont(f)
        p.setPen(QColor(T.text2 if en else T.text3))
        desc = self.reason or self.d
        w2 = r.width() - 70 - (50 if self.dev is None else 130)
        p.drawText(QRectF(72, 36, w2, 20), ALIGN_L,
                   QFontMetrics(f).elidedText(desc, Qt.TextElideMode.ElideMiddle, int(w2)))
        if self.dev is not None:
            k, label = self.dev.badge
            paint_pill(p, r.right() - 46, 24, 21, label, badge_color(k), dot=True, right=True)
        c = QPointF(r.right() - 24, r.center().y())
        p.setBrush(QColor(T.bg0))
        p.setPen(QPen(QColor(T.accent if on else "#3d5686" if en else T.line2), 1.4))
        p.drawEllipse(c, 8, 8)
        if on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T.cyan))
            p.drawEllipse(c, 4, 4)
        if self.hasFocus():
            focus_ring(p, r, 10)


class PathField(QWidget):
    """A path that must not exist yet (kind=new) or must exist (kind=open|dir)."""

    changed = Signal()

    def __init__(self, env, path="", kind="new", filt=IMAGES, optional=False):
        super().__init__()
        self.env, self.kind, self.filt, self.optional = env, kind, filt, optional
        self.edit = QLineEdit(path)
        self.edit.setFont(T.font(12, mono=True))
        b = Button("Browse", "folder")
        b.clicked.connect(self._browse)
        self.msg = text("", 12, role="faint", wrap=True)
        row = hbox(self.edit, b, spacing=8)
        self.setLayout(vbox(row, self.msg, spacing=5))
        self.edit.textChanged.connect(self._check)
        self._check()

    @property
    def path(self):
        return os.path.abspath(os.path.expanduser(self.edit.text().strip())) \
            if self.edit.text().strip() else ""

    def set(self, p):
        self.edit.setText(p)

    def problem(self):
        p = self.path
        if not p:
            return "" if self.optional else "Choose a file."
        if "\0" in p:
            return "Not a usable path."
        if self.kind == "new":
            if self.env.exists(p):
                return "This file already exists. Nothing is ever overwritten; choose another name."
            d = os.path.dirname(p)
            while d and not os.path.isdir(d):
                d = os.path.dirname(d) if os.path.dirname(d) != d else ""
            if not self.env.demo and not os.access(d, os.W_OK):
                return "This folder is not writable."
        elif self.kind == "open" and not self.env.exists(p):
            return "This file does not exist."
        return ""

    def ok(self):
        return not self.problem()

    def _check(self, *_):
        p = self.problem()
        self.msg.setText(p or (short_path(os.path.dirname(self.path)) if self.kind == "new" and self.path else ""))
        self.msg.setStyleSheet(f"color: {T.warn if p else T.text3};")
        self.msg.setVisible(bool(self.msg.text()))
        self.edit.setProperty("bad", bool(p) and bool(self.path))
        restyle(self.edit)
        self.changed.emit()

    def _browse(self):
        if self.kind == "new":
            p = pick_save(self, "Save as", self.path, self.filt)
        elif self.kind == "dir":
            p = QFileDialog.getExistingDirectory(self, "Choose a folder", self.path or os.path.expanduser("~"))
        else:
            p = pick_open(self, "Open", os.path.dirname(self.path) or os.path.expanduser("~"), self.filt)
        if p:
            self.edit.setText(p)


def ensure_dir(env, path):
    if not env.demo:
        os.makedirs(os.path.dirname(path), exist_ok=True)


class Page(QWidget):
    changed = Signal()
    step = ""

    def __init__(self, title, sub=""):
        super().__init__()
        self.lay = vbox(text(title, 18, 600), spacing=12, margins=(0, 0, 0, 0))
        if sub:
            self.lay.itemAt(0).widget().setContentsMargins(0, 0, 0, 0)
            s = text(sub, 13, role="muted", wrap=True)
            self.lay.addWidget(s)
            self.sub = s
        self.setLayout(self.lay)

    def ok(self):
        return True

    def enter(self):
        pass


class DevicePage(Page):
    """Choose a card or image."""

    def __init__(self, wiz, title, sub, reason_fn, initial=None, can_open=True):
        super().__init__(title, sub)
        self.wiz, self.reason_fn = wiz, reason_fn
        self.dev = initial
        self.rows = []
        self.box = vbox(spacing=8)
        self.box.addStretch(1)
        inner = holder(self.box)
        self.lay.addWidget(scroll(inner), 1)
        if can_open:
            b = Button("Open another image", "folder", "ghost")
            b.clicked.connect(self._open)
            self.lay.addLayout(hbox(b, None))

    def enter(self):
        for r in self.rows:
            self.box.removeWidget(r)
            r.hide()
            r.deleteLater()
        self.rows = []
        if self.dev and (self.dev not in self.wiz.studio.devices or self.reason_fn(self.dev)):
            self.dev = None
        for d in self.wiz.studio.devices:
            reason = self.reason_fn(d)
            desc = (d.card_id or "no card ID") if d.is_hw else short_path(os.path.dirname(d.key))
            if d.total_kb:
                desc += f"   {fmt_kb(d.free_kb)} free of {fmt_kb(d.total_kb)}"
            c = Choice(d.name, desc, dev=d, reason=reason)
            c.setChecked(d is self.dev)
            c.clicked.connect(lambda _=False, d=d: self._pick(d))
            self.rows.append(c)
            self.box.insertWidget(self.box.count() - 1, c)
        self.changed.emit()

    def _pick(self, d):
        self.dev = d
        self.changed.emit()

    def _open(self):
        p = pick_open(self, "Open image", self.wiz.studio.settings.path_of("backup_dir"))
        if p:
            self.dev = self.wiz.studio.open_image(p)
            self.enter()

    def ok(self):
        return self.dev is not None and not self.reason_fn(self.dev)


class FlowArt(QWidget):
    """Source card, stream of light, destination card, big percentage."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(150)
        self.op = None
        self.left = self.right = None       # (label, is_image)
        self._t = QTimer(self, interval=40)
        self._t.timeout.connect(self.update)

    def showEvent(self, e):
        if not T.reduce_motion:
            self._t.start()

    def hideEvent(self, e):
        self._t.stop()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        w, h = self.width(), self.height()
        y = 18
        a = QRectF(w * .12, y, 66, 88)
        b = QRectF(w * .88 - 66, y, 66, 88)
        op = self.op
        crit = bool(op and op.critical)
        col = T.warn if crit else T.accent
        for r, side in ((a, self.left), (b, self.right)):
            if side:
                paint_card(p, r, col if r is b and crit else T.accent, image=side[1])
                f = T.font(12)
                p.setFont(f)
                p.setPen(QColor(T.text2))
                p.drawText(QRectF(r.center().x() - 110, r.bottom() + 10, 220, 18),
                           Qt.AlignmentFlag.AlignCenter,
                           QFontMetrics(f).elidedText(side[0], Qt.TextElideMode.ElideMiddle, 210))
        x0, x1, cy = a.right() + 26, b.x() - 26, a.center().y()
        t = time.monotonic() if not T.reduce_motion else 0
        n = 18
        for i in range(n):
            k = ((i / n) + t * .22) % 1
            c = QColor(T.cyan if not crit else T.warn)
            c.setAlphaF(.12 + .6 * (1 - abs(2 * k - 1)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            s = 2 + 1.6 * (1 - abs(2 * k - 1))
            p.drawEllipse(QPointF(x0 + (x1 - x0) * k, cy + 32), s, s)
        p.setFont(T.font(44, 600))
        p.setPen(QColor(T.text))
        pr = op.progress if op else None
        big = f"{int(pr.fraction * 100)}%" if pr and pr.total else "· · ·"
        p.drawText(QRectF(x0, cy - 46, x1 - x0, 64), Qt.AlignmentFlag.AlignCenter, big)


class ProgressPage(Page):
    step = "Progress"

    def __init__(self, wiz):
        super().__init__("Working", "")
        self.wiz = wiz
        self.head = self.lay.itemAt(0).widget()
        self.art = FlowArt()
        self.bar = ProgressBar(10)
        self.phase = text("", 13, 500, wrap=True)
        self.times = text("", 12, role="faint", mono=True)
        self.lock = Callout("warn", "The card is being written. This part cannot be interrupted: do not "
                            "unplug the card or the adaptor.")
        self.calm = Callout("info", "Nothing is being written at the moment. You can cancel safely.")
        self.hint = text("", 12, role="faint", wrap=True)
        for w in (self.art, self.bar):
            self.lay.addWidget(w)
        self.lay.addLayout(hbox(self.phase, None, self.times))
        self.lay.addSpacing(6)
        self.lay.addWidget(self.lock)
        self.lay.addWidget(self.calm)
        self.lay.addStretch(1)

    def refresh(self, op):
        self.art.op = op
        self.head.setText(op.step or op.title)
        p = op.progress
        self.bar.color = T.warn if op.critical else None
        self.bar.set(p.fraction if p and p.total else None)
        self.phase.setText((p.phase if p and p.phase else progress_text(op)) or " ")
        eta = op.eta
        self.times.setText(f"{fmt_span(op.elapsed)} elapsed" +
                           (f"   about {fmt_span(eta)} left" if eta and eta >= 1 else ""))
        self.lock.setVisible(op.critical)
        self.calm.setVisible(not op.critical and op.cancellable)


class ResultPage(Page):
    step = "Result"

    def __init__(self, wiz):
        super().__init__(" ", "")
        self.wiz = wiz
        self.lay.takeAt(0).widget().hide()
        self.icon = IconLabel("ok", 60, T.ok)
        self.head = text("", 22, 600, wrap=True)
        self.msg = text("", 13, role="muted", wrap=True)
        for w in (self.head, self.msg):
            w.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.pan = Panel(margins=(16, 12, 16, 12), radius=10)
        self.kv = KV(label_w=128)
        self.pan.lay.addWidget(self.kv)
        self.extra = vbox(spacing=8)
        self.lay.addStretch(1)
        self.lay.addLayout(hbox(None, self.icon, None))
        self.lay.addWidget(self.head)
        self.lay.addWidget(self.msg)
        self.lay.addSpacing(6)
        self.lay.addWidget(self.pan)
        self.lay.addLayout(self.extra)
        self.lay.addStretch(2)

    def show(self, *a):
        super().show(*a)

    def result(self, outcome, head, msg, rows=(), notes=()):
        ok = outcome.ok
        can = outcome.code == "cancelled"
        self.icon.set("ok" if ok else "stop" if can else "error", T.ok if ok else T.text2 if can else T.err)
        self.head.setText(head)
        self.msg.setText(msg)
        self.kv.set(rows)
        self.pan.setVisible(bool(rows))
        while self.extra.count():
            w = self.extra.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for n in notes:
            self.extra.addWidget(Callout(*n))


class Rail(QWidget):
    def __init__(self, steps):
        super().__init__()
        self.steps, self.i, self.failed = steps, 0, False
        self.setFixedWidth(176)

    def set(self, i, failed=False):
        self.i, self.failed = i, failed
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        for k, s in enumerate(self.steps):
            y = 24 + k * 54
            c = QPointF(16, y)
            if k < len(self.steps) - 1:
                p.setPen(QPen(T.c(T.accent, 150) if k < self.i else QColor(T.line2), 1.6))
                p.drawLine(QPointF(16, y + 15), QPointF(16, y + 39))
            last = k == len(self.steps) - 1
            if k < self.i or (last and k == self.i):
                col = T.err if last and self.failed else T.ok if last else T.accent
                p.setPen(QPen(QColor(col), 1.4))
                p.setBrush(T.c(col, 60))
                p.drawEllipse(c, 12, 12)
                icons.paint(p, "close" if last and self.failed else "check", QRectF(9, y - 7, 14, 14), T.text, 2.6)
            else:
                cur = k == self.i
                if cur:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(T.c(T.accent, 40))
                    p.drawEllipse(c, 17, 17)
                p.setPen(QPen(QColor(T.accent if cur else T.line2), 1.5))
                p.setBrush(QColor(T.accent) if cur else QColor(T.bg0))
                p.drawEllipse(c, 12, 12)
                p.setFont(T.font(12, 700))
                p.setPen(QColor("#04101e" if cur else T.text3))
                p.drawText(QRectF(4, y - 12, 24, 24), Qt.AlignmentFlag.AlignCenter, str(k + 1))
            p.setFont(T.font(13, 600 if k == self.i else 500))
            p.setPen(QColor(T.text if k == self.i else T.text2 if k < self.i else T.text3))
            p.drawText(QRectF(40, y - 12, 136, 24), ALIGN_L, s)


class Wizard(Sheet):
    """Configuration pages, then the operation, then its result. The operation is
    created once; a second click on the start button can do nothing."""

    start_label = "Start"

    def __init__(self, main, title, sub, icon):
        super().__init__(title, sub, icon, None, 860, 590)
        self.main, self.studio = main, main.studio
        self.env = self.studio.env
        self.op = None
        self.keep = True
        self.pages = []
        self.stack = QStackedWidget()
        self.progress, self.result_page = ProgressPage(self), ResultPage(self)

    def build(self, pages):
        self.pages = pages + [self.progress, self.result_page]
        for p in self.pages:
            self.stack.addWidget(p)
            p.changed.connect(self._update)
        self.rail = Rail([p.step for p in self.pages])
        row = hbox(self.rail, Divider(True), self.stack, spacing=22)
        row.setStretch(2, 1)
        self.body.addLayout(row, 1)
        self.b_back = self.add_button(Button("Back", "left", "ghost"), self.back)
        self.b_bg = self.add_button(Button("Continue in background", None, "ghost"), self.background)
        self.foot.addStretch(1)
        self.b_cancel = self.add_button(Button("Cancel", None, "secondary"), self._cancel)
        self.b_next = self.add_button(Button("Next", None, "primary"), self.next)
        self.b_next.setMinimumWidth(110)
        self.goto(0)

    @property
    def index(self):
        return self.stack.currentIndex()

    @property
    def n_config(self):
        return len(self.pages) - 2

    def goto(self, i):
        self.stack.setCurrentIndex(i)
        self.pages[i].enter()
        self.rail.set(i)
        self._update()

    def _update(self, *_):
        i = self.index
        conf = i < self.n_config
        prog = i == self.n_config
        self.b_back.setVisible(conf and i > 0)
        self.b_bg.setVisible(prog and self.can_background())
        self.b_next.setVisible(not prog)
        self.b_cancel.setVisible(not (i == self.n_config + 1))
        if conf:
            last = i == self.n_config - 1
            self.b_next.setText(self.start_label if last else "Next")
            self.b_next.kind = "danger" if last and self.destructive() else "primary"
            self.b_next.setEnabled(self.pages[i].ok() and not (last and (self.studio.busy or self.op)))
        elif not prog:
            self.b_next.setText("Close")
            self.b_next.kind = "secondary"
            self.b_next.setEnabled(True)
        else:
            self.b_cancel.setEnabled(bool(self.op and self.op.cancellable))
        self.b_cancel.setText("Cancel operation" if prog else "Cancel")
        self.x.setEnabled(not prog or self.can_background())
        self.b_next.update()
        self.b_next.updateGeometry()

    def destructive(self):
        return False

    def can_background(self):
        return True

    def back(self):
        if 0 < self.index < self.n_config:
            self.goto(self.index - 1)

    def next(self):
        i = self.index
        if i > self.n_config:
            return self.close_now()
        if i >= self.n_config or not self.pages[i].ok():
            return
        if i < self.n_config - 1:
            return self.goto(i + 1)
        self.begin()

    def begin(self):
        if self.op is not None or self.studio.busy:
            return
        try:
            op = self.make_op()
        except (OSError, ValueError) as e:
            return self.main.toasts.add("error", "Cannot start", str(e))
        if op is None:
            return
        self.op = op
        op.changed.connect(self._op_changed)
        op.finished.connect(self._op_finished)
        op.prompted.connect(self.prompted)
        if not self.studio.run(op):
            self.op = None
            return self._update()
        self.goto(self.n_config)
        self._op_changed()

    def _op_changed(self):
        if self.index == self.n_config:
            self.progress.refresh(self.op)
            self._update()

    def _op_finished(self, outcome):
        self.show_result(outcome)
        self.goto(self.n_config + 1)
        self.rail.set(self.n_config + 1, failed=not outcome.ok)
        if not self.is_open:
            # It ran in the background: say how it ended.
            self.main.toasts.add("ok" if outcome.ok else "error", self.op.title,
                                 "Completed." if outcome.ok else outcome.text)
            self.deleteLater()

    def prompted(self, prompt):
        pass

    def _cancel(self):
        if self.index == self.n_config:
            if self.op:
                self.op.cancel()
            self._update()
        else:
            self.dismiss()

    def background(self):
        self.close_now()

    def can_close(self):
        # Closing the sheet never stops the operation; it goes on in the status bar.
        if self.op is not None and self.op.running and not self.can_background():
            return False
        return True

    def close_now(self):
        self.keep = self.op is not None and self.op.outcome is None
        super().close_now()

    def make_op(self):
        raise NotImplementedError

    def show_result(self, outcome):
        raise NotImplementedError


def readable_reason(d):
    if d.is_hw and not d.usable:
        return d.badge[1]
    if d.mount:
        return "Mounted. Unmount it first."
    if d.busy:
        return "Busy"
    if d.content == "error":
        return d.error.text if d.error else "Not readable"
    if d.content != "ready":
        return "Still reading"
    return ""


def is_damaged(d):
    """The card answers and was identified, but its file system cannot be opened."""
    return bool(d.content == "error" and d.error and d.error.code in ("badfs", "ecc") and d.info
                and (d.info.clusters or d.info.fault))


def needs_rebuild(d):
    return not d.ps1 and is_damaged(d) and (d.error.code == "ecc" or bool(d.info.fault))


def raw_reason(d):
    """Like readable_reason, for what also works on a damaged card: backup and check."""
    if is_damaged(d) and d.usable and not d.mount and not d.busy:
        return ""
    return readable_reason(d)


def writable_reason(d):
    r = readable_reason(d)
    damaged = is_damaged(d)
    if r and not (damaged and d.usable and not d.mount and not d.busy):
        return r
    if d.info and d.info.readonly:
        return d.info.why_readonly
    if d.is_hw and not d.card_id:
        return "The card has no readable ID, so writing to it cannot be made safe."
    return ""


class BackupTarget(Page):
    step = "Destination"

    def __init__(self, wiz, source):
        super().__init__("Where should the copy go?", "A new file is created. Existing files are never replaced.")
        self.wiz, self.source = wiz, source
        s = wiz.studio.settings
        self.field = PathField(wiz.env)
        self.fmt = Segmented([("ps2", "With ECC (.ps2)", None), ("raw", "Without ECC (raw)", None)],
                             s.backup_format, 36)
        self.fmt.changed.connect(self._fmt)
        self.about = text("", 12, role="faint", wrap=True)
        self.lay.addWidget(self.field)
        self.lay.addSpacing(4)
        self.fmt_lab = caption("Image format")
        self.lay.addWidget(self.fmt_lab)
        self.lay.addLayout(hbox(self.fmt, None))
        self.lay.addWidget(self.about)
        self.lay.addStretch(1)
        self.field.changed.connect(self.changed)
        self._for = None

    def enter(self):
        d = self.source()
        if d is not self._for:
            self._for = d
            base = f"card-{d.card_id[:6] if d.card_id else 'ps2'}" if d.is_hw else \
                host_filename(os.path.splitext(os.path.basename(d.key))[0]) + "-copy"
            folder = self.wiz.studio.settings.path_of("backup_dir")
            self.field.set(os.path.join(folder, f"{base}-{stamp()}{self._ext()}"))
        self.fmt.setVisible(not d.ps1)
        self.fmt_lab.setVisible(not d.ps1)
        self._fmt(self.fmt.value)
        if d.ps1:
            self.about.setText("The whole 128 KB, as used by PS1 emulators.")

    def _ext(self):
        d = self.source()
        if d is not None and d.ps1:
            return ".mcr"
        return ".ps2" if self.fmt.value == "ps2" else ".vmc"

    def _fmt(self, v):
        root, ext = os.path.splitext(self.field.edit.text())
        if ext in (".ps2", ".vmc", ".mc2", ".bin"):
            self.field.set(root + self._ext())
        self.about.setText("Every page with its error-correction bytes, exactly as on the card. "
                           "Used by PCSX2 and by most tools." if v == "ps2" else
                           "Data only, 3% smaller. Used by some emulators and launchers.")

    def ok(self):
        return self.field.ok()


class BackupVerify(Page):
    step = "Verify"

    def __init__(self, wiz, source, target):
        super().__init__("Check and start", "")
        self.wiz, self.source, self.target = wiz, source, target
        self.pan = Panel(margins=(16, 14, 16, 14), radius=10)
        self.kv = KV(label_w=110)
        self.pan.lay.addWidget(self.kv)
        self.verify = Toggle("Read the card a second time and compare", wiz.studio.settings.verify)
        self.off = Callout("warn", "Without this second pass a read error could go unnoticed.")
        self.off.setVisible(not self.verify.isChecked())
        self.verify.toggled.connect(lambda on: self.off.setVisible(not on))
        self.fmcb = Callout("fmcb", "The backup will contain FreeMcBoot's files, but they only boot from "
                            "the card they were signed for.", "FreeMcBoot card")
        self.lay.addWidget(self.pan)
        self.lay.addWidget(self.verify)
        self.lay.addWidget(self.off)
        self.lay.addWidget(self.fmcb)
        self.lay.addStretch(1)

    def enter(self):
        d = self.source()
        self.kv.set([("Source", d.name + (f"  {d.card_id}" if d.card_id else "")),
                     ("Size", d.info.size_text if d.info else "–"),
                     ("Saves", str(len(d.saves))),
                     ("File", short_path(self.target.field.path)),
                     ("Writes to card", "nothing")])
        self.fmcb.setVisible(d.fmcb)


class BackupWizard(Wizard):
    start_label = "Back up"

    def __init__(self, main, dev=None, title="Back up a card", icon="backup"):
        super().__init__(main, title, "Copies a whole card or image to a new file. The source is only read.", icon)
        self.src = DevicePage(self, "What should be backed up?", "", raw_reason, dev)
        self.src.step = "Source"
        self.dst = BackupTarget(self, lambda: self.src.dev)
        self.chk = BackupVerify(self, lambda: self.src.dev, self.dst)
        self.build([self.src, self.dst, self.chk])

    def make_op(self):
        d, out = self.src.dev, self.dst.field.path
        if not self.src.ok() or not self.dst.field.ok():
            return None
        ensure_dir(self.env, out)
        self.progress.art.left = (d.name, not d.is_hw)
        self.progress.art.right = (os.path.basename(out), True)
        return ops.make_backup(self.studio, d.guard(), out, self.dst.fmt.value, self.chk.verify.isChecked())

    def show_result(self, o):
        out = self.dst.field.path
        if o.ok:
            verified = o.data.get("verified") is True
            by_card = o.data.get("verified_by") == "card"
            self.result_page.result(o, "Backup complete",
                                    ("The card was read a second time and matches the file." if by_card else
                                     "The file was read back from the disk and matches what was read from the card.")
                                    if verified else "The copy was written. It was not compared with the card.",
                                    [("File", short_path(out)),
                                     ("Compared", ("card read twice" if by_card else "file against the card's reading")
                                      if verified else "no"),
                                     *([("SHA-256", hash_text(o.data["sha256"]))] if o.data.get("sha256") else []),
                                     ("Duration", fmt_span(self.op.elapsed))])
            if self.main.studio.settings:
                QTimer.singleShot(0, lambda: self.studio.open_image(out))
        else:
            self.result_page.result(o, "Backup cancelled" if o.code == "cancelled" else "Backup failed",
                                    o.text, (), [("info", "The card was only read. An incomplete file is "
                                                  "removed by the tool.")])


class RestoreTarget(DevicePage):
    step = "Destination"


class RestoreConfirm(Page):
    """Typed confirmation naming the device, and the mandatory safety backup."""

    step = "Verify"

    def __init__(self, wiz):
        super().__init__("This replaces everything on the destination", "")
        self.wiz = wiz
        self.guard = self.img_guard = None
        self.pan = Panel(margins=(16, 12, 16, 12), radius=10)
        self.kv = KV(label_w=110, gap=5)
        self.pan.lay.addWidget(self.kv)
        self.pre_lab = caption("Safety backup of the destination, made first")
        self.pre = PathField(wiz.env)
        self.bad = Callout("error", "")
        self.fmcb = Callout("fmcb", "Restoring replaces its signed FreeMcBoot files. The card will very "
                            "likely no longer boot.", "The destination is a FreeMcBoot card")
        self.ack = Check("I understand that this card may stop booting FreeMcBoot.")
        self.whole_note = Callout("warn", "The whole card is replaced, its layout included. Do not interrupt it: if that "
                                  "happens, write it again from the image or from the safety backup.", "Whole card")
        self.lab = text("", 13, 500)
        self.edit = QLineEdit()
        self.edit.setFont(T.font(14, mono=True))
        for w in (self.pan, self.pre_lab, self.pre, self.bad, self.whole_note, self.fmcb, self.ack, self.lab, self.edit):
            self.lay.addWidget(w)
        self.lay.addStretch(1)
        self.lay.setSpacing(9)
        self.edit.textChanged.connect(self.changed)
        self.ack.toggled.connect(self.changed)
        self.pre.changed.connect(self.changed)

    @property
    def phrase(self):
        d = self.wiz.dst.dev
        return f"RESTORE {d.card_id[-6:]}" if d.is_hw and d.card_id else "RESTORE"

    def enter(self):
        s, d = self.wiz.src.dev, self.wiz.dst.dev
        # Everything confirmed here is bound to this exact snapshot.
        self.guard, self.img_guard = d.guard(), s.guard()
        self.edit.clear()
        self.ack.setChecked(False)
        folder = self.wiz.studio.settings.path_of("backup_dir")
        base = f"before-restore-{d.card_id[:6]}" if d.card_id else "before-restore-" + \
            host_filename(os.path.splitext(os.path.basename(d.key))[0])
        self.pre.set(os.path.join(folder, f"{base}-{stamp()}.ps2"))
        self.kv.set([("Image", short_path(s.key)),
                     ("Destination", d.name + (f"  card ID {d.card_id}" if d.is_hw else "")),
                     ("Will be lost", f"{len(d.saves)} saves, {fmt_kb(d.used_kb)}", T.err if d.saves else None)])
        p = self.problem()
        self.bad.set(p)
        self.bad.setVisible(bool(p))
        self.fmcb.setVisible(d.fmcb and not p)
        self.ack.setVisible(d.fmcb and not p)
        self.whole_note.setVisible(self.wiz.whole and not p)
        for w in (self.pre, self.pre_lab, self.lab, self.edit):
            w.setVisible(not p)
        self.lab.setText(f"Type  {self.phrase}  to confirm")
        self.edit.setPlaceholderText(self.phrase)
        self.changed.emit()

    def problem(self):
        s, d = self.wiz.src.dev, self.wiz.dst.dev
        if s.info is None or d.info is None:
            return "One side has not been read yet."
        if self.wiz.whole:
            if s.info.total_bytes != d.info.total_bytes:
                return f"The image ({s.info.size_text}) and the destination ({d.info.size_text}) differ in size."
        elif s.info.geometry != d.info.geometry:
            return (f"The image ({s.info.size_text}) and the destination ({d.info.size_text}) have a "
                    "different size or layout, so a block-for-block restore is not possible. "
                    "Copy the saves instead.")
        if s.info.bad_blocks or d.info.bad_blocks:
            return "One side lists bad blocks, so a block-for-block restore would not be safe."
        return ""

    def ok(self):
        d = self.wiz.dst.dev
        typed = self.edit.text().strip() == self.phrase
        self.edit.setProperty("good", typed)
        restyle(self.edit)
        return (not self.problem() and typed and self.pre.ok() and
                (not d.fmcb or self.ack.isChecked()) and
                self.guard is not None and d.generation == self.guard.generation)


class RestoreWizard(Wizard):
    start_label = "Restore"
    whole = False           # replace the whole card, layout included (set for complete card images)

    def __init__(self, main, image=None, dest=None):
        super().__init__(main, "Restore an image", "Writes a whole image back to a card or another image.",
                         "restore")

        def src_reason(d):
            return "Only images can be restored." if d.is_hw else readable_reason(d)

        def dst_reason(d):
            from ..fmcb import is_pro2_image
            src = getattr(self.src, "dev", None) if hasattr(self, "src") else None
            if src is not None and d.is_hw and d.info and d.info.maker == "sony" and is_pro2_image(src.key):
                return ("This FreeMcBoot image only boots on a MemCard PRO2. On a Sony card use the install that lets "
                        "the card sign its own files.")
            return "This is the source." if d is self.src.dev else writable_reason(d)
        self.src = DevicePage(self, "Which image should be restored?", "", src_reason,
                              image if image and not image.is_hw else None)
        self.src.step = "Source"
        self.dst = RestoreTarget(self, "Where should it be written?",
                                 "Its current content is backed up first, then replaced.", dst_reason, dest)
        self.chk = RestoreConfirm(self)
        self.build([self.src, self.dst, self.chk])

    def destructive(self):
        return True

    def make_op(self):
        if not self.chk.ok():
            return None
        d, pre = self.dst.dev, self.chk.pre.path
        ensure_dir(self.env, pre)
        self.progress.art.left = (self.src.dev.name, True)
        self.progress.art.right = (d.name, not d.is_hw)
        return ops.make_restore(self.studio, self.chk.img_guard, self.chk.guard, pre, self.whole)

    def show_result(self, o):
        pre = self.chk.pre.path
        have_pre = self.env.exists(pre)
        rows = [("Safety backup", short_path(pre))] if have_pre else []
        if o.ok:
            n = o.data.get("blocks_written")
            self.result_page.result(o, "Restore complete", "The destination was written and verified." if
                                    o.data.get("verified") is not False else
                                    "The destination was written. Writes were not read back (Settings).",
                                    rows + ([("Blocks written", str(n))] if isinstance(n, int) else []) +
                                    [("Duration", fmt_span(self.op.elapsed))])
        else:
            early = o.code in ("stale", "mismatch", "confirm", "cancelled", "exists", "no_card", "not_ready", "auth",
                               "usage", "unsupported", "refused", "notstarted")
            self.result_page.result(
                o, "Restore cancelled" if o.code == "cancelled" else "Restore failed", o.text, rows,
                [] if early else [("warn", "The destination may be incomplete. Do not use it in a console "
                                   "before it has been checked or restored again" +
                                   (" from the safety backup." if have_pre else "."), None)])


class ClonePick(Page):
    step = "Mode"

    def __init__(self, wiz):
        super().__init__("What do you want to clone?", "")
        self.wiz, self.mode = wiz, None
        for m, t, d, i in (("cards", "Card to card", "One adaptor: read the source, swap cards, write the target", "clone"),
                           ("tofile", "Card to file", "Make an image of a card", "backup"),
                           ("tocard", "File to card", "Write an image to a card", "restore")):
            c = Choice(t, d, icon=i)
            c.clicked.connect(lambda _=False, m=m: self._pick(m))
            self.lay.addWidget(c)
        self.lay.addStretch(1)

    def _pick(self, m):
        self.mode = m
        self.changed.emit()

    def ok(self):
        return self.mode is not None


class CloneSource(Page):
    step = "Source"

    def __init__(self, wiz):
        super().__init__("Source card", "The card that is in the adaptor now. It is only read.")
        self.wiz = wiz
        self.pan = Panel(margins=(16, 12, 16, 12), radius=10)
        self.kv = KV(label_w=110)
        self.pan.lay.addWidget(self.kv)
        self.bad = Callout("error", "")
        self.fmcb = Callout("fmcb", "FreeMcBoot's boot files are signed for the source card. They are copied "
                            "but will not boot from the target.", "FreeMcBoot card")
        for w in (self.pan, self.bad, self.fmcb):
            self.lay.addWidget(w)
        self.lay.addStretch(1)
        self.guard = None

    def problem(self):
        d = self.wiz.hw
        r = readable_reason(d)
        if r:
            return f"The card cannot be used: {r}"
        if not d.card_id:
            return "This card has no readable ID, so swapping cards could not be checked safely."
        if d.info.bad_blocks:
            return "The card lists bad blocks, so a block-for-block clone would not be safe."
        return ""

    def enter(self):
        d = self.wiz.hw
        p = self.problem()
        self.guard = d.guard()
        self.kv.set([("Card ID", d.card_id or "–"), ("Size", d.info.size_text if d.info else "–"),
                     ("Saves", f"{len(d.saves)}, {fmt_kb(d.used_kb)}")])
        self.bad.set(p)
        self.bad.setVisible(bool(p))
        self.fmcb.setVisible(d.fmcb and not p)
        self.changed.emit()

    def ok(self):
        return not self.problem() and self.guard is not None and \
            self.guard.generation == self.wiz.hw.generation


class CloneNote(Page):
    step = "Verify"

    def __init__(self, wiz):
        super().__init__("How this works", "")
        for i, (t, d) in enumerate((("Read", "The source card is copied to a temporary image and verified."),
                                    ("Swap", "You are asked to insert the target card. It must be a different "
                                     "card of the same size."),
                                    ("Confirm", "You see the target's card ID and type it to confirm."),
                                    ("Write", "The target is backed up, written and verified."))):
            lab = vbox(text(t, 13, 600), text(d, 13, role="muted", wrap=True), spacing=2)
            n = text(str(i + 1), 18, 600, color=T.cyan)
            n.setFixedWidth(30)
            row = hbox(n, lab, spacing=8)
            row.setStretch(1, 1)
            self.lay.addLayout(row)
        self.lay.addWidget(Callout("warn", "Everything on the target card will be replaced."))
        self.lay.addStretch(1)


class SwapPage(Page):
    step = "Swap"

    def __init__(self, wiz):
        super().__init__("Insert the target card", "Take the source card out of the adaptor and insert the card "
                         "that should become the copy.")
        self.wiz = wiz
        self.state = Callout("info", "")
        self.err = Callout("error", "")
        self.art = FlowArt()
        self.art.left, self.art.right = ("Source", False), ("Target", False)
        for w in (self.art, self.state, self.err):
            self.lay.addWidget(w)
        self.b = Button("The target card is inserted", "check", "primary")
        self.lay.addLayout(hbox(self.b, None))
        self.lay.addStretch(1)


class TargetPage(Page):
    """Typed confirmation of the *target* card, shown only after it was identified."""

    step = "Confirm"

    def __init__(self, wiz):
        super().__init__("Everything on this card will be replaced", "")
        self.pan = Panel(margins=(16, 12, 16, 12), radius=10)
        self.kv = KV(label_w=110)
        self.pan.lay.addWidget(self.kv)
        self.fmcb = Callout("fmcb", "Its own FreeMcBoot installation will be destroyed, and the copied one will "
                            "not boot from it.", "The target is a FreeMcBoot card")
        self.ack = Check("I understand that this card will stop booting FreeMcBoot.")
        self.lab = text("", 13, 500)
        self.edit = QLineEdit()
        self.edit.setFont(T.font(14, mono=True))
        self.b_again = Button("Use another card", "swap", "secondary")
        self.b_go = Button("Write the target card", None, "danger")
        for w in (self.pan, self.fmcb, self.ack, self.lab, self.edit):
            self.lay.addWidget(w)
        self.lay.addLayout(hbox(self.b_again, None, self.b_go))
        self.lay.addStretch(1)
        self.target = None
        self.edit.textChanged.connect(self._check)
        self.ack.toggled.connect(self._check)

    def fill(self, target, source_id):
        self.target = target
        self.edit.clear()
        self.ack.setChecked(False)
        self.kv.set([("Target card ID", target.card_id), ("Source card ID", source_id),
                     ("Size", target.size_text),
                     ("Will be lost", f"{fmt_kb(target.used_kb)} of data", T.err)])
        self.fmcb.setVisible(target.fmcb)
        self.ack.setVisible(target.fmcb)
        self.lab.setText(f"Type  {self.phrase}  to confirm")
        self.edit.setPlaceholderText(self.phrase)
        self.edit.setFocus()
        self._check()

    @property
    def phrase(self):
        return f"CLONE {self.target.card_id[-6:]}"

    def ready(self):
        return (self.target is not None and self.edit.text().strip() == self.phrase
                and (not self.target.fmcb or self.ack.isChecked()))

    def _check(self, *_):
        self.b_go.setEnabled(self.ready())
        self.edit.setProperty("good", bool(self.target) and self.edit.text().strip() == self.phrase)
        restyle(self.edit)


class CloneWizard(Wizard):
    start_label = "Start reading"

    def __init__(self, main):
        self.hw = main.studio.adaptor_dev(main.dev)        # the one adaptor the cards are swapped in
        super().__init__(main, "Clone a card", "Make an exact copy of a memory card.", "clone")
        self.pick = ClonePick(self)
        self.src, self.note = CloneSource(self), CloneNote(self)
        self.build([self.pick, self.src, self.note])
        self.swap, self.target = SwapPage(self), TargetPage(self)
        self.prog_stack = {"swap": self.stack.addWidget(self.swap), "target": self.stack.addWidget(self.target)}
        self._prompt = None
        self._pre = None
        self.swap.b.clicked.connect(lambda: self._answer(True))
        self.target.b_again.clicked.connect(lambda: self._answer("again"))
        self.target.b_go.clicked.connect(self._write)
        self.hw.changed.connect(self._hw)

    def next(self):
        if self.index == 0 and self.pick.mode in ("tofile", "tocard"):
            mode = self.pick.mode
            hw = self.hw
            self.close_now()
            w = BackupWizard(self.main, hw if not readable_reason(hw) else None, "Clone a card to a file", "clone") \
                if mode == "tofile" else RestoreWizard(self.main, None, hw if not writable_reason(hw) else None)
            self.main.overlay.present(w)
            return
        super().next()

    def can_background(self):
        return self._prompt is None if hasattr(self, "_prompt") else True

    def make_op(self):
        self.progress.art.left = ("Source card", False)
        self.progress.art.right = ("Target card", False)
        folder = self.studio.settings.path_of("backup_dir")

        def pre_for(card_id):
            self._pre = os.path.join(folder, f"before-clone-{card_id[:6]}-{stamp()}.ps2")
            ensure_dir(self.env, self._pre)
            return self._pre
        return ops.make_clone_cards(self.studio, self.src.guard, self.studio.temp_path("clone.ps2"), pre_for)

    def _update(self, *_):
        if getattr(self, "_prompt", None) is not None:
            for b in (self.b_back, self.b_bg, self.b_next):
                b.hide()
            self.b_cancel.show()
            self.b_cancel.setText("Cancel operation")
            self.b_cancel.setEnabled(True)
            self.x.setEnabled(False)
            return
        super()._update()

    def prompted(self, prompt):
        self._prompt = prompt
        if not self.is_open:
            self.main.overlay.present(self)
        if prompt.kind == "swap":
            e = prompt.data.get("error", "")
            self.swap.err.set(clean(e, 300))
            self.swap.err.setVisible(bool(e))
            self._hw()
            self.stack.setCurrentIndex(self.prog_stack["swap"])
        else:
            self.target.fill(prompt.data["target"], prompt.data["source_id"])
            self.stack.setCurrentIndex(self.prog_stack["target"])
        self._update()

    def _hw(self):
        hw = self.hw
        here = hw.usable
        self.swap.state.set("A card is in the adaptor. Make sure it is the target card." if here else
                            "Waiting for a card…")

    def _answer(self, v):
        p, self._prompt = self._prompt, None
        if p is None:
            return
        self.stack.setCurrentIndex(self.n_config)
        p.answer(v)
        self._update()

    def _write(self):
        if self.target.ready():
            self.target.b_go.setEnabled(False)
            self._answer(True)

    def _cancel(self):
        if self._prompt is not None:
            p, self._prompt = self._prompt, None
            self.stack.setCurrentIndex(self.n_config)
            if self.op:
                self.op.cancel()
            del p
            return self._update()
        super()._cancel()

    def _op_finished(self, outcome):
        self._prompt = None
        super()._op_finished(outcome)

    def show_result(self, o):
        rows = [("Safety backup", short_path(self._pre))] if self._pre and self.env.exists(self._pre) else []
        if o.ok:
            self.result_page.result(o, "Clone complete", "The target card was written and verified." if
                                    self.studio.settings.readback else
                                    "The target card was written. Writes were not read back (Settings).",
                                    [("Target card ID", o.data.get("target_id", "–"))] + rows)
        else:
            wrote = bool(self._pre) and o.code not in ("stale", "confirm", "cancelled", "mismatch", "exists")
            self.result_page.result(o, "Clone cancelled" if o.code == "cancelled" else "Clone failed", o.text, rows,
                                    [("warn", "The target card may be incomplete. Restore its safety backup or "
                                      "clone again before using it.", None)] if wrote else
                                    [("info", "Nothing was written to any card.", None)])
