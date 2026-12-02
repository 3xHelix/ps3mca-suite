"""Custom-painted building blocks."""

import time

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, \
    QVariantAnimation
from PySide6.QtGui import QColor, QFontMetrics, QFontMetricsF, QLinearGradient, QPainter, \
    QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QAbstractButton, QComboBox, QFrame, QHBoxLayout, QLabel, QLayout, \
    QLineEdit, QSizePolicy, QVBoxLayout, QWidget

from . import icons
from .theme import ALIGN_L, T

AA = QPainter.RenderHint.Antialiasing


def text(s="", px=13, weight=400, role=None, mono=False, wrap=False, select=False, color=None):
    """A label that never interprets its content."""
    w = QLabel()
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setText(str(s))
    w.setFont(T.font(px, weight, mono))
    if role:
        w.setProperty("role", role)
    if color:
        w.setStyleSheet(f"color: {color};")
    if wrap:
        w.setWordWrap(True)
        w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    if select:
        w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def caption(s):
    w = QLabel(s.upper())
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setFont(T.font(11, 600, spacing=1.1))
    w.setProperty("role", "faint")
    return w


def hbox(*items, margins=(0, 0, 0, 0), spacing=8):
    return _box(QHBoxLayout(), items, margins, spacing)


def vbox(*items, margins=(0, 0, 0, 0), spacing=8):
    return _box(QVBoxLayout(), items, margins, spacing)


def _box(lay, items, margins, spacing):
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for it in items:
        if it is None:
            lay.addStretch(1)
        elif isinstance(it, int):
            lay.addSpacing(it)
        elif isinstance(it, QLayout):
            lay.addLayout(it)
        else:
            lay.addWidget(it)
    return lay


def holder(layout):
    w = QWidget()
    w.setLayout(layout)
    return w


def glow_rect(p, rect, radius, color, spread=10, alpha=70):
    """A soft neon glow around a rounded rectangle."""
    p.save()
    p.setRenderHint(AA)
    p.setPen(Qt.PenStyle.NoPen)
    steps = 6
    for i in range(steps, 0, -1):
        d = spread * i / steps
        c = QColor(color)
        c.setAlpha(int(alpha / steps * (1 - (i - 1) / steps)))
        p.setBrush(c)
        p.drawRoundedRect(QRectF(rect).adjusted(-d, -d, d, d), radius + d, radius + d)
    p.restore()


def focus_ring(p, rect, radius, color=None):
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(T.c(color or T.cyan, 230), 1.6))
    p.drawRoundedRect(QRectF(rect).adjusted(.8, .8, -.8, -.8), radius, radius)


class Button(QAbstractButton):
    """kind: primary | secondary | ghost | danger. size: m | s | l"""

    H = {"s": 28, "m": 34, "l": 40}

    def __init__(self, label="", icon=None, kind="secondary", size="m", tip=""):
        super().__init__()
        self.setText(label)
        self.icon_name, self.kind, self.size_ = icon, kind, size
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(label or tip)
        if tip:
            self.setToolTip(tip)
        self.setSizePolicy(QSizePolicy.Policy.Fixed if not label else QSizePolicy.Policy.Minimum,
                           QSizePolicy.Policy.Fixed)

    def _font(self):
        return T.font(12 if self.size_ == "s" else 13, 600 if self.kind in ("primary", "danger") else 500)

    def sizeHint(self):
        h = self.H[self.size_]
        if not self.text():
            return QSize(h, h)
        w = QFontMetrics(self._font()).horizontalAdvance(self.text()) + (20 if self.size_ == "s" else 30)
        if self.icon_name:
            w += 22
        return QSize(w, h)

    minimumSizeHint = sizeHint

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        hot = self.underMouse() and self.isEnabled()
        down = self.isDown() or self.isChecked()
        rad = 7 if self.size_ != "l" else 9
        fg = T.text
        dis = not self.isEnabled()
        base = T.err if self.kind == "danger" else T.accent
        if self.kind in ("primary", "danger") and not dis:
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            c = QColor(base)
            if self.kind == "danger":
                c = QColor("#e8405a")
            top = c.lighter(118 if hot else 110)
            bot = c.darker(112 if not down else 135)
            g.setColorAt(0, top)
            g.setColorAt(1, bot)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawRoundedRect(r, rad, rad)
            p.setPen(QPen(QColor(255, 255, 255, 46), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            fg = "#04101e" if QColor(base).lightnessF() > .45 and self.kind == "primary" else "#ffffff"
        elif self.kind == "ghost":
            if (hot or down) and not dis:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T.bg4 if down else T.bg3))
                p.drawRoundedRect(r, rad, rad)
            fg = T.text if hot else T.text2
        else:
            p.setPen(QPen(QColor(T.line if dis else "#3d5686" if hot else T.line2), 1))
            p.setBrush(QColor(T.bg2 if dis else T.bg4 if down else "#1a2841" if hot else T.bg3))
            p.drawRoundedRect(r, rad, rad)
        if dis:
            fg = "#566785"
        if self.hasFocus():
            focus_ring(p, self.rect(), rad, "#ffffff" if self.kind in ("primary", "danger") else None)
        isz = 16 if self.size_ != "l" else 18
        f = self._font()
        tw = QFontMetrics(f).horizontalAdvance(self.text()) if self.text() else 0
        total = tw + (isz if self.icon_name else 0) + (7 if tw and self.icon_name else 0)
        x = (self.width() - total) / 2
        if self.icon_name:
            icons.paint(p, self.icon_name, QRectF(x, (self.height() - isz) / 2, isz, isz), fg, 1.7)
            x += isz + 7
        if tw:
            p.setFont(f)
            p.setPen(QColor(fg))
            p.drawText(QRectF(x, 0, tw + 4, self.height()), ALIGN_L, self.text())


