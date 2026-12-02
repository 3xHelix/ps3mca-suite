"""PS1 saves: the title and icon frame of a save, and single-save files. Any bytes are survived."""
import struct
from typing import NamedTuple

BLOCK, SEC = 8192, 128


class Ps1Error(ValueError):
    pass


class Icon(NamedTuple):
    title: str
    frames: list        # 16x16 RGBA bytes, 1 to 3 of them


class Single(NamedTuple):
    name: str
    blocks: int


def parse_icon(b):
    if len(b) < 512 or b[:2] != b"SC":
        raise Ps1Error("not a PS1 save")
    title = b[4:68].split(b"\0\0")[0].rstrip(b"\0").decode("shift_jis", "replace")
    pal = []
    for c in struct.unpack("<16H", b[96:128]):
        rgb = [(c >> s & 31) * 255 // 31 for s in (0, 5, 10)]
        pal.append(bytes(rgb + [0 if c == 0 else 255]))
    n = b[2] & 15 if b[2] in (0x11, 0x12, 0x13) else 1
    frames = []
    for i in range(n):
        raw = b[128 + i * 128:256 + i * 128]
        frames.append(b"".join(pal[x & 15] + pal[x >> 4] for x in raw))
    return Icon(title, frames)


def parse_single(b):
    """.mcs, or the 54-byte Action Replay form."""
    h = len(b) % BLOCK
    n = len(b) // BLOCK
    if not 1 <= n <= 15 or h not in (SEC, 54) or b[h:h + 2] != b"SC":
        raise Ps1Error("This is not a PS1 save (.mcs).")
    if h == SEC and struct.unpack("<II", b[:8]) != (0x51, n * BLOCK):
        raise Ps1Error("This is not a PS1 save (.mcs).")
    raw = (b[10:30] if h == SEC else b[:20]).split(b"\0")[0]
    if not raw:
        raise Ps1Error("The save has no name.")
    return Single(raw.decode("latin-1"), n)
