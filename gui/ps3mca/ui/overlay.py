"""In-window modal sheets: a scrim, a stack of panels, confirmations."""

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QLineEdit, QScrollArea, QSizePolicy, QWidget

from . import icons
from .theme import T, restyle
from .widgets import AA, KV, Button, Callout, Check, Divider, Panel, glow_rect, hbox, holder, \
    text, vbox


class Sheet(QWidget):
    closed = Signal()

    def __init__(self, title, subtitle="", icon=None, color=None, width=560, height=None):
        super().__init__()
        self.want = (width, height)
        self.color = color or T.accent
        self.icon_name = icon
        self._closed = False
        self.title = text(title, 18, 600, wrap=True)
        self.subtitle = text(subtitle, 13, role="muted", wrap=True)
        self.subtitle.setVisible(bool(subtitle))
        if icon and not subtitle:
            self.title.setMinimumHeight(42)     # centred on the icon
            self.title.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.x = Button("", "close", "ghost", tip="Close (Esc)")
        self.x.clicked.connect(self.dismiss)
        head = hbox(58 if icon else 0, vbox(self.title, self.subtitle, spacing=3), self.x,
                    margins=(24, 20, 16, 14), spacing=0)
        head.setAlignment(self.x, Qt.AlignmentFlag.AlignTop)
        self.head = head
        self.body = vbox(spacing=12, margins=(24, 4, 24, 16))
        self.foot = hbox(margins=(24, 12, 24, 16), spacing=10)
        self.foot_w = holder(vbox(Divider(), self.foot, spacing=0))
        self.root = vbox(head, spacing=0)
        self.root.addLayout(self.body, 1)
        self.root.addWidget(self.foot_w)
        self.setLayout(self.root)
        self.focus_first = None

    def can_close(self):
        return True

    def dismiss(self):
        if self.can_close():
            self.close_now()

    def close_now(self):
        if not self._closed:
            self._closed = True
            self.closed.emit()

    @property
    def is_open(self):
        return not self._closed

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(12.5, 12.5, -12.5, -12.5)
        glow_rect(p, r, 16, self.color, 12, 50)
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#111c31"))
        g.setColorAt(1, QColor("#0b1322"))
        p.setPen(QPen(T.c(self.color, 110), 1))
        p.setBrush(g)
        p.drawRoundedRect(r, 16, 16)
        rg = QRadialGradient(r.x() + 60, r.y(), 320)
        rg.setColorAt(0, T.c(self.color, 34))
        rg.setColorAt(1, T.c(self.color, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(rg)
        p.drawRoundedRect(r, 16, 16)
        if self.icon_name:
            b = QRectF(r.x() + 24, r.y() + 20, 42, 42)
            p.setBrush(T.c(self.color, 34))
            p.setPen(QPen(T.c(self.color, 90), 1))
            p.drawRoundedRect(b, 11, 11)
            icons.paint(p, self.icon_name, b.adjusted(10, 10, -10, -10), self.color)

    def add_button(self, b, fn=None):
        if fn:
            b.clicked.connect(lambda _=False: fn())
        self.foot.addWidget(b)
        return b


class Overlay(QWidget):
    active_changed = Signal(bool)

    def __init__(self, window):
        super().__init__(window)
        self.stack = []
        self._last_focus = None
        self.hide()
        window.installEventFilter(self)

    @property
    def active(self):
        return bool(self.stack)

    @property
    def top(self):
        return self.stack[-1] if self.stack else None

    def present(self, sheet):
        if sheet in self.stack:
            return sheet
        sheet._closed = False
        if self.stack:
            self.stack[-1].hide()
        else:
            self._last_focus = self.window().focusWidget()
        # The sheet's own margin of 12px holds its glow.
        sheet.setContentsMargins(12, 12, 12, 12)
        sheet.setParent(self)
        self.stack.append(sheet)
        sheet.closed.connect(lambda s=sheet: self._drop(s))
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self._place()
        sheet.show()
        self._focus(sheet)
        QTimer.singleShot(0, self, self._place)
        if len(self.stack) == 1:
            self.active_changed.emit(True)
            self._focus(sheet)
        return sheet

    def _focus(self, s):
        w = getattr(s, "focus_first", None)
        (w or s).setFocus(Qt.FocusReason.TabFocusReason if w else Qt.FocusReason.OtherFocusReason)

    def _drop(self, sheet):
        if sheet not in self.stack:
            return
        self.stack.remove(sheet)
        sheet.hide()
        if not getattr(sheet, "keep", False):
            sheet.deleteLater()
        if self.stack:
            self.stack[-1].show()
            self._place()
            self._focus(self.stack[-1])
        else:
            self.hide()
            self.active_changed.emit(False)
            try:
                if self._last_focus:
                    self._last_focus.setFocus()
            except RuntimeError:
                pass
            self._last_focus = None

    def _place(self):
        s = self.top
        if not s:
            return
        w, h = s.want
        W, H = self.width(), self.height()
        w = min(w + 24, W - 24)
        if h is None:
            lay = s.layout()
            lay.activate()
            h = (lay.totalHeightForWidth(w) if lay.hasHeightForWidth() else lay.totalSizeHint().height())
        else:
            h += 24
        h = min(h, H - 16)
        s.setGeometry((W - w) // 2, max(8, int((H - h) * .46)), w, h)

    def relayout(self):
        self._place()

    def eventFilter(self, o, e):
        if e.type() == QEvent.Type.Resize and self.active:
            self.setGeometry(self.parentWidget().rect())
            self._place()
        return False

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(3, 6, 12, 196))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.top:
            self.top.dismiss()
        e.accept()

    def mousePressEvent(self, e):
        e.accept()

    def wheelEvent(self, e):
        e.accept()


class ConfirmSheet(Sheet):
    """Names exactly what will happen to what. Fires `accepted` at most once."""

    accepted = Signal()

    def __init__(self, title, message="", facts=(), notes=(), confirm="Continue", cancel="Cancel",
                 typed=None, ack=None, danger=True, icon="warn", width=540, body_widgets=(), label_w=112):
        super().__init__(title, message, icon, T.err if danger else T.accent, width)
        self._fired = False
        self.typed = typed
        if facts:
            pan = Panel(margins=(16, 12, 16, 12), radius=10)
            pan.lay.addWidget(KV(facts, label_w=label_w))
            self.body.addWidget(pan)
        for w in body_widgets:
            self.body.addWidget(w)
        for kind, body, *t in notes:
            self.body.addWidget(Callout(kind, body, t[0] if t else None))
        self.ack = None
        if ack:
            self.ack = Check(ack)
            self.ack.toggled.connect(self._check)
            self.body.addWidget(self.ack)
        self.edit = None
        if typed:
            lab = self.typed_lab = text(f"Type  {typed}  to confirm", 13, 500)
            self.edit = QLineEdit()
            self.edit.setFont(T.font(14, mono=True))
            self.edit.setPlaceholderText(typed)
            self.edit.setAccessibleName(f"Type {typed} to confirm")
            self.edit.textChanged.connect(self._check)
            self.edit.returnPressed.connect(self._accept)
            self.body.addWidget(lab)
            self.body.addWidget(self.edit)
        self.foot.addStretch(1)
        self.b_cancel = self.add_button(Button(cancel, None, "secondary"), self.dismiss)
        self.b_ok = self.add_button(Button(confirm, None, "danger" if danger else "primary"), self._accept)
        # A stray Enter must never confirm something destructive.
        self.focus_first = self.edit or self.b_cancel
        self._check()

    def ready(self):
        return (not self.typed or self.edit.text().strip() == self.typed) and \
            (not self.ack or self.ack.isChecked())

    def _check(self, *_):
        self.b_ok.setEnabled(self.ready() and not self._fired)
        if self.edit:
            good = self.edit.text().strip() == self.typed
            self.edit.setProperty("good", good)
            restyle(self.edit)

    def _accept(self):
        if self._fired or not self.ready() or not self.is_open:
            return
        self._fired = True
        self.b_ok.setEnabled(False)
        self.close_now()
        self.accepted.emit()


class MessageSheet(Sheet):
    def __init__(self, title, message="", kind="error", notes=(), facts=(), width=500):
        icon, col = {"error": ("error", T.err), "warn": ("warn", T.warn), "ok": ("ok", T.ok),
                     "info": ("info", T.accent)}[kind]
        super().__init__(title, message, icon, col, width)
        if facts:
            pan = Panel(margins=(16, 12, 16, 12), radius=10)
            pan.lay.addWidget(KV(facts, label_w=124))
            self.body.addWidget(pan)
        for n in notes:
            self.body.addWidget(Callout(*n))
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close", None, "secondary"), self.dismiss)


class ChoiceSheet(Sheet):
    """A question with several explicit answers; `chosen` fires at most once."""

    chosen = Signal(str)

    def __init__(self, title, message, options, icon="info", color=None, facts=(), width=560, notes=()):
        super().__init__(title, message, icon, color, width)
        if facts:
            pan = Panel(margins=(16, 12, 16, 12), radius=10)
            pan.lay.addWidget(KV(facts, label_w=124))
            self.body.addWidget(pan)
        for n in notes:
            self.body.addWidget(Callout(*n))
        self._fired = False
        self.foot.addStretch(1)
        self.buttons = {}
        for key, label, kind in options:
            self.buttons[key] = self.add_button(Button(label, None, kind), lambda k=key: self._pick(k))
        self.focus_first = self.buttons[options[0][0]]

    def _pick(self, k):
        if not self._fired and self.is_open:
            self._fired = True
            self.close_now()
            self.chosen.emit(k)


def scroll(widget):
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sc.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    sc.setWidget(widget)
    widget.setAutoFillBackground(False)
    sc.viewport().setAutoFillBackground(False)
    sc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    return sc