class Segmented(QWidget):
    """A small row of exclusive icon/text choices."""

    changed = Signal(str)

    def __init__(self, items, value=None, height=32):
        super().__init__()
        self.items = items              # [(id, label, icon)]
        self.value = value or items[0][0]
        self.setFixedHeight(height)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._f = T.font(12, 500)
        self.disabled_ids = set()
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(" / ".join(i[1] for i in items))

    def _w(self, it):
        fm = QFontMetrics(self._f)
        return (fm.horizontalAdvance(it[1]) + 22 if it[1] else 12) + (22 if it[2] else 0)

    def sizeHint(self):
        return QSize(sum(self._w(i) for i in self.items) + 6, self.height())

    minimumSizeHint = sizeHint

    def set(self, v, emit=False):
        if v != self.value and v not in self.disabled_ids:
            self.value = v
            self.update()
            if emit:
                self.changed.emit(v)

    def _rects(self):
        x = 3
        for it in self.items:
            w = self._w(it)
            yield it, QRectF(x, 3, w, self.height() - 6)
            x += w

    def mousePressEvent(self, e):
        for it, r in self._rects():
            if r.contains(e.position()):
                self.set(it[0], True)

    def keyPressEvent(self, e):
        ids = [i[0] for i in self.items if i[0] not in self.disabled_ids]
        k = ids.index(self.value) if self.value in ids else 0
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set(ids[max(0, k - 1)], True)
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set(ids[min(len(ids) - 1, k + 1)], True)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        p.setPen(QPen(QColor(T.line), 1))
        p.setBrush(QColor(T.bg0))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8, 8)
        p.setFont(self._f)
        for it, r in self._rects():
            on = it[0] == self.value
            col = T.text if on else T.text2
            if it[0] in self.disabled_ids or not self.isEnabled():
                col = "#4a5a76"
            if on:
                p.setPen(QPen(T.c(T.accent, 110), 1))
                p.setBrush(T.c(T.accent, 48))
                p.drawRoundedRect(r, 6, 6)
            x = r.x() + (11 if it[1] else (r.width() - 16) / 2)
            if it[2]:
                icons.paint(p, it[2], QRectF(x, r.center().y() - 8, 16, 16),
                            T.cyan if on else col, 1.7)
                x += 22
            p.setPen(QColor(col))
            p.drawText(QRectF(x, r.y(), r.width(), r.height()), ALIGN_L, it[1])
        if self.hasFocus():
            focus_ring(p, self.rect(), 8)


