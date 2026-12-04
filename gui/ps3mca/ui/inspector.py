"""Right-hand inspector: the selected save with its animated icon."""

import os
import time

from shiboken6 import isValid
from PySide6.QtCore import QPointF, QRectF, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QWidget

from .. import ident
from ..tasks import run_async
from ..util import clean, fmt_bytes, fmt_kb, fmt_time
from . import icons
from .contents import KIND_COLOR, paint_glyph, paint_thumb
from .theme import T
from .widgets import AA, KV, Button, Callout, Divider, Elided, IconLabel, Pill, caption, \
    card_path, hbox, holder, paint_card, paint_pro2, paint_stage, text, vbox


class IconStage(QWidget):
    """Shows one save (3D, drag to turn), several (a fan), or the device."""

    RENDER = 256

    pro2_clicked = Signal()        # the MemCard Pro2 screen was clicked
    _screen, _hot = None, False

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setFixedHeight(264)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.saves, self.dev = [], None
        self.frame = None
        self.yaw, self.drag = 0.45, None
        self.auto = True
        self._renderer = None
        self._busy = False
        self._token = 0
        self._t0 = self._last = time.monotonic()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set(self, dev, saves):
        same = saves == self.saves and len(saves) == 1
        self.dev, self.saves = dev, saves
        if not same:
            self._token += 1
            self.frame = None
            self.yaw, self.auto = 0.45, True
            self._t0 = time.monotonic()
        self._sync()
        self.update()

    def _model(self):
        return self.saves[0].model if len(self.saves) == 1 else None

    def _sync(self):
        many = len(self.saves) == 1 and len(self.saves[0].frames) > 1 and not T.reduce_motion
        run = self.isVisible() and (many or self._model() is not None)
        if run and T.reduce_motion:
            self._request()
            run = False
        if run and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()
        elif not run and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, e):
        self._sync()

    def hideEvent(self, e):
        self._timer.stop()

    def _tick(self):
        now = time.monotonic()
        if self.window().isMinimized():
            return
        if self.auto and self.drag is None:
            self.yaw += (now - self._last) * .7
        self._last = now
        if len(self.saves) == 1 and self.saves[0].frames:
            self.update()
        self._request()

    def _request(self):
        m = self._model()
        if m is None or self._busy:
            return
        if self._renderer is None:
            self._renderer = ident.make_renderer(self.RENDER) or False
        if not self._renderer:
            return
        self._busy = True
        tok, iconsys, t, yaw, r = (self._token, self.saves[0].iconsys,
                                   time.monotonic() - self._t0, self.yaw, self._renderer)

        def done(img):
            if not isValid(self):           # the window closed while it was rendering
                return
            self._busy = False
            if tok == self._token and not isinstance(img, BaseException):
                self.frame = img
                self.update()
        run_async(lambda: r.render(m, iconsys, t, yaw), done, self._pool)

    def _on_screen(self, pos):
        return self._screen is not None and self._screen.adjusted(-6, -6, 6, 6).contains(pos)

    def leaveEvent(self, e):
        if self._hot:
            self._hot = False
            self.update()

    def mousePressEvent(self, e):
        if self._on_screen(e.position()):
            self.pro2_clicked.emit()
            return
        if self._model() is not None:
            self.drag = (e.position().x(), self.yaw)
            self.auto = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        hot = self._on_screen(e.position())
        if hot != self._hot:
            self._hot = hot
            self.setCursor(Qt.CursorShape.PointingHandCursor if hot else Qt.CursorShape.ArrowCursor)
            self.setToolTip("Manage this MemCard Pro2 (Ctrl+Shift+P)" if hot else "")
            self.update()
        if self.drag:
            self.yaw = self.drag[1] + (e.position().x() - self.drag[0]) / 90
            self._request()

    def mouseReleaseEvent(self, e):
        self.drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseDoubleClickEvent(self, e):
        self.auto = True

    def paintEvent(self, e):
        p = QPainter(self)
        r = QRectF(self.rect())
        self._screen = None
        paint_stage(p, r, strong=False)
        p.setRenderHint(AA)
        c = QPointF(r.center().x(), r.y() + r.height() * .46)
        base = QPointF(c.x(), r.bottom() - 46)
        # Plinth: concentric light rings on the floor.
        p.save()
        p.translate(base)
        p.scale(1, .24)
        rg = QRadialGradient(QPointF(0, 0), 130)
        rg.setColorAt(0, T.c(T.cyan, 90 if self.saves else 34))
        rg.setColorAt(.5, T.c(T.accent, 40 if self.saves else 14))
        rg.setColorAt(1, T.c(T.accent, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(rg)
        p.drawEllipse(QPointF(0, 0), 130, 130)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rad, a in ((62, 120), (92, 60), (122, 28)):
            p.setPen(QPen(T.c(T.accent, a), 1.5))
            p.drawEllipse(QPointF(0, 0), rad, rad)
        p.restore()
        if len(self.saves) == 1:
            s = self.saves[0]
            col = getattr(T, KIND_COLOR.get(s.kind, "accent"))
            rg = QRadialGradient(c, 120)
            rg.setColorAt(0, T.c(col, 60))
            rg.setColorAt(1, T.c(col, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(rg)
            p.drawEllipse(c, 120, 110)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if self.frame is not None:
                p.drawImage(QRectF(c.x() - 110, c.y() - 106, 220, 220), self.frame)
            elif s.frames:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                f = s.frames[int(time.monotonic() * 4) % len(s.frames)]
                p.drawImage(QRectF(c.x() - 110, c.y() - 106, 220, 220), f)
            elif s.thumb is not None:
                p.drawImage(QRectF(c.x() - 110, c.y() - 106, 220, 220), s.thumb)
            else:
                paint_glyph(p, QRectF(c.x() - 70, c.y() - 66, 140, 140), s)
        elif self.saves:
            n = min(5, len(self.saves))
            for i in range(n):
                k = i - (n - 1) / 2
                size = 104 - abs(k) * 8
                paint_thumb(p, QRectF(c.x() + k * 46 - size / 2, c.y() - size / 2 + abs(k) * 8,
                                      size, size), self.saves[i])
        elif self.dev is not None:
            d = self.dev
            kind = d.badge[0]
            col = T.warn if kind == "rw" else T.err if kind == "error" else T.accent
            rr = QRectF(c.x() - 48, c.y() - 64, 96, 128)
            if d.is_pro2:
                self._screen = paint_pro2(p, QRectF(c.x() - 56, c.y() - 80, 112, 160), col, hover=self._hot)
            elif d.is_hw and not d.usable:
                p.setPen(QPen(T.c(T.text3, 130), 1.4, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(card_path(rr))
                icons.paint(p, "card", QRectF(c.x() - 18, c.y() - 18, 36, 36), T.text3, 1.4)
            else:
                mb = f"{d.info.nominal_mb}" if d.info and d.info.nominal_mb else None
                paint_card(p, rr, col, image=not d.is_hw, label=mb)
        g = QLinearGradient(0, r.bottom() - 30, 0, r.bottom())
        g.setColorAt(0, T.c(T.bg1, 0))
        g.setColorAt(1, QColor(T.bg1))
        p.fillRect(QRectF(0, r.bottom() - 30, r.width(), 31), g)


class Inspector(QWidget):
    manage_pro2 = Signal()
    export = Signal()
    copy = Signal()
    move = Signal()
    delete = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedWidth(316)
        self.dev, self.saves = None, []
        self._sig = 0
        self.stage = IconStage()
        self.stage.pro2_clicked.connect(self.manage_pro2)
        self.title = text("", 18, 600, wrap=True)
        self.sub = text("", 13, role="muted", wrap=True)
        self.ident = Elided("", 12, mono=True, color=T.text3)
        self.pills = hbox(spacing=6)
        self.kv = KV(label_w=82)
        self.files_head = caption("Files")
        self.files = vbox(spacing=2)
        self.notes = vbox(spacing=8)
        body = vbox(self.title, self.sub, self.ident, 2, self.pills, 4, self.kv, 6,
                    self.files_head, self.files, self.notes, None, margins=(20, 4, 16, 12), spacing=5)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sc.setWidget(holder(body))
        sc.widget().setAutoFillBackground(False)
        sc.viewport().setAutoFillBackground(False)
        self.b_export = Button("Export", "export", tip="Export to save files (.psu, or .mcs for PS1)")
        self.b_copy = Button("Copy to", "copy", tip="Copy to another card or image")
        self.b_del = Button("", "trash", tip="Delete")
        self.b_export.clicked.connect(self.export)
        self.b_copy.clicked.connect(self.copy)
        self.b_del.clicked.connect(self.delete)
        row = hbox(self.b_export, self.b_copy, self.b_del, margins=(16, 10, 16, 14), spacing=8)
        row.setStretch(0, 1)
        row.setStretch(1, 1)
        self.bar = holder(vbox(Divider(), row, spacing=0))
        self.setLayout(vbox(self.stage, sc, self.bar, spacing=0))

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T.bg1))
        p.fillRect(QRectF(0, 0, 1, self.height()), QColor(T.line))

    @staticmethod
    def _clear(lay):
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.deleteLater()

    def show_selection(self, dev, saves):
        self.dev, self.saves = dev, saves
        self.refresh()

    def refresh(self):
        dev, saves = self.dev, self.saves
        self.stage.set(dev, saves)
        # Rebuild only when something shown here changed: no flicker while icons load.
        sig = (dev and (dev.key, dev.badge, dev.card_id, dev.free_kb, dev.total_kb, dev.fmcb, dev.warning,
                        bool(dev.saves), dev.info is None),
               tuple((s.fingerprint, s.title, s.title2) for s in saves))
        if sig == self._sig:
            return
        self._sig = sig
        self._clear(self.pills)
        self._clear(self.files)
        self._clear(self.notes)
        self.files_head.hide()
        self.bar.setVisible(bool(saves))
        self.ident.hide()
        if dev is None:
            self.title.setText("")
            self.sub.setText("")
            self.kv.set([])
            return
        if len(saves) == 1:
            s = saves[0]
            self.title.setText(s.title)
            self.sub.setText(s.title2)
            self.ident.setText(clean(s.name))
            self.ident.show()
            kind = {"save": "Game save", "system": "System", "app": "Application",
                    "folder": "Folder"}[s.kind]
            self.pills.addWidget(Pill(kind, getattr(T, KIND_COLOR[s.kind])))
            if s.region:
                self.pills.addWidget(Pill(s.region, T.text2))
            if s.protected:
                self.pills.addWidget(Pill("Protected", T.warn))
            self.pills.addStretch(1)
            if not s.valid:
                self.notes.addWidget(Callout("warn", "This name contains characters that cannot be "
                                             "handled safely, so the save can only be viewed."))
            self.kv.set([r for r in (("Code", s.code) if s.code else None,
                                     ("Size", fmt_kb(s.kb)),
                                     ("Modified", fmt_time(s.modified)),
                                     ("Created", fmt_time(s.created)) if s.created else None) if r])
            if s.files:
                self.files_head.show()
                for f in s.files[:40]:
                    n = Elided(clean(os.path.basename(f.path)), 12, mono=True, color=T.text2,
                               mode=Qt.TextElideMode.ElideMiddle)
                    z = text(fmt_bytes(f.size), 12, role="faint", mono=True)
                    self.files.addWidget(holder(hbox(IconLabel("file", 14, T.text3), n, z, spacing=8)))
                if len(s.files) > 40:
                    self.files.addWidget(text(f"and {len(s.files) - 40} more", 12, role="faint"))
        elif saves:
            self.title.setText(f"{len(saves)} saves selected")
            self.sub.setText(f"{fmt_kb(sum(s.kb for s in saves))} in total")
            self.kv.set([])
            for s in saves[:40]:
                n = Elided(s.title, 13, color=T.text2)
                z = text(fmt_kb(s.kb), 12, role="faint", mono=True)
                self.files.addWidget(holder(hbox(n, z, spacing=8)))
        else:
            self.title.setText(dev.name)
            self.sub.setText({"ok": "Ready", "ro": "Mounted read-only", "rw": "Mounted read-write"}
                             .get(dev.badge[0], dev.badge[1]))
            rows = []
            if dev.total_kb:
                rows += [("Capacity", fmt_kb(dev.total_kb)), ("Used", fmt_kb(dev.used_kb)),
                         ("Free", fmt_kb(dev.free_kb))]
            if dev.info:
                if dev.card_id:
                    rows.append(("Contents ID" if dev.ps1 else "Card ID", dev.card_id))
                if dev.is_hw and dev.info.maker_text:
                    rows.append(("Kind", dev.info.maker_text))
                if dev.info.readonly:
                    rows.append(("Writing", "read-only card"))
                rows.append(("Format", "PS1" if dev.ps1 else f"PS2 {dev.info.version}".strip()))
            if dev.is_hw and dev.info and dev.info.volatile and not dev.mount:
                rows.append(("Watching", "off: press Refresh after changing cards"))
            self.kv.set(rows)
            if dev.warning:
                self.notes.addWidget(Callout("warn", dev.warning, "Interrupted write"))
            if dev.fmcb:
                self.notes.addWidget(Callout("fmcb", "Its boot files are signed for this one card. "
                                             "A copy will not boot from another.",
                                             "FreeMcBoot card"))
            if dev.saves:
                self.notes.addWidget(text("Select a save to see its details.", 12, role="faint"))
