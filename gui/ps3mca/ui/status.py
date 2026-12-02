"""Status bar, toasts and the toolbar."""


from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from ..util import fmt_kb, fmt_span
from . import icons
from .theme import ALIGN_L, T
from .widgets import AA, Button, Elided, IconLabel, ProgressBar, badge_color, focus_ring, glow_rect, \
    hbox, text, vbox


def progress_text(op):
    """'Reading the card · 62% · 38 s left'"""
    if op is None:
        return ""
    if op.pending is not None:
        return "Waiting for you"
    p = op.progress
    bits = [(p.phase if p and p.phase else op.step) or "Starting"]
    if p and p.total:
        bits.append(f"{p.fraction * 100:.0f}%")
    if op.eta is not None and op.eta >= 1:
        bits.append(f"{fmt_span(op.eta)} left")
    if op.cancel_requested:
        bits = [bits[0], "cancelling…"]
    return " · ".join(bits)


class StatusBar(QWidget):
    cancel = Signal()
    show_op = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedHeight(36)
        self.dot = T.text3
        self.state = Elided("", 12, color=T.text2)
        self.state.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.free = text("", 12, role="muted", mono=True)
        self.version = text("", 12, role="faint", mono=True)
        self.op_title = Elided("", 12, 600)
        self.op_text = Elided("", 12, color=T.text2)
        self.bar = ProgressBar(6)
        self.bar.setFixedWidth(170)
        self.b_cancel = Button("Cancel", None, "ghost", "s")
        self.b_cancel.clicked.connect(self.cancel)
        self.hold = IconLabel("lock", 15, T.warn)
        self.hold.setToolTip("Writing to the card: this part cannot be interrupted")
        self.op_box = QWidget()
        self.op_box.setLayout(hbox(self.bar, self.op_title, self.op_text, self.hold, self.b_cancel, spacing=10))
        self.op_box.layout().setStretch(1, 3)
        self.op_box.layout().setStretch(2, 4)
        self.op_box.hide()
        self.filler = QWidget()
        self.filler.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setLayout(hbox(20, self.state, 8, self.op_box, self.filler, self.free, 8, self.version,
                            margins=(14, 0, 16, 0), spacing=8))
        self.layout().setStretch(3, 10)

    def set_device(self, dev, studio):
        if dev is None:
            return
        kind, label = dev.badge
        self.dot = badge_color(kind)
        s = label
        if dev.mount:
            from ..util import short_path
            s = f"{label} at {short_path(dev.mount.mountpoint)}"
        self.state.setText(s)
        self.state.setMinimumWidth(min(260, QFontMetrics(self.state.f).horizontalAdvance(s) + 4))
        self.free.setText(f"{fmt_kb(dev.free_kb)} free of {fmt_kb(dev.total_kb)}" if dev.total_kb else "")
        self.version.setText(f"ps3mca-cli {studio.driver_version}" if studio.driver_version else
                             "demo" if studio.env.demo else "tool not found" if not studio.env.have_tool() else "")
        self.update()

    def set_op(self, op):
        on = op is not None and (op.running or op.outcome is None)
        self.op_box.setVisible(on)
        self.filler.setVisible(not on)
        if not on:
            self.bar.set(0)
            return
        self.op_title.setText(op.title)
        self.op_text.setText(progress_text(op))
        p = op.progress
        self.bar.set(p.fraction if p and p.total else None)
        self.b_cancel.setEnabled(op.cancellable)
        self.b_cancel.setVisible(not op.critical)
        self.hold.setVisible(op.critical)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T.bg0))
        p.fillRect(QRectF(0, 0, self.width(), 1), QColor(T.line))
        p.setRenderHint(AA)
        c = QPointF(23, self.height() / 2 + .5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.c(self.dot, 60))
        p.drawEllipse(c, 7, 7)
        p.setBrush(QColor(self.dot))
        p.drawEllipse(c, 3.6, 3.6)


class ToolButton(QAbstractButton):
    """Toolbar button driven by a QAction."""

    def __init__(self, action, icon, label, accent=None):
        super().__init__()
        self.action, self.icon_name, self.label, self.accent = action, icon, label, accent
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(label)
        self.clicked.connect(action.trigger)
        action.changed.connect(self._sync)
        self._sync()

    def _sync(self):
        self.setEnabled(self.action.isEnabled())
        k = self.action.shortcut().toString()
        why = self.action.property("why") or ""
        self.setToolTip((why if why and not self.isEnabled() else
                         self.action.statusTip() or self.label) + (f"  ({k})" if k else ""))
        self.update()

    def sizeHint(self):
        return QSize(max(70, QFontMetrics(T.font(12, 500)).horizontalAdvance(self.label) + 26), 56)

    def enterEvent(self, e):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        on, hot = self.isEnabled(), self.underMouse()
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        col = (self.accent and getattr(T, self.accent)) or T.cyan
        if on and (hot or self.isDown()):
            glow_rect(p, r.adjusted(3, 3, -3, -3), 9, col, 4, 22)
            p.setPen(QPen(T.c(col, 60), 1))
            p.setBrush(QColor(T.bg3 if not self.isDown() else T.bg4))
            p.drawRoundedRect(r, 9, 9)
        fg = col if on and hot else T.text if on else "#4a5a77"
        icons.paint(p, self.icon_name, QRectF(r.center().x() - 11, r.y() + 6, 22, 22), fg)
        p.setFont(T.font(12, 500))
        p.setPen(QColor(T.text if on and hot else T.text2 if on else "#566785"))
        p.drawText(QRectF(r.x(), r.bottom() - 21, r.width(), 18), Qt.AlignmentFlag.AlignCenter, self.label)
        if self.hasFocus():
            focus_ring(p, r, 9)