class Toggle(QAbstractButton):
    def __init__(self, label="", checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(label)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        w = QFontMetrics(T.font(13)).horizontalAdvance(self.text())
        return QSize(38 + (w + 14 if w else 0), 28)

    minimumSizeHint = sizeHint

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        on = self.isChecked()
        r = QRectF(1, self.height() / 2 - 10, 36, 20)
        p.setPen(QPen(QColor(T.accent if on else T.line2), 1))
        p.setBrush(T.c(T.accent, 200) if on else QColor(T.bg0))
        p.drawRoundedRect(r, 10, 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff" if on else T.text3))
        p.drawEllipse(QPointF(r.right() - 10 if on else r.x() + 10, r.center().y()), 6.5, 6.5)
        if self.hasFocus():
            focus_ring(p, r.adjusted(-1, -1, 1, 1), 11)
        p.setFont(T.font(13))
        p.setPen(QColor(T.text if self.isEnabled() else "#566785"))
        p.drawText(QRectF(50, 0, self.width(), self.height()), ALIGN_L, self.text())


class Check(QAbstractButton):
    """Checkbox whose text wraps."""

    def __init__(self, label, checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(label)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def _tr(self, w):
        return QFontMetrics(T.font(13)).boundingRect(QRect(0, 0, max(40, w - 30), 1000),
                                                     Qt.TextFlag.TextWordWrap, self.text())

    def heightForWidth(self, w):
        return max(24, self._tr(w).height() + 6)

    def hasHeightForWidth(self):
        return True

    def sizeHint(self):
        w = min(460, QFontMetrics(T.font(13)).horizontalAdvance(self.text()) + 34)
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self):
        return QSize(60, 24)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(1.5, 3.5, 17, 17)
        on = self.isChecked()
        p.setPen(QPen(QColor(T.accent if on else "#3d5686"), 1.2))
        p.setBrush(QColor(T.accent) if on else QColor(T.bg0))
        p.drawRoundedRect(r, 4.5, 4.5)
        if on:
            icons.paint(p, "check", r.adjusted(1, 1, -1, -1), "#04101e", 2.8)
        if self.hasFocus():
            focus_ring(p, r.adjusted(-2.5, -2.5, 2.5, 2.5), 6.5)
        p.setFont(T.font(13))
        p.setPen(QColor(T.text if self.isEnabled() else "#566785"))
        p.drawText(QRectF(30, 3, self.width() - 30, self.height()), Qt.TextFlag.TextWordWrap, self.text())


class Combo(QComboBox):
    def __init__(self):
        super().__init__()
        self.setFont(T.font(13))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        icons.paint(p, "down", QRectF(self.width() - 25, self.height() / 2 - 7, 14, 14), T.text2, 2)

    def wheelEvent(self, e):
        e.ignore()


class Search(QLineEdit):
    def __init__(self, hint):
        super().__init__()
        self.setPlaceholderText(hint)
        self.setTextMargins(22, 0, 0, 0)
        self.setClearButtonEnabled(False)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        icons.paint(p, "search", QRectF(11, self.height() / 2 - 7.5, 15, 15),
                    T.cyan if self.hasFocus() else T.text3, 1.8)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.text():
            self.clear()
        else:
            super().keyPressEvent(e)


# --- badges, chips, bars ------------------------------------------------------

BADGE = {"ok": "text2", "ro": "cyan", "rw": "warn", "busy": "accent", "error": "err", "off": "text3"}


def badge_color(kind):
    return getattr(T, BADGE.get(kind, "text3"))


def paint_pill(p, x, y, h, label, color, filled=True, dot=False, font=None, right=False):
    """Draw a rounded tag; returns its width. `right` anchors x at the right edge."""
    f = font or T.font(11, 600)
    w = QFontMetricsF(f).horizontalAdvance(label) + 16 + (11 if dot else 0)
    r = QRectF(x - w if right else x, y, w, h)
    p.save()
    p.setRenderHint(AA)
    p.setPen(QPen(T.c(color, 90), 1))
    p.setBrush(T.c(color, 32 if filled else 0))
    p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), h / 2, h / 2)
    tx = r.x() + 8
    if dot:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.c(color, 60))
        p.drawEllipse(QPointF(tx + 3, r.center().y()), 4.5, 4.5)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(tx + 3, r.center().y()), 2.5, 2.5)
        tx += 11
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(QRectF(tx, r.y(), w, h), ALIGN_L, label)
    p.restore()
    return w


class Pill(QWidget):
    def __init__(self, label="", color=None, dot=False, height=22):
        super().__init__()
        self.label, self.color, self.dot = label, color or T.text2, dot
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set(self, label, color=None):
        self.label = label
        self.color = color or self.color
        self.setVisible(bool(label))
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        w = QFontMetricsF(T.font(11, 600)).horizontalAdvance(self.label) + 16 + (11 if self.dot else 0)
        return QSize(int(w) + 1, self.height())

    minimumSizeHint = sizeHint

    def paintEvent(self, e):
        paint_pill(QPainter(self), 0, 0, self.height(), self.label, self.color, dot=self.dot)


