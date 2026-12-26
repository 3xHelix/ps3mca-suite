"""Contents: the icon-grid stage and the table, over one shared selection."""

import json

from PySide6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QMimeData, \
    QModelIndex, QPoint, QPointF, QRect, QRectF, QSize, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFontMetrics, QLinearGradient, QPainter, QPen, QPixmap, \
    QRadialGradient
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QListView, QStackedWidget, QStyle, \
    QStyledItemDelegate, QTableView, QWidget

from ..util import clean, fmt_date, fmt_kb, fmt_time
from . import icons
from .sidebar import MIME
from .theme import ALIGN_L, ALIGN_R, T
from .widgets import AA, Pill, Search, Segmented, Skeleton, StatePage, glow_rect, hbox, \
    holder, paint_pill, paint_stage, text, vbox

COLS = ["", "Title", "Region", "Product code", "Identifier", "Size", "Modified"]
KIND_ICON = {"save": "save", "system": "system", "app": "app", "folder": "folder"}
KIND_COLOR = {"save": "accent", "system": "text2", "app": "violet", "folder": "warn"}
SAVE = Qt.ItemDataRole.UserRole + 1


class SaveModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.dev = None
        self.rows = []

    def set_device(self, dev):
        self.beginResetModel()
        self.dev, self.rows = dev, list(dev.saves) if dev else []
        self.endResetModel()

    def save_changed(self, save):
        for i, s in enumerate(self.rows):
            if s is save:
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLS) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLS)

    def headerData(self, i, o, role):
        if o == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLS[i]
        return None

    def flags(self, i):
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def data(self, i, role):
        if not i.isValid() or i.row() >= len(self.rows):
            return None
        s = self.rows[i.row()]
        if role == SAVE:
            return s
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return [s.title, " ".join(filter(None, (s.title, s.title2))), s.region, s.code,
                    clean(s.name), fmt_kb(s.kb), fmt_time(s.modified)][i.column()]
        return None


class SaveProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.needle = ""
        self.setDynamicSortFilter(True)

    def set_needle(self, s):
        self.needle = s.strip().lower()
        self.invalidate()

    def filterAcceptsRow(self, row, parent):
        s = self.sourceModel().rows[row]
        hay = f"{s.title} {s.title2} {s.name} {s.code} {s.region}".lower()
        return all(w in hay for w in self.needle.split())

    def lessThan(self, a, b):
        x, y = self.sourceModel().rows[a.row()], self.sourceModel().rows[b.row()]

        def k(s):
            return [s.kind, (s.title.lower(), s.title2.lower()), s.region, s.code, s.name, s.kb,
                    s.modified][a.column()]
        kx, ky = k(x), k(y)
        return (kx, x.name) < (ky, y.name)


def paint_glyph(p, rect, save, t=0.0):
    """The stand-in for saves without a usable 3D icon."""
    r = QRectF(rect)
    col = getattr(T, KIND_COLOR.get(save.kind, "accent"))
    s = r.width()
    box = r.adjusted(s * .13, s * .13, -s * .13, -s * .13)
    g = QLinearGradient(box.topLeft(), box.bottomRight())
    g.setColorAt(0, T.c(col, 70))
    g.setColorAt(1, T.c(col, 14))
    p.setPen(QPen(T.c(col, 120), 1.2))
    p.setBrush(g)
    p.drawRoundedRect(box, s * .16, s * .16)
    icons.paint(p, KIND_ICON.get(save.kind, "save"), box.adjusted(s * .16, s * .16, -s * .16, -s * .16),
                col, 1.5)


def paint_thumb(p, rect, save):
    r = QRectF(rect)
    if save.thumb is not None:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(r, save.thumb)
    elif save.icon_state == "wait":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.c(T.text2, 26))
        k = r.width() * .16
        p.drawRoundedRect(r.adjusted(k, k, -k, -k), 14, 14)
    else:
        paint_glyph(p, r, save)


class GridDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def sizeHint(self, opt, idx):
        return self.view.gridSize()

    def paint(self, p, opt, idx):
        s = idx.data(SAVE)
        if s is None:
            return
        p.save()
        p.setRenderHint(AA)
        full = QRectF(opt.rect)
        w = min(156.0, full.width() - 8)
        r = QRectF(full.center().x() - w / 2, full.y() + 6, w, full.height() - 12)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hot = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        foc = bool(opt.state & QStyle.StateFlag.State_HasFocus) and self.view.hasFocus()
        ic = QRectF(r.center().x() - 46, r.y() + 10, 92, 92)
        if sel:
            glow_rect(p, r, 14, T.accent, spread=10, alpha=80)
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            g.setColorAt(0, T.c(T.accent, 66))
            g.setColorAt(1, T.c(T.accent, 20))
            p.setPen(QPen(T.c(T.cyan, 200), 1.4))
            p.setBrush(g)
            p.drawRoundedRect(r, 14, 14)
        elif hot:
            p.setPen(QPen(T.c(T.text2, 40), 1))
            p.setBrush(T.c(T.text2, 18))
            p.drawRoundedRect(r, 14, 14)
        # Floor light under the icon.
        rg = QRadialGradient(QPointF(0, 0), 46)
        rg.setColorAt(0, T.c(T.cyan if sel else T.accent, 120 if sel else 46))
        rg.setColorAt(1, T.c(T.accent, 0))
        p.save()
        p.translate(ic.center().x(), ic.bottom() - 2)
        p.scale(1, .26)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(rg)
        p.drawEllipse(QPointF(0, 0), 46, 46)
        p.restore()
        paint_thumb(p, ic.adjusted(-4, -4, 4, 4) if sel else ic, s)
        f = T.font(13, 600)
        p.setFont(f)
        p.setPen(QColor(T.text))
        fm = QFontMetrics(f)
        tw = int(r.width() - 16)
        p.drawText(QRectF(r.x() + 8, ic.bottom() + 8, tw, 18), Qt.AlignmentFlag.AlignCenter,
                   fm.elidedText(s.title, Qt.TextElideMode.ElideRight, tw))
        f = T.font(12)
        p.setFont(f)
        p.setPen(QColor(T.text2))
        sub = s.title2 or (clean(s.name) if s.title1 or s.kind != "save" else s.code)
        p.drawText(QRectF(r.x() + 8, ic.bottom() + 26, tw, 17), Qt.AlignmentFlag.AlignCenter,
                   QFontMetrics(f).elidedText(sub, Qt.TextElideMode.ElideRight, tw))
        f = T.font(11, mono=True)
        p.setFont(f)
        p.setPen(QColor("#9fc4ee" if sel else T.text3))
        meta = fmt_kb(s.kb) + (f"  {s.region}" if s.region else "")
        p.drawText(QRectF(r.x() + 4, ic.bottom() + 45, r.width() - 8, 16),
                   Qt.AlignmentFlag.AlignCenter, meta)
        if s.protected:
            icons.paint(p, "lock", QRectF(r.right() - 25, r.y() + 9, 15, 15), T.warn, 1.8)
        if not s.valid:
            icons.paint(p, "warn", QRectF(r.x() + 10, r.y() + 9, 15, 15), T.err, 1.8)
        if foc:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#ffffff") if sel else QColor(T.cyan), 1.6,
                          Qt.PenStyle.SolidLine if sel else Qt.PenStyle.DashLine))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 13, 13)
        p.restore()


class _DragSource:
    """Shared by both views: start drags carrying names, never file data."""

    def startDrag(self, actions):
        saves = self.owner.selected_saves()
        dev = self.owner.dev
        if not saves or dev is None:
            return
        m = QMimeData()
        m.setData(MIME, json.dumps({"key": dev.key, "generation": dev.generation,
                                    "names": [s.name for s in saves]}).encode())
        d = QDrag(self)
        d.setMimeData(m)
        pm = QPixmap(150, 88)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(AA)
        for i, s in enumerate(saves[:3][::-1]):
            paint_thumb(p, QRectF(10 + i * 26, 2, 64, 64), s)
        paint_pill(p, 10, 66, 20, f"{len(saves)} save{'s' if len(saves) != 1 else ''}", T.cyan)
        p.end()
        d.setPixmap(pm)
        d.setHotSpot(QPoint(40, 40))
        d.exec(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, e):
        m = e.mimeData()
        if m.hasFormat(MIME) and e.source() is not self or \
                any(u.isLocalFile() for u in m.urls()):
            e.acceptProposedAction()
        else:
            e.ignore()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        e.acceptProposedAction()
        self.owner.dropped.emit(e.mimeData())


