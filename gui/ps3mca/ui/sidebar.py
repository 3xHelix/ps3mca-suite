"""Devices: one slot tile per card or image."""

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ..util import SAVE_EXTS, fmt_bytes, fmt_kb
from . import icons
from .theme import ALIGN_L, T
from .widgets import AA, Button, badge_color, capacity_color, caption, focus_ring, glow_rect, hbox, \
    paint_bar, paint_card, paint_pro2, paint_pill, vbox

MIME = "application/x-ps3mca-saves"


class SlotTile(QWidget):
    manage = Signal(object)             # the screen of a MemCard Pro2 was clicked
    _screen, _hot = None, False
    clicked = Signal(object)
    menu = Signal(object, object)
    activated = Signal(object)
    closing = Signal(object)
    dropped = Signal(object, object)
    arrow = Signal(object, int)

    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.selected = False
        self.drop_hot = False
        self.setFixedHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setAccessibleName(dev.name)
        self._spin = QTimer(self, interval=60)
        self._spin.timeout.connect(self.update)
        dev.changed.connect(self._changed)
        self._changed()

    def _changed(self):
        run = self.dev.badge[0] == "busy" and not T.reduce_motion
        if run != self._spin.isActive():
            self._spin.start() if run else self._spin.stop()
        self.setAccessibleDescription(self.dev.badge[1])
        self.update()

    def set_selected(self, on):
        if on != self.selected:
            self.selected = on
            self.update()

    def _close_rect(self):
        return QRectF(self.width() - 30, 8, 20, 20)

    def subtitle(self):
        d = self.dev
        if d.sd:
            return f"PRO2 SD · {d.sd.id}-{d.sd.channel}"
        if not d.is_hw:
            mb = "PS1 128 KB" if d.ps1 else f"{d.info.nominal_mb} MB" if d.info and d.info.nominal_mb else "image"
            return f"{mb} · {d.info.format if d.info else '…'}"
        if d.presence == "no_adaptor":
            return "Plug in the USB adaptor"
        if d.presence == "empty":
            return "Insert a memory card"
        if d.presence == "foreign":
            return "Used by another program"
        if d.presence == "not_ready":
            return "No card ready"
        if d.presence == "sd":
            m = d.msd or {}
            size = fmt_bytes(m["bytes"]) if isinstance(m.get("bytes"), int) else ""
            return " · ".join(x for x in ("microSD adapter", str(m.get("fs") or ""), size) if x)
        if d.ps1:
            return "PS1 memory card · 128 KB"
        if d.info and d.info.mmce == "bridge":
            return f"Acting as the adaptor · {d.info.size_text}"      # its name says what it is
        if d.info and d.info.maker in ("mmce", "third-party"):
            return f"{d.info.maker_text} · {d.info.size_text}"
        if d.card_id:
            return d.card_id
        return "Memory card" if not d.info else "PS2 memory card"

    def paintEvent(self, e):
        d = self.dev
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(6, 4, -6, -4)
        kind, label = d.badge
        active = d.usable and kind != "off"
        tint = T.accent if active else T.text3
        if kind in ("rw", "error"):
            tint = badge_color(kind)
        hot = self.underMouse()
        if self.selected:
            glow_rect(p, r, 12, T.accent, spread=6, alpha=60)
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        if self.selected:
            g.setColorAt(0, QColor("#14274a"))
            g.setColorAt(1, QColor("#0e1a31"))
        else:
            g.setColorAt(0, QColor("#131f34" if hot else "#0f1929"))
            g.setColorAt(1, QColor("#0e1728" if hot else "#0c1422"))
        edge = T.c(T.accent, 190) if self.selected or self.drop_hot else \
            QColor("#26385a" if hot else T.line)
        p.setPen(QPen(edge, 1.6 if self.drop_hot else 1.1))
        p.setBrush(g)
        p.drawRoundedRect(r, 12, 12)
        # The slot the card sits in.
        slot = QRectF(r.x() + 12, r.y() + 12, 52, 58)
        rg = QRadialGradient(slot.center(), 46)
        rg.setColorAt(0, T.c(tint, 70 if self.selected else 34))
        rg.setColorAt(1, T.c(tint, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(rg)
        p.drawEllipse(slot.center(), 46, 42)
        mb = str(d.info.nominal_mb) if d.info and d.info.nominal_mb else None
        if d.is_pro2:
            self._screen = paint_pro2(p, QRectF(slot.x() + 6, slot.y(), 40, 57), tint, hover=self._hot, label=False)
        elif d.is_hw and not d.usable:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(T.c(T.text3, 130), 1.2, Qt.PenStyle.DashLine))
            from .widgets import card_path
            p.drawPath(card_path(QRectF(slot.x() + 5, slot.y() + 1, 42, 56)))
        else:
            paint_card(p, QRectF(slot.x() + 5, slot.y() + 1, 42, 56), tint,
                       image=not d.is_hw, label=mb)
        x = slot.right() + 12
        w = r.right() - x - 10
        closable = not d.is_hw and (hot or self.hasFocus())
        f = T.font(13, 600)
        p.setFont(f)
        p.setPen(QColor(T.text if active or not d.is_hw else T.text2))
        nm = QFontMetrics(f).elidedText(d.name, Qt.TextElideMode.ElideMiddle,
                                        int(w - (18 if closable else 0)))
        p.drawText(QRectF(x, r.y() + 10, w, 20), ALIGN_L, nm)
        sub = self.subtitle()
        f = T.font(11, 400, mono=bool(d.card_id and d.is_hw and sub == d.card_id))
        p.setFont(f)
        p.setPen(QColor(T.text3))
        p.drawText(QRectF(x, r.y() + 29, w, 17), ALIGN_L,
                   QFontMetrics(f).elidedText(sub, Qt.TextElideMode.ElideRight, int(w)))
        c = badge_color(kind)
        pw = paint_pill(p, x, r.y() + 50, 20, label, c, dot=kind != "busy",
                        font=T.font(11, 600))
        if kind == "busy":
            icons.round_dots(p, QPointF(x + pw + 14, r.y() + 60), 6, 8, T.accent,
                             time.monotonic() % 1.0 if not T.reduce_motion else 0)
        elif d.fmcb:
            paint_pill(p, x + pw + 6, r.y() + 50, 20, "FMCB", T.violet, filled=False)
        if d.used_kb is not None and d.total_kb:
            frac = d.used_kb / d.total_kb
            txt = f"{fmt_kb(d.free_kb)} free"
            f = T.font(11, 400, mono=True)
            tw = QFontMetrics(f).horizontalAdvance(txt)
            bar = QRectF(r.x() + 14, r.bottom() - 15, r.width() - 28 - tw - 12, 5)
            paint_bar(p, bar, frac, capacity_color(frac), track="#050912", glow=self.selected)
            p.setFont(f)
            p.setPen(QColor(T.text2))
            p.drawText(QRectF(bar.right() + 12, bar.center().y() - 9, tw + 2, 18), ALIGN_L, txt)
        else:
            paint_bar(p, QRectF(r.x() + 14, r.bottom() - 15, r.width() - 28, 5), None, track="#050912")
        if closable:
            icons.paint(p, "close", self._close_rect().adjusted(2, 2, -2, -2), T.text2, 1.8)
        if self.hasFocus():
            focus_ring(p, r, 12)

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        if self._hot:
            self._hot = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
    focusInEvent = focusOutEvent = enterEvent

    def _on_screen(self, pos):
        return self.dev.is_pro2 and self._screen is not None and self._screen.adjusted(-4, -4, 4, 4).contains(pos)

    def mouseMoveEvent(self, e):
        hot = self._on_screen(e.position())
        if hot != self._hot:
            self._hot = hot
            self.setCursor(Qt.CursorShape.PointingHandCursor if hot else Qt.CursorShape.ArrowCursor)
            self.setToolTip("Manage this MemCard Pro2 (Ctrl+Shift+P)" if hot else "")
            self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            if self._on_screen(e.position()):
                self.clicked.emit(self.dev)
                self.manage.emit(self.dev)
            elif not self.dev.is_hw and self._close_rect().contains(e.position()):
                self.closing.emit(self.dev)
            else:
                self.clicked.emit(self.dev)

    def mouseDoubleClickEvent(self, e):
        self.activated.emit(self.dev)

    def contextMenuEvent(self, e):
        self.clicked.emit(self.dev)
        self.menu.emit(self.dev, e.globalPos())

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.dev)
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.arrow.emit(self.dev, 1 if k == Qt.Key.Key_Down else -1)
        elif k == Qt.Key.Key_Delete and not self.dev.is_hw:
            self.closing.emit(self.dev)
        else:
            super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        m = e.mimeData()
        if m.hasFormat(MIME) or any(u.toLocalFile().lower().endswith(SAVE_EXTS) for u in m.urls()):
            self.drop_hot = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.drop_hot = False
        self.update()

    def dropEvent(self, e):
        self.dragLeaveEvent(None)
        e.acceptProposedAction()
        self.dropped.emit(self.dev, e.mimeData())


