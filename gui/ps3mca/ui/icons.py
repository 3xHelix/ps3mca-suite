"""The icon set: original line icons on a 24x24 grid, drawn as vector paths.

A tiny path language: M L H V C Q Z as in SVG (absolute), plus
`o cx cy r` circle and `r x y w h rad` rounded rectangle.
"""

import math
import os
import re

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap

_CARD = "M6 3.5 H15 L18 6.5 V20.5 H6 Z"
ICONS = {
    # devices
    "card": _CARD + " M9 3.5 V8 M12 3.5 V8 M9 12 H15 V17 H9 Z",
    "image": "M5 3.5 H14 L19 8.5 V20.5 H5 Z M14 3.5 V8.5 H19 M8.5 12.5 H15.5 V17 H8.5 Z",
    "adaptor": "r 4 10 16 9 2 M8 10 V5 H16 V10 M8 14.5 H12 M16 14.5 H16.2",
    # toolbar
    "mount": "M12 3.5 V13 M8.5 9.8 L12 13.3 L15.5 9.8 M4 14 V18.5 Q4 20.5 6 20.5 H18 Q20 20.5 20 18.5 V14 M8 17 H16",
    "unmount": "M12 4.5 L19 13 H5 Z M5 18.5 H19",
    "backup": "M7 3.5 H15.5 L20 8 V20.5 H4 V3.5 Z M8 3.5 V8.5 H14.5 V3.5 M8 20.5 V13.5 H16 V20.5",
    "restore": "M4.5 12 C4.5 7.8 7.8 4.5 12 4.5 C16.2 4.5 19.5 7.8 19.5 12 C19.5 16.2 16.2 19.5 12 19.5 C9.3 19.5 7 18.2 5.6 16.1 M4.2 20 V15.6 H8.6 M12 8 V12.4 L15 14",
    "clone": "M9 7.5 V3.5 H17 L20 6.5 V16.5 H15 M4 7.5 H12 L15 10.5 V20.5 H4 Z M7 7.5 V11 M9.6 7.5 V11",
    "format": "M9.5 19.5 L4.4 14.4 Q3.5 13.5 4.4 12.6 L12.6 4.4 Q13.5 3.5 14.4 4.4 L19.6 9.6 Q20.5 10.5 19.6 11.4 L11.5 19.5 Z M8.5 8.5 L15.5 15.5 M9.5 19.5 H20",
    "refresh": "M19.5 11 C19 7.3 15.9 4.5 12 4.5 C9.2 4.5 6.8 6 5.5 8.2 M5 4 V8.6 H9.6 M4.5 13 C5 16.7 8.1 19.5 12 19.5 C14.8 19.5 17.2 18 18.5 15.8 M19 20 V15.4 H14.4",
    # saves
    "save": "M8 7 H16 C19 7 20.5 9.5 21 14.5 C21.2 17 20 18.2 18.8 18.2 C17.2 18.2 16.6 16 15.4 15 H8.6 C7.4 16 6.8 18.2 5.2 18.2 C4 18.2 2.8 17 3 14.5 C3.5 9.5 5 7 8 7 Z M8 9.6 V12.6 M6.5 11.1 H9.5 M15.2 11.8 H15.4 M17.2 10.2 H17.4",
    "system": "o 12 12 3 M12 3 V6 M12 18 V21 M3 12 H6 M18 12 H21 M5.6 5.6 L7.8 7.8 M16.2 16.2 L18.4 18.4 M18.4 5.6 L16.2 7.8 M7.8 16.2 L5.6 18.4",
    "app": "r 4 4 16 16 3 M4 8.5 H20 M8 12.5 L10.5 15 L8 17.5 M13 17 H16.5",
    "folder": "M3.5 6.5 Q3.5 5 5 5 H9.5 L11.5 7.5 H19 Q20.5 7.5 20.5 9 V17.5 Q20.5 19 19 19 H5 Q3.5 19 3.5 17.5 Z",
    "file": "M6 3.5 H13.5 L18 8 V20.5 H6 Z M13.5 3.5 V8 H18",
    "edit": "M4.5 19.5 L5.4 15.2 L15.2 5.4 Q16.2 4.4 17.2 5.4 L18.6 6.8 Q19.6 7.8 18.6 8.8 L8.8 18.6 Z M13.6 7 L17 10.4",
    "copy": "r 8.5 8.5 11.5 11.5 2 M15.5 8.5 V6 Q15.5 4 13.5 4 H6 Q4 4 4 6 V13.5 Q4 15.5 6 15.5 H8.5",
    "move": "M4 12 H19.5 M14.5 6.5 L20 12 L14.5 17.5 M4 7 V17",
    "trash": "M4.5 6.5 H19.5 M9 6.5 V4 H15 V6.5 M6.5 6.5 L7.4 20.5 H16.6 L17.5 6.5 M10.3 10 V17 M13.7 10 V17",
    "import": "M12 3.5 V14.5 M7.8 10.5 L12 14.7 L16.2 10.5 M4.5 16 V20.5 H19.5 V16",
    "export": "M12 15 V4 M7.8 8 L12 3.8 L16.2 8 M4.5 14 V20.5 H19.5 V14",
    "transfer": "M4 8.5 H19 M15 4.5 L19.2 8.5 L15 12.5 M20 15.5 H5 M9 11.5 L4.8 15.5 L9 19.5",
    # views
    "grid": "r 4 4 6.5 6.5 1.5 r 13.5 4 6.5 6.5 1.5 r 4 13.5 6.5 6.5 1.5 r 13.5 13.5 6.5 6.5 1.5",
    "table": "M4 6 H5 M8.5 6 H20 M4 12 H5 M8.5 12 H20 M4 18 H5 M8.5 18 H20",
    "info": "o 12 12 8.5 M12 11 V16.5 M12 7.6 V7.9",
    "log": "r 4 4.5 16 15 2.5 M7.5 9 H13 M7.5 12.5 H16.5 M7.5 16 H11",
    "search": "o 10.5 10.5 6 M15 15 L20 20",
    "sliders": "M4 7 H13 M18 7 H20 o 15.5 7 2.3 M4 17 H6 M11 17 H20 o 8.5 17 2.3",
    "gear": "o 12 12 3 M12 3.2 L13.6 5.9 L16.7 5.2 L17.6 8.2 L20.6 9.3 L19.6 12 L20.6 14.7 L17.6 15.8 L16.7 18.8 L13.6 18.1 L12 20.8 L10.4 18.1 L7.3 18.8 L6.4 15.8 L3.4 14.7 L4.4 12 L3.4 9.3 L6.4 8.2 L7.3 5.2 L10.4 5.9 Z",
    # state
    "check": "M5 12.5 L10 17.5 L19.5 7",
    "ok": "o 12 12 8.5 M8 12.4 L11 15.4 L16.2 9.4",
    "warn": "M12 4 L21 19.5 H3 Z M12 10 V14.2 M12 16.8 V17",
    "error": "o 12 12 8.5 M9 9 L15 15 M15 9 L9 15",
    "stop": "o 12 12 8.5 M9 9 H15 V15 H9 Z",
    "clock": "o 12 12 8.5 M12 7 V12.3 L15.5 14.3",
    "shield": "M12 3.5 L19 6 V12 C19 16.2 16 19.2 12 20.5 C8 19.2 5 16.2 5 12 V6 Z M8.8 12 L11.2 14.4 L15.4 9.8",
    "lock": "r 5.5 10.5 13 9.5 2 M8.5 10.5 V8 C8.5 5.8 10 4 12 4 C14 4 15.5 5.8 15.5 8 V10.5 M12 14 V16.5",
    "unlock": "r 5.5 10.5 13 9.5 2 M8.5 10.5 V8 C8.5 5.8 10 4 12 4 C13.6 4 14.9 5.1 15.3 6.6 M12 14 V16.5",
    "key": "o 8 15.5 4 M11 12.5 L19.5 4 M16 7.5 L19 10.5 M13.5 10 L15.5 12",
    "chip": "r 6.5 6.5 11 11 2 M9.5 3.5 V6.5 M14.5 3.5 V6.5 M9.5 17.5 V20.5 M14.5 17.5 V20.5 M3.5 9.5 H6.5 M3.5 14.5 H6.5 M17.5 9.5 H20.5 M17.5 14.5 H20.5",
    "bolt": "M13 3.5 L5.5 13.5 H11.5 L10.5 20.5 L18.5 10 H12.5 Z",
    "bell": "M6 16.5 V11 C6 7.4 8.6 5 12 5 C15.4 5 18 7.4 18 11 V16.5 L19.5 18 H4.5 Z M10 20.5 H14",
    # glyphs
    "plus": "M12 5 V19 M5 12 H19",
    "close": "M6.5 6.5 L17.5 17.5 M17.5 6.5 L6.5 17.5",
    "left": "M14.5 5.5 L8 12 L14.5 18.5",
    "right": "M9.5 5.5 L16 12 L9.5 18.5",
    "down": "M5.5 9.5 L12 16 L18.5 9.5",
    "up": "M5.5 14.5 L12 8 L18.5 14.5",
    "arrow_r": "M4 12 H19 M13.5 6.5 L19 12 L13.5 17.5",
    "arrow_l": "M20 12 H5 M10.5 6.5 L5 12 L10.5 17.5",
    "external": "M13.5 4.5 H19.5 V10.5 M19.5 4.5 L11 13 M17 13.5 V19.5 H4.5 V7 H10.5",
    "download": "M12 4 V15 M7.5 10.8 L12 15.3 L16.5 10.8 M5 19.5 H19",
    "drive": "r 3.5 7 17 10 2 M7 14 H12 M16.8 12 H17",
    "more": "o 5.5 12 .9 o 12 12 .9 o 18.5 12 .9",
    "palette": "M12 3.5 C7 3.5 3.5 7.2 3.5 12 C3.5 17 7.4 20.5 11.6 20.5 C13.2 20.5 13.7 19.4 13.2 18.3 C12.5 16.7 13.4 15.2 15.2 15.2 H17.4 C19.4 15.2 20.5 13.8 20.5 11.6 C20.5 7 16.8 3.5 12 3.5 Z M7.6 12 H7.8 M9.6 8 H9.8 M14.6 7.8 H14.8",
    "swap": "M7 4.5 V17.5 M3.5 14 L7 17.7 L10.5 14 M17 19.5 V6.5 M13.5 10 L17 6.3 L20.5 10",
    "new": _CARD + " M12 10 V17 M8.5 13.5 H15.5",
    "compare": "M4 8 H20 M4 16 H20 M15 5 L9 19",
    "health": "M3.5 12 H8 L10 7 L14 17.5 L16 12 H20.5",
    "eye": "M2.8 12 C5 7.8 8.2 5.8 12 5.8 C15.8 5.8 19 7.8 21.2 12 C19 16.2 15.8 18.2 12 18.2 C8.2 18.2 5 16.2 2.8 12 Z o 12 12 2.8",
}