class Grid(_DragSource, QListView):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setItemDelegate(GridDelegate(self))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("Saves")
        self._bg = None
        self.setGridSize(QSize(164, 182))

    def resizeEvent(self, e):
        self.fit()
        self._bg = None
        super().resizeEvent(e)

    def fit(self):
        # Reserve the scroll bar so that its appearance cannot cost a column.
        w = self.width() - 24
        n = max(1, w // 164)
        count = self.model().rowCount() if self.model() else 0
        # Spread a full row, but never scatter a handful of saves across a wide stage.
        gw = w // n
        if count and count < n:
            gw = min(gw, 190)
        if self.gridSize().width() != gw:
            self.setGridSize(QSize(gw, 184))

    def paintEvent(self, e):
        vp = self.viewport()
        dpr = self.devicePixelRatioF()
        if self._bg is None or self._bg.deviceIndependentSize().toSize() != vp.size():
            self._bg = QPixmap(vp.size() * dpr)
            self._bg.setDevicePixelRatio(dpr)
            q = QPainter(self._bg)
            paint_stage(q, QRectF(0, 0, vp.width(), vp.height()))
            q.end()
        p = QPainter(vp)
        p.drawPixmap(0, 0, self._bg)
        p.end()
        super().paintEvent(e)

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        self.viewport().update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.clearSelection()
        else:
            super().keyPressEvent(e)


class RowDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def paint(self, p, opt, idx):
        s = idx.data(SAVE)
        if s is None:
            return
        p.save()
        p.setRenderHint(AA)
        r = QRectF(opt.rect)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hov = self.view.hover_row == idx.row()
        col = idx.column()
        if sel:
            p.fillRect(r, T.c(T.accent, 46))
            if col == 0:
                p.fillRect(QRectF(r.x(), r.y(), 3, r.height()), QColor(T.cyan))
        elif hov:
            p.fillRect(r, T.c(T.text2, 14))
        elif idx.row() % 2:
            p.fillRect(r, T.c(T.text2, 6))
        p.fillRect(QRectF(r.x(), r.bottom() - .5, r.width(), 1), T.c(T.line, 160))
        tr = r.adjusted(10, 0, -8, 0)
        if col == 0:
            paint_thumb(p, QRectF(r.center().x() - 18, r.center().y() - 18, 36, 36), s)
        elif col == 1:
            has2 = bool(s.title2)
            f = T.font(13, 600)
            p.setFont(f)
            p.setPen(QColor(T.text))
            p.drawText(QRectF(tr.x(), r.y() + (5 if has2 else 0), tr.width(),
                              20 if has2 else r.height()), ALIGN_L,
                       QFontMetrics(f).elidedText(s.title, Qt.TextElideMode.ElideRight, int(tr.width())))
            if has2:
                f = T.font(12)
                p.setFont(f)
                p.setPen(QColor(T.text2))
                p.drawText(QRectF(tr.x(), r.y() + 24, tr.width(), 17), ALIGN_L,
                           QFontMetrics(f).elidedText(s.title2, Qt.TextElideMode.ElideRight, int(tr.width())))
        elif col == 2:
            if s.region:
                paint_pill(p, tr.x(), r.center().y() - 10, 20, s.region.split(" ")[0], T.text2)
            elif s.kind in ("system", "app"):
                paint_pill(p, tr.x(), r.center().y() - 10, 20, s.kind.capitalize(),
                           getattr(T, KIND_COLOR[s.kind]))
        else:
            mono = True
            f = T.font(12, mono=mono)
            p.setFont(f)
            p.setPen(QColor(T.text2 if col != 3 else T.text))
            t = [None, None, None, s.code or "–", clean(s.name), fmt_kb(s.kb),
                 fmt_time(s.modified) if self.view.wide else fmt_date(s.modified)][col]
            mode = Qt.TextElideMode.ElideMiddle if col == 4 else Qt.TextElideMode.ElideRight
            if col == 4 and (s.protected or not s.valid):
                icons.paint(p, "lock" if s.valid else "warn",
                            QRectF(tr.right() - 16, r.center().y() - 8, 16, 16),
                            T.warn if s.valid else T.err, 1.8)
                tr.setRight(tr.right() - 22)
            p.drawText(tr, ALIGN_R if col == 5 else ALIGN_L,
                       QFontMetrics(f).elidedText(t, mode, int(tr.width())))
        if self.view.hasFocus() and idx.row() == self.view.currentIndex().row():
            p.setPen(QPen(T.c(T.cyan, 170), 1.2))
            p.drawLine(r.topLeft() + QPointF(0, .6), r.topRight() + QPointF(0, .6))
            p.drawLine(r.bottomLeft() + QPointF(0, -.4), r.bottomRight() + QPointF(0, -.4))
        p.restore()


class Header(QHeaderView):
    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setFixedHeight(34)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintSection(self, p, rect, i):
        p.save()
        p.fillRect(rect, QColor(T.bg1))
        p.fillRect(QRect(rect.x(), rect.bottom(), rect.width(), 1), QColor(T.line))
        f = T.font(11, 600, spacing=.6)
        p.setFont(f)
        on = self.isSortIndicatorShown() and self.sortIndicatorSection() == i and i > 0
        p.setPen(QColor(T.cyan if on else T.text3))
        label = COLS[i].upper()
        r = QRectF(rect).adjusted(10, 0, -8, 0)
        if i == 5:
            p.drawText(r, ALIGN_R, label)
            x = r.right() - QFontMetrics(f).horizontalAdvance(label) - 18
        else:
            p.drawText(r, ALIGN_L, label)
            x = r.x() + QFontMetrics(f).horizontalAdvance(label) + 6
        if on:
            icons.paint(p, "down" if self.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder else "up",
                        QRectF(x, rect.center().y() - 6, 12, 12), T.cyan, 2.2)
        p.restore()


class Table(_DragSource, QTableView):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.hover_row = -1
        self.wide = True
        self.setHorizontalHeader(Header())
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(46)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSortingEnabled(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setTabKeyNavigation(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        self.setItemDelegate(RowDelegate(self))
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setAccessibleName("Saves")
        self.viewport().setAutoFillBackground(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.viewport().width()
        self.wide = w >= 960
        fixed = [52, 0, 88, 118, 0, 92, 152 if self.wide else 108]
        # The identifier contains the product code, so that column goes first.
        self.setColumnHidden(3, not self.wide)
        hidden = fixed[3] if not self.wide else 0
        rest = max(200, w - sum(fixed) + hidden)
        fixed[4] = min(int(rest * .46), 300)
        fixed[1] = rest - fixed[4]
        for i, c in enumerate(fixed):
            self.setColumnWidth(i, c)

    def mouseMoveEvent(self, e):
        r = self.indexAt(e.position().toPoint()).row()
        if r != self.hover_row:
            self.hover_row = r
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self.hover_row = -1
        self.viewport().update()
        super().leaveEvent(e)

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        p.fillRect(self.viewport().rect(), QColor(T.bg1))
        p.end()
        super().paintEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.clearSelection()
        else:
            super().keyPressEvent(e)

    def selectionChanged(self, a, b):
        super().selectionChanged(a, b)
        self.viewport().update()


class ContentsTab(QWidget):
    selection_changed = Signal(list)
    menu = Signal(object)
    activated = Signal(object)
    dropped = Signal(object)
    view_changed = Signal(str)

    def __init__(self, view="grid"):
        super().__init__()
        self.dev = None
        self.state_fn = None
        self.model = SaveModel()
        self.proxy = SaveProxy()
        self.proxy.setSourceModel(self.model)
        self.grid, self.table = Grid(self), Table(self)
        for v in (self.grid, self.table):
            v.setModel(self.proxy)
        self.sel = QItemSelectionModel(self.proxy, self)
        self.grid.setSelectionModel(self.sel)
        self.table.setSelectionModel(self.sel)
        self.sel.selectionChanged.connect(lambda *_: self.selection_changed.emit(self.selected_saves()))
        self.proxy.sort(1)
        self.table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        for v in (self.grid, self.table):
            v.customContextMenuRequested.connect(lambda pos, v=v: self.menu.emit(v.viewport().mapToGlobal(pos)))
            v.doubleClicked.connect(lambda i: self.activated.emit(i.data(SAVE)))
        self.title = text("", 18, 600)
        self.count = text("", 12, role="faint")
        self.pill = Pill("", T.text2)
        self.search = Search("Filter saves")
        self.search.setMinimumWidth(110)
        self.search.setMaximumWidth(200)
        self.search.textChanged.connect(self._filter)
        self.seg = Segmented([("grid", "", "grid"), ("table", "", "table")], view, 34)
        self.seg.setAccessibleName("View: icons or table")
        self.seg.changed.connect(self.set_view)
        head = hbox(self.title, 2, self.count, None, self.search, self.seg,
                    margins=(20, 12, 16, 12), spacing=8)
        self.title.setMinimumWidth(40)
        head.setStretch(0, 0)
        self.warning = None
        self.stack = QStackedWidget()
        self.skel, self.state = Skeleton(), StatePage()
        for w in (self.grid, self.table, self.skel, self.state):
            self.stack.addWidget(w)
        self.view = view
        head_w = holder(head)
        head_w.setFixedHeight(60)
        self.setLayout(vbox(head_w, self.stack, spacing=0))

    def set_view(self, v):
        self.view = v
        self.seg.set(v)
        self.view_changed.emit(v)
        self.refresh_page()

    def _filter(self, s):
        self.proxy.set_needle(s)
        self.refresh_page()

    def set_device(self, dev):
        if self.dev is not dev:
            self.search.clear()
        self.dev = dev
        self.reload()

    def reload(self):
        d = self.dev
        if d and self.model.dev is d and len(d.saves) == len(self.model.rows) and \
                all(a is b for a, b in zip(d.saves, self.model.rows)):
            return self.refresh_page()      # nothing listed changed: keep view and selection
        keep = {s.fingerprint for s in self.selected_saves()} if self.model.dev is self.dev else set()
        gen = getattr(self, "_card", None)
        self._card = self.dev.card_id if self.dev else None
        self.model.set_device(self.dev)
        if keep and gen == self._card and self.dev and self.dev.content == "ready":
            # Same card, same unchanged saves: keep them selected. Anything else is dropped.
            sel = QItemSelection()
            for r in range(self.proxy.rowCount()):
                i = self.proxy.index(r, 0)
                if i.data(SAVE).fingerprint in keep:
                    sel.select(i, self.proxy.index(r, len(COLS) - 1))
            self.sel.select(sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self.refresh_page()
        self.selection_changed.emit(self.selected_saves())

    def save_changed(self, s):
        self.model.save_changed(s)

    def selected_saves(self):
        rows = sorted({i.row() for i in self.sel.selectedIndexes()})
        return [self.proxy.index(r, 0).data(SAVE) for r in rows]

    def select_names(self, names):
        self.sel.clearSelection()
        for r in range(self.proxy.rowCount()):
            i = self.proxy.index(r, 0)
            if i.data(SAVE).name in names:
                self.sel.select(i, QItemSelectionModel.SelectionFlag.Select |
                                QItemSelectionModel.SelectionFlag.Rows)
                self.sel.setCurrentIndex(i, QItemSelectionModel.SelectionFlag.NoUpdate)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.count.setVisible(self.width() > 600)

    def current_view(self):
        return self.grid if self.view == "grid" else self.table

    def refresh_page(self):
        d = self.dev
        self.title.setText(d.name if d and len(d.name) <= 34 else (d.name[:33] + "…" if d else ""))
        n, kb = len(d.saves) if d else 0, sum(s.kb for s in d.saves) if d else 0
        shown = self.proxy.rowCount()
        self.count.setText("" if not n else f"{shown} of {n} saves" if shown != n else
                           f"{n} save{'s' if n != 1 else ''} · {fmt_kb(kb)}")
        for w in (self.search, self.seg):
            w.setVisible(bool(n))
        if d is None:
            return self.stack.setCurrentWidget(self.state)
        if d.content == "loading" and not d.saves:
            self.skel.mode = "grid" if self.view == "grid" else "rows"
            return self.stack.setCurrentWidget(self.skel)
        spec = self.state_fn(d, shown, self.search.text()) if self.state_fn else None
        if isinstance(spec, QWidget):           # a page of its own (the microSD browser)
            if self.stack.indexOf(spec) < 0:
                self.stack.addWidget(spec)
            return self.stack.setCurrentWidget(spec)
        if spec:
            self.state.set(*spec)
            return self.stack.setCurrentWidget(self.state)
        self.stack.setCurrentWidget(self.current_view())
        self.grid.fit()