class Sidebar(QWidget):
    manage_pro2 = Signal()
    selected = Signal(object)
    menu = Signal(object, object)
    open_clicked = Signal()
    new_clicked = Signal()
    close_device = Signal(object)
    dropped = Signal(object, object)
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setFixedWidth(284)
        self.setAcceptDrops(True)
        self.tiles = {}
        self.current = None
        self.col = QVBoxLayout()
        self.col.setContentsMargins(6, 2, 6, 8)
        self.col.setSpacing(2)
        self.col.addStretch(1)
        inner = QWidget()
        inner.setLayout(self.col)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QScrollArea.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setWidget(inner)
        sc.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll = sc
        inner.setAutoFillBackground(False)
        sc.viewport().setAutoFillBackground(False)
        add = Button("Open image", "folder", "secondary")
        new = Button("New", "plus", "secondary", tip="Create a blank image")
        add.clicked.connect(self.open_clicked)
        new.clicked.connect(self.new_clicked)
        row = hbox(add, new, margins=(14, 10, 14, 14), spacing=8)
        row.setStretch(0, 3)
        row.setStretch(1, 2)
        head = hbox(caption("Devices"), None, margins=(18, 14, 12, 4))
        self.setLayout(vbox(head, sc, row, spacing=0))

    def add(self, dev):
        t = SlotTile(dev)
        # Adaptors first, then images, each in the order they came.
        at = sum(1 for x in self.tiles.values() if x.dev.is_hw) if dev.is_hw else self.col.count() - 1
        self.tiles[dev.key] = t
        self.col.insertWidget(at, t)
        t.clicked.connect(self.select)
        t.manage.connect(lambda _d: self.manage_pro2.emit())
        t.menu.connect(self.menu)
        t.closing.connect(self.close_device)
        t.dropped.connect(self.dropped)
        t.arrow.connect(self._arrow)

    def remove(self, dev):
        t = self.tiles.pop(dev.key, None)
        if t:
            t.hide()
            t.deleteLater()
        if self.current is dev:
            self.current = None

    def select(self, dev):
        self.current = dev
        for t in self.tiles.values():
            t.set_selected(t.dev is dev)
        self.selected.emit(dev)

    def _arrow(self, dev, step):
        keys = sorted(self.tiles, key=lambda k: self.col.indexOf(self.tiles[k]))      # as shown
        i = keys.index(dev.key) + step
        if 0 <= i < len(keys):
            t = self.tiles[keys[i]]
            t.setFocus()
            self.select(t.dev)
            self.scroll.ensureWidgetVisible(t)

    def paintEvent(self, e):
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, QColor("#0a111f"))
        g.setColorAt(1, QColor("#080e1a"))
        p.fillRect(self.rect(), g)
        p.fillRect(QRectF(self.width() - 1, 0, 1, self.height()), QColor(T.line))

    def dragEnterEvent(self, e):
        if any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.files_dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def sizeHint(self):
        return QSize(284, 600)