_TOK = re.compile(r"[A-Za-z]|-?\d*\.?\d+")
_cache = {}


def path(name):
    if name in _cache:
        return _cache[name]
    p = QPainterPath()
    toks = _TOK.findall(ICONS[name])
    i, cmd = 0, None

    def num():
        nonlocal i
        v = float(toks[i])
        i += 1
        return v
    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
        cur = p.currentPosition()
        if cmd == "M":
            p.moveTo(num(), num())
        elif cmd == "L":
            p.lineTo(num(), num())
        elif cmd == "H":
            p.lineTo(num(), cur.y())
        elif cmd == "V":
            p.lineTo(cur.x(), num())
        elif cmd == "C":
            p.cubicTo(num(), num(), num(), num(), num(), num())
        elif cmd == "Q":
            p.quadTo(num(), num(), num(), num())
        elif cmd == "Z":
            p.closeSubpath()
        elif cmd == "o":
            p.addEllipse(QPointF(num(), num()), *(lambda r: (r, r))(num()))
        elif cmd == "r":
            x, y, w, h, r = num(), num(), num(), num(), num()
            p.addRoundedRect(QRectF(x, y, w, h), r, r)
    _cache[name] = p
    return p


def paint(p, name, rect, color, width=1.6):
    """Draw an icon centred in rect."""
    r = QRectF(rect)
    s = min(r.width(), r.height()) / 24
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(r.center().x() - 12 * s, r.center().y() - 12 * s)
    p.scale(s, s)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Keep strokes from becoming hairlines at 14px or ropes at 64px.
    w = width / max(.72, min(s, 1.6)) if s < 1.6 else width / 1.6 * 1.1
    p.setPen(QPen(QColor(color), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path(name))
    p.restore()


class _Engine(QIconEngine):
    def __init__(self, name, color, disabled):
        super().__init__()
        self.name, self.color, self.dis = name, color, disabled

    def paint(self, p, rect, mode, state):
        paint(p, self.name, rect, self.dis if mode == QIcon.Mode.Disabled else self.color)

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, QRectF(0, 0, size.width(), size.height()).toRect(), mode, state)
        p.end()
        return pm

    def clone(self):
        return _Engine(self.name, self.color, self.dis)


