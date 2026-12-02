"""PSU (EMS) save archives: 512-byte PS2 dirents, file data padded to 1024."""
import calendar
import struct
import time
from dataclasses import dataclass, field
from typing import NamedTuple

DIRENT = 512
MAX_SIZE = 256 * 1024 * 1024
MODE_DIR = 0x8427
MODE_FILE = 0x8497
DF_FILE = 0x0010
DF_DIR = 0x0020
DF_EXISTS = 0x8000
_JST = 9 * 3600


class PsuError(ValueError):
    pass


class PsuFile(NamedTuple):
    name: str
    data: bytes
    mode: int = MODE_FILE
    created: int = 0        # unix seconds; 0 = unknown
    modified: int = 0


@dataclass
class Save:
    name: str
    files: list = field(default_factory=list)   # PsuFile or a plain 5-tuple
    mode: int = MODE_DIR
    created: int = 0
    modified: int = 0

    @property
    def size(self):
        return sum(len(f[1]) for f in self.files)


def valid_name(name):
    """Same rule as the driver: what a PS2 accepts, and safe as a path component."""
    return (isinstance(name, str) and 0 < len(name) <= 32 and name not in (".", "..")
            and all(32 <= ord(c) <= 126 and c not in "?*/" for c in name))


def unpack_time(raw):
    """8-byte PS2 time of day (Japan time) to unix seconds; 0 if it is not a date."""
    _, s, mi, h, d, mo, y = struct.unpack("<6BH", raw)
    if not (s < 60 and mi < 60 and h < 24 and 1 <= mo <= 12 and 1970 <= y <= 9999
            and 1 <= d <= calendar.monthrange(y, mo)[1]):
        return 0
    return max(0, calendar.timegm((y, mo, d, h, mi, s)) - _JST)


def pack_time(when):
    # 253402300799 is 9999-12-31T23:59:59Z; a u16 year could not hold much more.
    if not when or not 0 < when <= 253402300799 - _JST:
        return bytes(8)
    t = time.gmtime(int(when) + _JST)
    return struct.pack("<6BH", 0, t.tm_sec, t.tm_min, t.tm_hour, t.tm_mday,
                       t.tm_mon, t.tm_year)


def _read_dirent(data, off):
    if off + DIRENT > len(data):
        raise PsuError("truncated PSU: directory entry missing")
    mode, _, length = struct.unpack_from("<HHI", data, off)
    raw = bytes(data[off + 64:off + 96]).split(b"\0")[0]
    try:
        name = raw.decode("ascii")
    except UnicodeDecodeError:
        raise PsuError("PSU entry has an illegal name") from None
    return (mode, length, unpack_time(bytes(data[off + 8:off + 16])),
            unpack_time(bytes(data[off + 24:off + 32])), name)


def parse(data):
    """bytes -> Save. Raises PsuError only."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise PsuError("PSU data must be bytes")
    data = memoryview(data)
    if len(data) > MAX_SIZE:
        raise PsuError("PSU is too large")
    mode, count, created, modified, name = _read_dirent(data, 0)
    if not mode & DF_DIR or not mode & DF_EXISTS:
        raise PsuError("not a PSU file")
    if not valid_name(name):
        raise PsuError("PSU folder has an illegal name")
    if count < 2 or count > len(data) // DIRENT:
        raise PsuError("PSU has an impossible entry count")
    for i, want in enumerate((".", "..")):
        m, _, _, _, n = _read_dirent(data, DIRENT * (1 + i))
        if n != want or not m & DF_DIR:
            raise PsuError("not a PSU file")
    save = Save(name, [], mode, created, modified)
    off, seen = DIRENT * 3, set()
    for _ in range(count - 2):
        m, length, c, t, n = _read_dirent(data, off)
        off += DIRENT
        if m & DF_DIR or not m & DF_FILE:
            raise PsuError("PSU contains a subfolder or special entry")
        if not valid_name(n):
            raise PsuError("PSU entry has an illegal name")
        if n in seen:
            raise PsuError("PSU contains the same name twice")
        seen.add(n)
        if length > len(data) - off:
            raise PsuError("truncated PSU: file data missing")
        save.files.append(PsuFile(n, bytes(data[off:off + length]), m, c, t))
        off += (length + 1023) & ~1023       # the last file's padding may be missing
    return save


def _dirent(mode, length, created, modified, name):
    e = struct.pack("<HHI8sII8sI", mode, 0, length, pack_time(created), 0, 0,
                    pack_time(modified), 0)
    return e.ljust(64, b"\0") + name.encode("ascii").ljust(DIRENT - 64, b"\0")


def build(save):
    """Save -> PSU bytes. Raises PsuError for names or sizes the format cannot hold."""
    names = [f[0] for f in save.files]
    if not all(valid_name(n) for n in [save.name, *names]):
        raise PsuError("illegal name")
    if len(set(names)) != len(names):
        raise PsuError("the same name appears twice")
    if sum(len(f[1]) + 2048 for f in save.files) > MAX_SIZE:
        raise PsuError("save is too large")

    def mode_ok(m):
        return isinstance(m, int) and 0 <= m <= 0xFFFF

    if not mode_ok(save.mode) or not all(mode_ok(f[2]) for f in save.files):
        raise PsuError("illegal mode")
    dmode = save.mode & ~DF_FILE | DF_DIR | DF_EXISTS
    out = [_dirent(dmode, len(names) + 2, save.created, save.modified, save.name),
           _dirent(dmode, 0, save.created, save.modified, "."),
           _dirent(dmode, 0, save.created, save.modified, "..")]
    for name, data, mode, created, modified in save.files:
        out.append(_dirent(mode & ~DF_DIR | DF_FILE | DF_EXISTS, len(data), created,
                           modified, name))
        out.append(bytes(data).ljust((len(data) + 1023) & ~1023, b"\0"))
    return b"".join(out)
