"""Details tab: everything known about the selected device."""

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QGridLayout, QScrollArea, QSizePolicy, QWidget

from ..util import fmt_bytes, fmt_kb, short_path
from .theme import ALIGN_L, T
from .widgets import AA, KV, Button, Callout, Panel, capacity_color, card_path, glow_rect, \
    holder, paint_bar, paint_card, paint_pro2, paint_pill, vbox


class Hero(QWidget):
    def __init__(self):
        super().__init__()
        self.dev = None
        self.setFixedHeight(172)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, e):
        d = self.dev
        if d is None:
            return
        p = QPainter(self)
        p.setRenderHint(AA)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0, QColor("#11203d"))
        g.setColorAt(1, QColor("#0a1326"))
        p.setPen(QPen(QColor(T.line2), 1))
        p.setBrush(g)
        p.drawRoundedRect(r, 14, 14)
        clip = QRectF(r)
        rg = QRadialGradient(clip.x() + 90, clip.center().y(), 190)
        rg.setColorAt(0, T.c(T.accent, 60))
        rg.setColorAt(1, T.c(T.accent, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(rg)
        p.drawRoundedRect(r, 14, 14)
        cr = QRectF(r.x() + 34, r.y() + 24, 92, 124)
        kind, label = d.badge
        col = T.warn if kind == "rw" else T.err if kind == "error" else T.accent
        if d.is_pro2:
            paint_pro2(p, QRectF(cr.x() + 3, cr.y(), 86, 124), col, label=True)
        elif d.is_hw and not d.usable:
            p.setPen(QPen(T.c(T.text3, 130), 1.4, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(card_path(cr))
        else:
            paint_card(p, cr, col, image=not d.is_hw,
                       label="128K" if d.ps1 else str(d.info.nominal_mb) if d.info and d.info.nominal_mb else None)
        x, w = cr.right() + 32, r.right() - cr.right() - 62
        from PySide6.QtGui import QFontMetrics
        f = T.font(24, 600)
        p.setFont(f)
        p.setPen(QColor(T.text))
        name = QFontMetrics(f).elidedText(d.name, Qt.TextElideMode.ElideMiddle, int(w - 120))
        p.drawText(QRectF(x, r.y() + 22, w, 32), ALIGN_L, name)
        tw = QFontMetrics(f).horizontalAdvance(name)
        bc = {"ro": T.cyan, "rw": T.warn, "error": T.err, "busy": T.accent}.get(kind, T.text2)
        paint_pill(p, x + tw + 14, r.y() + 28, 22, label, bc, dot=True)
        f = T.font(12, mono=True)
        p.setFont(f)
        p.setPen(QColor(T.text2))
        sub = (d.card_id and f"{'contents' if d.ps1 else 'card'} ID {d.card_id}") if d.is_hw else short_path(d.key)
        p.drawText(QRectF(x, r.y() + 56, w, 20), ALIGN_L,
                   QFontMetrics(f).elidedText(sub or "", Qt.TextElideMode.ElideMiddle, int(w)))
        if d.used_kb is None or not d.total_kb:
            p.setFont(T.font(13))
            p.setPen(QColor(T.text3))
            p.drawText(QRectF(x, r.y() + 92, w, 24), ALIGN_L, "Capacity not read yet.")
            return
        frac = d.used_kb / d.total_kb
        bar = QRectF(x, r.y() + 98, w, 16)
        col = capacity_color(frac)
        glow_rect(p, QRectF(bar.x(), bar.y(), max(16, bar.width() * frac), bar.height()), 8,
                  col or T.accent, 8, 60)
        paint_bar(p, bar, frac, col, track="#050912", glow=False)
        y = bar.bottom() + 10
        for label, val, c in (("Used", d.used_kb, col or T.accent), ("Free", d.free_kb, T.text3),
                              ("Total", d.total_kb, None)):
            if c:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(c))
                p.drawRoundedRect(QRectF(x, y + 6, 9, 9), 2.5, 2.5)
                x += 16
            f = T.font(12)
            p.setFont(f)
            p.setPen(QColor(T.text3))
            p.drawText(QRectF(x, y, 80, 22), ALIGN_L, label)
            x += QFontMetrics(f).horizontalAdvance(label) + 8
            f = T.font(13, 600, mono=True)
            p.setFont(f)
            p.setPen(QColor(T.text))
            v = fmt_kb(val) + (f"  {frac * 100:.0f}%" if label == "Used" else "")
            p.drawText(QRectF(x, y, 200, 22), ALIGN_L, v)
            x += QFontMetrics(f).horizontalAdvance(v) + 28


def rng(v):
    if not v:
        return "none"
    s = ", ".join(str(x) for x in v[:16])
    return s + (f", … ({len(v)})" if len(v) > 16 else "")


class DetailsTab(QWidget):
    check = Signal()
    open_folder = Signal()
    read = Signal()

    def __init__(self):
        super().__init__()
        self.dev = None
        self._sig = 0
        self.hero = Hero()
        self.notes = vbox(spacing=10)
        self.p_fs = Panel("File system", "chip")
        self.p_geo = Panel("Geometry", "table")
        self.p_auth = Panel("Identity", "key")
        self.p_mount = Panel("Mount", "mount")
        self.kv = {}
        for name, panel in (("fs", self.p_fs), ("geo", self.p_geo), ("auth", self.p_auth),
                            ("mount", self.p_mount)):
            self.kv[name] = KV(label_w=124)
            panel.lay.addWidget(self.kv[name])
            panel.lay.addStretch(1)
        self.b_check = Button("Check card", "health", size="s")
        self.b_check.clicked.connect(self.check)
        self.p_fs.head_row.addWidget(self.b_check)
        self.b_open = Button("Open folder", "external", size="s")
        self.b_open.clicked.connect(self.open_folder)
        self.p_mount.head_row.addWidget(self.b_open)
        grid = QGridLayout()
        grid.setSpacing(14)
        grid.addWidget(self.p_fs, 0, 0)
        grid.addWidget(self.p_geo, 0, 1)
        grid.addWidget(self.p_auth, 1, 0)
        grid.addWidget(self.p_mount, 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        col = vbox(self.hero, self.notes, grid, None, margins=(20, 16, 20, 20), spacing=14)
        inner = holder(col)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner.setAutoFillBackground(False)
        sc.viewport().setAutoFillBackground(False)
        self.setLayout(vbox(sc))

    def set_device(self, dev):
        self.dev = dev
        self.refresh()

    def refresh(self):
        d = self.dev
        self.hero.dev = d
        self.hero.update()
        sig = d and (d.key, id(d.info), len(d.saves), len(d.deleted), d.free_kb, d.info_stale, d.warning, d.error and d.error.text, d.fmcb,
                     d.mount and d.mount.identity, d.usable)
        self.b_check.setEnabled(bool(d and d.usable and not d.mount and not d.busy))
        if sig == self._sig:
            return
        self._sig = sig
        while self.notes.count():
            w = self.notes.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        if d is None:
            return
        i = d.info
        if d.warning:
            self.notes.addWidget(Callout("warn", d.warning, "Interrupted write"))
        if d.error:
            self.notes.addWidget(Callout("error", d.error.text))
        if i and i.journal == "pending":
            self.notes.addWidget(Callout("info", "An interrupted write is stored in the card's journal. "
                                         "The next read-write mount finishes it.", "Pending journal"))
        if i and i.readonly:
            self.notes.addWidget(Callout("info", i.why_readonly + " Reading, exporting and backing up work.", i.maker_text or
                                         "Read-only card"))
        if i and i.pro2:
            self.notes.addWidget(Callout("info", "Its virtual cards can be managed with Tools, MemCard PRO2. The reader cannot "
                                         "tell its device ID; enter it there.", "MemCard PRO2"))
        if d.fmcb:
            self.notes.addWidget(Callout("fmcb", "FreeMcBoot is installed. Its boot files are signed "
                                         "for this one physical card: formatting, restoring or cloning "
                                         "can destroy them, and a copy will not boot elsewhere."))
        dash = "–"
        if i and i.ps1:
            self._ps1(d, i)
        elif i:
            stale = " (read before mounting)" if d.info_stale else ""
            self.kv["fs"].set([
                ("Type", "PS2 memory card" if i.card_type in (0, 2) or not d.is_hw else f"type {i.card_type}"),
                ("Format", {"ps2": "PS2 image with ECC (.ps2)", "raw": "PS2 image without ECC (raw)"}
                 .get(i.format, i.format or dash) if not d.is_hw else "PS2 native"),
                ("Version", i.version or dash),
                ("Formatted", "yes" if i.formatted else "no", None if i.formatted else T.warn),
                ("ECC", "yes" if i.ecc else "no"),
                ("Journal", i.journal or dash, T.warn if i.journal == "pending" else None),
                ("Flags", f"0x{i.flags:02x}"),
                ("IFC clusters", rng(i.ifc)),
                ("Root directory", f"cluster {i.rootdir}"),
                ("FreeMcBoot", "detected" if d.fmcb else "not detected", T.violet if d.fmcb else None)])
            self.kv["geo"].set([
                ("Raw size", fmt_bytes(i.total_bytes)),
                ("Page", f"{i.page_size} bytes"),
                ("Cluster", f"{i.cluster_size} bytes ({i.pages_per_cluster} pages)"),
                ("Erase block", f"{i.pages_per_block} pages"),
                ("Pages", f"{i.pages}"), ("Clusters", f"{i.clusters}"),
                ("FAT data area", f"offset {i.alloc_offset}, end {i.alloc_end}"),
                ("Max allocatable", f"{i.max_alloc}"),
                ("Backup blocks", rng(i.backup_blocks)),
                ("Bad blocks", rng(i.bad_blocks), T.err if i.bad_blocks else None)])
            if d.is_hw:
                self.kv["auth"].set([
                    ("Kind", i.maker_text or dash, T.warn if i.maker in ("third-party", "mmce", "unknown") else None),
                    ("Card ID", (i.card_id or "not available") + stale),
                    ("Login", i.login or dash),
                    *([("MMCE reply", i.mmce)] if i.mmce else []),
                    ("Writing", "never: can only be read" if i.readonly else "with a backup each time" if i.volatile else "possible", T.warn if i.readonly else None),
                    ("MagicGate", {"magicgate": "authenticated", "none": "not used by this card"}
                     .get(i.auth, i.auth or dash), T.ok if i.auth == "magicgate" else None),
                    ("Key file", short_path(i.keyfile) if i.keyfile else dash),
                    ("Adaptor", "USB 054c:02ea")])
            else:
                self.kv["auth"].set([("File", short_path(d.key)), ("Card ID", "images have none"),
                                     ("MagicGate", "not used for images")])
        else:
            why = "not readable while mounted" if d.mount else "not read"
            self.kv["fs"].set([("Information", why)])
            self.kv["geo"].set([("Information", why)])
            self.kv["auth"].set([("Card ID", why)] if d.is_hw else [("File", short_path(d.key))])
        m = d.mount
        if m:
            self.kv["mount"].set([
                ("Folder", short_path(m.mountpoint)),
                ("Mode", "read-only" if m.ro else "read-write", T.cyan if m.ro else T.warn),
                ("Options", m.options or dash),
                ("Driver", f"process {m.pid}" if m.pid else "not running", None if m.pid else T.err),
                ("Source", "card adaptor" if d.is_hw else "image file")])
        else:
            self.kv["mount"].set([("State", "not mounted")])
        self.b_open.setVisible(bool(m))

    def _ps1(self, d, i):
        self.kv["fs"].set([
            ("Type", "PS1 memory card" if d.is_hw else "PS1 card image"),
            ("Format", "PS1 native"),
            ("Formatted", "yes" if i.formatted else "no", None if i.formatted else T.warn),
            ("Saves", str(len(d.saves))),
            ("Recoverable", f"{len(d.deleted)} deleted" if d.deleted else "none"),
            ("Error checks", "checksum per sector, no ECC" if d.is_hw else "none in images")])
        self.kv["geo"].set([
            ("Raw size", fmt_bytes(i.total_bytes)),
            ("Sector", f"{i.page_size} bytes"), ("Sectors", f"{i.pages}"),
            ("Block", f"{i.cluster_size} bytes ({i.pages_per_cluster} sectors)"),
            ("Blocks", "15 for saves, 1 for the system"),
            ("Free blocks", str(d.free_kb // 8) if d.free_kb is not None else "\u2013"),
            ("Remapped sectors", rng(i.bad_blocks), T.err if i.bad_blocks else None)])
        if d.is_hw:
            self.kv["auth"].set([
                ("Contents ID", i.card_id or "not read"),
                ("Serial number", "PS1 cards have none"),
                ("Answers as", "a Sony card" if i.sony_id else "a card of another make"),
                ("MagicGate", "PS1 cards have none"),
                ("Adaptor", "USB 054c:02ea")])
        else:
            self.kv["auth"].set([("File", short_path(d.key)), ("MagicGate", "PS1 cards have none")])


