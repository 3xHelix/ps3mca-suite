"""The main window: layout, actions and every confirmation."""

import json
import os
import subprocess

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QMainWindow, QMenu, QSizePolicy, QStackedWidget, QWidget

from .. import APP_NAME, APP_VERSION, guard, ops, plat
from ..util import SAVE_EXTS, clean, fmt_kb, host_filename, short_path, stamp, unique_path
from . import icons
from .contents import ContentsTab
from .details import DetailsTab
from .inspector import Inspector
from .logtab import LogTab
from .mcp2_ui import MemCardSheet
from .overlay import ChoiceSheet, ConfirmSheet, MessageSheet, Overlay, Sheet
from .settings_ui import CompareSheet, ConvertSheet, FmcbSheet, NewImageSheet, SettingsSheet, field
from .sidebar import MIME, Sidebar
from .status import StatusBar, Toasts, ToolBar
from .theme import T
from .transfer import ConflictSheet, TransferView
from .widgets import AA, Button, Callout, Divider, KV, Panel, Toggle, focus_ring, hbox, holder, text, vbox
from .wizards import BackupWizard, CloneWizard, PathField, RestoreWizard, ensure_dir, pick_open, \
    is_damaged, needs_rebuild, raw_reason, readable_reason, writable_reason


def SYNC_NOTE(d):
    """Shown before every write to an emulator."""
    if d.sd:
        return [("warn", "Only while the device is not running from this SD card. The card file is backed up first; eject the SD card "
                 "afterwards.", f"MemCard PRO2, {d.sd.name}, channel {d.sd.channel}")]
    if not (d.is_hw and d.info and d.info.volatile):
        return []
    if d.content == "ready" and not d.saves:
        return [("error", "All blank cards of such a device look the same from here, so this could be another card or channel than you "
                 "think. Compare with its screen: which card and which channel does it show?", "This card is blank"),
                ("warn", "Only start when its screen is idle. The backup made first takes minutes.", "Memory card emulator")]
    return [("warn", "Only start when its screen is idle. The backup made first takes minutes. Afterwards the device may sync the "
             "card to the cloud; this window then leaves it alone until you press Read card.", "Memory card emulator")]


