"""Design tokens: colour, type scale, spacing, and the stylesheet built from them."""

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QPalette
from PySide6.QtWidgets import QApplication

from ..settings import ACCENTS


class Theme(QObject):
    changed = Signal()

    # surfaces, darkest first
    bg0 = "#060a13"
    bg1 = "#0a101d"
    bg2 = "#0f1828"
    bg3 = "#152136"
    bg4 = "#1d2c47"
    line = "#1a2740"
    line2 = "#2a3c5e"
    # text
    text = "#e8f0fc"
    text2 = "#a9bbd8"
    text3 = "#7a8fb3"
    # meaning
    ok = "#37d6a0"
    warn = "#ffb84d"
    err = "#ff6178"
    violet = "#9b8bff"
    accent = "#1ea0ff"
    cyan = "#4fd8ff"

    reduce_motion = False
    _sans = _mono = None

    def set_accent(self, name):
        self.accent = ACCENTS.get(name, ACCENTS["blue"])
        c = QColor(self.accent)
        h, s, v, _ = c.getHsvF()
        self.cyan = QColor.fromHsvF((h - .04) % 1, s * .62, 1.0).name()
        self.changed.emit()

    # -- helpers --
    @staticmethod
    def c(hexcolor, alpha=255):
        q = QColor(hexcolor)
        q.setAlpha(alpha if isinstance(alpha, int) else int(alpha * 255))
        return q

    def _pick(self, names, fallback):
        have = set(QFontDatabase.families())
        for n in names:
            if n in have:
                return n
        return QFontInfo(QFontDatabase.systemFont(fallback)).family()

    @property
    def sans(self):
        if not self._sans:
            self._sans = self._pick(["Inter", "Inter Variable", "Adwaita Sans", "Noto Sans", "Cantarell"],
                                    QFontDatabase.SystemFont.GeneralFont)
        return self._sans

    @property
    def mono(self):
        if not self._mono:
            self._mono = self._pick(["Hack", "JetBrains Mono", "Adwaita Mono", "Noto Sans Mono",
                                     "DejaVu Sans Mono"], QFontDatabase.SystemFont.FixedFont)
        return self._mono

    def font(self, px=13, weight=400, mono=False, spacing=0.0):
        f = QFont(self.mono if mono else self.sans)
        f.setPixelSize(px)
        f.setWeight(QFont.Weight(weight))
        if spacing:
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        return f

    def apply(self, app=None):
        app = app or QApplication.instance()
        app.setStyle("Fusion")
        p = QPalette()
        R = QPalette.ColorRole
        for role, col in ((R.Window, self.bg1), (R.Base, self.bg1), (R.AlternateBase, self.bg2),
                          (R.Text, self.text), (R.WindowText, self.text), (R.Button, self.bg3),
                          (R.ButtonText, self.text), (R.Highlight, self.accent),
                          (R.HighlightedText, "#ffffff"), (R.ToolTipBase, self.bg4),
                          (R.ToolTipText, self.text), (R.PlaceholderText, self.text3),
                          (R.Link, self.accent)):
            p.setColor(role, QColor(col))
        for role in (R.Text, R.WindowText, R.ButtonText):
            p.setColor(QPalette.ColorGroup.Disabled, role, QColor("#50617f"))
        app.setPalette(p)
        app.setFont(self.font(13))
        app.setStyleSheet(self.qss())

    def rgba(self, hexcolor, a):
        c = QColor(hexcolor)
        return f"rgba({c.red()},{c.green()},{c.blue()},{a})"

    def qss(self):
        t = self
        return f"""
* {{ outline: none; }}
QMainWindow, QDialog {{ background: {t.bg0}; }}
QToolTip {{ background: {t.bg4}; color: {t.text}; border: 1px solid {t.line2};
  padding: 5px 8px; font-size: 12px; }}

QMenuBar {{ background: {t.bg0}; color: {t.text2}; padding: 3px 8px; border: none; }}
QMenuBar::item {{ padding: 5px 10px; background: transparent; border-radius: 6px; }}
QMenuBar::item:selected, QMenuBar::item:pressed {{ background: {t.bg3}; color: {t.text}; }}
QMenuBar::item:disabled {{ color: #50617f; }}
QMenu {{ background: {t.bg2}; border: 1px solid {t.line2}; padding: 6px; }}
QMenu::item {{ padding: 7px 28px 7px 12px; border-radius: 6px; color: {t.text}; }}
QMenu::item:selected {{ background: {t.rgba(t.accent, .22)}; }}
QMenu::item:disabled {{ color: #566785; background: transparent; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 6px 8px; }}
QMenu::icon {{ padding-left: 10px; }}
QMenu::right-arrow {{ width: 10px; height: 10px; }}

QLabel {{ background: transparent; color: {t.text}; }}
QLabel[role="muted"] {{ color: {t.text2}; }}
QLabel[role="faint"] {{ color: {t.text3}; }}
QLabel[role="mono"] {{ color: {t.text}; }}

QLineEdit, QComboBox {{ background: {t.bg0}; border: 1px solid {t.line2};
  border-radius: 7px; padding: 0 11px; min-height: 34px; color: {t.text};
  selection-background-color: {t.rgba(t.accent, .55)}; selection-color: white; }}
QLineEdit:hover, QComboBox:hover {{ border-color: #3a5180; }}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {t.accent}; background: {t.bg1}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: #566785; border-color: {t.line}; }}
QLineEdit[bad="true"] {{ border-color: {t.err}; }}
QLineEdit[good="true"] {{ border-color: {t.ok}; }}
QComboBox {{ padding-right: 30px; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ background: {t.bg2}; border: 1px solid {t.line2}; padding: 4px;
  selection-background-color: {t.rgba(t.accent, .25)}; selection-color: {t.text}; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 2px 8px; border-radius: 5px; }}

QPlainTextEdit {{ background: {t.bg0}; border: 1px solid {t.line}; border-radius: 10px;
  color: {t.text2}; selection-background-color: {t.rgba(t.accent, .45)}; padding: 6px; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {t.bg4}; border-radius: 3px; min-height: 36px; min-width: 36px; }}
QScrollBar::handle:hover {{ background: #33507c; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QTableView {{ background: transparent; border: none; gridline-color: transparent;
  selection-background-color: transparent; color: {t.text}; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: {t.bg1}; color: {t.text3}; border: none;
  border-bottom: 1px solid {t.line}; padding: 0 10px; height: 34px; }}
QHeaderView::section:hover {{ color: {t.text}; }}
QTableCornerButton::section {{ background: {t.bg1}; border: none; }}
"""


T = Theme()


def restyle(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)


ALIGN_L = Qt.AlignLeft | Qt.AlignVCenter
ALIGN_R = Qt.AlignRight | Qt.AlignVCenter