def paint_bar(p, rect, fraction, color=None, track=None, glow=True):
    r = QRectF(rect)
    rad = r.height() / 2
    p.save()
    p.setRenderHint(AA)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(track or T.bg0))
    p.drawRoundedRect(r, rad, rad)
    if fraction is not None and fraction > 0:
        w = max(r.height(), r.width() * min(1, fraction))
        f = QRectF(r.x(), r.y(), w, r.height())
        a = QColor(color or T.accent)
        b = QColor(T.cyan) if color is None else a.lighter(125)
        if glow:
            glow_rect(p, f, rad, a, spread=5, alpha=60)
        g = QLinearGradient(f.topLeft(), f.topRight())
        g.setColorAt(0, a)
        g.setColorAt(1, b)
        p.setBrush(g)
        p.drawRoundedRect(f, rad, rad)
    p.restore()


def capacity_color(frac):
    if frac is None or frac < .85:
        return None
    return T.warn if frac < .97 else T.err


class ProgressBar(QWidget):
    def __init__(self, height=8):
        super().__init__()
        self.fraction = 0.0
        self.indeterminate = False
        self.color = None
        self._t0 = time.monotonic()
        self.setFixedHeight(height + 8)
        self._h = height
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self.update)

    def set(self, fraction):
        self.indeterminate = fraction is None
        self.fraction = fraction or 0.0
        run = self.indeterminate and not T.reduce_motion
        if run != self._timer.isActive():
            self._timer.start() if run else self._timer.stop()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        r = QRectF(4, (self.height() - self._h) / 2, self.width() - 8, self._h)
        if not self.indeterminate:
            return paint_bar(p, r, self.fraction, self.color, track=T.bg3)
        paint_bar(p, r, None, track=T.bg3)
        t = ((time.monotonic() - self._t0) / 1.4) % 1.0 if not T.reduce_motion else .4
        w = r.width() * .3
        x = r.x() - w + (r.width() + w) * t
        clip = QPainterPath()
        clip.addRoundedRect(r, self._h / 2, self._h / 2)
        p.setClipPath(clip)
        g = QLinearGradient(x, 0, x + w, 0)
        g.setColorAt(0, T.c(T.accent, 0))
        g.setColorAt(.5, QColor(T.cyan))
        g.setColorAt(1, T.c(T.accent, 0))
        p.fillRect(QRectF(x, r.y(), w, r.height()), g)


# --- the memory card illustration ----------------------------------------------

def card_path(r, cut=.18):
    c = r.width() * cut
    k = r.width() * .07
    q = QPainterPath()
    q.moveTo(r.x() + k, r.y())
    q.lineTo(r.right() - c, r.y())
    q.lineTo(r.right(), r.y() + c)
    q.lineTo(r.right(), r.bottom() - k)
    q.quadTo(r.right(), r.bottom(), r.right() - k, r.bottom())
    q.lineTo(r.x() + k, r.bottom())
    q.quadTo(r.x(), r.bottom(), r.x(), r.bottom() - k)
    q.lineTo(r.x(), r.y() + k)
    q.quadTo(r.x(), r.y(), r.x() + k, r.y())
    return q


