"""Tools > PS2 Settings: the settings files of OPL, FreeMcBoot and uLaunchELF on a PS2 card, as forms."""

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit, QStackedWidget, QWidget

from .. import netcnf, ops, ps2schemas
from ..ps2conf import ConfError
from ..settings import data_dir
from ..util import clean
from .overlay import ConfirmSheet, Sheet
from .settings_ui import NavButton, field, scroll
from .widgets import Button, Callout, Combo, Divider, Toggle, hbox, holder, text, vbox



def profiles_dir():
    return os.path.join(data_dir(), "profiles")


def consoles():
    """PS2 consoles whose network settings the app has learned (netcnf.py), on this computer only."""
    return netcnf.Consoles(os.path.join(data_dir(), "netcnf"))


def _gather(spec, files):
    """What a page parses: one file's bytes, or for a whole folder (the PS2's network settings) its files."""
    if spec.codec != "netcnf":
        return files.get(spec.path)
    if not files.get(spec.path):
        return None
    return {p: b for p, b in files.items() if p.startswith(spec.folder + "/") and b is not None}


class _Input:
    """One form control for one key."""

    def __init__(self, f, value):
        self.f, self.start = f, value
        if f.kind == "bool":
            self.w = Toggle("", value == f.bool_values[1])
        elif f.kind == "choice":
            self.w = Combo()
            for v, label in f.choices:
                self.w.addItem(label, v)
            if value is not None and self.w.findData(value) < 0:
                self.w.addItem(f"{value} (unknown value, kept)", value)
            i = self.w.findData(value if value is not None else f.default)
            self.w.setCurrentIndex(max(0, i))
        else:
            self.w = QLineEdit(value if value is not None else "")
            self.w.setMaxLength(f.maxlen if f.kind in ("text", "path", "secret") else 64)
            if f.kind == "secret":
                self.w.setEchoMode(QLineEdit.EchoMode.Password)
                self.w.setPlaceholderText("not set")
            elif f.default is not None:
                self.w.setPlaceholderText(f"default: {f.default}")
            self.w.textChanged.connect(lambda _t: self.check())

    def raw(self):
        if self.f.kind == "bool":
            return self.f.bool_values[1 if self.w.isChecked() else 0]
        if self.f.kind == "choice":
            return self.w.currentData()
        return self.w.text().strip()

    def set(self, v):
        if self.f.kind == "bool":
            self.w.setChecked(v == self.f.bool_values[1])
        elif self.f.kind == "choice":
            i = self.w.findData(v)
            if i >= 0:
                self.w.setCurrentIndex(i)
        else:
            self.w.setText(v)

    def value(self):
        """None: leave the key exactly as it is. Only what the user changed is checked and written."""
        v = self.raw()
        if v == self._initial:
            return None
        return self.f.check(v)

    def check(self):
        try:
            self.value()
            ok = True
        except ConfError:
            ok = False
        if isinstance(self.w, QLineEdit):
            self.w.setProperty("bad", "false" if ok else "true")
            self.w.style().unpolish(self.w)
            self.w.style().polish(self.w)
        return ok


