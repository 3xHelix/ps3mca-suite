"""Devices, saves and the snapshots ("guards") that confirmations are bound to."""

import os
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from . import ident
from .guard import is_hw_name
from .util import clean, name_ok


def _int(v, lo=0, hi=1 << 50):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else 0


def _str(v, limit=80):
    return clean(v, limit) if isinstance(v, str) else ""


class CardInfo:
    """Validated result of `info`. Unknown or malformed fields become neutral values."""

    INTS = ("total_bytes pages page_size pages_per_cluster cluster_size pages_per_block clusters "
            "alloc_offset alloc_end max_alloc rootdir flags card_type free_kb used_kb total_kb").split()

    def __init__(self, d):
        for k in self.INTS:
            setattr(self, k, _int(d.get(k)))
        for k in ("format", "version", "auth", "journal", "keyfile", "path", "kind", "fault", "system", "maker",
                  "login", "mmce"):
            setattr(self, k, _str(d.get(k), 400))
        for k in ("ifc", "bad_blocks", "backup_blocks"):
            v = d.get(k)
            setattr(self, k, [_int(x) for x in v[:64]] if isinstance(v, list) else [])
        for k in ("ecc", "formatted", "fmcb", "sony_id", "readonly", "volatile"):
            setattr(self, k, d.get(k) is True)
        cid = d.get("card_id")
        ok = isinstance(cid, str) and len(cid) == 16 and all(c in "0123456789abcdefABCDEF" for c in cid)
        self.card_id = cid if ok else None

    @property
    def ps1(self):
        return self.system == "ps1"

    @property
    def maker_text(self):
        """What the card answers like. Evidence, never proof of who made it."""
        if self.maker == "mmce" and self.mmce == "bridge":
            return "MemCard Pro2 acting as the adaptor"
        if self.maker == "mmce":
            return {"8b27": "MemCard Pro2"}.get(self.mmce[:4]) or {
                "01": "Reports itself as SD2PSX", "02": "MemCard Pro2",
                "03": "Reports itself as PicoMemcard+", "04": "Reports itself as PicoMemcardZero",
            }.get(self.mmce[2:4], "Memory card emulator (MMCE)")
        return {"sony": "Answers like a Sony card", "third-party": "Third-party card",
                "unknown": "Not identified"}.get(self.maker, "")

    @property
    def pro2(self):
        # "bridge": plugged in as the adaptor itself, which only the PRO2 has been seen to do
        return self.maker == "mmce" and (self.mmce == "bridge" or self.mmce[:4] == "8b27" or self.mmce[2:4] == "02")

    @property
    def mount_ro_only(self):
        return self.readonly or self.volatile

    @property
    def why_mount_ro(self):
        return self.why_readonly or ("An emulator can present another card at any time, so it is only mounted read-only. "
                                     "Use this window to change it." if self.volatile else "")

    @property
    def why_readonly(self):
        if not self.readonly:
            return ""
        if self.pages_per_block not in (0, 16, 32):
            return f"This card's filesystem uses blocks of {self.pages_per_block} pages. It can only be read."
        if self.maker == "third-party" and self.card_id:
            return ("This card's filesystem is laid out in blocks of a different size than the card erases, "
                    "so it can only be read.")
        if self.maker == "mmce" and self.mmce == "bridge":
            return ("This emulator is plugged in as the adaptor itself, and its card is not a standard 8 MB card, "
                    "so it can only be read.")
        if self.maker == "mmce":
            return "This emulator has an unusual size or no login, so it can only be read."
        return "Cards that cannot be identified can only be read."

    @property
    def size_text(self):
        return "128 KB" if self.ps1 else f"{self.nominal_mb or self.total_bytes >> 20} MB"

    @property
    def nominal_mb(self):
        return round(self.clusters * self.cluster_size / (1 << 20)) if self.clusters else 0

    @property
    def geometry(self):
        return (self.clusters, self.page_size, self.pages_per_cluster, self.pages_per_block,
                self.alloc_offset, self.alloc_end)