def paint_card(p, rect, color, dim=False, image=False, label=None):
    """A stylised, original memory card (or image file) filling rect."""
    r = QRectF(rect)
    p.save()
    p.setRenderHint(AA)
    body = card_path(r)
    g = QLinearGradient(r.topLeft(), r.bottomRight())
    if image:
        g.setColorAt(0, QColor("#1c3050"))
        g.setColorAt(1, QColor("#111d33"))
    else:
        g.setColorAt(0, QColor("#2b3a57"))
        g.setColorAt(.5, QColor("#18243b"))
        g.setColorAt(1, QColor("#0e1728"))
    p.setOpacity(.5 if dim else 1)
    pen = QPen(T.c(color, 170), max(1, r.width() * .022))
    if image:
        pen.setDashPattern([3.2, 2.2])
    p.setPen(pen)
    p.setBrush(g)
    p.drawPath(body)
    p.setPen(Qt.PenStyle.NoPen)
    n = 5
    w = r.width() * .07
    x0 = r.x() + r.width() * .14
    for i in range(n):
        p.setBrush(T.c(color, 210 if not dim else 90))
        p.drawRoundedRect(QRectF(x0 + i * w * 1.72, r.y() + r.height() * .07, w, r.height() * .13), 1, 1)
    lab = QRectF(r.x() + r.width() * .17, r.y() + r.height() * .42, r.width() * .66, r.height() * .4)
    g = QLinearGradient(lab.topLeft(), lab.bottomRight())
    g.setColorAt(0, T.c(color, 70))
    g.setColorAt(1, T.c(color, 22))
    p.setBrush(g)
    p.setPen(QPen(T.c(color, 120), 1))
    p.drawRoundedRect(lab, r.width() * .06, r.width() * .06)
    if label:
        p.setFont(T.font(max(8, int(r.width() * .2)), 700))
        p.setPen(QColor(T.text if not dim else T.text3))
        p.drawText(lab, Qt.AlignmentFlag.AlignCenter, label)
    else:
        p.setPen(QPen(T.c(color, 150), max(1, r.width() * .03)))
        for k in (.36, .62):
            p.drawLine(QPointF(lab.x() + lab.width() * .2, lab.y() + lab.height() * k),
                       QPointF(lab.x() + lab.width() * (.8 if k < .5 else .55), lab.y() + lab.height() * k))
    p.restore()


def paint_pro2(p, rect, color, dim=False, hover=False, label=True):
    """A stylised MemCard Pro2 (smoky shell, label half, OLED screen between two buttons), drawn for this app.
    Returns the screen's rectangle, which callers may make clickable."""
    r = QRectF(rect)
    w, h = r.width(), r.height()
    p.save()
    p.setRenderHint(AA)
    p.setOpacity(.5 if dim else 1)
    rad = w * .06
    shell = QPainterPath()
    shell.addRoundedRect(r, rad, rad)
    g = QLinearGradient(r.topLeft(), r.bottomRight())
    g.setColorAt(0, QColor(78, 82, 92, 235))
    g.setColorAt(1, QColor(42, 44, 52, 245))
    p.setPen(QPen(T.c(color, 170), max(1, w * .02)))
    p.setBrush(g)
    p.drawPath(shell)
    # The seam between the two halves, and the label half's ribs.
    seam = r.y() + h * .47
    p.setPen(QPen(QColor(20, 22, 28, 200), max(1, w * .02)))
    p.drawLine(QPointF(r.x() + w * .02, seam), QPointF(r.right() - w * .02, seam))
    p.setPen(QPen(QColor(255, 255, 255, 22), max(1, w * .05)))
    for k in (.2, .5, .8):
        x = r.x() + w * k
        p.drawLine(QPointF(x, r.y() + h * .02), QPointF(x, r.y() + h * .14))
    # Notch arrow and corner screws.
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(60, 150, 110, 200))
    tri = QPainterPath()
    tri.moveTo(r.x() + w * .44, r.y() + h * .09)
    tri.lineTo(r.x() + w * .56, r.y() + h * .09)
    tri.lineTo(r.x() + w * .5, r.y() + h * .055)
    tri.closeSubpath()
    p.drawPath(tri)
    p.setBrush(QColor(20, 22, 26, 170))
    for x in (.1, .9):
        p.drawEllipse(QPointF(r.x() + w * x, r.y() + h * .08), w * .03, w * .03)
    if label and w >= 60:
        p.setPen(QColor(230, 232, 240, 230 if not dim else 120))
        f = T.font(max(7, int(w * .115)), 600)
        p.setFont(f)
        tr = QRectF(r.x(), r.y() + h * .2, w * .86, h * .12)
        p.drawText(tr, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "MemCard")
        p.setFont(T.font(max(5, int(w * .065)), 700))
        p.drawText(QRectF(r.x() + w * .66, r.y() + h * .17, w * .3, h * .08), Qt.AlignmentFlag.AlignCenter, "PRO2")
    # The OLED screen.
    scr = QRectF(r.x() + w * .16, r.y() + h * .58, w * .68, h * .22)
    p.setPen(QPen(QColor(10, 10, 14), max(1, w * .03)))
    p.setBrush(QColor(18, 18, 24))
    p.drawRoundedRect(scr.adjusted(-w * .03, -w * .03, w * .03, w * .03), w * .03, w * .03)
    sg = QLinearGradient(scr.topLeft(), scr.bottomRight())
    sg.setColorAt(0, QColor(120, 90, 220) if hover else QColor(70, 52, 150))
    sg.setColorAt(1, QColor(40, 30, 95) if hover else QColor(28, 22, 66))
    p.setPen(QPen(T.c(T.cyan, 230), max(1.5, w * .02)) if hover else Qt.PenStyle.NoPen)
    p.setBrush(sg)
    p.drawRoundedRect(scr, w * .015, w * .015)
    if label and w >= 70:
        p.setPen(QColor(235, 228, 255) if hover else QColor(196, 186, 240))
        p.setFont(T.font(max(7, int(w * .09)), 700))
        p.drawText(QRectF(scr.x(), scr.y() + scr.height() * .08, scr.width(), scr.height() * .5),
                   Qt.AlignmentFlag.AlignCenter, "Manage")
        p.setFont(T.font(max(6, int(w * .062)), 500, mono=True))
        p.drawText(QRectF(scr.x(), scr.y() + scr.height() * .5, scr.width(), scr.height() * .42),
                   Qt.AlignmentFlag.AlignCenter, "Ctrl+Shift+P")
    # The two buttons.
    p.setPen(QPen(QColor(15, 16, 20, 200), max(1, w * .015)))
    p.setBrush(QColor(90, 94, 104, 220))
    for x in (.08, .8):
        p.drawRoundedRect(QRectF(r.x() + w * x, r.y() + h * .84, w * .12, w * .12), w * .02, w * .02)
    p.restore()
    return scr