class ToolBar(QWidget):
    def __init__(self, groups):
        super().__init__()
        self.setFixedHeight(66)
        lay = hbox(margins=(12, 5, 16, 5), spacing=2)
        lay.addSpacing(186)
        for i, g in enumerate(groups):
            if i:
                lay.addSpacing(17)
            for act, icon, label, accent in g:
                lay.addWidget(ToolButton(act, icon, label, accent))
        lay.addStretch(1)
        self.lay = lay
        self.right = hbox(spacing=8)
        lay.addLayout(self.right)
        self.setLayout(lay)

    def paintEvent(self, e):
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, QColor(T.bg0))
        g.setColorAt(1, QColor("#0b1424"))
        p.fillRect(self.rect(), g)
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(T.line))
        # A thin light line under the wordmark.
        lg = QLinearGradient(0, 0, 420, 0)
        lg.setColorAt(0, T.c(T.accent, 190))
        lg.setColorAt(1, T.c(T.accent, 0))
        p.fillRect(QRectF(0, self.height() - 1, 420, 1), lg)
        mark = icons.app_icon().pixmap(38, 38)
        if mark.isNull():
            icons.logo(p, QRectF(18, 15, 36, 36), T)
        else:
            p.drawPixmap(17, 14, mark)
        p.setFont(T.font(18, 700))
        p.setPen(QColor(T.text))
        p.drawText(QRectF(62, 14, 130, 22), ALIGN_L, "PS3MCA")
        p.setFont(T.font(11, 500, spacing=2.6))
        p.setPen(QColor(T.cyan))
        p.drawText(QRectF(63, 35, 120, 16), ALIGN_L, "SUITE")
        items = [self.lay.itemAt(i) for i in range(self.lay.count())]
        for i, it in enumerate(items[:-1]):
            sp = it.spacerItem()
            if sp and i > 0 and sp.sizeHint().width() == 17:
                prev = items[i - 1].geometry().right()
                p.fillRect(QRectF(prev + 10, 18, 1, 30), QColor(T.line2))


class Toast(QWidget):
    KIND = {"info": ("card", "accent"), "ok": ("ok", "ok"), "warn": ("warn", "warn"), "error": ("error", "err")}
    gone = Signal(object)

    def __init__(self, parent, kind, title, body, actions=(), ms=6000):
        super().__init__(parent)
        self.icon_name, col = self.KIND.get(kind, self.KIND["info"])
        self.color = getattr(T, col)
        self.setFixedWidth(372)
        t = text(title, 13, 600, wrap=True)
        b = text(body, 12, role="muted", wrap=True)
        x = Button("", "close", "ghost", "s", tip="Dismiss")
        x.clicked.connect(self.dismiss)
        col_ = vbox(t, b, spacing=2)
        if actions:
            row = hbox(spacing=8)
            for label, k, fn in actions:
                btn = Button(label, None, k, "s")
                btn.clicked.connect(lambda _=False, fn=fn: (self.dismiss(), fn()))
                row.addWidget(btn)
            row.addStretch(1)
            col_.addSpacing(6)
            col_.addLayout(row)
        h = hbox(col_, x, margins=(54, 12, 8, 13), spacing=6)
        h.setAlignment(x, Qt.AlignmentFlag.AlignTop)
        self.setLayout(h)
        self._done = False
        if ms:
            QTimer.singleShot(ms, self.dismiss)

    def place_height(self):
        return self.layout().totalHeightForWidth(372) if self.layout().hasHeightForWidth() else \
            self.sizeHint().height()

    def dismiss(self):
        if not self._done:
            self._done = True
            try:
                self.gone.emit(self)
            except RuntimeError:
                pass

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(QPen(T.c(self.color, 120), 1))
        p.setBrush(QColor("#121e34"))
        p.drawRoundedRect(r, 11, 11)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.c(self.color, 36))
        p.drawRoundedRect(QRectF(12, 12, 32, 32), 9, 9)
        icons.paint(p, self.icon_name, QRectF(18, 18, 20, 20), self.color)


class Toasts:
    """Bottom-right stack inside the window."""

    def __init__(self, window):
        self.w, self.items = window, []

    def add(self, kind, title, body, actions=(), ms=6000):
        while len(self.items) > 3:
            self.items[0].dismiss()
        t = Toast(self.w, kind, title, body, actions, ms)
        t.gone.connect(self._gone)
        self.items.append(t)
        t.show()
        t.raise_()
        self.layout()
        return t

    def _gone(self, t):
        if t in self.items:
            self.items.remove(t)
        t.hide()
        t.deleteLater()
        self.layout()

    def layout(self):
        y = self.w.height() - 36 - 14
        ins = self.w.inspector
        x = self.w.width() - 372 - 18 - (ins.width() if ins.isVisible() else 0)
        for t in reversed(self.items):
            h = t.place_height()
            y -= h
            t.setGeometry(x, y, 372, h)
            y -= 10