def icon(name, color="#a9bbd8", disabled="#46566f"):
    ic = QIcon()
    for mode, col in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, disabled)):
        for s in (16, 20, 32, 40):
            pm = QPixmap(QSize(s, s))
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            paint(p, name, QRectF(0, 0, s, s), col)
            p.end()
            ic.addPixmap(pm, mode)
    return ic


APP_ICON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "app-icon.png")


def app_icon():
    from .theme import T
    ic = QIcon()
    big = QPixmap(APP_ICON)
    if not big.isNull():
        for s in (16, 24, 32, 48, 64, 128, 256, 512):
            ic.addPixmap(big.scaled(s, s, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        return ic
    for s in (16, 24, 32, 48, 64, 128, 256):         # the drawn mark, if the picture is missing
        pm = QPixmap(s, s)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        logo(p, QRectF(0, 0, s, s), T)
        p.end()
        ic.addPixmap(pm)
    return ic


def logo(p, rect, T):
    """The app mark: a chamfered card with a glowing label."""
    from PySide6.QtGui import QLinearGradient
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = QRectF(rect)
    s = min(r.width(), r.height()) / 24
    p.translate(r.center().x() - 12 * s, r.center().y() - 12 * s)
    p.scale(s, s)
    body = QPainterPath()
    body.moveTo(5.5, 2.5)
    body.lineTo(15, 2.5)
    body.lineTo(19, 6.5)
    body.lineTo(19, 21.5)
    body.lineTo(5, 21.5)
    body.lineTo(5, 3)
    body.closeSubpath()
    g = QLinearGradient(0, 2, 0, 22)
    g.setColorAt(0, QColor("#26406b"))
    g.setColorAt(1, QColor("#101d35"))
    p.setBrush(g)
    p.setPen(QPen(QColor(T.accent), 1.1))
    p.drawPath(body)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(T.cyan))
    for x in (8, 10.6, 13.2):
        p.drawRoundedRect(QRectF(x, 4.6, 1.3, 3.6), .5, .5)
    g = QLinearGradient(8, 12, 16, 19)
    g.setColorAt(0, QColor(T.accent))
    g.setColorAt(1, QColor(T.cyan))
    p.setBrush(g)
    p.drawRoundedRect(QRectF(8, 11.5, 8, 7), 1.4, 1.4)
    p.restore()


def round_dots(p, center, radius, n, color, t):
    """A small activity ring."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(n):
        a = i * 2 * math.pi / n - math.pi / 2
        c = QColor(color)
        c.setAlphaF(.12 + .88 * (((i / n) - t) % 1.0) ** 2)
        p.setBrush(c)
        r = radius * .2
        p.drawEllipse(QPointF(center.x() + math.cos(a) * radius, center.y() + math.sin(a) * radius), r, r)
    p.restore()