def paint_stage(p, rect, strong=True):
    """The soft gradient stage behind saves: deep blue light with drifting pillars."""
    r = QRectF(rect)
    p.save()
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    g.setColorAt(0, QColor("#070d1a"))
    g.setColorAt(.55, QColor("#0a1530"))
    g.setColorAt(1, QColor("#081126"))
    p.fillRect(r, g)
    rg = QRadialGradient(r.center().x(), r.y() + r.height() * .62, max(r.width(), r.height()) * .62)
    rg.setColorAt(0, T.c(T.accent, 46 if strong else 60))
    rg.setColorAt(.55, T.c(T.accent, 14))
    rg.setColorAt(1, T.c(T.accent, 0))
    p.fillRect(r, rg)
    rg = QRadialGradient(r.x() + r.width() * .82, r.y() + r.height() * .1, r.width() * .45)
    rg.setColorAt(0, T.c(T.violet, 30))
    rg.setColorAt(1, T.c(T.violet, 0))
    p.fillRect(r, rg)
    p.setRenderHint(AA)
    p.setClipRect(r)
    # Pillars of light rising from the floor: a fixed pseudo-random skyline.
    seed = 7
    x = r.x() - 20
    while x < r.right():
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        w = 18 + seed % 34
        h = r.height() * (.10 + (seed >> 8) % 100 / 100 * (.34 if strong else .22))
        top = QRectF(x, r.bottom() - h, w, h)
        lg = QLinearGradient(top.topLeft(), top.bottomLeft())
        lg.setColorAt(0, T.c(T.accent, 0))
        lg.setColorAt(1, T.c(T.accent, 16))
        p.fillRect(top, lg)
        x += w + 10 + (seed >> 16) % 46
    p.restore()


