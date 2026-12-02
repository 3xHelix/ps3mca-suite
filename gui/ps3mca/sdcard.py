"""The SD card of a MemCard PRO2: PS2/ID/ID-N.mc2 (and PS1/ID/ID-N.mcd), N = channel, with
the name shown on the device in ID/name.txt. Everything found on it is untrusted."""

import os
import re
import stat
from typing import NamedTuple

from . import plat
from .tasks import TaskError
from .util import clean

_ID = re.compile(r"[A-Za-z0-9][\x20-\x2e\x30-\x7e]{0,63}")
_FILE = re.compile(r"(.+)-([1-8])\.(mc2|mcd|mcr)", re.I | re.S)
SIZES = {8 << 20, 16 << 20, 32 << 20, 64 << 20, 128 << 20, 128 << 10}
MAX_CARDS = 4000


class Slot(NamedTuple):
    system: str
    id: str
    name: str
    channel: int
    path: str
    size: int


def _name(folder, fallback):
    try:
        fd = os.open(os.path.join(folder, "name.txt"), plat.READ | plat.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return fallback
            return clean(f.read(200).decode("utf-8", "replace").splitlines()[0].strip(), 80) or fallback
    except (OSError, IndexError):
        return fallback


def root_of(folder):
    """The SD card's top folder, if `folder` is it or lies directly in it."""
    folder = os.path.realpath(folder)
    for p in (folder, os.path.dirname(folder), os.path.dirname(os.path.dirname(folder))):
        if os.path.isdir(os.path.join(p, "PS2")) and (p != "/" or folder == "/"):
            return p
    return None


def describe(path):
    """Slot for a card file in this layout, or None."""
    folder, base = os.path.split(path)
    m = _FILE.fullmatch(base)
    cid, system = os.path.basename(folder), os.path.basename(os.path.dirname(folder))
    if not m or m[1] != cid or system not in ("PS1", "PS2") or not _ID.fullmatch(cid):
        return None
    try:
        s = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(s.st_mode) or s.st_size not in SIZES:
        return None
    return Slot(system, cid, _name(folder, cid), int(m[2]), path, s.st_size)


def scan(root):
    """All card files, by system, name and channel."""
    out, seen = [], 0
    for system in ("PS2", "PS1"):
        try:
            with os.scandir(os.path.join(root, system)) as it:
                cards = sorted(e.path for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            continue
        for d in cards:
            seen += 1
            if seen > MAX_CARDS:
                return out
            try:
                with os.scandir(d) as it:
                    files = sorted(e.path for e in it)[:200]
            except OSError:
                continue
            out += [s for s in map(describe, files) if s]
    return out


def _copy(src, dst, ctx=None):
    """Copy to a new file and compare what was written. Never replaces anything."""
    part = f"{dst}.part-{os.getpid()}"
    if os.path.lexists(dst):
        raise TaskError("exists", "The copy already exists.")
    done = False
    try:
        a = os.open(src, plat.READ)
        with os.fdopen(a, "rb") as f, open(part, "xb") as g:
            if not stat.S_ISREG(os.fstat(a).st_mode):
                raise TaskError("unsupported", "Not a regular file.")
            for b in iter(lambda: f.read(1 << 20), b""):
                if ctx:
                    ctx.check()
                g.write(b)
            g.flush()
            os.fsync(g.fileno())
        with open(src, "rb") as f, open(part, "rb") as g:
            while True:
                x, y = f.read(1 << 20), g.read(1 << 20)
                if x != y:
                    raise TaskError("mismatch", "The copy does not match the original.")
                if not x:
                    break
        if os.path.lexists(dst):
            raise TaskError("exists", "The copy already exists.")
        os.rename(part, dst)
        done = True
    except OSError as e:
        raise TaskError("space" if e.errno in (28, 122) else "io", e.strerror or "copy failed") from None
    finally:
        if not done and os.path.lexists(part):
            os.unlink(part)


def backup_one(path, folder, stamp):
    """Before a change. Returns the copy's path."""
    s = describe(path)
    os.makedirs(folder, exist_ok=True)
    base = f"pro2-{s.id}-{s.channel}" if s else "pro2-card"
    n = 0
    while True:
        dst = os.path.join(folder, f"{base}-{stamp}{f'-{n}' if n else ''}{os.path.splitext(path)[1].lower()}")
        if not os.path.lexists(dst):
            _copy(path, dst)
            return dst
        n += 1


def copy_all(slots, folder):
    """fn(ctx) for a task: every card file to a new folder, in the same layout, compared."""
    def run(ctx):
        if os.path.lexists(folder):
            raise TaskError("exists", "The folder already exists.")
        for i, s in enumerate(slots):
            ctx.check()
            ctx.progress("Copying", i, len(slots), True)
            d = os.path.join(folder, s.system, s.id)
            os.makedirs(d, exist_ok=True)
            _copy(s.path, os.path.join(d, os.path.basename(s.path)), ctx)
            t = os.path.join(d, "name.txt")
            if s.name != s.id and not os.path.lexists(t):
                with open(t, "x", encoding="utf-8") as f:
                    f.write(s.name)
        return {"copied": len(slots), "path": folder}
    return run


def add_card(root, src, base, name):
    """fn(ctx): a new card on the SD card, PS2/<base>/<base>-1.mc2 copied from src, with name.txt. Never replaces."""
    def run(ctx):
        if not root or not os.path.isdir(os.path.join(root, "PS2")) or os.path.islink(os.path.join(root, "PS2")):
            raise TaskError("unsupported", "This is not the SD card of a MemCard PRO2.")
        cid = base
        for n in range(2, 100):
            if not os.path.lexists(os.path.join(root, "PS2", cid)):
                break
            cid = f"{base}{n}"
        else:
            raise TaskError("exists", "There are too many such cards already.")
        d = os.path.join(root, "PS2", cid)
        os.mkdir(d)
        dst = os.path.join(d, f"{cid}-1.mc2")
        _copy(src, dst, ctx)
        with open(os.path.join(d, "name.txt"), "x", encoding="utf-8") as f:
            f.write(name)
        return {"path": dst, "id": cid}
    return run


def template_path(root, s):
    if s.system == "PS2":
        return os.path.join(root, "PS2", "Templates", f"Template_{s.size >> 20}mb.mc2")
    return None


def make_template(root, s):
    """fn(ctx): new cards the device makes with "use templates" on start as a copy of this one."""
    def run(ctx):
        dst = template_path(root, s)
        if not dst or describe(s.path) is None:
            raise TaskError("unsupported", "Only PS2 cards can be templates.")
        d = os.path.dirname(dst)
        if os.path.islink(d):
            raise TaskError("unsupported", "The Templates folder is a link.")
        os.makedirs(d, exist_ok=True)
        _copy(s.path, dst, ctx)
        return {"path": dst}
    return run