class _Page:
    def __init__(self, sheet, spec, data, folder_there):
        self.spec, self.sheet = spec, sheet
        self.create = self.console = None
        self.inputs = {}
        self.extra = {}
        lay = vbox(spacing=18, margins=(4, 4, 10, 4))
        lay.addWidget(text(spec.title, 17, 700))
        lay.addWidget(text(spec.about, 12, role="muted", wrap=True))
        try:
            self.conf = spec.parse(data) if data is not None else None
        except ConfError as e:
            self.conf = None
            lay.addWidget(Callout("warn", f"{e} Nothing here is changed.", "Cannot be read"))
            lay.addStretch(1)
            self.widget = scroll(holder(lay))
            return
        if self.conf is not None and spec.codec == "netcnf" and self.conf.count > 1:
            lay.addWidget(Callout("info", f"This card has {self.conf.count} network configurations; the first, "
                                  f"{clean(self.conf.combo_name, 40)}, is shown.", "Several configurations"))
        known = consoles().load() if spec.codec == "netcnf" and self.conf is None else []
        if self.conf is None and spec.codec == "netcnf" and known and not folder_there:
            self._offer_net(lay, known)
        elif self.conf is None:
            if folder_there and spec.can_create:
                self.create = Toggle(f"Create {spec.path} on this card", False)
                lay.addWidget(Callout("info", f"{spec.path} is not on this card. {spec.create_note}", "Not set up yet"))
                lay.addLayout(hbox(self.create, None))
            else:
                lay.addWidget(Callout("info", f"{spec.path} is not on this card"
                                      + ("" if folder_there else f", nor its folder {spec.path.split('/')[0]}")
                                      + f". {spec.missing_note}", "Nothing to edit"))
                lay.addStretch(1)
                self.widget = scroll(holder(lay))
                return
        conf = self.conf or self._new_net() or spec.parse(b"")
        self.variant, about = spec.variant(conf if self.conf is not None else None)
        if about:
            lay.addWidget(Callout("info" if self.variant else "warn", about, "Version"))
        for note in spec.warnings:
            lay.addWidget(Callout(*note))
        for group in spec.groups(self.variant, conf):
            lay.addWidget(text(group or "General", 13, 700, role="muted"))
            for f in spec.fields_in(group, self.variant, conf):
                inp = _Input(f, conf.get(f.key))
                inp._initial = inp.raw()
                self.inputs[f.key] = inp
                lay.addLayout(field(f.label, f.help, inp.w if not isinstance(inp.w, Toggle) else hbox(inp.w, None)))
        rest = [(k, v) for k, v in conf.items() if k not in self.inputs and not spec.is_hidden(k)]
        if rest:
            lay.addWidget(Divider())
            lay.addWidget(text("Other settings in this file", 13, 700, role="muted"))
            lay.addWidget(text("Kept exactly as they are unless you change them here.", 12, role="faint", wrap=True))
            for k, v in rest:
                e = QLineEdit(v)
                e.setMaxLength(255)
                self.extra[k] = (e, v)
                lay.addLayout(hbox(text(clean(k, 40), 12, mono=True), e, spacing=12))
        lay.addStretch(1)
        self.widget = scroll(holder(lay))

    def _offer_net(self, lay, known):
        self.create = Toggle(f"Create the PS2's network settings on this card", False)
        self.console = Combo()
        for c in known:
            self.console.addItem(c["label"], c["key"])
        lay.addWidget(Callout("info", "This card has none. The app can make them for a PS2 it has learned from "
                              "another card: only that PS2 can read them. They start with an automatic address and "
                              "the Sony Network Adaptor; change anything below first.", "Not set up yet"))
        lay.addLayout(hbox(self.create, None))
        lay.addLayout(field("For this PS2", "Learned from a card that held its settings.", self.console))

    def _new_net(self):
        if self.console is None:
            return None
        key = netcnf.key_from_text(self.console.currentData())
        return netcnf.NetConfig.blank(key, consoles().icons()) if key else None

    def apply(self):
        """(ConfFile with the edits, [(key, old, new)], errors) or None when nothing applies."""
        if self.conf is None and not (self.create and self.create.isChecked()):
            return None
        if self.spec.codec == "netcnf":
            conf = self.conf.copy() if self.conf is not None else self._new_net()
            if conf is None:
                return None, ["The PS2 to make them for is not known."]
            if self.conf is None and consoles().icons() is None:
                return conf, ["The folder's icons have not been seen yet: open a card that has this PS2's network "
                              "settings once."]
        else:
            conf = self.spec.parse(self.conf.to_bytes() if self.conf else self.spec.template())
        if self.conf is None and self.spec.codec != "netcnf":
            conf.original = b""
        errs, dns = [], {}
        for k, inp in self.inputs.items():
            try:
                v = inp.value()
                if v is None:
                    continue
                if k in ("dns1", "dns2") and hasattr(conf, "set_dns"):
                    dns[k] = v          # both together, below
                else:
                    conf.set(k, v)
            except ConfError as e:      # what the file cannot hold (a comma in a name, say)
                errs.append(str(e))
        if dns:
            try:
                conf.set_dns(dns.get("dns1", conf.get("dns1", "")), dns.get("dns2", conf.get("dns2", "")))
            except ConfError as e:
                errs.append(str(e))
        for k, (e, v) in self.extra.items():
            new = e.text().strip()
            if new != v:
                try:
                    conf.set(k, new)
                except ConfError as x:
                    errs.append(str(x))
        return conf, errs

    def values(self, secrets=False):
        out = {k: i.raw() for k, i in self.inputs.items() if secrets or i.f.kind != "secret"}
        return {k: v for k, v in out.items() if k not in self.spec.per_card}

    def load(self, values):
        for k, v in values.items():
            if k in self.inputs and k not in self.spec.per_card and self.inputs[k].f.kind != "secret":
                self.inputs[k].set(str(v))


