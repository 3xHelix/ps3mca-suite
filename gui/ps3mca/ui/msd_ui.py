"""A microSD card in a memory card slot adapter (MC2SIO, MX4SIO) in the Sony adaptor, shown in the main window.

The adaptor passes an SD card one byte at a time (about 4 KB/s, reading and writing alike), so this is for settings
and small files, not games. Every write names the card by its ID, and a file is backed up before it is replaced or
deleted."""

import os
import shutil
import tempfile
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QHeaderView, QLineEdit, QPlainTextEdit, QTreeWidget, \
    QTreeWidgetItem, QWidget

from .. import tool
from ..ops import OpError, Operation, Try
from ..util import clean, fmt_bytes, short_path, stamp, unique_path
from .overlay import ConfirmSheet, MessageSheet, Sheet
from .theme import T
from .widgets import Button, hbox, text, vbox

SPEED = 4000                        # bytes a second, measured: for the time a copy will take
EDIT_MAX = 256 << 10                # the biggest file Edit opens
PUT_MAX = 8 << 20                   # the biggest file Copy from PC sends (about an hour)
BIG = 64 << 10                      # above this a write says how long it takes before it starts
BAD = set('/\\:*?"<>|')
BOM = b"\xef\xbb\xbf"


def _name_ok(n):
    return isinstance(n, str) and n not in ("", ".", "..") and "/" not in n and "\\" not in n and "\0" not in n


def name_problem(n):
    """Why the SD card's file system cannot hold this name, or ""."""
    if not n:
        return "Enter a name."
    if n in (".", ".."):
        return "That name is reserved."
    if len(n) > 255:
        return "The name is too long (at most 255 characters)."
    if any(c in BAD for c in n):
        return "A name cannot contain / \\ : * ? \" < > |"
    if any(ord(c) < 32 or ord(c) == 127 for c in n):
        return "A name cannot contain control characters."
    if n.endswith((" ", ".")):
        return "A name cannot end with a space or a dot."
    return ""


def entries_of(d):
    """The folder's entries from sd-ls, folders first; anything malformed left out."""
    out = []
    for e in d.get("entries") if isinstance(d.get("entries"), list) else []:
        if not isinstance(e, dict) or not _name_ok(e.get("name")):
            continue
        size = e.get("size") if isinstance(e.get("size"), int) and e.get("size") >= 0 else 0
        mt = e.get("mtime") if isinstance(e.get("mtime"), int) and e.get("mtime") > 0 else 0
        out.append({"name": e["name"], "dir": e.get("dir") is True, "size": size, "mtime": mt})
    return sorted(out, key=lambda e: (not e["dir"], e["name"].casefold()))


def eta(nbytes):
    s = int(nbytes / SPEED) + 1
    return f"about {s} s" if s < 90 else f"about {round(s / 60)} min" if s < 5400 else f"about {s / 3600:.1f} hours"


def write_eta(nbytes):
    """Written, then read back to check it."""
    return eta(2 * nbytes)


def card_id_of(info):
    c = info.get("card_id") if isinstance(info, dict) else None
    return c.lower() if isinstance(c, str) and len(c) == 16 and all(x in "0123456789abcdefABCDEF" for x in c) else None


def facts_of(m):
    """fs · size · free · label, from sd-info."""
    m = m or {}
    bits = [str(m.get("fs") or "")]
    if isinstance(m.get("bytes"), int):
        bits.append(fmt_bytes(m["bytes"]))
    if isinstance(m.get("free_bytes"), int):
        bits.append(f"{fmt_bytes(m['free_bytes'])} free")
    if isinstance(m.get("label"), str) and m["label"]:
        bits.append(f"“{clean(m['label'], 40)}”")
    if isinstance(m.get("product"), str) and m["product"]:
        bits.append(f"card {clean(m['product'], 12)}")
    return " · ".join(b for b in bits if b)