class Skeleton(QWidget):
    """Loading placeholders with a slow shimmer. mode: grid | rows"""

    def __init__(self, mode="grid"):
        super().__init__()
        self.mode = mode
        self._t = QTimer(self, interval=40)
        self._t.timeout.connect(self.update)

    def showEvent(self, e):
        if not T.reduce_motion:
            self._t.start()

    def hideEvent(self, e):
        self._t.stop()

    def paintEvent(self, e):
        p = QPainter(self)
        paint_stage(p, self.rect())
        p.setRenderHint(AA)
        p.setPen(Qt.PenStyle.NoPen)
        t = (time.monotonic() / 1.6) % 1.0 if not T.reduce_motion else .3
        x = self.width() * (t * 1.8 - .4)
        g = QLinearGradient(x - 160, 0, x + 160, 60)
        g.setColorAt(0, T.c(T.text2, 18))
        g.setColorAt(.5, T.c(T.cyan, 50))
        g.setColorAt(1, T.c(T.text2, 18))
        p.setBrush(g)
        if self.mode == "grid":
            cw, ch = 156, 176
            n = max(1, (self.width() - 32) // cw)
            pad = (self.width() - 32 - n * cw) / n
            for i in range(n * 2):
                cx = 16 + (i % n) * (cw + pad) + pad / 2
                cy = 16 + (i // n) * (ch + 8)
                p.drawRoundedRect(QRectF(cx + cw / 2 - 42, cy + 20, 84, 84), 18, 18)
                p.drawRoundedRect(QRectF(cx + 22, cy + 118, cw - 44, 11), 5, 5)
                p.drawRoundedRect(QRectF(cx + 44, cy + 138, cw - 88, 9), 4, 4)
        else:
            for i in range(8):
                y = 16 + i * 44
                p.drawRoundedRect(QRectF(16, y, 32, 32), 8, 8)
                p.drawRoundedRect(QRectF(62, y + 4, self.width() * .4, 10), 5, 5)
                p.drawRoundedRect(QRectF(62, y + 20, self.width() * .22, 8), 4, 4)


class StatePage(QWidget):
    """Empty and error states: an illustration, a sentence and what to do about it."""

    def __init__(self, stage=True):
        super().__init__()
        self.stage = stage
        self.icon, self.color = "card", T.accent
        self.title = text("", 18, 600)
        self.body = text("", 13, role="muted", wrap=True)
        for w in (self.title, self.body):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.setFixedWidth(440)
        self.row = QHBoxLayout()
        self.row.setSpacing(10)
        lay = vbox(None, 120, self.title, self.body, 8, None, spacing=8)
        lay.setAlignment(self.title, Qt.AlignmentFlag.AlignHCenter)
        lay.setAlignment(self.body, Qt.AlignmentFlag.AlignHCenter)
        rowbox = QHBoxLayout()
        rowbox.addStretch(1)
        rowbox.addLayout(self.row)
        rowbox.addStretch(1)
        lay.insertLayout(5, rowbox)
        self.setLayout(lay)

    def set(self, icon, title, body, actions=(), color=None):
        self.icon, self.color = icon, color or T.accent
        self.title.setText(title)
        self.body.setText(body)
        self.body.setFixedHeight(self.body.heightForWidth(440) + 2 if body else 0)
        while self.row.count():
            w = self.row.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for label, ic, kind, fn in actions:
            b = Button(label, ic, kind)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            self.row.addWidget(b)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        if self.stage:
            paint_stage(p, self.rect())
        p.setRenderHint(AA)
        c = QPointF(self.width() / 2, self.title.y() - 70)
        g = QRadialGradient(c, 110)
        g.setColorAt(0, T.c(self.color, 70))
        g.setColorAt(1, T.c(self.color, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawEllipse(c, 110, 110)
        p.setBrush(T.c(T.bg1, 170))
        p.setPen(QPen(T.c(self.color, 110), 1.2))
        p.drawEllipse(c, 46, 46)
        icons.paint(p, self.icon, QRectF(c.x() - 22, c.y() - 22, 44, 44), self.color, 1.5)


class Divider(QFrame):
    def __init__(self, vertical=False):
        super().__init__()
        if vertical:
            self.setFixedWidth(1)
        else:
            self.setFixedHeight(1)
        self.vertical = vertical

    def paintEvent(self, e):
        QPainter(self).fillRect(self.rect(), QColor(T.line))


class Panel(QWidget):
    """A raised surface with an optional heading."""

    def __init__(self, title=None, icon=None, margins=(18, 14, 18, 16), radius=12):
        super().__init__()
        self.icon_name, self.radius = icon, radius
        self.accent_edge = None
        self.lay = vbox(margins=margins, spacing=10)
        self.setLayout(self.lay)
        if title:
            self.head = text(title, 13, 600)
            self.head.setFixedHeight(28)
            h = hbox(*( [IconLabel(icon, 18, T.cyan)] if icon else []), self.head, None, spacing=9)
            self.lay.addLayout(h)
            self.head_row = h

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor(T.bg2).lighter(108))
        g.setColorAt(1, QColor(T.bg2))
        p.setPen(QPen(T.c(self.accent_edge, 130) if self.accent_edge else QColor(T.line), 1))
        p.setBrush(g)
        p.drawRoundedRect(r, self.radius, self.radius)


class IconLabel(QWidget):
    def __init__(self, name, size=18, color=None):
        super().__init__()
        self.name, self.color = name, color
        self.setFixedSize(size, size)

    def set(self, name, color=None):
        self.name, self.color = name, color or self.color
        self.update()

    def paintEvent(self, e):
        if self.name:
            icons.paint(QPainter(self), self.name, QRectF(self.rect()), self.color or T.text2)


class Callout(QWidget):
    """A coloured note: info | warn | error | ok"""

    KIND = {"info": ("info", "accent"), "warn": ("warn", "warn"), "error": ("error", "err"),
            "ok": ("ok", "ok"), "fmcb": ("chip", "violet")}

    def __init__(self, kind, message, title=None):
        super().__init__()
        self.icon_name, col = self.KIND[kind]
        self.color = getattr(T, col)
        self.msg = text(message, 12, role="muted", wrap=True)
        col_ = vbox(spacing=3)
        self.title = text(title or "", 13, 600)
        self.title.setVisible(bool(title))
        col_.addWidget(self.title)
        col_.addWidget(self.msg)
        self.setLayout(hbox(col_, margins=(46, 11, 14, 12)))
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def set(self, message, title=None):
        self.msg.setText(message)
        if title is not None:
            self.title.setText(title)
            self.title.setVisible(bool(title))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(QPen(T.c(self.color, 80), 1))
        p.setBrush(T.c(self.color, 20))
        p.drawRoundedRect(r, 9, 9)
        icons.paint(p, self.icon_name, QRectF(14, 11, 20, 20), self.color)


class KV(QWidget):
    """Aligned label/value rows; values are selectable plain text."""

    def __init__(self, rows=(), label_w=110, mono=True, gap=7):
        super().__init__()
        self.lay = vbox(spacing=gap)
        self.setLayout(self.lay)
        self.label_w, self.mono = label_w, mono
        self._rows = []
        self.lay.addStretch(1)
        self.set(rows)

    def set(self, rows):
        while self._rows:
            w = self._rows.pop()
            self.lay.removeWidget(w)
            w.hide()
            w.deleteLater()
        for row in rows:
            k, v = row[0], row[1]
            col = row[2] if len(row) > 2 else None
            lab = text(k, 12, role="faint")
            lab.setFixedWidth(self.label_w)
            lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            val = text(v, 12, mono=self.mono, wrap=True, select=True, color=col)
            val.setMinimumWidth(40)
            if self.mono:   # share a baseline with the label
                val.setContentsMargins(0, 1, 0, 0)
            h = holder(hbox(lab, val, spacing=10))
            h.layout().setStretch(1, 1)
            self.lay.insertWidget(len(self._rows), h)
            self._rows.append(h)


class Elided(QWidget):
    """Single-line plain text that elides instead of clipping."""

    def __init__(self, s="", px=13, weight=400, color=None, mono=False,
                 mode=Qt.TextElideMode.ElideRight, align=ALIGN_L):
        super().__init__()
        self.s, self.f, self.color, self.mode, self.al = s, T.font(px, weight, mono), color, mode, align
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(QFontMetrics(self.f).height() + 2)

    def setText(self, s):
        self.s = s
        fm = QFontMetrics(self.f)
        self.setToolTip("" if fm.horizontalAdvance(s) <= self.width() else "​" + s)
        self.update()

    def text(self):
        return self.s

    def sizeHint(self):
        return QSize(min(600, QFontMetrics(self.f).horizontalAdvance(self.s) + 2), self.height())

    def minimumSizeHint(self):
        return QSize(30, self.height())

    def event(self, e):
        # Tooltips are auto-detected rich text in Qt: force plain text for untrusted names.
        if e.type() == QEvent.Type.ToolTip and self.s:
            from PySide6.QtWidgets import QToolTip
            if QFontMetrics(self.f).horizontalAdvance(self.s) > self.width():
                QToolTip.showText(e.globalPos(), plain_tip(self.s), self)
            return True
        return super().event(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setFont(self.f)
        p.setPen(QColor(self.color or T.text))
        s = QFontMetrics(self.f).elidedText(self.s, self.mode, self.width())
        p.drawText(QRectF(self.rect()), self.al, s)


def plain_tip(s):
    """Tooltip text that Qt cannot mistake for rich text."""
    esc = (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>"))
    return f"<span style='white-space:nowrap'>{esc}</span>"


class Fade(QVariantAnimation):
    def __init__(self, parent, fn, ms=160):
        super().__init__(parent)
        self.setStartValue(0.0)
        self.setEndValue(1.0)
        self.setDuration(1 if T.reduce_motion else ms)
        self.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.valueChanged.connect(fn)