class Ps2SettingsSheet(Sheet):
    def __init__(self, main, dev, files):
        super().__init__("PS2 Settings", dev.name, "sliders", None, 900, 660)
        self.main, self.dev = main, dev
        self.guard = dev.guard()
        folders = {s.name for s in dev.saves}
        self.pages = []
        stack, nav = QStackedWidget(), vbox(spacing=4)
        self.nav = []
        for i, spec in enumerate(ps2schemas.SPECS):
            pg = _Page(self, spec, _gather(spec, files), spec.folder in folders)
            if spec.codec == "netcnf" and pg.conf is not None and pg.conf.key is not None:
                self._learn(pg.conf, files, dev)
            self.pages.append(pg)
            b = NavButton(spec.nav, spec.icon)
            b.clicked.connect(lambda _=False, i=i: stack.setCurrentIndex(i))
            self.nav.append(b)
            nav.addWidget(b)
            stack.addWidget(pg.widget)
        nav.addStretch(1)
        self.nav[0].setChecked(True)
        left = holder(nav)
        left.setFixedWidth(176)
        row = hbox(left, Divider(True), stack, spacing=18)
        row.setStretch(2, 1)
        self.body.addLayout(row, 1)
        self.msg = text("", 12, role="faint", wrap=True)
        self.foot.addWidget(self.msg, 1)
        self.add_button(Button("Profiles…", "copy", "secondary"), self.profiles)
        self.add_button(Button("Cancel", None, "secondary"), self.dismiss)
        self.b_review = self.add_button(Button("Review changes…", None, "primary"), self.review)
        self.focus_first = self.nav[0]

    @staticmethod
    def _learn(conf, files, dev):
        """Remember how this PS2 scrambles its settings, and the folder's icons, to create them on other cards."""
        c = consoles()
        c.remember(conf.key, f"PS2 {netcnf.console_tag(conf.key)}, settings first seen on {clean(dev.name, 30)}")
        c.keep_icons(files)

    # -- saving -------------------------------------------------------------------------------
    def collect(self):
        out, errs = [], []
        for pg in self.pages:
            r = pg.apply()
            if r is None:
                continue
            conf, e = r
            errs += [f"{pg.spec.nav}: {x}" for x in e]
            if conf is not None and conf.changed:
                found = conf.problems() if hasattr(conf, "problems") else \
                    pg.spec.problems(conf.to_bytes(), pg.conf.original if pg.conf else b"")
                errs += [f"{pg.spec.nav}: {x}" for x in found]
                out.append((pg, conf))
        return out, errs

    def review(self):
        todo, errs = self.collect()
        if errs:
            self.msg.setText(" ".join(errs[:3]))
            return
        if not todo:
            self.msg.setText("Nothing has changed.")
            return
        rows, notes = [], []
        for pg, conf in todo:
            ch = conf.changes()
            rows.append((pg.spec.nav, f"{pg.spec.folder} (a new save)" if getattr(conf, "new", False) else
                         pg.spec.folder if pg.spec.codec == "netcnf" else pg.spec.path))
            for k, old, new in ch[:12]:
                inp = pg.inputs.get(k)
                f = inp.f if inp else None

                def show(v, f=f):
                    if v is None:
                        return "not set"
                    if f and f.kind == "secret":
                        return "set" if v else "empty"
                    if f and f.kind == "bool":
                        return "on" if v == f.bool_values[1] else "off"
                    if f and f.kind == "choice":
                        return clean(dict(f.choices).get(v, v), 34)
                    return clean(v, 34) if v else "empty"
                rows.append(("  " + clean(f.label if f else k, 30), f"{show(old)}  →  {show(new)}"))
            if len(ch) > 12:
                rows.append(("", f"and {len(ch) - 12} more"))
        for pg, _c in todo:
            notes += pg.spec.save_notes
        s = ConfirmSheet("Save these settings?", f"{len(todo)} file{'s' if len(todo) > 1 else ''} on {self.dev.name}. "
                         "Each is only replaced if it still holds what was read.", rows,
                         notes, "Save", danger=False, icon="sliders", width=720, label_w=250)
        s.accepted.connect(lambda: self._save(todo))
        self.main.overlay.present(s)

    def _save(self, todo):
        writes = []
        for pg, conf in todo:
            if pg.spec.codec == "netcnf":
                writes += [(pg.spec.folder + "/", conf.psu(), None)] if conf.new else conf.file_writes()
            else:
                writes.append((pg.spec.path, conf.to_bytes(), pg.conf.original if pg.conf else None))
        self.close_now()
        self.main.run(ops.make_write_settings(self.main.studio, self.guard, writes))

    # -- profiles -----------------------------------------------------------------------------
    def profiles(self):
        self.main.overlay.present(ProfileSheet(self))

    def snapshot(self):
        return {pg.spec.path: pg.values() for pg in self.pages if pg.inputs}

    def load_profile(self, data):
        for pg in self.pages:
            v = data.get("files", {}).get(pg.spec.path)
            if isinstance(v, dict):
                if pg.create is not None and not pg.create.isChecked():
                    pg.create.setChecked(True)
                pg.load({str(k): str(x) for k, x in v.items() if isinstance(k, str)})
        self.msg.setText("Profile applied to the form. Nothing is written until you save.")