class Text:
    """A file's bytes as text, and how to turn edited text back into the same kind of bytes."""

    def __init__(self, data):
        if b"\0" in data:
            raise ValueError("binary")
        self.bom = data.startswith(BOM)
        try:
            s, self.enc = data[3 if self.bom else 0:].decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            s, self.enc, self.bom = data.decode("latin-1"), "latin-1", False
        self.eol = "\r\n" if "\r\n" in s else "\n"
        self.text = s.replace("\r\n", "\n") if self.eol == "\r\n" else s

    def encode(self, s):
        """Raises UnicodeEncodeError for a character the file's encoding cannot hold."""
        return (BOM if self.bom else b"") + (s.replace("\n", "\r\n") if self.eol == "\r\n" else s).encode(self.enc)

    @property
    def describe(self):
        return ("UTF-8" + (" with BOM" if self.bom else "") if self.enc == "utf-8" else "Latin-1") + \
            (" · CRLF line endings" if self.eol == "\r\n" else " · LF line endings")


class MicroSdPanel(QWidget):
    """The SD card's folders, in the Contents tab while the adapter is in the adaptor."""

    def __init__(self, main):
        super().__init__()
        self.main, self.studio = main, main.studio
        self.dev = None
        self.path, self.entries, self.op = "/", [], None
        self.listed = False             # the folder shown was read from this card
        self.session = 0                # changes each time the adapter goes in or out
        self._cid = None
        self._info_tried = False
        self._auto_tried = False        # the top folder is read by itself once; after a failure, Refresh
        self._pending = None            # (path, info, note): to read when the adaptor is free
        self._hooked = set()
        self._live = False              # the adapter is in, as far as this panel has seen
        self.card = text("", 13, 500, wrap=True, select=True)
        self.note = text("Slow by design: about 4 KB/s, one byte at a time through the adaptor. Fine for settings, "
                         "cheats and other small files; copy games with a USB card reader.", 12, role="faint", wrap=True)
        self.where = text("/", 13, mono=True, select=True)
        self.b_up = Button("Up", "up", "ghost", tip="The folder above")
        self.b_up.clicked.connect(lambda: self.up())
        self.b_reload = Button("Refresh", "refresh", "ghost", tip="Read the folder and the card's details again")
        self.b_reload.clicked.connect(lambda: self.load(self.path, info=True))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", "Modified"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setFont(T.font(13))
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.itemActivated.connect(lambda it, _c: self.activate(it))
        self.tree.itemSelectionChanged.connect(self._sync)
        self.msg = text("", 12, role="muted", wrap=True, select=True)
        self.b_edit = Button("Edit", "edit", "secondary")
        self.b_edit.clicked.connect(lambda: self.edit())
        self.b_put = Button("Copy from PC…", "import", "secondary")
        self.b_put.clicked.connect(lambda: self.copy_in())
        self.b_mkdir = Button("New Folder…", "plus", "secondary")
        self.b_mkdir.clicked.connect(lambda: self.new_folder())
        self.b_del = Button("Delete…", "trash", "secondary")
        self.b_del.clicked.connect(lambda: self.delete())
        self.b_copy = Button("Copy to PC…", "export", "primary")
        self.b_copy.clicked.connect(lambda: self.copy())
        self.setLayout(vbox(vbox(self.card, self.note, spacing=3),
                            hbox(self.b_up, self.where, None, self.b_reload),
                            self.tree, self.msg,
                            hbox(self.b_edit, self.b_put, self.b_mkdir, self.b_del, None, self.b_copy),
                            margins=(20, 4, 20, 16), spacing=10))
        self.layout().setStretch(2, 1)
        self.studio.op_started.connect(lambda _op: self._sync())
        self.studio.op_finished.connect(self._other_finished)
        self._sync()

    # -- the device ------------------------------------------------------------------------
    def set_device(self, dev):
        """Called whenever the Contents tab shows this adapter."""
        if dev is not self.dev:
            self.dev = dev
            self.reset()
            self._live = dev.presence == "sd"
        if dev.key not in self._hooked:
            self._hooked.add(dev.key)
            dev.changed.connect(lambda d=dev: self._dev_changed(d))
        self._show_card()
        self._sync()
        if self.isVisible():
            QTimer.singleShot(0, self, self._auto)

    def reset(self):
        """Taken out, or another adapter: start again at the top folder."""
        self.session += 1
        self.path, self.entries, self.listed = "/", [], False
        self._cid, self._info_tried, self._pending, self._auto_tried = None, False, None, False
        self.tree.clear()
        self.where.setText("/")
        self.msg.setText("")
        top = self.main.overlay.top
        if isinstance(top, EditSheet) and top.panel is self:
            top.close_now()
        self._show_card()
        self._sync()

    def _dev_changed(self, d):
        if d is not self.dev:
            return
        cid = card_id_of(d.msd)
        if d.presence != "sd":
            if self._live:
                self.reset()
            self._live = False
        elif not self._live:
            self._live = True
            self._cid = cid
        elif cid and self._cid and cid != self._cid:
            self.reset()                # another card in the same adapter
            self._cid = cid
        elif cid:
            self._cid = cid
        self._show_card()
        self._sync()

    def _show_card(self):
        m = self.dev.msd if self.dev else None
        f = facts_of(m)
        self.card.setText(f"microSD · {f}" if f else "microSD in an MC2SIO or MX4SIO adapter")

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self, self._auto)

    def _auto(self):
        """Read what is due (the top folder at first) once the adaptor is free."""
        d = self.dev
        if not d or d.presence != "sd" or self.running or not self.isVisible():
            return
        want = self._pending or (None if self.listed or self._auto_tried else (self.path, False, None))
        if not want:
            return
        if self.studio.busy:
            self._pending = want
            if not self.listed:
                self.msg.setText("Waiting for another operation to finish…")
            return
        self._pending = None
        self._auto_tried = True
        self.load(*want)

    def _other_finished(self, op):
        if op is not self.op:
            QTimer.singleShot(0, self, self._auto)
        self._sync()

    # -- running the tool ----------------------------------------------------------------
    @property
    def running(self):
        """An operation of this panel's was started and has not finished (it may still wait for its turn)."""
        return self.op is not None and self.op.outcome is None

    def _start(self, title, body, done, writes=False):
        """One operation on the adapter; `done(outcome)` unless the adapter went away meanwhile."""
        session = self.session

        def finished(o):
            self.op = None
            if session == self.session:
                done(o)
            self._sync()
        op = Operation(title, "sd_write" if writes else "sd_browse", body, [self.dev.key], writes=writes)
        op.finished.connect(lambda _x: finished(op.outcome))
        self.op = op
        if not self.main.run(op):
            self.op = None
            self.msg.setText("Another operation is still running.")
        self._sync()
        return self.op is not None

    def load(self, path, info=False, note=None):
        """List `path`; with `info` (or when nothing is known yet) also read the card's details again."""
        st, arg = self.studio, self.dev.arg
        need_info = info or (self.dev.msd is None and not self._info_tried)
        self._info_tried = self._info_tried or need_info
        if not self.listed and not note:
            self.msg.setText("Reading the SD card…")

        def body(_op):
            got = (yield Try(st.env.task(tool.build("sd-info", arg), "Reading the SD card"))) if need_info else None
            listing = yield st.env.task(tool.build("sd-ls", arg, path), "Reading the folder")
            return {"info": got.data if got and got.ok else None, "ls": listing}

        def done(o):
            if not o.ok:
                err = clean(o.text or "The SD card could not be read.", 300)
                self.msg.setText(f"{note} The folder could not be read again: {err}" if note else err)
                return
            if o.data.get("info"):
                session = self.session
                self._set_info(o.data["info"])
                if session != self.session:     # another card: from its top folder
                    return QTimer.singleShot(0, self, self._auto)
            self.path, self.entries, self.listed = path, entries_of(o.data["ls"]), True
            self._fill(note)
        self._start("Read the SD card", body, done)

    def _set_info(self, info):
        cid = card_id_of(info)
        if cid and self._cid and cid != self._cid:
            self.reset()
        self._cid = cid or self._cid
        self.dev.msd = info
        self._show_card()
        self.dev.changed.emit()

    def _fill(self, note=None):
        self.tree.clear()
        self.where.setText(self.path)
        for e in self.entries:
            it = QTreeWidgetItem([("▸ " if e["dir"] else "  ") + e["name"], "" if e["dir"] else fmt_bytes(e["size"]),
                                  time.strftime("%Y-%m-%d %H:%M", time.gmtime(e["mtime"])) if e["mtime"] else ""])
            it.setData(0, Qt.ItemDataRole.UserRole, e)
            it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tree.addTopLevelItem(it)
        n = len(self.entries)
        self.msg.setText(note or ("This folder is empty." if not n else
                                  f"{n} item{'s' if n != 1 else ''}. Double-click a folder to open it, a file to edit it."))
        self._sync()

    def _after_write(self, o, ok_text, writing):
        """Say how it went, then read the folder and the free space again. `writing`: a write had been started."""
        if o.ok:
            note = ok_text
        elif o.code == "cancelled":
            note = "Cancelled." if writing else "Cancelled. Nothing was written."
        else:
            note = "This is not the SD card that was read before, so nothing was written. Its details are read again." \
                if o.code == "confirm" else clean(o.text, 300)
            notes = [("warn", "It was interrupted while it may have been writing. Check the file on the card.")] \
                if writing and o.code in ("crash", "protocol", "io", "removed") else []
            unchanged = not writing or o.code in ("confirm", "exists", "notempty", "notfound", "unsupported", "readonly",
                                                  "space", "refused", "usage")
            self.main.overlay.present(MessageSheet("The SD card was not changed" if unchanged else "Did not complete",
                                                   note, "error", notes))
        self.msg.setText(note)
        if self.dev and self.dev.presence == "sd" and o.code not in ("removed", "no_card"):
            self._pending = (self.path, True, note)
            QTimer.singleShot(0, self, self._auto)

    # -- moving about ----------------------------------------------------------------------
    def _child(self, name):
        return self.path.rstrip("/") + "/" + name

    def activate(self, it):
        e = it.data(0, Qt.ItemDataRole.UserRole)
        if not e or self.running:
            return
        if e["dir"]:
            self.load(self._child(e["name"]))
        elif self.b_edit.isEnabled():
            self.edit()

    def enter(self, it):
        e = it.data(0, Qt.ItemDataRole.UserRole)
        if e and e["dir"] and not self.running:
            self.load(self._child(e["name"]))

    def up(self):
        if self.path != "/" and not self.running:
            self.load(self.path.rstrip("/").rsplit("/", 1)[0] or "/")

    def selected(self):
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self.tree.selectedItems()]

    def _write_reason(self):
        if self.dev is None or self.dev.presence != "sd":
            return "No microSD adapter"
        if not self.listed:
            return "Not read yet"
        if self.dev.msd is not None and not card_id_of(self.dev.msd):
            return "The card's ID is unknown (ps3mca-cli too old?), so it is not written to"
        return ""

    @staticmethod
    def _en(b, why, tip=""):
        b.setEnabled(not why)
        b.setProperty("why", why)
        b.setToolTip(why or tip)

    def _sync(self):
        sel = self.selected()
        wait = "Wait for the SD card to finish" if self.running else \
            "Another operation is running" if self.studio.busy else ""
        write = wait or self._write_reason()
        files = [e for e in sel if not e["dir"]]
        fbytes = sum(e["size"] for e in files)
        self._en(self.b_up, wait or ("At the top" if self.path == "/" else ""))
        self._en(self.b_reload, wait or ("" if self.dev and self.dev.presence == "sd" else "No microSD adapter"))
        self.tree.setEnabled(not self.running)
        self._en(self.b_copy, wait or ("" if sel else "Nothing is selected"),
                 f"{fmt_bytes(fbytes)} in files, {eta(fbytes)}" + (" (and the folders' contents)"
                                                                   if any(e["dir"] for e in sel) else ""))
        self._en(self.b_edit, write or ("" if len(sel) == 1 and files else "Select one file") or
                 (f"Only files up to {fmt_bytes(EDIT_MAX)} can be edited here" if files[0]["size"] > EDIT_MAX else ""),
                 "Change a small text file")
        self._en(self.b_put, write, f"Files up to {fmt_bytes(PUT_MAX)}, into {self.path}")
        self._en(self.b_mkdir, write, f"In {self.path}")
        self._en(self.b_del, write or ("" if sel else "Nothing is selected"),
                 "Files and empty folders. Files are backed up first.")

    # -- writing: the steps every write shares ------------------------------------------------
    def _ident(self, st, arg, got):
        """The card ID to confirm the write with, read again if it is not known."""
        cid = card_id_of(self.dev.msd)
        if cid:
            return cid
        info = yield st.env.task(tool.build("sd-info", arg), "Reading the SD card")
        cid = card_id_of(info)
        if not cid:
            raise OpError("unsupported", "The SD card's ID could not be read, so nothing was written.")
        got["info"] = info
        return cid

    def backup_root(self):
        return os.path.join(self.main.settings.path_of("backup_dir"), "sd-backups")

    def _backup(self, st, arg, paths):
        """Copy these files off the card first. If any of them cannot be, nothing is written."""
        if not paths:
            return None, {}
        root = unique_path(os.path.join(self.backup_root(), stamp()))
        saved = {}
        for p in paths:
            out = os.path.join(root, *[x for x in p.split("/") if x])
            try:
                os.makedirs(os.path.dirname(out), exist_ok=True)
            except OSError as e:
                raise OpError("io", f"Nothing was written: the backup folder could not be made ({e.strerror}).") from None
            o = yield Try(st.env.task(tool.build("sd-get", arg, p, out), "Backing up from the SD card"))
            if not o.ok:
                if o.code in ("cancelled", "removed", "no_card"):
                    raise OpError(o.code, o.msg)
                raise OpError("backup", f"Nothing was written: {p} could not be backed up first. {o.text}")
            saved[p] = out
        return root, saved

    def _write_op(self, title, body, ok_text):
        """A writing operation; `body(st, arg, cid, got)` after the card ID is known. The body sets got["writing"]
        before its first write."""
        st, arg, got = self.studio, self.dev.arg, {}

        def run(_op):
            cid = yield from self._ident(st, arg, got)
            return (yield from body(st, arg, cid, got)) or {}

        def done(o):
            if got.get("info"):
                self._set_info(got["info"])
            self._after_write(o, ok_text(o.data) if o.ok else "", got.get("writing", False))
        return self._start(title, run, done, writes=True)

    # -- editing --------------------------------------------------------------------------------
    def edit(self):
        sel = self.selected()
        if not self.b_edit.isEnabled() or len(sel) != 1 or sel[0]["dir"]:
            return
        e, path = sel[0], self._child(sel[0]["name"])
        st, arg = self.studio, self.dev.arg
        tmp = tempfile.mkdtemp(prefix="ps3mca-sd-")
        out = os.path.join(tmp, "file")

        def body(_op):
            yield st.env.task(tool.build("sd-get", arg, path, out), "Reading the file")
            with open(out, "rb") as f:
                return {"data": f.read(EDIT_MAX + 1)}

        def done(o):
            shutil.rmtree(tmp, ignore_errors=True)
            if not o.ok:
                self.msg.setText(clean(o.text or "The file could not be read.", 300))
                return
            data = o.data["data"]
            if len(data) > EDIT_MAX:
                self.msg.setText(f"{e['name']} is bigger than {fmt_bytes(EDIT_MAX)}: it cannot be edited here.")
                return
            try:
                t = Text(data)
            except ValueError:
                self.msg.setText(f"{e['name']} is not a text file, so it cannot be edited here. Copy it to the PC instead.")
                return
            self.msg.setText("")
            self.main.overlay.present(EditSheet(self, path, data, t))
        if not self._start("Read the SD card", body, done):
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            self.msg.setText(f"Reading {e['name']}, {eta(e['size'])}…")

    def save_edit(self, sheet, new):
        """Write the edited bytes back; the file on the card must still be what was opened."""
        path, old, name = sheet.path, sheet.data, sheet.path.rsplit("/", 1)[-1]
        if sheet.session != self.session:
            self.msg.setText("The SD card was taken out since the file was opened. Nothing was written.")
            return False
        tmp = tempfile.mkdtemp(prefix="ps3mca-sd-")
        newf = os.path.join(tmp, name)
        try:
            with open(newf, "wb") as f:
                f.write(new)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            self.msg.setText(f"Nothing was written: {e.strerror}.")
            return False

        def body(st, arg, cid, got):
            root, saved = yield from self._backup(st, arg, [path])
            got["root"] = root
            with open(saved[path], "rb") as f:
                if f.read() != old:
                    raise OpError("stale", f"{name} changed on the SD card since it was opened. Nothing was written; "
                                  f"what is on the card now is in {short_path(root)}.")
            got["writing"] = True
            yield st.env.task(tool.build("sd-put", arg, path, newf, confirm_id=cid, opts=["--overwrite"]),
                              f"Saving {name}", writes=True)
            return {"root": root}

        def text_(d):
            return f"Saved {name} ({fmt_bytes(len(new))}). The old one is in {short_path(d['root'])}."
        started = self._write_op(f"Save {name} to the SD card", body, text_)
        if started:
            self.op.finished.connect(lambda _o: shutil.rmtree(tmp, ignore_errors=True))
            self.msg.setText(f"Saving {name}, {eta(len(old) + 2 * len(new))}…")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
        return started

    # -- copying in -------------------------------------------------------------------------------
    def copy_in(self, files=None):
        if not self.b_put.isEnabled():
            return
        if files is None:
            files, _f = QFileDialog.getOpenFileNames(self, "Copy which files to the SD card?", os.path.expanduser("~"))
        if not files:
            return
        have = {e["name"].casefold(): e for e in self.entries}
        items, replace, seen = [], [], set()
        for p in files:
            name = os.path.basename(p)
            why = name_problem(name)
            try:
                size = os.path.getsize(p) if os.path.isfile(p) else None
            except OSError:
                size = None
            if size is None:
                why = why or "it is not a file that can be read"
            elif size > PUT_MAX:
                why = why or f"it is bigger than {fmt_bytes(PUT_MAX)} ({eta(size)} at 4 KB/s); use a USB card reader"
            if not why and name.casefold() in seen:
                why = "two of the chosen files have this name"
            old = have.get(name.casefold())
            if not why and old and old["dir"]:
                why = "a folder on the SD card has this name"
            if why:
                self.msg.setText(f"Nothing was copied: {clean(name, 80)}: {why}.")
                return
            seen.add(name.casefold())
            items.append((p, self._child(old["name"] if old else name), old is not None, size))
            if old:
                replace.append(old["name"])
        total = sum(i[3] for i in items)
        if not replace and total <= BIG:
            return self._put(items)
        facts = [("To", self.path), ("Files", f"{len(items)}, {fmt_bytes(total)}"),
                 ("Takes", f"{write_eta(total)} (written, then read back to check)" +
                  (f", plus {eta(sum(have[n.casefold()]['size'] for n in replace))} for the backup" if replace else ""))]
        notes = []
        if replace:
            facts.insert(2, ("Replaces", ", ".join(clean(n, 60) for n in replace[:6]) +
                             (f" and {len(replace) - 6} more" if len(replace) > 6 else "")))
            notes.append(("info", f"The files it replaces are copied to {short_path(self.backup_root())} first."))
        s = ConfirmSheet("Replace files on the SD card?" if replace else "Copy to the SD card?",
                         "Writing to an SD card through the adaptor is slow.", facts, notes,
                         "Replace" if replace else "Copy", danger=bool(replace), icon="warn" if replace else "import")
        s.accepted.connect(lambda: self._put(items))
        self.main.overlay.present(s)

    def _put(self, items):
        n, total = len(items), sum(i[3] for i in items)

        def body(st, arg, cid, got):
            root, _saved = yield from self._backup(st, arg, [dest for _p, dest, rep, _s in items if rep])
            got["writing"] = True
            for p, dest, rep, _s in items:
                yield st.env.task(tool.build("sd-put", arg, dest, p, confirm_id=cid,
                                             opts=["--overwrite"] if rep else []),
                                  f"Copying {dest.rsplit('/', 1)[-1]} to the SD card", writes=True)
            return {"root": root}

        def text_(d):
            return f"Copied {n} file{'s' if n != 1 else ''} ({fmt_bytes(total)}) to {self.path}." + \
                (f" The ones replaced are in {short_path(d['root'])}." if d.get("root") else "")
        if self._write_op("Copy to the SD card", body, text_):
            self.msg.setText(f"Copying {n} file{'s' if n != 1 else ''}, {write_eta(total)}…")

    # -- folders and deleting ------------------------------------------------------------------------
    def new_folder(self):
        if self.b_mkdir.isEnabled():
            self.main.overlay.present(FolderSheet(self))

    def make_folder(self, name):
        if any(e["name"].casefold() == name.casefold() for e in self.entries):
            self.msg.setText(f"{clean(name, 80)} is already in {self.path}.")
            return False
        path = self._child(name)

        def body(st, arg, cid, got):
            got["writing"] = True
            yield st.env.task(tool.build("sd-mkdir", arg, path, confirm_id=cid), "Making the folder", writes=True)
        return self._write_op("New folder on the SD card", body, lambda d: f"Made the folder {clean(name, 80)}.")

    def delete(self):
        sel = self.selected()
        if not self.b_del.isEnabled() or not sel:
            return
        files = [e for e in sel if not e["dir"]]
        dirs = [e for e in sel if e["dir"]]
        fbytes = sum(e["size"] for e in files)
        names = [e["name"] + ("/" if e["dir"] else "") for e in sel]
        facts = [("From", self.path), ("Delete", ", ".join(clean(n, 60) for n in names[:8]) +
                                       (f" and {len(names) - 8} more" if len(names) > 8 else ""))]
        notes = []
        if files:
            facts.append(("Backup", f"{len(files)} file{'s' if len(files) != 1 else ''}, {fmt_bytes(fbytes)}, "
                                    f"{eta(fbytes)}"))
            notes.append(("info", f"Files are copied to {short_path(self.backup_root())} first."))
        if dirs:
            notes.append(("info", "Only empty folders can be deleted here."))
        s = ConfirmSheet("Delete from the SD card?", f"{len(sel)} item{'s' if len(sel) != 1 else ''}.", facts, notes,
                         "Delete", icon="trash")
        s.accepted.connect(lambda: self._delete(files, dirs))
        self.main.overlay.present(s)

    def _delete(self, files, dirs):
        fpaths = [self._child(e["name"]) for e in files]
        dpaths = [self._child(e["name"]) for e in dirs]
        n = len(fpaths) + len(dpaths)

        def body(st, arg, cid, got):
            for d in dpaths:          # before anything is written: only empty folders
                listing = yield st.env.task(tool.build("sd-ls", arg, d), "Reading the folder")
                if entries_of(listing):
                    raise OpError("notempty", f"{d.rsplit('/', 1)[-1]} is not empty, so nothing was deleted. Only "
                                  "empty folders can be deleted here: delete what is in it first.")
            root, _saved = yield from self._backup(st, arg, fpaths)
            got["writing"] = True
            for p in fpaths + dpaths:
                yield st.env.task(tool.build("sd-rm", arg, p, confirm_id=cid),
                                  f"Deleting {p.rsplit('/', 1)[-1]}", writes=True)
            return {"root": root}

        def text_(d):
            return f"Deleted {n} item{'s' if n != 1 else ''}." + \
                (f" The files are backed up in {short_path(d['root'])}." if d.get("root") else "")
        self._write_op("Delete from the SD card", body, text_)

    # -- copying out ---------------------------------------------------------------------------
    def copy(self, dest=None):
        sel = self.selected()
        if not sel or self.running:
            return
        if dest is None:
            dest = QFileDialog.getExistingDirectory(self, "Copy to which folder?", self.main.settings.path_of("backup_dir"))
        if not dest:
            return
        clash = [e["name"] for e in sel if os.path.lexists(os.path.join(dest, e["name"]))]
        if clash:
            self.msg.setText(f"Nothing was copied: {clean(clash[0], 80)} is already in {short_path(dest)}. Choose another "
                             "folder, or move it away first.")
            return
        st, arg = self.studio, self.dev.arg
        items = [(self._child(e["name"]), os.path.join(dest, e["name"])) for e in sel]

        def body(_op):
            files = total = 0
            for src, out in items:
                d = yield st.env.task(tool.build("sd-get", arg, src, out), "Copying from the SD card")
                files += d.get("files") if isinstance(d.get("files"), int) else 0
                total += d.get("bytes") if isinstance(d.get("bytes"), int) else 0
            return {"files": files, "bytes": total}

        def done(o):
            if o.ok:
                self.msg.setText(f"Copied {o.data['files']} file{'s' if o.data['files'] != 1 else ''} "
                                 f"({fmt_bytes(o.data['bytes'])}) to {short_path(dest)}.")
            elif o.code == "cancelled":
                self.msg.setText("Cancelled. A file that was being copied was removed; any finished before it are there.")
            else:
                self.msg.setText(clean(o.text or "The copy failed.", 300))
        self._start("Copy from the SD card", body, done)