class TabButton(QAbstractButton):
    def __init__(self, label, icon, key):
        super().__init__()
        self.setText(label)
        self.icon_name, self.key = icon, key
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(118, 44)
        self.setToolTip(f"{label}  (Ctrl+{key})")

    def enterEvent(self, e):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        on = self.isChecked()
        col = T.text if on else T.text2 if self.underMouse() else T.text3
        icons.paint(p, self.icon_name, QRectF(14, 13, 18, 18), T.cyan if on else col)
        p.setFont(T.font(13, 600 if on else 500))
        p.setPen(QColor(col))
        p.drawText(QRectF(40, 0, 90, 44), Qt.AlignmentFlag.AlignVCenter, self.text())
        if on:
            for w, a in ((5, 40), (2.2, 255)):
                p.setPen(QPen(T.c(T.accent, a), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(14, 42), QPointF(self.width() - 14, 42))
        if self.hasFocus():
            focus_ring(p, QRectF(self.rect()).adjusted(3, 5, -3, -5), 8)


class MainWindow(QMainWindow):
    closing_done = Signal()

    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.settings = studio.settings
        self.setWindowTitle(APP_NAME + ("  (demo)" if studio.env.demo else ""))
        self.setMinimumSize(1060, 660)
        self.resize(1360, 840)
        self.setAcceptDrops(True)
        self.dev = None
        self._closing = self._close_when_idle = False
        self._quit_choice = None
        self._devs = set()

        self.sidebar = Sidebar()
        self.contents = ContentsTab(self.settings.view)
        self.contents.state_fn = self.content_state
        self.details = DetailsTab()
        self.logtab = LogTab(studio)
        self.inspector = Inspector()
        self.status = StatusBar()
        self.transfer = TransferView(studio)
        self._make_actions()

        self.tabs = QStackedWidget()
        for w in (self.contents, self.details, self.logtab):
            self.tabs.addWidget(w)
        self.tab_buttons = [TabButton("Contents", "grid", 1), TabButton("Details", "info", 2),
                            TabButton("Log", "log", 3)]
        tabrow = hbox(*self.tab_buttons, None, margins=(10, 2, 16, 0), spacing=2)
        for i, b in enumerate(self.tab_buttons):
            b.clicked.connect(lambda _=False, i=i: self.show_tab(i))
        self.tab_buttons[0].setChecked(True)
        left = vbox(tabrow, Divider(), self.tabs, spacing=0)
        center = QWidget()
        row = hbox(spacing=0)
        row.addLayout(left, 1)
        row.addWidget(self.inspector)
        center.setLayout(row)
        self.pages = QStackedWidget()
        self.pages.addWidget(center)
        self.pages.addWidget(self.transfer)
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        mid = hbox(self.sidebar, self.pages, spacing=0)
        a = self.a
        self.toolbar = ToolBar([
            [(a["mount"], "mount", "Mount", None), (a["unmount"], "unmount", "Unmount", None)],
            [(a["backup"], "backup", "Backup", None), (a["restore"], "restore", "Restore", None),
             (a["clone"], "clone", "Clone", None)],
            [(a["format"], "format", "Format", "err"), (a["refresh"], "refresh", "Refresh", None)]])
        b = Button("Transfer", "transfer", "secondary")
        b.setToolTip("Dual-pane view  (F6)")
        b.clicked.connect(a["dual"].trigger)
        s = Button("", "sliders", "ghost", tip="Settings  (Ctrl+,)")
        s.clicked.connect(a["settings"].trigger)
        self.toolbar.right.addWidget(b)
        self.toolbar.right.addWidget(s)
        root = QWidget()
        lay = vbox(self.toolbar, spacing=0)
        lay.addLayout(mid, 1)
        lay.addWidget(self.status)
        root.setLayout(lay)
        self.setCentralWidget(root)
        self.overlay = Overlay(self)
        self.toasts = Toasts(self)
        self.overlay.active_changed.connect(self._overlay_changed)

        sb = self.sidebar
        sb.selected.connect(self.select_device)
        sb.open_clicked.connect(a["open"].trigger)
        sb.new_clicked.connect(a["new"].trigger)
        sb.close_device.connect(self.close_device)
        sb.menu.connect(self._device_menu)
        sb.dropped.connect(self.drop_on)
        sb.files_dropped.connect(self.drop_files)
        c = self.contents
        c.selection_changed.connect(self._selection)
        c.menu.connect(self._save_menu)
        c.dropped.connect(lambda m: self.drop_on(self.dev, m))
        c.view_changed.connect(lambda v: self.settings.set(view=v))
        c.activated.connect(lambda s: None)
        self.inspector.manage_pro2.connect(a["mcp2"].trigger)
        self.sidebar.manage_pro2.connect(a["mcp2"].trigger)
        self.inspector.export.connect(a["export"].trigger)
        self.inspector.copy.connect(a["copy"].trigger)
        self.inspector.delete.connect(a["delete"].trigger)
        self.details.check.connect(a["check"].trigger)
        self.details.open_folder.connect(a["folder"].trigger)
        self.status.cancel.connect(self.cancel_op)
        self.transfer.closed.connect(lambda: self.show_transfer(False))
        self.transfer.open_clicked.connect(a["open"].trigger)
        self.transfer.request.connect(self.start_transfer)
        self.transfer.pane_drop.connect(lambda m, d: self.drop_on(d, m))

        st = studio
        st.device_added.connect(self._device_added)
        st.device_removed.connect(self._device_removed)
        st.op_started.connect(self._op_started)
        st.op_changed.connect(self._op_changed)
        st.op_finished.connect(self._op_finished)
        st.toast.connect(self._toast)
        st.ask_mount.connect(self._ask_mount)
        st.settings_changed.connect(self._refresh_status)
        st.hw_state.connect(lambda s: self._sync())
        self._tick = QTimer(self, interval=500)
        self._tick.timeout.connect(lambda: self.status.set_op(self.studio.op) if self.studio.op else None)
        self._tick.start()
        for d in st.devices:
            self._device_added(d)
        sb.select(st.devices[0])
        self._sync()

    # -- actions ----------------------------------------------------------------
    def _make_actions(self):
        self.a = {}
        bar = self.menuBar()
        bar.setNativeMenuBar(False)

        def act(menu, key, label, fn, shortcut=None, icon=None, tip="", always=False):
            q = QAction(label, self)
            if shortcut:
                q.setShortcut(QKeySequence(shortcut))
            if icon:
                q.setIcon(icons.icon(icon, T.text2))
            q.setStatusTip(tip)
            q.triggered.connect(lambda _=False: self._run_action(key, fn))
            q.setProperty("always", always)
            menu.addAction(q)
            self.a[key] = q
            return q
        m = bar.addMenu("&File")
        act(m, "open", "Open Image…", self.open_dialog, "Ctrl+O", "folder")
        self.recent_menu = m.addMenu("Open Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        act(m, "sd", "Open MemCard PRO2 SD Card…", self.open_sd, None, "card", "All its cards and channels")
        act(m, "msd", "Browse microSD in Adaptor", self.open_msd, None, "drive",
            "An MC2SIO or MX4SIO adapter in the Sony adaptor: small files, about 4 KB/s")
        act(m, "new", "New Blank Image…", lambda: self.overlay.present(NewImageSheet(self)), "Ctrl+N", "new")
        m.addSeparator()
        act(m, "close", "Close Image", lambda: self.close_device(self.dev), "Ctrl+W", "close")
        m.addSeparator()
        act(m, "settings", "Settings…", lambda: self.overlay.present(SettingsSheet(self)), "Ctrl+,", "sliders")
        m.addSeparator()
        act(m, "quit", "Quit", self.close, "Ctrl+Q", "close", always=True)
        m = bar.addMenu("&Card")
        act(m, "mount", "Mount…", self.mount_dialog, "Ctrl+M", "mount", "Mount as a folder")
        act(m, "unmount", "Unmount", self.unmount, "Ctrl+U", "unmount", "Write cached data and unmount")
        act(m, "folder", "Open Mount Folder", self.open_folder, "Ctrl+Shift+O", "external")
        m.addSeparator()
        act(m, "backup", "Back Up…", lambda: self.overlay.present(BackupWizard(
            self, self.dev if self.dev and not raw_reason(self.dev) else None)), "Ctrl+B", "backup",
            "Copy the whole card to a file")
        act(m, "restore", "Restore…", self.restore_wizard, "Ctrl+Shift+R", "restore",
            "Write an image back to a card")
        act(m, "clone", "Clone…", lambda: self.overlay.present(CloneWizard(self)), "Ctrl+Shift+C", "clone",
            "Copy a card to another card or file")
        m.addSeparator()
        act(m, "format", "Format…", self.format_dialog, "Ctrl+Shift+F", "format", "Erase the card")
        m.addSeparator()
        act(m, "refresh", "Refresh", self.refresh, "F5", "refresh", "Read the card again")
        m = bar.addMenu("&Saves")
        act(m, "import", "Import Save…", self.import_dialog, "Ctrl+I", "import")
        act(m, "export", "Export Save…", self.export_dialog, "Ctrl+E", "export")
        act(m, "export_psv", "Export for PS3 (.psv)…", lambda: self.export_dialog(psv=True), None, "export",
            "A signed save a PS3 imports from USB:/PS3/EXPORT/PSV")
        m.addSeparator()
        act(m, "copy", "Copy To…", lambda: self.copy_dialog(False), "Ctrl+Shift+D", "copy")
        act(m, "move", "Move To…", lambda: self.copy_dialog(True), "Ctrl+Shift+M", "move")
        act(m, "delete", "Delete…", self.delete_dialog, "Del", "trash")
        act(m, "undelete", "Recover Deleted…", self.undelete_dialog, None, "refresh", "PS1 cards only")
        m.addSeparator()
        act(m, "selall", "Select All", self._select_all, "Ctrl+A", "check")
        act(m, "find", "Filter", lambda: (self.show_tab(0), self.contents.search.setFocus()), "Ctrl+F", "search")
        m.addSeparator()
        act(m, "dual", "Dual-Pane Transfer", lambda: self.show_transfer(self.pages.currentIndex() == 0), "F6",
            "transfer")
        act(m, "vgrid", "Icon View", lambda: self.contents.set_view("grid"), "Ctrl+Alt+1", "grid")
        act(m, "vtable", "Table View", lambda: self.contents.set_view("table"), "Ctrl+Alt+2", "table")
        m = bar.addMenu("&Tools")
        act(m, "check", "Check Card", self.check_card, "Ctrl+K", "health")
        act(m, "compare", "Compare with Image…", lambda: self.overlay.present(CompareSheet(self, self.dev)), None,
            "compare")
        act(m, "ps2set", "PS2 Settings…", self.ps2_settings, None, "sliders", "OPL, FreeMcBoot and uLaunchELF settings on this card")
        act(m, "speed", "Speed Test…", self.speed_test, None, "transfer", "How fast the adaptor reads and writes this card")
        act(m, "convert", "Convert Image…", lambda: self.overlay.present(ConvertSheet(self, self.dev)), None, "copy")
        m.addSeparator()
        act(m, "mcp2", "MemCard PRO2…", lambda: self.overlay.present(MemCardSheet(self)), "Ctrl+Shift+P", "card",
            "Manage the device's virtual cards over the network")
        act(m, "fmcb", "FreeMcBoot…", lambda: self.overlay.present(FmcbSheet(self)), "Ctrl+Shift+B", "chip")
        m.addSeparator()
        for i, (n, ic) in enumerate((("Contents", "grid"), ("Details", "info"), ("Log", "log"))):
            act(m, f"tab{i}", n, lambda i=i: self.show_tab(i), f"Ctrl+{i + 1}", ic)
        m = bar.addMenu("&Help")
        act(m, "keys", "Keyboard Shortcuts", self.show_keys, "F1", "info")
        act(m, "about", f"About {APP_NAME}", self.show_about, None, "card")

    def _run_action(self, key, fn):
        """Every action goes through here: nothing starts underneath a sheet."""
        q = self.a[key]
        if not q.property("always"):
            if self.overlay.active or self._closing:
                return
            self._sync()
            if not q.isEnabled():
                return
        fn()

    def _overlay_changed(self, on):
        self.centralWidget().setEnabled(not on)
        self._sync()

    def _sync(self):
        """Enable exactly what can be done right now; say why for the rest."""
        d, st = self.dev, self.studio
        ov = self.overlay.active or self._closing
        busy = st.busy
        sels = self.contents.selected_saves() if self.tabs.currentIndex() == 0 else []
        valid = all(s.valid for s in sels)
        dual = self.pages.currentIndex() == 1

        def en(key, reason):
            q = self.a[key]
            q.setProperty("why", reason or "")
            q.setEnabled(not reason and not ov)
        wait = "Another operation is running" if busy else ""
        none = "Nothing is selected" if d is None else ""
        m = d.mount if d else None
        usable = "" if d and d.usable else "A microSD adapter is in the adaptor" if d and d.presence == "sd" else "No card"
        read = readable_reason(d) if d else none
        write = writable_reason(d) if d else none
        mount_rw = "" if not (m and m.ro) else "The card is mounted read-only"
        en("mount", none or wait or (plat.NO_MOUNT if plat.IS_WIN and not self.studio.env.demo else "") or
           ("Already mounted" if m else "") or usable or
           ("ps3mca-fuse was not found" if not st.env.have_driver() else "") or
           ("Still reading" if d.content == "loading" else ""))
        en("unmount", none or wait or ("" if m else "Not mounted"))
        en("folder", none or ("" if m else "Not mounted"))
        en("backup", wait or ("" if any(not raw_reason(x) for x in st.devices) else "No card is ready"))
        en("restore", wait or ("" if any(not readable_reason(x) and not x.is_hw for x in st.devices)
                               else "Open an image first"))
        en("clone", wait)
        en("format", none or wait or write)
        en("refresh", none or (wait if d and d.busy else ""))
        en("close", none or ("Only images can be closed" if d and d.is_hw else "Busy" if d and d.busy else ""))
        sel = "" if sels and not dual else "No save is selected"
        bad = "" if valid else "The name cannot be handled safely"
        ready = "" if d and d.usable and d.content == "ready" else "Not read yet"
        # Saves on a mounted card go through the mounted folder.
        fixed = d.info.why_readonly if d and d.info else ""
        writable = mount_rw or fixed if m else fixed or ("" if d and not d.is_hw else write)
        en("export", none or wait or sel or bad or ready)
        en("export_psv", none or wait or sel or bad or ready)
        en("copy", none or wait or sel or bad or ready)
        en("move", none or wait or sel or bad or ready or writable)
        en("delete", none or wait or sel or bad or ready or writable)
        en("undelete", none or wait or usable or ready or ("Unmount it first" if m else write if d and d.is_hw else "")
           or ("" if d and d.deleted else "Nothing to recover (PS1 cards only)"))
        en("import", none or wait or usable or ready or writable or ("Close the transfer view" if dual else ""))
        en("check", none or wait or (raw_reason(d) if d else none))
        en("ps2set", none or wait or ready or ("Not for PS1 cards" if d.ps1 else "") or ("Unmount it first" if m else "")
           or ("Only on cards that can be written" if d.info and d.info.why_readonly else ""))
        en("speed", none or wait or ("Only for the card in the adaptor" if not d.is_hw else "") or ("Unmount it first" if m else "") or
           ("Not for PS1 cards: they always take 10 ms per sector" if d.ps1 else "") or ready)
        sony = self.sony_adaptor()
        en("msd", ("" if sony else "Needs the Sony adaptor") or
           ("Remove the memory card from the adaptor and put the adapter in" if sony.usable else "") or
           ("No microSD adapter in the adaptor" if sony.presence != "sd" else ""))
        en("compare", none or wait or read)
        en("convert", none or wait or read or ("Only images can be converted" if d.is_hw else ""))
        for k in ("open", "sd", "new", "settings", "selall", "find", "dual", "vgrid", "vtable", "fmcb", "mcp2", "keys", "about",
                  "tab0", "tab1", "tab2"):
            en(k, "")
        for k in ("new",):
            en(k, wait)
        self.inspector.b_export.setEnabled(self.a["export"].isEnabled())
        self.inspector.b_copy.setEnabled(self.a["copy"].isEnabled())
        self.inspector.b_del.setEnabled(self.a["delete"].isEnabled())

    # -- devices -----------------------------------------------------------------
    def _device_added(self, d):
        if d.key in self._devs:
            return
        self._devs.add(d.key)
        self.sidebar.add(d)
        d.changed.connect(lambda d=d: self._device_changed(d))
        d.contents_changed.connect(lambda d=d: self._contents_changed(d))
        d.save_changed.connect(lambda s, d=d: self._save_changed(d, s))
        if self.pages.currentIndex() == 1:
            self.transfer.devices_changed()

    def _device_removed(self, d):
        self._devs.discard(d.key)
        self.sidebar.remove(d)
        if self.dev is d:
            self.sidebar.select(self.studio.devices[0])
        self.transfer.devices_changed()

    def select_device(self, d):
        self.dev = d
        self.contents.set_device(d)
        self.details.set_device(d)
        self.inspector.show_selection(d, self.contents.selected_saves())
        self._refresh_status()
        self._sync()

    def _device_changed(self, d):
        if d is self.dev:
            self.details.refresh()
            if not self.contents.selected_saves():
                self.inspector.refresh()
            self.contents.refresh_page()
            self._refresh_status()
        if self.pages.currentIndex() == 1:
            self.transfer.device_changed(d)
        self._sync()

    def _contents_changed(self, d):
        if d is self.dev:
            self.contents.reload()
            self.details.refresh()
            self._refresh_status()
        if self.pages.currentIndex() == 1:
            self.transfer.device_changed(d)
        self._sync()

    def _save_changed(self, d, s):
        if d is self.dev:
            self.contents.save_changed(s)
            if any(x is s for x in self.inspector.saves):
                self.inspector.refresh()
        if self.pages.currentIndex() == 1:
            self.transfer.save_changed(s)

    def _selection(self, saves):
        self.inspector.show_selection(self.dev, saves)
        self._sync()

    def _refresh_status(self):
        self.status.set_device(self.dev, self.studio)

    def content_state(self, d, shown, needle):
        a = self.a

        def go(key):
            return lambda: a[key].trigger()
        if d.is_hw and not d.mount:
            if d.presence == "no_adaptor":
                return ("adaptor", "No card adaptor", "Plug the PS3 Memory Card Adaptor into a USB port. "
                        "Images can be used without it. If it is plugged in: " + plat.adaptor_help(),
                        [("Open image", "folder", "secondary", go("open"))])
            if d.presence == "empty":
                return ("card", "No memory card", "Insert a PlayStation 2 memory card into the adaptor. "
                        "It is only read until you decide otherwise.",
                        [("Open image", "folder", "secondary", go("open"))])
            if d.presence == "sd":
                return self.msd_panel(d)
            if d.presence == "not_ready" and d.pro2_waiting:
                return ("card", "No card ready", "The MemCard PRO2 is plugged in as the adaptor, but has no PS2 card "
                        "ready. Choose one on it, or with Manage. This window continues by itself once it is ready.",
                        [("Manage", "card", "primary", go("mcp2")), ("Open image", "folder", "secondary", go("open"))],
                        T.warn)
            if d.presence == "not_ready":
                return ("card", "No card ready", "The adaptor answers, but has no card ready. On a MemCard PRO2 "
                        "in adaptor mode, choose a PS2 card on it. This window continues by itself once it is "
                        "ready.", [("Open image", "folder", "secondary", go("open"))], T.warn)
            if d.presence == "resting":
                return ("card", "Let the card finish", "It was just written to and may be syncing to the cloud. Nothing is sent to "
                        "it now. Wait until its screen shows that it is idle, then read it again.",
                        [("Read card", "refresh", "primary", go("refresh"))], T.warn)
            if d.presence == "foreign":
                return ("lock", "In use by another program", "Another program is using the card adaptor. "
                        "This window continues by itself as soon as it is free.", [], T.warn)
            if d.presence == "unknown" and not d.error and d.content != "loading":
                if not self.studio.env.have_tool():
                    return ("warn", "ps3mca-cli was not found", "Build it with “make” in the project folder, "
                            "or set its path in Settings.", [("Settings", "sliders", "primary", go("settings"))],
                            T.warn)
                return ("card", "Looking for a card", "Waiting for the card adaptor to report.", [])
        if d.mount and d.error and d.error.code == "removed":
            return ("warn", "The card was removed", "The card was pulled out, or the driver stopped, while it was "
                    "mounted. Data that was not written yet is lost. Unmount it, then mount it again.",
                    [("Unmount", "unmount", "primary", go("unmount"))], T.err)
        if d.error and not d.saves:
            body = {"auth": "The card did not accept the MagicGate login. Check that the key file is present "
                            "and complete (Settings, Programs).",
                    "badfs": "There is no usable file system here. It can be formatted or restored if the card itself still answers.",
                    "ecc": "The card returned data that could not be corrected. Try again, and clean its contacts. "
                           "If it stays, make a backup of what is readable before anything else.",
                    "busy": "The card or file is in use by another program."}.get(d.error.code, d.error.text)
            title = {"auth": "Login refused", "badfs": "Not formatted or damaged", "ecc": "Unreadable data",
                     "busy": "In use", "crash": "The tool stopped unexpectedly",
                     "protocol": "Unreadable answer from the tool"}.get(d.error.code, "Could not read the card"
                                                                        if d.is_hw else "Could not read the image")
            acts = [("Try again", "refresh", "primary", go("refresh"))]
            if d.error.code == "auth":
                acts.append(("Settings", "sliders", "secondary", go("settings")))
            if is_damaged(d):
                fault = d.info.fault
                if d.error.code == "ecc" or fault in ("superblock", "filesystem"):
                    title = "File system damaged"
                    body = ("The card answers, but its " + ("superblock" if fault == "superblock" else "file system") +
                            " cannot be read without errors. Nothing has been written. Try again and clean the "
                            "contacts first; if it stays, use Check for details and Back up to keep a full copy. "
                            "The files may still be recoverable. Formatting is the last resort: it erases everything.")
                acts += [("Check", "health", "secondary", go("check")),
                         ("Back up", "backup", "secondary", go("backup"))]
            if is_damaged(d) and not writable_reason(d):
                acts.append(("Format…", "format", "secondary", go("format")))
            return ("error", title, body, acts, T.err)
        if d.content == "idle" and not d.saves:
            return ("card", "Not read yet", "Read the card to see what is on it.",
                    [("Read card", "refresh", "primary", go("refresh"))])
        if not d.saves and d.content == "ready":
            if d.mount and d.mount.ro:
                return ("card", "Empty card", "There are no saves on this card.", [])
            return ("card", "Empty card", "There are no saves here. Import a save file, or drag saves from another "
                    "card.", [("Import save", "import", "primary", go("import"))])
        if d.saves and not shown and needle:
            return ("search", "No match", f"No save matches “{clean(needle, 40)}”.",
                    [("Clear filter", "close", "secondary", lambda: self.contents.search.clear())])
        return None

    # -- navigation ----------------------------------------------------------------
    def show_tab(self, i):
        self.pages.setCurrentIndex(0)
        self.tabs.setCurrentIndex(i)
        self.tab_buttons[i].setChecked(True)
        self.inspector.setVisible(i == 0)
        self.toasts.layout()
        self._sync()

    def show_pair(self, a, b):
        """Two cards side by side, for copying saves between them."""
        self.sidebar.select(a)
        self.transfer.open(a, b)
        self.pages.setCurrentIndex(1)
        self._sync()

    def show_transfer(self, on):
        if on:
            self.transfer.open(self.dev)
        self.pages.setCurrentIndex(1 if on else 0)
        self._sync()

    def _select_all(self):
        if self.pages.currentIndex() == 1:
            (self.transfer.right if self.transfer.right.list.hasFocus() else self.transfer.left).list.selectAll()
        elif self.contents.search.hasFocus():
            self.contents.search.selectAll()
        else:
            self.contents.current_view().selectAll()

    # A MemCard Pro2 is not polled (it holds back its cloud upload while used), so after it switched cards through
    # its manager the card is read again by itself: 3 s for the switch to settle, then 1 s more.
    PRO2_SETTLE_MS, PRO2_RESCAN_MS = 3000, 1000
    _pro2_seq = 0

    def pro2_switched(self):
        self._pro2_seq += 1
        seq = self._pro2_seq
        self.toasts.add("info", "MemCard Pro2", "The card changed. It is read again in a few seconds.")
        QTimer.singleShot(self.PRO2_SETTLE_MS,
                          lambda: QTimer.singleShot(self.PRO2_RESCAN_MS, lambda: self._pro2_reread(seq, 0)))

    def _pro2_reread(self, seq, tries):
        if seq != self._pro2_seq or self._closing:
            return                      # a newer switch replaced this one
        st = self.studio
        hw = st.pro2_dev()
        if st.busy or hw.busy:
            if tries < 15:
                QTimer.singleShot(1000, lambda: self._pro2_reread(seq, tries + 1))
            return
        if hw.mount:
            return
        if st.resting:
            return st.end_rest()        # ends the pause after a write and reads the card
        st.rescan()
        st.load(hw, user=True)

    def refresh(self):
        d = self.dev
        if d and d.is_hw and self.studio.resting:
            return self.studio.end_rest()
        if d and d.is_hw and d.presence == "sd" and not d.mount:
            p = self.msd_panel(d)
            return p.load(p.path, info=True) if not p.running else None
        self.studio.rescan()
        self.studio.load(d, user=True)

    # -- images ---------------------------------------------------------------------
    def open_dialog(self):
        for p in pick_open(self, "Open memory card images", self.settings.path_of("backup_dir"), many=True):
            self.open_path(p)

    def sony_adaptor(self):
        """The Sony adaptor (not a MemCard PRO2 acting as one), if one is plugged in."""
        return next((d for d in self.studio.hw_devices if d.adaptor != "emulator" and not d.is_pro2 and
                     d.presence != "no_adaptor"), None)

    def msd_panel(self, d=None):
        """The microSD browser shown in Contents for an adapter in the adaptor (made the first time)."""
        if getattr(self, "_msd", None) is None:
            from .msd_ui import MicroSdPanel
            self._msd = MicroSdPanel(self)
        if d is not None:
            self._msd.set_device(d)
        return self._msd

    def open_msd(self):
        d = self.sony_adaptor()
        if d and d.presence == "sd" and not self.overlay.active:
            self.sidebar.select(d)
            self.show_tab(0)

    def open_sd(self, folder=None):
        from .sd_ui import SdSheet
        from .. import sdcard
        if folder is None:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(self, "Choose the SD card of the MemCard PRO2")
        if not folder or self.overlay.active:
            return None
        root = sdcard.root_of(folder)
        if not root:
            return self.toasts.add("warn", "Not a MemCard PRO2 SD card", "There is no PS2 folder here.")
        return self.overlay.present(SdSheet(self, root))

    def open_path(self, path):
        try:
            d = self.studio.open_image(path)
        except (ValueError, OSError) as e:
            return self.toasts.add("error", "Cannot open", clean(str(e)))
        if not self.overlay.active:
            self.sidebar.select(d)
        return d

    def close_device(self, d):
        if d is None or d.is_hw or self.overlay.active:
            return
        if d.mount:
            return self.overlay.present(MessageSheet("The image is mounted",
                                                     "Unmount it before closing it.", "info"))
        if not self.studio.close_image(d):
            self.toasts.add("warn", "Busy", "The image is in use by a running operation.")

    def _fill_recent(self):
        m = self.recent_menu
        m.clear()
        for p in self.settings.recent:
            q = m.addAction(icons.icon("image", T.text2), short_path(clean(p, 120)).replace("&", "&&"))
            q.triggered.connect(lambda _=False, p=p: self.overlay.active or self.open_path(p))
        if not self.settings.recent:
            m.addAction("No recent images").setEnabled(False)

    # -- running operations ------------------------------------------------------------
    def run(self, op, prepare=None):
        """Start an operation, or explain why not."""
        if self.studio.busy:
            self.toasts.add("warn", "Busy", "Another operation is still running.")
            return False
        try:
            if prepare:
                prepare()
        except OSError as e:
            self.toasts.add("error", "Cannot start", clean(str(e)))
            return False
        return self.studio.run(op)

    def _op_started(self, op):
        self.status.set_op(op)
        self._sync()

    def _op_changed(self, op):
        self.status.set_op(op)
        self._sync_cancel()

    def _sync_cancel(self):
        pass

    def _op_finished(self, op):
        self.status.set_op(None)
        o = op.outcome
        self._sync()
        wizard = isinstance(self.overlay.top, Sheet) and getattr(self.overlay.top, "op", None) is op or \
            op.kind in ("sd_browse", "sd_write")       # the microSD panel says how it went
        if wizard:
            pass
        elif o.ok:
            text_ = {"mount": self._mounted_text(op), "unmount": "It is safe to unplug the card.",
                     "create": "The image was created."}.get(op.kind)
            if op.kind == "check":
                self.check_result(op)
            elif op.kind == "speed":
                self.speed_result(op)
            elif op.kind == "settings_read":
                self.ps2_settings_result(op)
            elif op.kind == "save_convert":
                self.convert_result(op)
            elif op.kind not in ("verify", "backup", "restore", "clone"):
                self.toasts.add("ok", op.title, text_ or "Done.")
        elif o.code == "cancelled":
            self.toasts.add("info", op.title, "Cancelled.")
        elif op.kind not in ("backup", "restore", "clone") and not self._closing:
            self.error_sheet(op)
        if self._close_when_idle:
            QTimer.singleShot(0, self.close)

    def _mounted_text(self, op):
        o = op.outcome
        mp = o.data.get("mountpoint") if o and o.ok else None
        return f"Available at {short_path(mp)}" if mp else "Mounted."

    def error_sheet(self, op):
        o = op.outcome
        notes = []
        if op.writes and o.code in ("crash", "protocol", "io", "removed"):
            notes.append(("warn", "The operation was interrupted while it may have been writing. Check the card "
                          "before using it in a console."))
        self.overlay.present(MessageSheet("Did not complete", op.title, "error",
                                          [("error", o.text)] + notes))

    def cancel_op(self):
        op = self.studio.op
        if op and not op.cancel():
            self.toasts.add("warn", "Cannot be interrupted now", "The card is being written. It can be cancelled "
                            "only at a safe point.")

    def _toast(self, kind, title, body):
        if self.settings.notify:
            self.toasts.add(kind, title, body)
            if not self.isActiveWindow() and not guard.testing() and not self.studio.env.demo:
                try:
                    if plat.IS_WIN:
                        raise OSError("no notify-send")
                    subprocess.Popen(["notify-send", "-a", APP_NAME, "-i", icons.APP_ICON, "--",
                                      title, body], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                except OSError:
                    pass

    # -- mount ------------------------------------------------------------------------
    def mount_dialog(self, rw=None):
        self._mount_sheet(self.dev, rw)

    def _mount_sheet(self, d, rw=None):
        sheet = MountSheet(self, d, rw)
        self.overlay.present(sheet)
        return sheet

    def _ask_mount(self, d):
        if self.overlay.active or self.studio.busy:
            return
        gen = d.generation

        def go(rw):
            # The toast may be old: it must still be the same card.
            if d.generation != gen or d.mount or self.overlay.active:
                return self.toasts.add("warn", "The card changed", "Use Mount to mount the current card.")
            if rw:
                return self.confirm_rw(d, self.settings.path_of("mountpoint"))
            self.run(ops.make_mount(self.studio, d.guard(), self.settings.path_of("mountpoint"), False))
        self.toasts.add("info", "Mount this card?", "A PS1 card was inserted." if d.ps1 else f"Card {d.card_id or ''} was inserted.",
                        [("Read-only", "secondary", lambda: go(False)), ("Read-write…", "ghost", lambda: go(True))],
                        ms=20000)

    def confirm_rw(self, d, mountpoint):
        g = d.guard()
        notes = [("info", "Never pull the card while it is mounted, not even read-only. Always unmount first.")]
        if d.fmcb:
            notes.insert(0, ("fmcb", "Deleting or changing its signed files stops it from booting.",
                             "This is a FreeMcBoot card"))
        s = ConfirmSheet("Mount read-write?", "Programs will be able to change and delete what is on it.",
                         self._facts(d) + [("Folder", short_path(mountpoint))], notes,
                         "Mount read-write", ack="Mount this card so that it can be written to.", icon="unlock")
        s.accepted.connect(lambda: self.run(ops.make_mount(self.studio, g, mountpoint, True)))
        self.overlay.present(s)
        return s

    def _facts(self, d):
        rows = [("Device", d.name)]
        if d.is_hw:
            if d.mount:
                rows.append(("Mounted at", short_path(d.mount.mountpoint)))
            if d.card_id:
                rows.append(("Contents ID" if d.ps1 else "Card ID", d.card_id + ("  (read before mounting)" if d.info_stale else "")))
            elif not d.mount:
                rows.append(("Contents ID" if d.ps1 else "Card ID", "not read" if d.ps1 else "none (not a MagicGate card)"))
        else:
            rows.append(("File", short_path(d.key)))
        return rows

    def unmount(self):
        if self.dev and self.dev.mount:
            self.run(ops.make_unmount(self.studio, self.dev))

    def open_folder(self):
        m = self.dev and self.dev.mount
        if m and not guard.testing():
            QDesktopServices.openUrl(QUrl.fromLocalFile(m.mountpoint))

    # -- whole-card actions ---------------------------------------------------------------
    def restore_wizard(self):
        d = self.dev
        hw = self.studio.adaptor_dev()
        if d and not d.is_hw:
            return self.overlay.present(RestoreWizard(self, d, hw if not writable_reason(hw) else None))
        self.overlay.present(RestoreWizard(self, None, d if d and not writable_reason(d) else None))

    def format_dialog(self):
        self.overlay.present(FormatSheet(self, self.dev))

    def check_card(self):
        self.run(ops.make_check(self.studio, self.dev.key, self.dev.label))

    def check_result(self, op):
        d = op.outcome.data
        bad = bool(d["errors"] or d["ecc_bad"] or d["lost_clusters"])
        notes = [("error", e) for e in d["errors"][:6]]
        notes += [("warn", w) for w in d.get("warnings", [])[:4]]
        if d["lost_clusters"]:
            notes.append(("info", "Lost clusters only waste space; no save is damaged by them."))
        self._present_later(MessageSheet(
            "Problems were found" if bad else "The card is consistent", op.title,
            "warn" if bad else "ok", notes,
            [("File system", f"{len(d['errors'])} errors" if d["errors"] else "no errors"),
             *([] if self.dev and self.dev.ps1 else
               [("ECC corrected", str(d["ecc_corrected"])), ("ECC failures", str(d["ecc_bad"])),
                ("Lost clusters", str(d["lost_clusters"]))])]))

    def ps2_settings(self):
        from .. import ps2schemas
        d = self.dev
        if d and d.content == "ready" and not d.ps1 and not d.mount:
            self.run(ops.make_read_settings(self.studio, d.guard(), [s.path for s in ps2schemas.SPECS]))

    def convert_result(self, op):
        r = op.outcome.data
        if r["bad"]:
            return self.overlay.present(MessageSheet(
                "Cannot import", "Nothing was written.", "error",
                [("error", clean(e, 200), clean(n, 80)) for n, e in r["bad"][:4]]))
        for n, note in r["notes"]:
            self.toasts.add("warn", clean(n, 60), note)
        d = self.studio.device(r["dev"])
        if d is not None and r["paths"]:
            QTimer.singleShot(0, lambda: self.start_import(d, r["paths"], converted=True))

    def ps2_settings_result(self, op):
        from .ps2settings_ui import Ps2SettingsSheet
        d = self.studio.device(op.devices[0])
        if d is not None:
            self._present_later(Ps2SettingsSheet(self, d, op.outcome.data["files"]))

    def speed_test(self):
        from .speed_ui import SpeedSheet
        if self.dev and self.dev.is_hw:
            self.overlay.present(SpeedSheet(self, self.dev))

    def speed_result(self, op):
        from .speed_ui import result_sheet
        self._present_later(result_sheet(op))

    def verify_result(self, op):
        o = op.outcome
        if not o.ok:
            return
        same = o.data["equal"]
        self._present_later(MessageSheet(
            "Identical" if same else "Different",
            "Both sides contain exactly the same data." if same else f"{o.data['differ']} blocks differ.",
            "ok" if same else "warn"))

    def _present_later(self, sheet):
        QTimer.singleShot(0, lambda: self.overlay.present(sheet))

    # -- saves ------------------------------------------------------------------------------
    def _sel(self):
        return [s for s in self.contents.selected_saves() if s.valid]

    def delete_dialog(self):
        d, saves = self.dev, self._sel()
        if not saves:
            return
        g = d.guard([s.name for s in saves])
        notes = []
        sysf = [s for s in saves if s.kind == "system"]
        if d.fmcb and any(s.kind in ("system", "app") for s in saves):
            notes.append(("fmcb", "This selection contains system or application folders. Without its signed files "
                          "the card no longer boots FreeMcBoot, and a backup cannot bring that back on another card.",
                          "This is a FreeMcBoot card"))
        elif sysf:
            notes.append(("warn", "System data stores console settings used by games and by the DVD player."))
        if any(s.protected for s in saves):
            notes.append(("warn", "A protected save is selected."))
        notes += SYNC_NOTE(d)
        n = len(saves)
        names = ", ".join(s.title for s in saves[:3]) + (f" and {n - 3} more" if n > 3 else "")
        s = ConfirmSheet(f"Delete {'this save' if n == 1 else f'{n} saves'}?", "Its space is freed. Until that is reused, Recover Deleted can bring it back." if d.ps1
                         else "This cannot be undone.",
                         [("Saves", names), ("Size", fmt_kb(sum(x.kb for x in saves)))] + self._facts(d), notes,
                         "Delete", icon="trash",
                         ack="I understand what will be lost." if notes else None)
        s.accepted.connect(lambda: self.run(ops.make_delete(self.studio, g)))
        self.overlay.present(s)
        return s

    def undelete_dialog(self):
        d = self.dev
        if not d or not d.deleted:
            return
        names, g = list(d.deleted), d.guard()
        s = ConfirmSheet(f"Recover {len(names)} deleted save{'s' if len(names) > 1 else ''}?",
                         "Their data is still on the card and is marked as used again.",
                         [("Saves", clean(", ".join(names[:4]), 120))] + self._facts(d), [], "Recover",
                         danger=False, icon="refresh")
        s.accepted.connect(lambda: self.run(ops.make_undelete(self.studio, g, names)))
        self.overlay.present(s)

    def export_dialog(self, folder=None, psv=False):
        d, saves = self.dev, self._sel()
        if not saves:
            return
        g = d.guard([s.name for s in saves])
        if folder is None:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(self, "Export saves to", self.settings.path_of("backup_dir"))
        if not folder or self.overlay.active:
            return
        outs, used = [], set()
        ext = ".mcs" if d.ps1 else ".psu"
        for s in saves:
            if psv:                     # the name the PS3 looks for, which other tools use too
                from ..formats.saves import psv_filename
                base = psv_filename(s.name)
                p = unique_path(os.path.join(folder, host_filename(base[:-4], ".PSV")))
            else:
                p = unique_path(os.path.join(folder, host_filename(s.name, ext)))
            while p in used:
                p = os.path.splitext(p)[0] + "_" + (".PSV" if psv else ext)
            used.add(p)
            outs.append((s.name, p))
        self.run(ops.make_export_psv(self.studio, g, outs, d.ps1) if psv else ops.make_export(self.studio, g, outs))

    def import_dialog(self, paths=None):
        d = self.dev
        if paths is None:
            paths = pick_open(self, "Import saves", self.settings.path_of("backup_dir"),
                              ("PS1 saves (*.mcs *.mcx *.psx *.psv)" if d.ps1 else
                               "PS2 saves (*.psu *.max *.cbs *.xps *.sps *.psv)") + ";;All files (*)", many=True)
        if paths:
            self.start_import(d, paths)

    def _psu_name(self, path, ps1=False):
        from .. import ident
        if ps1:
            from ..formats import ps1 as fmt
            with open(path, "rb") as f:
                s = fmt.parse_single(f.read(1 << 18))
            return s.name, s.blocks * 8
        m = ident.psu()
        with open(path, "rb") as f:
            data = f.read(128 << 20)
        if m is not None:
            s = m.parse(data)
            return s.name, sum((len(x[1]) + 1023) // 1024 + 1 for x in s.files) + 2
        raise ValueError("no PSU module")

    def start_import(self, d, paths, converted=False):
        if self.overlay.active or self.studio.busy or d is None:
            return
        if not converted:
            try:
                other = [p for p in paths if not ops.native_save(p, d.ps1)]
            except OSError as e:
                return self.overlay.present(MessageSheet("Cannot import", "Nothing was written.", "error",
                                                         [("error", clean(str(e), 200), "")]))
            if other:                   # .max .cbs .xps .sps .psv: turned into .psu / .mcs first, off the UI thread
                self.run(ops.make_convert_saves(self.studio, d.key, list(paths), d.ps1))
                return
        items, bad = [], []
        for p in paths:
            try:
                name, kb = self._psu_name(p, d.ps1)
                from ..util import check_name
                items.append((os.path.abspath(p), check_name(name), kb))
            except Exception as e:
                bad.append((os.path.basename(p), str(e)))
        if bad:
            return self.overlay.present(MessageSheet(
                "Cannot import", "Nothing was written.", "error",
                [("error", clean(e, 200), clean(n, 80)) for n, e in bad[:4]]))
        if len({n for _, n, _ in items}) != len(items):
            return self.overlay.present(MessageSheet("Cannot import", "Two of the files contain the same save. "
                                                     "Import them one after the other.", "error"))
        on = {s.name: s for s in d.saves}
        conflicts = [(on[n].title, n, (kb, 0), (on[n].kb, on[n].modified)) for _, n, kb in items if n in on]

        def decided(dec):
            todo = []
            for p, n, kb in items:
                act, new = dec.get(n, ("new", None))
                if act != "skip":
                    todo.append((p, n, kb, new if act == "rename" else None, act == "replace"))
            self._confirm_write(d, "Import", [(on[t[1]].title if t[1] in on else t[1], t[2], t[4]) for t in todo],
                                [t[1] for t in todo if t[4]],
                                lambda g: ops.make_import(self.studio, g, [(t[0], t[3], t[4]) for t in todo]))
        self._resolve(d, conflicts, decided)

    def _resolve(self, d, conflicts, decided):
        if not conflicts:
            return decided({})
        s = ConflictSheet(d.label, conflicts, {x.name for x in d.saves})
        s.decided.connect(decided)
        self.overlay.present(s)

    def _confirm_write(self, d, verb, rows, replaced, make, src_guard=None, move_from=None):
        """rows: [(title, kb, replaces)]. The guard is taken now and shown to the user."""
        if not rows:
            return self.toasts.add("info", verb, "Nothing to do.")
        kb = sum(r[1] for r in rows)
        if d.free_kb is not None and kb > d.free_kb:
            return self.overlay.present(MessageSheet(
                "Not enough space", f"Nothing was written to {d.label}.", "error", [],
                [("Needed", fmt_kb(kb)), ("Free", fmt_kb(d.free_kb)), ("Missing", fmt_kb(kb - d.free_kb))]))
        g = d.guard(replaced)
        danger = bool(replaced) or move_from is not None

        def go():
            self.run(make(g))
        if not d.is_hw and not danger and not d.sd:
            return go()
        n = len(rows)
        facts = [("Saves", ", ".join(clean(r[0], 60) for r in rows[:3]) + (f" and {n - 3} more" if n > 3 else "")),
                 ("Size", fmt_kb(kb))] + [("To" if k == "Device" else k, v) for k, v in self._facts(d)]
        notes = []
        if replaced:
            notes.append(("warn", f"{len(replaced)} existing save{'s' if len(replaced) > 1 else ''} will be replaced. "
                          "The old version is kept until the new one is completely written."))
        if move_from is not None:
            notes.append(("warn", f"After the copy has been verified, the originals are deleted from {move_from.label}."))
            if move_from.fmcb:
                notes.append(("fmcb", "The source card has FreeMcBoot: its signed files only work on that card."))
        if d.fmcb and replaced:
            notes.append(("fmcb", "The destination has FreeMcBoot. Replacing its signed files stops it from booting."))
        notes += SYNC_NOTE(d)
        s = ConfirmSheet(f"{verb} {n} save{'s' if n > 1 else ''}?", "", facts, notes, verb, danger=danger,
                         icon="warn" if danger else "import",
                         ack="I understand that this overwrites or deletes data." if danger else None)
        s.accepted.connect(go)
        self.overlay.present(s)
        return s

    def start_transfer(self, src, saves, dst, move):
        if self.overlay.active or self.studio.busy or src is dst or not saves:
            return
        if not dst.usable or dst.content != "ready":
            return self.toasts.add("warn", "Not ready", "The destination has not been read yet.")
        for dev, need in ((dst, True), (src, move)):
            why = "It is mounted read-only." if need and dev.mount and dev.mount.ro else \
                "The card has no readable ID, so writing to it cannot be made safe." \
                if need and dev.is_hw and not dev.mount and not dev.card_id else ""
            if why:
                return self.overlay.present(MessageSheet("Cannot write", f"{dev.name}: {why}", "error"))
        sg = src.guard([s.name for s in saves])
        on = {s.name: s for s in dst.saves}
        conflicts = [(s.title, s.name, (s.kb, s.modified), (on[s.name].kb, on[s.name].modified))
                     for s in saves if s.name in on]
        verb = "Move" if move else "Copy"

        def decided(dec):
            todo = []
            for s in saves:
                act, new = dec.get(s.name, ("new", None))
                if act != "skip":
                    todo.append((s, new if act == "rename" else None, act == "replace"))
            sg.saves = {s.name: sg.saves[s.name] for s, _, _ in todo}
            self._confirm_write(dst, verb, [(s.title, s.kb, r) for s, _, r in todo],
                                [s.name for s, _, r in todo if r],
                                lambda g: ops.make_transfer(self.studio, sg, g,
                                                            [(s.name, new, r) for s, new, r in todo], move),
                                move_from=src if move else None)
        self._resolve(dst, conflicts, decided)

    def copy_dialog(self, move):
        saves = self._sel()
        src = self.dev
        dests = [d for d in self.studio.devices if d is not src]
        if not saves:
            return
        self.overlay.present(TargetSheet(self, src, saves, dests, move))

    # -- drag and drop ----------------------------------------------------------------------
    def drop_on(self, dst, mime):
        if dst is None or self.overlay.active:
            return
        if mime.hasFormat(MIME):
            try:
                d = json.loads(bytes(mime.data(MIME).data()))
                src = self.studio.device(d["key"])
                names, gen = list(d["names"]), d["generation"]
            except (ValueError, KeyError, TypeError):
                return
            if src is None or src is dst:
                return
            if src.generation != gen:
                return self.toasts.add("warn", "The card changed", "The dragged saves are no longer what they were.")
            saves = [s for s in (src.save(n) for n in names if isinstance(n, str)) if s and s.valid]
            return self.start_transfer(src, saves, dst, False)
        self.drop_files([u.toLocalFile() for u in mime.urls() if u.isLocalFile()], dst)

    def drop_files(self, paths, dst=None):
        if self.overlay.active:
            return
        psu = [p for p in paths if p.lower().endswith(SAVE_EXTS)]
        for p in paths:
            if p not in psu and os.path.isfile(p):
                self.open_path(p)
        if psu:
            d = dst or self.dev
            why = "" if d and d.usable and d.content == "ready" else "The card has not been read yet."
            if d and d.info and d.info.readonly:
                why = d.info.why_readonly
            if d and d.mount and d.mount.ro:
                why = "The card is mounted read-only."
            if d and d.is_hw and not d.mount and not d.card_id:
                why = "The card has no readable ID."
            if why:
                return self.toasts.add("warn", "Cannot import", why)
            self.start_import(d, psu)

    def dragEnterEvent(self, e):
        if any(u.isLocalFile() for u in e.mimeData().urls()) and not self.overlay.active:
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.drop_files([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    # -- menus ---------------------------------------------------------------------------------
    def _menu(self, keys, pos):
        m = QMenu(self)
        for k in keys:
            m.addSeparator() if k is None else m.addAction(self.a[k])
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        m.popup(pos)
        return m

    def _device_menu(self, d, pos):
        keys = ["mount", "unmount", "folder", None, "backup", "restore", "check", None, "import", "refresh", None,
                "format"]
        self._menu(keys + ([] if d.is_hw else [None, "convert", "close"]), pos)

    def _save_menu(self, pos):
        if self.contents.selected_saves():
            self._menu(["export", "copy", "move", None, "delete"], pos)
        else:
            self._menu(["import", "selall", None, "refresh"], pos)

    # -- misc sheets --------------------------------------------------------------------------------
    def apply_settings(self, tools_changed=False):
        T.reduce_motion = self.settings.reduce_motion
        T.set_accent(self.settings.accent)
        T.apply()
        self.setWindowIcon(icons.app_icon())
        for w in self.findChildren(QWidget):
            QWidget.update(w)       # item views overload update(index) in some Qt versions
        self.contents.grid._bg = None
        if tools_changed:
            a = self.studio.arbiter
            a.set_watch(False)
            QTimer.singleShot(600, lambda: not self._closing and self.studio.env.have_tool() and a.set_watch(True))
        self._sync()

    def show_keys(self):
        rows = [(q.text().replace("&", "").replace("…", ""), q.shortcut().toString())
                for q in self.a.values() if not q.shortcut().isEmpty()]
        s = Sheet("Keyboard shortcuts", "", "info", None, 640)
        n = (len(rows) + 1) // 2
        s.body.addLayout(hbox(KV(rows[:n], label_w=170, gap=4), KV(rows[n:], label_w=170, gap=4), spacing=24))
        s.foot.addStretch(1)
        s.focus_first = s.add_button(Button("Close"), s.dismiss)
        self.overlay.present(s)

    def show_about(self):
        self.overlay.present(MessageSheet(
            APP_NAME, "PlayStation 2 and PS1 memory cards through the PS3 Memory Card Adaptor.", "info", [],
            [("Version", APP_VERSION), ("ps3mca-cli", self.studio.driver_version or "not found"),
             ("Tool", short_path(self.studio.env.tool)), ("Driver", short_path(self.studio.env.driver)),
             ("Licence", "GPL version 3"), ("Artwork", "original; not affiliated with Sony")]))

    # -- closing ---------------------------------------------------------------------------------------
    def closeEvent(self, e):
        st = self.studio
        op = st.op or st._starting
        if op is not None and not self._closing:
            e.ignore()
            if op.critical:
                return self._refuse_close()
            if self._close_when_idle:
                return None
            return self._ask_close_busy(op)
        if op is not None:
            e.ignore()
            return None
        # Background tasks count too: a process of ours may still hold the adaptor.
        if not self._closing and self._quit_choice is None:
            m = [d for d in st.devices if d.mount]
            if m:
                e.ignore()
                return self._ask_close_mounted(m[0])
        self._closing = True
        self._sync()
        if st.shutdown():
            e.accept()
            self._tick.stop()
            self.closing_done.emit()
            return None
        e.ignore()
        QTimer.singleShot(60, self.close)
        return None

    def _top_is(self, name):
        return self.overlay.top is not None and self.overlay.top.objectName() == name

    def _refuse_close(self):
        self._close_when_idle = False
        if self._top_is("refuse"):
            return
        s = MessageSheet("The card is being written", "Closing now could damage it. This window can be closed as "
                         "soon as the write has finished.", "warn",
                         [("warn", "Do not unplug the card or the adaptor, and do not shut down the computer.")])
        s.setObjectName("refuse")
        self.overlay.present(s)

    def _ask_close_busy(self, op):
        if self._top_is("askbusy"):
            return
        s = ChoiceSheet("An operation is running", op.title,
                        [("stay", "Keep it running", "primary"), ("stop", "Cancel it and close", "secondary")],
                        "clock", T.warn)
        s.setObjectName("askbusy")

        def go(k):
            if k != "stop":
                return
            cur = self.studio.op or self.studio._starting
            if cur is None:
                return self.close()
            # It may have begun to write while the question was open.
            if cur.critical or not (cur.cancel() if cur.running else False):
                return self._refuse_close()
            self._close_when_idle = True
        s.chosen.connect(go)
        self.overlay.present(s)

    def _ask_close_mounted(self, d):
        if self._top_is("askmounted"):
            return
        mode = "read-only" if d.mount.ro else "read-write"
        s = ChoiceSheet("A card is still mounted", f"{d.name} is mounted {mode} at {short_path(d.mount.mountpoint)}.",
                        [("stay", "Cancel", "ghost"), ("leave", "Leave it mounted", "secondary"),
                         ("unmount", "Unmount and close", "primary")], "mount", T.accent,
                        notes=[("info", "A mounted card keeps working without this window. "
                                "Unmount it before unplugging.")])
        s.setObjectName("askmounted")

        def go(k):
            if k == "leave":
                self._quit_choice = "leave"
                self.close()
            elif k == "unmount" and d.mount:
                if self.run(ops.make_unmount(self.studio, d)):
                    def done(op):
                        self.studio.op_finished.disconnect(done)
                        if op.outcome.ok:
                            QTimer.singleShot(0, self.close)
                    self.studio.op_finished.connect(done)
        s.chosen.connect(go)
        self.overlay.present(s)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "toasts"):
            self.toasts.layout()


class MountSheet(Sheet):
    def __init__(self, main, d, rw=None):
        super().__init__("Mount as a folder", d.name, "mount", None, 560)
        from .widgets import Segmented
        self.main, self.dev = main, d
        s = main.settings
        self.generation = d.generation
        mode = ("rw" if rw else "ro") if rw is not None else s.mount_mode
        modes = [("ro", "Read-only", "lock"), ("rw", "Read-write", "unlock")]
        if d.ps1 or (d.info and d.info.mount_ro_only):
            mode, modes = "ro", modes[:1]
        self.mode = Segmented(modes, mode, 38)
        self.mode.changed.connect(self._mode)
        default = s.path_of("mountpoint") if d.is_hw else os.path.join(
            os.path.dirname(s.path_of("mountpoint")), host_filename(os.path.splitext(os.path.basename(d.key))[0]))
        self.path = PathField(main.studio.env, default, "dir")
        self.ro_note = Callout("info", "PS1 cards are always mounted read-only. Use this window to change them." if d.ps1 else
                               d.info.why_mount_ro if d.info and d.info.mount_ro_only else
                               "The safest choice: nothing on the card can be changed.")
        self.rw_note = Callout("warn", "Programs will be able to change and delete what is on it. You will be asked "
                               "to confirm.")
        pan = Panel(margins=(16, 12, 16, 12), radius=10)
        pan.lay.addWidget(KV(main._facts(d), label_w=100))
        self.body.addWidget(pan)
        self.body.addLayout(field("Mode", "", self.mode))
        self.body.addWidget(self.ro_note)
        self.body.addWidget(self.rw_note)
        self.body.addLayout(field("Folder", "Must be empty. It is created if it does not exist.", self.path))
        self.path.changed.connect(self._check)
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Mount", "mount", "primary"), self.go)
        self.focus_first = self.mode
        self._mode(mode)

    def _mode(self, v):
        self.ro_note.setVisible(v == "ro")
        self.rw_note.setVisible(v == "rw")
        self.b_ok.setText("Mount" if v == "ro" else "Continue")
        self.main.overlay.relayout()

    def _check(self):
        if hasattr(self, "b_ok"):
            self.b_ok.setEnabled(self.path.ok())

    def go(self):
        if not self.is_open or not self.path.ok():
            return
        d, path = self.dev, self.path.path
        self.close_now()
        if d.generation != self.generation or d not in self.main.studio.devices:
            return self.main.toasts.add("warn", "The card changed", "Nothing was mounted.")
        if self.mode.value == "rw":
            return self.main.confirm_rw(d, path)
        self.main.run(ops.make_mount(self.main.studio, d.guard(), path, False))


class FormatSheet(ConfirmSheet):
    """Native format only; the other file systems are shown, with the reason."""

    def __init__(self, main, d):
        self.main, self.dev = main, d
        self.guard = d.guard()
        env = main.studio.env
        folder = main.settings.path_of("backup_dir")
        base = f"before-format-{d.card_id[:6]}" if d.card_id else \
            "before-format-" + host_filename(os.path.splitext(os.path.basename(d.key))[0])
        self.pre = PathField(env, os.path.join(folder, f"{base}-{stamp()}{'.mcr' if d.ps1 else '.ps2'}"))
        fs = QWidget()
        lay = vbox(spacing=5)
        for name, on, why in ((("PS1 native" if d.ps1 else "PS2 native"), True, "new empty file system, standard layout" if needs_rebuild(d) else
                              ("all 15 blocks, standard layout" if d.ps1 else "quick format, keeps the card's geometry")),
                              ("FAT32", False, "not possible here" if d.ps1 else "needs about 33 MB"),
                              ("exFAT", False, "not possible here")):
            row = QWidget()
            dot = _Radio(on)
            row.setLayout(hbox(dot, text(name, 13, 600 if on else 400, role=None if on else "faint"),
                               text(why, 12, role="muted" if on else "faint"), None, spacing=9))
            lay.addWidget(row)
        fs.setLayout(lay)
        fs_why = text("FAT32 and exFAT are unavailable: the adaptor is not a block device, no console or computer "
                      "could read such a card" + ("." if d.ps1 else ", and it would destroy a signed FreeMcBoot."), 12, role="faint", wrap=True)
        notes = []
        if d.fmcb:
            notes.append(("fmcb", "Its signed boot files cannot be restored from a copy on another card. After "
                          "formatting you need the on-console installer again.", "This is a FreeMcBoot card"))
        notes += SYNC_NOTE(d)
        self.rebuild = needs_rebuild(d)
        ack = "I understand that FreeMcBoot will stop working on this card." if d.fmcb else None
        if self.rebuild:
            notes.append(("warn", "The file system is too damaged for a quick format, so a new empty one is "
                          "written. Files that could still be recovered, including any FreeMcBoot, are lost from "
                          "the card. The safety backup keeps every page as it is, damage included.", "Last resort"))
            ack = "I understand that this card's files, even recoverable ones, will be erased."
        phrase = f"FORMAT {d.card_id[-6:]}" if d.is_hw and d.card_id else "FORMAT"
        # Always on when the sheet opens: switching it off is a choice for this one time.
        self.keep = Toggle("Back up first", True)
        self.check2 = Toggle("Verify the backup", main.settings.verify)
        self.no_pre = Callout("warn", "Straight to it. No way back.", "No backup")
        super().__init__("Format this card?" if d.is_hw else "Format this image?", "Every save on it will be erased.",
                         main._facts(d) + [("Will be lost", "everything (contents unreadable)" if self.rebuild else
                                           f"{len(d.saves)} saves, {fmt_kb(d.used_kb)}")],
                         notes, "Format", typed=phrase, icon="format", width=600,
                         ack=ack,
                         body_widgets=(fs, fs_why, holder(hbox(self.keep, self.check2, None, spacing=24)), self.pre, self.no_pre))
        self.body.setSpacing(9)
        self.keep.toggled.connect(self._keep)
        self._keep(True)
        self.pre.changed.connect(self._check)
        self.accepted.connect(self._go)

    def ready(self):
        if not hasattr(self, "no_pre"):
            return False
        if not self.keep.isChecked():
            return not self.ack or self.ack.isChecked()     # nothing to type
        return super().ready() and self.pre.ok()

    def _keep(self, on):
        self.pre.setVisible(on)
        self.check2.setVisible(on)
        self.no_pre.setVisible(not on)
        self.edit.setVisible(on)
        self.typed_lab.setVisible(on)
        self.b_ok.setText("Format" if on else "Format now")
        self.focus_first = self.edit if on else self.b_cancel
        self._check()
        self.main.overlay.relayout()

    def _go(self):
        pre = self.pre.path if self.keep.isChecked() else None
        self.main.run(ops.make_format(self.main.studio, self.guard, pre, self.rebuild, self.check2.isChecked()),
                      lambda: pre and ensure_dir(self.main.studio.env, pre))


class _Radio(QWidget):
    def __init__(self, on):
        super().__init__()
        self.on = on
        self.setFixedSize(18, 18)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(AA)
        p.setPen(QPen(QColor(T.accent if self.on else T.line2), 1.5))
        p.setBrush(QColor(T.bg0))
        p.drawEllipse(QPointF(9, 9), 7, 7)
        if self.on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T.cyan))
            p.drawEllipse(QPointF(9, 9), 3.5, 3.5)


class TargetSheet(Sheet):
    """Choose where to copy or move the selected saves."""

    def __init__(self, main, src, saves, dests, move):
        from .wizards import Choice
        n = len(saves)
        super().__init__("Move to" if move else "Copy to", f"{n} save{'s' if n > 1 else ''}, "
                         f"{fmt_kb(sum(s.kb for s in saves))} from {src.name}", "move" if move else "copy", None, 600)
        self.main, self.src, self.saves, self.move = main, src, saves, move
        self.gen = src.generation
        self.dst = None
        for d in dests:
            why = "" if d.usable and d.content == "ready" else d.badge[1]
            if d.mount and d.mount.ro:
                why = "Mounted read-only"
            elif d.info and d.info.readonly:
                why = "Can only be read"
            elif d.is_hw and not d.mount and d.usable and not d.card_id:
                why = "No readable card ID"
            desc = f"{fmt_kb(d.free_kb)} free" if d.free_kb is not None else "–"
            c = Choice(d.name, desc + (f"   {d.card_id}" if d.card_id else ""), dev=d, reason=why)
            c.clicked.connect(lambda _=False, d=d: self._pick(d))
            self.body.addWidget(c)
            self.focus_first = self.focus_first or c
        if not dests:
            self.body.addWidget(Callout("info", "Open or create an image first. It then appears here."))
        self.foot.addStretch(1)
        b = self.add_button(Button("Cancel"), self.dismiss)
        self.focus_first = self.focus_first or b
        self.b_ok = self.add_button(Button("Continue", None, "primary"), self.go)
        self.b_ok.setEnabled(False)

    def _pick(self, d):
        self.dst = d
        self.b_ok.setEnabled(True)

    def go(self):
        if not self.is_open or self.dst is None:
            return
        self.close_now()
        if self.src.generation != self.gen:
            return self.main.toasts.add("warn", "The card changed", "Nothing was copied.")
        self.main.start_transfer(self.src, self.saves, self.dst, self.move)