class ProfileSheet(Sheet):
    def __init__(self, editor):
        super().__init__("Settings profiles", "Reuse settings on other cards. Passwords are never stored.", "copy", None, 560)
        self.editor = editor
        self.combo = Combo()
        self._fill()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name for the current settings")
        self.name.setMaxLength(40)
        b_apply = Button("Apply to the form", None, "primary")
        b_apply.clicked.connect(self.apply)
        b_save = Button("Save current", None, "secondary")
        b_save.clicked.connect(self.save)
        self.body.addLayout(field("Saved profiles", "", hbox(self.combo, b_apply, spacing=10)))
        self.body.addLayout(field("New profile", "From what the form shows now, without passwords or per-card values.",
                                  hbox(self.name, b_save, spacing=10)))
        self.msg = text("", 12, role="faint", wrap=True)
        self.body.addWidget(self.msg)
        self.foot.addStretch(1)
        self.focus_first = self.add_button(Button("Close"), self.dismiss)

    def _fill(self):
        self.combo.clear()
        try:
            names = sorted(f[:-5] for f in os.listdir(profiles_dir()) if f.endswith(".json"))
        except OSError:
            names = []
        for n in names:
            self.combo.addItem(n, os.path.join(profiles_dir(), n + ".json"))

    def apply(self):
        p = self.combo.currentData()
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("not a profile")
        except (OSError, ValueError) as e:
            self.msg.setText(f"Cannot read it: {clean(str(e), 80)}")
            return
        self.editor.load_profile(data)
        self.dismiss()

    def save(self):
        name = "".join(c for c in self.name.text().strip() if c.isalnum() or c in " -_.")[:40].strip(" .")
        if not name:
            self.msg.setText("Give it a name.")
            return
        os.makedirs(profiles_dir(), mode=0o700, exist_ok=True)
        p = os.path.join(profiles_dir(), name + ".json")
        if os.path.lexists(p):
            self.msg.setText("A profile with that name exists already.")
            return
        with open(p, "x", encoding="utf-8") as f:
            json.dump({"version": 1, "files": self.editor.snapshot()}, f, indent=1)
        self._fill()
        self.combo.setCurrentIndex(self.combo.findText(name))
        self.msg.setText(f"Saved as {name}.")
