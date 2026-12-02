"""Dual-pane transfer view and the conflict prompt."""

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QListView, QSizePolicy, QStackedWidget, \
    QStyle, QStyledItemDelegate, QWidget

from ..util import NameError_, check_name, clean, fmt_kb, fmt_time
from .contents import SAVE, _DragSource, paint_thumb
from .overlay import Sheet, scroll
from .theme import ALIGN_L, ALIGN_R, T, restyle
from .widgets import AA, Button, Combo, Elided, IconLabel, Panel, Segmented, Skeleton, StatePage, \
    capacity_color, hbox, holder, paint_bar, paint_pill, paint_stage, text, vbox


class ListModel(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.rows = []

    def set(self, dev):
        self.beginResetModel()
        self.rows = sorted(dev.saves, key=lambda s: (s.title.lower(), s.title2.lower())) if dev else []
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, i):
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def data(self, i, role):
        if not i.isValid() or i.row() >= len(self.rows):
            return None
        s = self.rows[i.row()]
        return s if role == SAVE else s.title if role == Qt.ItemDataRole.DisplayRole else None


class ListDelegate(QStyledItemDelegate):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane

    def sizeHint(self, o, i):
        return QSize(100, 60)

    def paint(self, p, opt, idx):
        s = idx.data(SAVE)
        if s is None:
            return
        p.save()
        p.setRenderHint(AA)
        r = QRectF(opt.rect).adjusted(8, 2, -8, -2)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hot = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        if sel:
            p.setPen(QPen(T.c(T.accent, 190), 1.2))
            p.setBrush(T.c(T.accent, 50))
            p.drawRoundedRect(r, 9, 9)
        elif hot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.c(T.text2, 18))
            p.drawRoundedRect(r, 9, 9)
        paint_thumb(p, QRectF(r.x() + 7, r.y() + 5, 46, 46), s)
        size = fmt_kb(s.kb)
        fm = T.font(12, mono=True)
        zw = QFontMetrics(fm).horizontalAdvance(size)
        other = self.pane.other_names()
        dup = s.name in other
        w = r.width() - 66 - zw - 22
        f = T.font(13, 600)
        p.setFont(f)
        p.setPen(QColor(T.text))
        dw = 0
        if dup:
            dw = QFontMetrics(T.font(11, 600)).horizontalAdvance("On both") + 24
        title = QFontMetrics(f).elidedText(s.title, Qt.TextElideMode.ElideRight, int(w - dw))
        p.drawText(QRectF(r.x() + 64, r.y() + 8, w, 20), ALIGN_L, title)
        if dup:
            paint_pill(p, r.x() + 64 + QFontMetrics(f).horizontalAdvance(title) + 8, r.y() + 9, 18,
                       "On both", T.warn)
        f = T.font(12)
        p.setFont(f)
        p.setPen(QColor(T.text2))
        sub = " · ".join(filter(None, (s.title2, s.region))) or clean(s.name)
        p.drawText(QRectF(r.x() + 64, r.y() + 29, w, 18), ALIGN_L,
                   QFontMetrics(f).elidedText(sub, Qt.TextElideMode.ElideRight, int(w)))
        p.setFont(fm)
        p.setPen(QColor(T.text2))
        p.drawText(QRectF(r.right() - zw - 14, r.y(), zw + 4, r.height()), ALIGN_R, size)
        if opt.state & QStyle.StateFlag.State_HasFocus and self.pane.list.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(T.c(T.cyan, 220), 1.5))
            p.drawRoundedRect(r, 9, 9)
        p.restore()


class PaneList(_DragSource, QListView):
    def __init__(self, pane):
        super().__init__()
        self.owner = pane
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        paint_stage(p, QRectF(self.viewport().rect()), strong=False)
        p.end()
        super().paintEvent(e)

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self.viewport().update()


