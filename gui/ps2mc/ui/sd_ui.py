"""The SD card of a MemCard PRO2: every card and channel, opened like any other image."""

import os

from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem

from .. import sdcard
from ..ops import Operation
from ..tasks import FnTask
from ..util import fmt_bytes, short_path, stamp
from .overlay import ConfirmSheet, Sheet
from .theme import T
from .widgets import Button, Callout, hbox, text


class SdSheet(Sheet):
    def __init__(self, main, root):
        super().__init__("MemCard PRO2 SD card", short_path(root), "card", None, 860, 620)
        self.main, self.root = main, root
        self.slots = []
        self.list = QListWidget()
        self.list.setFont(T.font(13, mono=True))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemSelectionChanged.connect(self._sync)
        self.list.itemDoubleClicked.connect(lambda _i: self.open())
        self.body.addWidget(Callout("warn", "Only while the device is not running from this SD card. Before every change the card file is "
                                    "copied to the backup folder and compared. Eject the SD card before taking it out.",
                                    "Changing cards here"))
        self.body.addWidget(self.list, 1)
        self.msg = text("", 12, role="muted", wrap=True, select=True)
        self.body.addWidget(self.msg)
        self.b_open = Button("Open", "folder", "secondary")
        self.b_open.clicked.connect(lambda: self.open())
        self.b_pair = Button("Copy between these two", "transfer", "primary")
        self.b_pair.clicked.connect(lambda: self.pair())
        self.b_tpl = Button("Use as template…", "copy", "secondary")
        self.b_tpl.clicked.connect(lambda: self.template())
        self.b_all = Button("Back up all…", "backup", "secondary")
        self.b_all.clicked.connect(lambda: self.backup_all())
        self.body.addWidget(text("Ctrl+click or Shift+click to choose several. Two cards of the same kind open side by side "
                                 "for copying and moving saves.", 12, role="faint", wrap=True))
        self.body.addLayout(hbox(self.b_pair, self.b_open, self.b_tpl, None, self.b_all))
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)
        self.reload()

    def reload(self):
        self.slots = sdcard.scan(self.root)
        self.list.clear()
        for s in self.slots:
            self.list.addItem(QListWidgetItem(f"{s.system}  {s.name[:34]:<35}channel {s.channel}   {s.id[:16]:<17}{fmt_bytes(s.size)}"))
        self.msg.setText(f"{len(self.slots)} card files. Channels that were never used have no file." if self.slots else
                         "No card files were found here.")
        self._sync()

    def sels(self):
        rows = sorted({self.list.row(i) for i in self.list.selectedItems()})
        return [self.slots[r] for r in rows if 0 <= r < len(self.slots)]

    def sel(self):
        s = self.sels()
        return s[0] if len(s) == 1 else None

    def _sync(self):
        s, many = self.sel(), self.sels()
        pair = len(many) == 2 and many[0].system == many[1].system
        self.b_open.setText(f"Open {len(many)}" if len(many) > 1 else "Open")
        self.b_open.setEnabled(0 < len(many) <= 8)
        self.b_pair.setEnabled(pair)
        self.b_pair.setToolTip("" if pair else "Choose exactly two cards of the same kind (PS2 or PS1)")
        self.b_tpl.setEnabled(bool(s and s.system == "PS2" and not self.main.studio.busy))
        self.b_all.setEnabled(bool(self.slots) and not self.main.studio.busy)

    def open(self):
        many = self.sels()
        if not many or len(many) > 8 or not self.is_open:
            return
        self.close_now()
        for s in many:
            self.main.open_path(s.path)

    def pair(self):
        many = self.sels()
        if len(many) != 2 or many[0].system != many[1].system or not self.is_open:
            return
        self.close_now()
        a, b = (self.main.open_path(s.path) for s in many)
        if a and b:
            self.main.show_pair(a, b)

    def _run(self, title, kind, label, fn):
        def body(_op):
            return (yield FnTask(label, fn))
        self.close_now()
        self.main.run(Operation(title, kind, body, []))

    def backup_all(self):
        folder = os.path.join(self.main.settings.path_of("backup_dir"), f"pro2-sd-{stamp()}")
        s = ConfirmSheet("Back up every card?", "", [("Cards", str(len(self.slots))),
                         ("Size", fmt_bytes(sum(x.size for x in self.slots))), ("To", short_path(folder))], [], "Back up",
                         danger=False, icon="backup")
        s.accepted.connect(lambda: self._run("Back up the SD card", "backup_sd", "Copying", sdcard.copy_all(self.slots, folder)))
        self.main.overlay.present(s)

    def template(self):
        c = self.sel()
        if not c or c.system != "PS2":
            return
        dst = sdcard.template_path(self.root, c)
        if os.path.lexists(dst):
            self.msg.setText("There already is a template of this size. Remove it first: " + short_path(dst))
            return
        s = ConfirmSheet("Use as a template?", "With “use templates” on, new cards of this size start as a copy of it. Existing cards "
                         "do not change.", [("Card", f"{c.name}, channel {c.channel}"), ("File", short_path(dst))],
                         [("info", "According to the device's older web page; not tested with current firmware.")], "Copy",
                         danger=False, icon="copy")
        s.accepted.connect(lambda: self._run("Make a template", "template", "Copying", sdcard.make_template(self.root, c)))
        self.main.overlay.present(s)