@dataclass
class Entry:
    path: str
    dir: bool
    size: int
    created: int
    modified: int
    protected: bool
    mode: int = 0


class Save:
    """One top-level folder on a card."""

    def __init__(self, entry, files):
        self.name = entry.path
        self.entry, self.files = entry, files
        self.valid = name_ok(self.name)
        self.ps1 = any(f.path == f"{self.name}/icon.ps1" for f in files)
        self.kb = sum((f.size + 1023) // 1024 for f in files) + 1 + (len(files) + 3) // 2
        if self.ps1:
            self.kb = 8 * max(1, sum(f.size for f in files if f.path.endswith("/save.mcs")) // 8192)
        self.modified = max([entry.modified] + [f.modified for f in files])
        self.created = entry.created
        self.protected = entry.protected
        self.has_icon = any(f.path.lower().endswith("/icon.sys") for f in files) or self.ps1
        self.code = ident.product_code(self.name) or ""
        self.region = ident.region(self.code) or ""
        self.kind = "save" if self.ps1 else ident.kind(self.name, self.has_icon)
        self.frames = []
        self.title1, self.title2 = "", ""
        self.iconsys = self.model = self.thumb = None
        self.icon_state = "wait" if self.has_icon else "none"

    @property
    def title(self):
        return self.title1 or {"system": "System data", "app": "Application",
                               "folder": "Folder"}.get(self.kind, clean(self.name))

    @property
    def fingerprint(self):
        return (self.name, tuple(sorted((f.path, f.size, f.modified) for f in self.files)))

    @property
    def icon_file(self):
        n = getattr(self.iconsys, "icon_normal", "") if self.iconsys else ""
        want = f"{self.name}/{n}".lower()
        return next((f.path for f in self.files if f.path.lower() == want), None)


def parse_entries(raw):
    """Flat `ls` entries to (saves, loose files). Tolerates anything."""
    entries = []
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            continue
        path = e["path"].lstrip("/")
        if not path or len(path) > 400:
            continue
        entries.append(Entry(path, e.get("dir") is True, _int(e.get("size")), _int(e.get("created")),
                             _int(e.get("modified")), e.get("protected") is True, _int(e.get("mode"))))
    kids, tops, loose = {}, {}, []
    for e in entries:
        top, _, rest = e.path.partition("/")
        if rest:
            if not e.dir:
                kids.setdefault(top, []).append(e)
        elif e.dir:
            tops.setdefault(top, e)
        else:
            loose.append(e)
    saves = [Save(e, kids.get(n, [])) for n, e in tops.items()]
    return saves, loose


@dataclass
class Guard:
    """What exactly the user looked at when confirming. Re-checked before execution."""
    key: str
    label: str
    generation: int
    card_id: str = None
    file_sig: tuple = None
    mount: tuple = None
    saves: dict = field(default_factory=dict)
    arg: str = ""                   # what the tool is given, if not the key ("hw@1-2")

    @property
    def target(self):
        return self.arg or self.key


def file_sig(path):
    try:
        s = os.stat(path)
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    except OSError:
        return None


class Device(QObject):
    changed = Signal()
    contents_changed = Signal()
    save_changed = Signal(object)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key                      # "hw", "hw@PORT" (another adaptor) or an absolute image path
        self.port = key[3:] if key.startswith("hw@") else None     # USB port of an adaptor, once known
        self.where = ""                     # "Sony adaptor", "USB 1-2": while more than one adaptor is plugged in
        self.adaptor = ""                   # what the adaptor is: "sony", "emulator" (a MemCard PRO2), "unknown"
        self.presence = "unknown" if is_hw_name(key) else "present"
        self.content = "idle"               # idle loading ready error
        self.error = None                   # Outcome of the last failed load
        self.info = None
        self.info_stale = False             # info read before the current mount
        self.sd = None                      # sdcard.Slot: a card file of a MemCard PRO2
        self.kind = 2                       # card type the adaptor reports: 1 PS1, 2 PS2
        self.deleted = []                   # PS1: names of saves that can be brought back
        self.saves, self.loose = [], []
        self.free_kb = self.total_kb = None
        self.mount = None
        self.generation = 0
        self.sig = None
        self.busy = None                    # running Operation
        self.warning = ""                   # e.g. an interrupted write
        self.load_token = 0
        self.answered_af = False            # the watch saw a MemCard PRO2 with no card ready
        self.msd = None                     # presence "sd": sd-info of the microSD in an adapter in the slot

    @property
    def is_pro2(self):
        """A MemCard Pro2 in the adaptor, or one of its card files from its SD card: drawn as the device."""
        return bool(self.sd) or bool(self.is_hw and (self.info and self.info.pro2 or self.pro2_waiting))

    @property
    def pro2_waiting(self):
        """The adaptor answered 55 AF, as only a MemCard PRO2 in adaptor mode does when no card is ready on it."""
        return self.is_hw and self.presence == "not_ready" and self.answered_af

    @property
    def is_hw(self):
        return is_hw_name(self.key)

    @property
    def arg(self):
        """What the tool is given: an adaptor by its port once that is known."""
        return f"hw@{self.port}" if self.is_hw and self.port else self.key

    @property
    def name(self):
        if self.is_hw and self.adaptor == "emulator":
            return f"MemCard PRO2 · {self.where}" if self.where else "MemCard PRO2"
        if self.is_hw and self.where == "Sony adaptor":
            return "Sony adaptor"           # short enough for the sidebar
        if self.is_hw:
            return f"Memory Card · {self.where}" if self.where else "Memory Card"
        if self.sd:
            return f"{self.sd.name} · channel {self.sd.channel}"
        return clean(os.path.basename(self.key), 120)

    @property
    def label(self):
        if not self.is_hw:
            return f"“{self.name}”"
        cid = self.card_id
        return f"physical card {cid}" if cid else "physical card"

    @property
    def card_id(self):
        return self.info.card_id if self.info else None

    @property
    def ps1(self):
        if self.info:
            return self.info.ps1
        return any(s.ps1 for s in self.saves) or (self.is_hw and self.kind == 1)

    @property
    def fmcb(self):
        if self.ps1:
            return False
        return bool(self.info and self.info.fmcb) or any(
            s.name.startswith("B") and s.name.endswith("EXEC-SYSTEM") for s in self.saves)

    @property
    def usable(self):
        return self.presence == "present"

    @property
    def used_kb(self):
        if self.free_kb is None or not self.total_kb:
            return None
        return max(0, self.total_kb - self.free_kb)

    @property
    def badge(self):
        """(id, text) for the sidebar."""
        if self.busy:
            return "busy", "Busy"
        if self.mount:
            if not self.mount.pid or (self.error and self.error.code == "removed"):
                return "error", "Error"
            return ("ro", "Mounted RO") if self.mount.ro else ("rw", "Mounted RW")
        if self.is_hw and self.presence != "present":
            return {"no_adaptor": ("off", "No adaptor"), "sd": ("ok", "microSD"),
                    "foreign": ("busy", "In use"), "not_ready": ("off", "Not ready"), "resting": ("busy", "Leave it alone"),
                    "unknown": ("off", "Not read")}.get(self.presence, ("off", "No card"))
        if self.content == "loading":
            return "busy", "Reading"
        if self.error:
            return "error", "Error"
        return "ok", "Unmounted"

    def save(self, name):
        return next((s for s in self.saves if s.name == name), None)

    def bump(self):
        self.generation += 1

    def clear(self):
        self.load_token += 1
        self.bump()
        self.info = self.sig = self.error = None
        self.saves, self.loose, self.deleted = [], [], []
        self.free_kb = self.total_kb = None
        self.content = "idle"
        self.warning = ""
        self.msd = None

    def guard(self, names=()):
        g = Guard(self.key, self.label, self.generation, arg=self.arg)
        g.mount = self.mount.identity if self.mount else None
        if self.is_hw and not self.mount:
            g.card_id = self.card_id
        if not self.is_hw:
            g.file_sig = self.sig
        for n in names:
            s = self.save(n)
            g.saves[n] = s.fingerprint if s else None
        return g