class CapacityPreview(QWidget):
    """Used, plus what the pending selection would add."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.dev, self.extra = None, 0

    def set(self, dev, extra):
        self.dev, self.extra = dev, extra
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        d = self.dev
        if d is None or not d.total_kb or d.free_kb is None:
            return
        frac = d.used_kb / d.total_kb
        r = QRectF(14, 8, self.width() - 28, 8)
        over = self.extra > d.free_kb
        if self.extra:
            paint_bar(p, r, min(1, frac + self.extra / d.total_kb), T.err if over else T.ok, glow=False)
            paint_bar(p, QRectF(r.x(), r.y(), r.width(), r.height()), None, track="transparent")
            w = max(8, r.width() * frac)
            paint_bar(p, QRectF(r.x(), r.y(), w, r.height()), 1.0, capacity_color(frac), glow=False)
        else:
            paint_bar(p, r, frac, capacity_color(frac))
        p.setFont(T.font(12, mono=True))
        p.setPen(QColor(T.text2))
        p.drawText(QRectF(14, 20, r.width(), 20), ALIGN_L, f"{fmt_kb(d.free_kb)} free of {fmt_kb(d.total_kb)}")
        if self.extra:
            p.setPen(QColor(T.err if over else T.ok))
            p.drawText(QRectF(14, 20, r.width(), 20), ALIGN_R,
                       "does not fit" if over else f"+{fmt_kb(self.extra)}")


class Pane(QWidget):
    changed = Signal()
    dropped = Signal(object)

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.dev = None
        self.combo = Combo()
        self.combo.activated.connect(self._picked)
        self.model = ListModel()
        self.list = PaneList(self)
        self.list.setModel(self.model)
        self.list.setItemDelegate(ListDelegate(self))
        self.list.selectionModel().selectionChanged.connect(lambda *_: self.changed.emit())
        self.state = StatePage()
        self.skel = Skeleton("rows")
        self.stack = QStackedWidget()
        for w in (self.list, self.state, self.skel):
            self.stack.addWidget(w)
        self.cap = CapacityPreview()
        self.info = Elided("", 12, color=T.text3)
        self.lay = vbox(hbox(self.combo, margins=(12, 12, 12, 6)),
                        hbox(self.info, margins=(16, 0, 16, 4)), self.stack, self.cap, spacing=0)
        self.setLayout(self.lay)
        self.setMinimumWidth(300)

    def other_names(self):
        o = self.view.right if self is self.view.left else self.view.left
        return {s.name for s in o.dev.saves} if o.dev else set()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        p.setPen(QPen(QColor(T.line2), 1))
        p.setBrush(QColor(T.bg2))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 12, 12)

    def selected_saves(self):
        return [self.model.rows[r] for r in sorted({i.row() for i in self.list.selectedIndexes()})]

    def _picked(self, i):
        self.set_device(self.view.studio.device(self.combo.itemData(i)))

    def fill(self):
        self.combo.blockSignals(True)
        self.combo.clear()
        for d in self.view.studio.devices:
            self.combo.addItem(d.name if len(d.name) < 44 else d.name[:43] + "…", d.key)
        if self.dev in self.view.studio.devices:
            self.combo.setCurrentIndex(self.combo.findData(self.dev.key))
        self.combo.blockSignals(False)

    def set_device(self, dev):
        self.dev = dev
        self.combo.setCurrentIndex(self.combo.findData(dev.key) if dev else -1)
        self.reload()

    def reload(self):
        keep = {s.fingerprint for s in self.selected_saves()}
        self.model.set(self.dev)
        for i, s in enumerate(self.model.rows):
            if s.fingerprint in keep:
                self.list.selectionModel().select(self.model.index(i),
                                                  self.list.selectionModel().SelectionFlag.Select)
        d = self.dev
        if d is None:
            self.state.set("card", "Nothing to show", "Open another image to copy saves between two cards.")
            self.stack.setCurrentWidget(self.state)
        elif d.saves:
            self.stack.setCurrentWidget(self.list)
        elif d.content == "loading":
            self.stack.setCurrentWidget(self.skel)
        else:
            t = "Empty card" if d.content == "ready" else d.badge[1]
            self.state.set("card", t, d.error.text if d.error else "Saves copied here will appear in this list."
                           if d.content == "ready" else "")
            self.stack.setCurrentWidget(self.state)
        if d:
            kind, label = d.badge
            self.info.setText(f"{label}   {len(d.saves)} saves" + (f"   {d.card_id}" if d.card_id and d.is_hw else ""))
        else:
            self.info.setText("")
        self.changed.emit()


class TransferView(QWidget):
    request = Signal(object, list, object, bool)     # src, saves, dst, move
    closed = Signal()
    open_clicked = Signal()

    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.left, self.right = Pane(self), Pane(self)
        self.b = {}
        mid = vbox(None, spacing=8)
        for key, label, icon, kind in (("cr", "Copy", "arrow_r", "primary"), ("mr", "Move", "arrow_r", "secondary"),
                                       ("cl", "Copy", "arrow_l", "primary"), ("ml", "Move", "arrow_l", "secondary")):
            b = Button(label, icon, kind)
            b.setFixedWidth(104)
            b.setToolTip({"c": "Copy", "m": "Move (copy, verify, then delete)"}[key[0]] +
                         (" to the right" if key[1] == "r" else " to the left"))
            b.clicked.connect(lambda _=False, k=key: self._go(k))
            self.b[key] = b
            mid.addWidget(b)
            if key == "mr":
                mid.addSpacing(26)
        mid.addStretch(1)
        self.hint = text("", 12, role="faint", wrap=True)
        close = Button("Close view", "close", "secondary")
        close.clicked.connect(self.closed)
        opn = Button("Open image", "folder", "ghost")
        opn.clicked.connect(self.open_clicked)
        head = hbox(IconLabel("transfer", 20, T.cyan), text("Transfer saves", 18, 600), 10, self.hint, opn, close,
                    margins=(20, 12, 16, 12), spacing=10)
        head.setStretch(3, 1)
        row = hbox(self.left, holder(mid), self.right, margins=(20, 0, 20, 18), spacing=16)
        row.setStretch(0, 1)
        row.setStretch(2, 1)
        self.setLayout(vbox(head, spacing=0))
        self.layout().addLayout(row, 1)
        for p in (self.left, self.right):
            p.changed.connect(self._sync)
        self.left.dropped.connect(lambda m: self._drop(m, self.left))
        self.right.dropped.connect(lambda m: self._drop(m, self.right))
        studio.op_finished.connect(lambda op: self._sync())
        studio.op_started.connect(lambda op: self._sync())

    def open(self, dev, other=None):
        devs = self.studio.devices
        self.left.fill()
        self.right.fill()
        self.left.set_device(dev or devs[0])
        usable = [d for d in devs if d is not self.left.dev and d.usable]
        self.right.set_device(other if other in devs and other is not self.left.dev else usable[0] if usable else None)

    def device_changed(self, dev):
        for p in (self.left, self.right):
            if p.dev is dev:
                p.reload()
            else:
                p.list.viewport().update()

    def save_changed(self, s):
        self.left.list.viewport().update()
        self.right.list.viewport().update()

    def devices_changed(self):
        for p in (self.left, self.right):
            if p.dev not in self.studio.devices:
                p.dev = None
            p.fill()
            if p.dev is None:
                others = [d for d in self.studio.devices
                          if d is not (self.right if p is self.left else self.left).dev]
                p.set_device(others[0] if others else None)

    def _sync(self):
        l, r = self.left, self.right
        sl, sr = l.selected_saves(), r.selected_saves()
        ok = l.dev and r.dev and l.dev is not r.dev and not self.studio.busy
        for k, sel, src, dst in (("cr", sl, l, r), ("mr", sl, l, r), ("cl", sr, r, l), ("ml", sr, r, l)):
            self.b[k].setEnabled(bool(ok and sel and dst.dev.usable and all(s.valid for s in sel)
                                      and not (dst.dev.mount and dst.dev.mount.ro)
                                      and not (k[0] == "m" and src.dev.mount and src.dev.mount.ro)))
        l.cap.set(l.dev, sum(s.kb for s in sr))
        r.cap.set(r.dev, sum(s.kb for s in sl))
        self.hint.setText("Both sides show the same card. Choose another one on one side."
                          if l.dev and l.dev is r.dev else
                          "Drag saves across, or select them and use the buttons.")

    def _go(self, k):
        src, dst = (self.left, self.right) if k[1] == "r" else (self.right, self.left)
        sel = src.selected_saves()
        if sel and src.dev and dst.dev and src.dev is not dst.dev:
            self.request.emit(src.dev, sel, dst.dev, k[0] == "m")

    def _drop(self, mime, pane):
        self.pane_drop.emit(mime, pane.dev)

    pane_drop = Signal(object, object)


class ConflictRow(Panel):
    changed = Signal()

    def __init__(self, title, name, src, dst, taken):
        super().__init__(margins=(14, 10, 14, 10), radius=10)
        self.name, self.taken = name, taken
        self.seg = Segmented([("skip", "Skip", None), ("replace", "Replace", None), ("rename", "Keep both", None)],
                             "skip", 32)
        self.seg.changed.connect(self._set)
        self.edit = QLineEdit(self._suggest())
        self.edit.setFont(T.font(12, mono=True))
        self.edit.setMaxLength(32)
        self.edit.hide()
        self.edit.textChanged.connect(self._check)
        t = Elided(title, 13, 600)
        self.lay.setSpacing(4)
        self.lay.addLayout(hbox(t, self.seg, spacing=12))
        self.lay.addWidget(Elided(clean(name), 12, color=T.text3, mono=True))
        self.lay.addWidget(text(f"new        {fmt_kb(src[0]):>9}   {fmt_time(src[1])}", 12, mono=True, role="muted"))
        self.lay.addWidget(text(f"existing   {fmt_kb(dst[0]):>9}   {fmt_time(dst[1])}", 12, mono=True, role="muted"))
        self.lay.addWidget(self.edit)
        self._check()

    def _suggest(self):
        for i in range(2, 100):
            n = self.name[:32 - len(f"-{i}")] + f"-{i}"
            if n not in self.taken:
                return n
        return ""

    def _set(self, v):
        self.seg.set(v)
        self.edit.setVisible(v == "rename")
        self.accent_edge = T.err if v == "replace" else None
        self.update()
        self._check()

    def ok(self):
        if self.seg.value != "rename":
            return True
        try:
            return check_name(self.edit.text()) not in self.taken
        except NameError_:
            return False

    def _check(self, *_):
        bad = not self.ok()
        if self.edit.property("bad") != bad:
            self.edit.setProperty("bad", bad)
            restyle(self.edit)
        self.changed.emit()


class ConflictSheet(Sheet):
    """One decision per save that already exists. Nothing is pre-selected to be replaced."""

    decided = Signal(dict)       # name -> ("skip"|"replace"|"rename", new name)

    def __init__(self, dst_label, conflicts, taken):
        n = len(conflicts)
        super().__init__("Already on the destination" if n == 1 else f"{n} saves are already on the destination",
                         f"Decide what to do on {dst_label}.", "copy", T.warn, 640,
                         min(560, 224 + 136 * n))
        self.rows = []
        col = vbox(spacing=10, margins=(0, 0, 6, 0))
        for title, name, src, dst in conflicts:
            r = ConflictRow(title, name, src, dst, taken)
            r.changed.connect(self._check)
            self.rows.append(r)
            col.addWidget(r)
        col.addStretch(1)
        self.body.addWidget(scroll(holder(col)), 1)
        if n > 1:
            for label, v in (("Skip all", "skip"), ("Replace all", "replace"), ("Keep both for all", "rename")):
                self.add_button(Button(label, None, "ghost", "s"), lambda v=v: self._all(v))
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Continue", None, "primary"), self._go)
        self._fired = False
        self._check()

    def _all(self, v):
        for r in self.rows:
            r._set(v)

    def _check(self):
        if hasattr(self, "b_ok"):
            names = [r.edit.text() for r in self.rows if r.seg.value == "rename"]
            self.b_ok.setEnabled(all(r.ok() for r in self.rows) and len(set(names)) == len(names))

    def _go(self):
        if self._fired or not self.is_open or not all(r.ok() for r in self.rows):
            return
        self._fired = True
        self.close_now()
        self.decided.emit({r.name: (r.seg.value, r.edit.text()) for r in self.rows})