class EditSheet(Sheet):
    """A small text file from the SD card. Save writes it back the way it was encoded."""

    def __init__(self, panel, path, data, t):
        name = path.rsplit("/", 1)[-1]
        super().__init__(f"Edit {clean(name, 60)}", f"{clean(path, 120)} on the SD card · {t.describe}", "edit",
                         None, 900, 700)
        self.panel, self.path, self.data, self.t = panel, path, data, t
        self.session = panel.session
        self.edit = QPlainTextEdit()
        self.edit.setFont(T.font(13, mono=True))
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.setTabChangesFocus(False)
        self.edit.setPlainText(t.text)
        self.initial = self.text()
        self.body.addWidget(self.edit, 1)
        self.msg = text("", 12, role="muted", wrap=True)
        self.body.addWidget(self.msg)
        self.when = text("", 12, role="faint")
        self.foot.addWidget(self.when)
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_save = self.add_button(Button("Save", "save", "primary"), self.save)
        self.edit.textChanged.connect(self._changed)
        self._warned = False
        self.focus_first = self.edit
        self._changed()

    def text(self):
        """What is in the editor, exactly (toPlainText would turn non-breaking spaces into spaces)."""
        return self.edit.document().toRawText().replace("\u2029", "\n")

    def _changed(self):
        n = len(self.text().encode(self.t.enc, "replace")) + (len(BOM) if self.t.bom else 0)
        self.when.setText(f"{fmt_bytes(n)} · saving takes {eta(len(self.data) + 2 * n)}")
        self._warned = False

    def dismiss(self):
        if self.text() != self.initial and not self._warned:
            self._warned = True
            self.msg.setText("The changes are not saved. Press Cancel again to throw them away.")
            return
        self.close_now()

    def save(self):
        s = self.text()
        if s == self.initial:
            self.msg.setText("Nothing has changed, so there is nothing to save.")
            return
        try:
            new = self.t.encode(s)
        except UnicodeEncodeError as e:
            self.msg.setText(f"This file is Latin-1, which cannot hold “{clean(s[e.start:e.end], 8)}”. Change that "
                             "character, or edit the file on a PC.")
            return
        if len(new) > PUT_MAX:
            self.msg.setText(f"That is more than {fmt_bytes(PUT_MAX)}: too much to write through the adaptor.")
            return
        if self.panel.running or self.panel.studio.busy:
            self.msg.setText("Another operation is running. Save again when it has finished.")
            return
        if self.panel.save_edit(self, new):
            self.close_now()
        else:
            self.msg.setText(self.panel.msg.text())


class FolderSheet(Sheet):
    """The name of a new folder, checked as the SD card's file system wants it."""

    def __init__(self, panel):
        super().__init__("New folder on the SD card", f"In {clean(panel.path, 120)}", "folder", None, 480)
        self.panel = panel
        self.edit = QLineEdit()
        self.edit.setMaxLength(255)
        self.body.addWidget(text("Name", 13, 500))
        self.body.addWidget(self.edit)
        self.why = text("", 12, role="muted", wrap=True)
        self.body.addWidget(self.why)
        self.foot.addStretch(1)
        self.add_button(Button("Cancel"), self.dismiss)
        self.b_ok = self.add_button(Button("Make Folder", None, "primary"), self.ok)
        self.edit.textChanged.connect(self._check)
        self.edit.returnPressed.connect(self.ok)
        self.focus_first = self.edit
        self._check()

    def _check(self, *_):
        n = self.edit.text()
        why = name_problem(n) if n else ""
        self.why.setText(why)
        self.b_ok.setEnabled(bool(n) and not why)

    def ok(self):
        n = self.edit.text()
        if not n or name_problem(n) or not self.is_open:
            return
        if self.panel.make_folder(n):
            self.close_now()
        else:
            self.why.setText(self.panel.msg.text())
