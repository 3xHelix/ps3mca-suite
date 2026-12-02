"""Log tab: operation history and live output."""

import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QScrollArea, QSizePolicy, QWidget

from ..util import fmt_span
from . import icons
from .theme import ALIGN_L, T
from .widgets import AA, Button, Segmented, caption, hbox, holder, text, vbox

LEVEL = {"op": "cyan", "ok": "ok", "warn": "warn", "error": "err", "driver": "violet", "tool": "text2"}


class HistoryRow(QWidget):
    def __init__(self, op):
        super().__init__()
        self.op = op
        self.setFixedHeight(62)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        o = self.op.outcome
        if o is None:
            ic, col, msg = "clock", T.accent, self.op.step or "Running"
        elif o.ok:
            ic, col, msg = "ok", T.ok, "Completed"
        elif o.code == "cancelled":
            ic, col, msg = "stop", T.text3, "Cancelled"
        else:
            ic, col, msg = "error", T.err, o.text
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.c(col, 14))
        p.drawRoundedRect(r.adjusted(0, 2, 0, -2), 9, 9)
        p.setBrush(QColor(col))
        p.drawRoundedRect(QRectF(0, 14, 3, r.height() - 28), 1.5, 1.5)
        icons.paint(p, ic, QRectF(14, r.center().y() - 10, 20, 20), col)
        w = r.width() - 56
        f = T.font(13, 600)
        p.setFont(f)
        p.setPen(QColor(T.text))
        p.drawText(QRectF(46, 10, w, 20), ALIGN_L,
                   QFontMetrics(f).elidedText(self.op.title, Qt.TextElideMode.ElideMiddle, int(w)))
        f = T.font(12)
        p.setFont(f)
        p.setPen(QColor(T.text2))
        when = time.strftime("%H:%M", time.localtime(getattr(self.op, "when", time.time())))
        line = f"{when} · {fmt_span(self.op.elapsed)} · {msg}"
        p.drawText(QRectF(46, 31, w, 20), ALIGN_L,
                   QFontMetrics(f).elidedText(line, Qt.TextElideMode.ElideRight, int(w)))

    def event(self, e):
        if e.type() == e.Type.ToolTip and self.op.outcome and not self.op.outcome.ok:
            from PySide6.QtWidgets import QToolTip
            from .widgets import plain_tip
            QToolTip.showText(e.globalPos(), plain_tip(self.op.outcome.text), self)
            return True
        return super().event(e)


class LogTab(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.filter = "all"
        self.hist = vbox(spacing=4)
        self.hist.addStretch(1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setWidget(holder(self.hist))
        sc.widget().setAutoFillBackground(False)
        sc.viewport().setAutoFillBackground(False)
        self.none = text("Nothing has been done yet.", 13, role="faint")
        self.hist.insertWidget(0, self.none)
        left = holder(vbox(caption("Operations"), sc, spacing=10))
        left.setFixedWidth(340)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setUndoRedoEnabled(False)
        self.out.setMaximumBlockCount(5000)
        self.out.setFont(T.font(12, mono=True))
        self.out.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.out.setPlaceholderText("Driver and tool messages appear here.")
        self.seg = Segmented([("all", "All", None), ("op", "Operations", None), ("driver", "Driver", None),
                              ("error", "Problems", None)], "all", 32)
        self.seg.changed.connect(self._set_filter)
        copy = Button("Copy", "copy", "ghost", "s")
        copy.clicked.connect(self._copy)
        clear = Button("Clear", "trash", "ghost", "s")
        clear.clicked.connect(self.out.clear)
        right = vbox(hbox(caption("Live output"), None, self.seg, 4, copy, clear), self.out, spacing=10)
        self.setLayout(hbox(left, holder(right), margins=(20, 16, 20, 18), spacing=20))
        for item in studio.log:
            self.add(*item)
        studio.log_line.connect(self.add)
        studio.op_finished.connect(self._finished)

    def _finished(self, op):
        self.none.hide()
        self.hist.insertWidget(0, HistoryRow(op))
        while self.hist.count() > 120:
            w = self.hist.takeAt(self.hist.count() - 2).widget()
            if w:
                w.deleteLater()

    def _wants(self, level):
        return (self.filter == "all" or self.filter == level
                or self.filter == "op" and level in ("ok", "warn", "error")
                or self.filter == "driver" and level in ("driver", "tool")
                or self.filter == "error" and level in ("warn", "error"))

    def _set_filter(self, f):
        self.filter = f
        self.out.clear()
        for item in self.studio.log:
            self.add(*item)

    def add(self, level, s, when):
        if not self._wants(level):
            return
        sb = self.out.verticalScrollBar()
        follow = sb.value() >= sb.maximum() - 4
        cur = QTextCursor(self.out.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        if not self.out.document().isEmpty():
            cur.insertBlock()
        f = QTextCharFormat()
        f.setForeground(QColor(T.text3))
        cur.insertText(time.strftime("%H:%M:%S  ", time.localtime(when)), f)
        f.setForeground(QColor(getattr(T, LEVEL.get(level, "text2"))))
        cur.insertText(f"{level:<7}", f)
        f.setForeground(QColor(T.text if level in ("op", "error") else T.text2))
        cur.insertText(s, f)
        if follow:
            sb.setValue(sb.maximum())

    def _copy(self):
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.clipboard().setText(self.out.toPlainText())
