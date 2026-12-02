"""icon.sys: title, stage colours, lights and icon file names of a save."""
import math
import struct
import unicodedata
from dataclasses import dataclass

SIZE = 964


@dataclass(frozen=True)
class IconSys:
    title_line1: str
    title_line2: str            # "" when the title has one line
    icon_normal: str            # plain file name inside the folder, or "" if unusable
    icon_copy: str
    icon_delete: str
    bg_opacity: int             # 0..128
    bg_colors: tuple            # 4 x (r, g, b) 0..255: top-left, top-right, bottom-left, -right
    light_dirs: tuple           # 3 x (x, y, z): the direction the light travels, y down
    light_colors: tuple         # 3 x (r, g, b) floats, 1.0 = full
    ambient: tuple              # (r, g, b)

    @property
    def title(self):
        return " ".join(s for s in (self.title_line1, self.title_line2) if s)


def _lead(b):
    return 0x81 <= b <= 0x9F or 0xE0 <= b <= 0xFC


def _decode(raw, brk):
    """Decode Shift-JIS one character at a time, so that a line break offset pointing
    into the middle of a character, or a broken character, costs nothing else."""
    lines = ["", ""]
    i = 0
    while i < len(raw):
        n = 2 if _lead(raw[i]) and i + 1 < len(raw) else 1
        lines[1 if 0 < brk < i + n else 0] += raw[i:i + n].decode("cp932", "ignore") or "�"
        i += n
    return [_clean(s) for s in lines]


def _clean(s):
    s = unicodedata.normalize("NFKC", s)
    s = "".join(" " if unicodedata.category(c) in ("Zs", "Zl", "Zp") else c for c in s
                if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return " ".join(s.split())


def _name(raw):
    raw = raw.split(b"\0")[0]
    if raw in (b"", b".", b"..") or len(raw) > 32 or \
            any(not 32 <= b <= 126 or b in b"?*/" for b in raw):
        return ""
    return raw.decode("ascii")


def _floats(data, off, lo, hi):
    return tuple(min(max(v, lo), hi) if math.isfinite(v) else 0.0
                 for v in struct.unpack_from("<3f", data, off))


def parse(data):
    """bytes -> IconSys, or None if this is not a usable icon.sys. Never raises."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < SIZE:
        return None
    data = bytes(data[:SIZE])
    if data[:4] != b"PS2D":
        return None
    brk, = struct.unpack_from("<H", data, 6)
    opacity, = struct.unpack_from("<I", data, 12)
    one, two = _decode(data[192:260].split(b"\0")[0], brk)
    if not one:
        one, two = two, ""
    bg = struct.unpack_from("<16i", data, 16)
    return IconSys(
        one, two, _name(data[260:324]), _name(data[324:388]), _name(data[388:452]),
        min(opacity, 128),
        tuple(tuple(min(max(v, 0), 255) for v in bg[i:i + 3]) for i in (0, 4, 8, 12)),
        tuple(_floats(data, 80 + 16 * i, -1e3, 1e3) for i in range(3)),
        tuple(_floats(data, 128 + 16 * i, 0.0, 2.0) for i in range(3)),
        _floats(data, 176, 0.0, 2.0))
