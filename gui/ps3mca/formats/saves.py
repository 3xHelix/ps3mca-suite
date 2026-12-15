"""PS2 and PS1 saves in the formats other tools use, read into the app's own model (psu.Save, or a PS1 .mcs), and
PS3 saves (.psv) written.

  .max   Action Replay Max / Max Drive      "Ps2PowerSave", LZARI                read
  .cbs   CodeBreaker                        "CFU\\0", RC4 (fixed state) + zlib    read
  .xps   X-Port, SharkPort (.sps), Xploder  "SharkPortSave", plain               read
  .psv   PS3 export of PS2 and PS1 saves    "\\0VSP", signed (HMAC-SHA1)          read (signature checked), written

The format is told by the content, never the file name. Sources, byte layouts checked against real files: mymc by
Ross Ridge (public domain), mymcplus (GPLv3), bucanero's psv-save-converter, Apollo and ps2vmc-tool (GPLv3), dots-tb's
ps3-psvresigner (GPLv3), PSV-Exporter (MIT). See docs/SAVE_FORMATS.md."""

import hashlib
import hmac
import struct
import time
import zlib
from typing import NamedTuple

from . import aes128, lzari, psu
from .psu import DF_DIR, DF_EXISTS, MAX_SIZE, MODE_DIR, MODE_FILE, PsuFile, Save, pack_time, unpack_time, valid_name

SEC, BLOCK = 128, 8192
MAX_FILES = 4096


class FormatError(ValueError):
    pass


class Loaded(NamedTuple):
    kind: str           # psu max cbs xps psv mcs
    system: str         # ps2 | ps1
    save: object        # psu.Save for PS2, the .mcs bytes for PS1
    note: str = ""      # how a .psv's signature turned out: "valid", "invalid", "unsigned"


def detect(b):
    """The format of a save file from its first bytes, or None."""
    b = bytes(b[:0x100])
    if b[:12] == b"Ps2PowerSave":
        return "max"
    if b[:4] == b"CFU\0":
        return "cbs"
    if b[:17] == b"\x0d\x00\x00\x00SharkPortSave":
        return "xps"
    if b[:4] == b"\0VSP" and len(b) >= 0x40 and struct.unpack_from("<II", b, 0x38) in ((0x14, 1), (0x2C, 2)):
        return "psv"
    if len(b) >= 0x60 and (struct.unpack_from("<H", b, 0)[0] & (DF_DIR | DF_EXISTS)) == DF_DIR | DF_EXISTS:
        return "psu"
    if len(b) >= SEC + 2 and b[0] == 0x51 and b[SEC:SEC + 2] == b"SC":
        return "mcs"
    return None


def load(data):
    """Any supported save file -> Loaded. FormatError (or psu.PsuError) when it is none, or damaged."""
    kind = detect(data)
    if kind == "max":
        return Loaded(kind, "ps2", read_max(data))
    if kind == "cbs":
        return Loaded(kind, "ps2", read_cbs(data))
    if kind == "xps":
        return Loaded(kind, "ps2", read_xps(data))
    if kind == "psv":
        return read_psv(data)
    if kind == "psu":
        return Loaded(kind, "ps2", psu.parse(data))
    if kind == "mcs":
        return Loaded(kind, "ps1", bytes(data))
    raise FormatError("Not a save file this app knows (.psu, .max, .cbs, .xps, .sps, .psv, .mcs).")


# --- shared --------------------------------------------------------------------------------------

def _name(raw, width=32):
    n = bytes(raw).split(b"\0")[0]
    if len(n) > width:
        raise FormatError("A name in the file is too long.")
    try:
        s = n.decode("ascii")
    except UnicodeDecodeError:
        raise FormatError("A name in the file is not plain text.") from None
    if not valid_name(s):
        raise FormatError(f"A name in the file is not allowed on a PS2 card: {s!r}.")
    return s


def _need(data, off, n):
    if off < 0 or n < 0 or off + n > len(data):
        raise FormatError("The file is cut short or damaged.")


def _check(save):
    if not save.files:
        raise FormatError("The save holds no files.")
    names = [f.name for f in save.files]
    if len(set(names)) != len(names):
        raise FormatError("A file name appears twice.")
    if len(names) > MAX_FILES or sum(len(f.data) for f in save.files) > MAX_SIZE:
        raise FormatError("The save is larger than any memory card.")
    try:
        psu.build(save)                 # the same rules as a .psu: names, sizes, modes
    except psu.PsuError as e:
        raise FormatError(str(e)) from None
    return save


def _dir_mode(m):
    """A folder's mode as the PS2 leaves it. X-Port writers set 0x0080 ("closed"), which only files have."""
    return m & ~0x0080 if (m & (DF_DIR | DF_EXISTS)) == DF_DIR | DF_EXISTS else MODE_DIR


def _file_mode(m):
    if not m or m & DF_DIR:
        if m & DF_DIR:
            raise FormatError("The save has a folder inside it, which PS2 saves never do.")
        return MODE_FILE
    return m


# --- .max ----------------------------------------------------------------------------------------

def read_max(data):
    _need(data, 0, 0x5C)
    crc, = struct.unpack_from("<I", data, 0x0C)
    if crc and zlib.crc32(bytes(data[:0x0C]) + b"\0\0\0\0" + bytes(data[0x10:])) != crc:
        raise FormatError("The file is damaged: its checksum does not match.")
    dirname = _name(data[0x10:0x30])
    nfiles, size = struct.unpack_from("<II", data, 0x54)
    if not 0 < nfiles <= MAX_FILES or size > MAX_SIZE:
        raise FormatError("The file states an impossible size.")
    try:
        arc = lzari.decode(bytes(data[0x5C:]), size)     # the size at 0x50 is unreliable: to the end
    except lzari.LzariError as e:
        raise FormatError(str(e)) from None
    now = int(time.time())              # .max keeps no times: as the PS2 does when it copies
    files, off = [], 0
    for _ in range(nfiles):
        _need(arc, off, 36)
        n, = struct.unpack_from("<I", arc, off)
        name = _name(arc[off + 4:off + 36])
        _need(arc, off + 36, n)
        files.append(PsuFile(name, bytes(arc[off + 36:off + 36 + n]), MODE_FILE, now, now))
        off += 36 + n
        off += (-(off + 8)) % 16
    return _check(Save(dirname, files, MODE_DIR, now, now))


# --- .cbs ----------------------------------------------------------------------------------------

# The RC4 state itself (no key schedule), SHA-1 167d283f4e46f151cd5392904df5e61008344ef7.
CBS_STATE = bytes.fromhex(
    "5f1f856f31aa3b1821b9ce1c074c9cb481b8ef9859aef926e380a3292d735162"
    "7c6446f4341af6e1ba3a0d82790a5c1671498eac8c9f351945943f560c91000b"
    "d7b0dd3966a176521357f3bb4ee5dcf06584b2d6df153c631d8914bdd236feb1"
    "ca8ba4c69e674737426d6a039270057d962f4090c4f13e3d01f7681ec3fc72b5"
    "54cfe741e44d835512220978fadea7060823bf0fccc19761c54ae6a011c2ea74"
    "0287d5d19db77e386053958d2577105e9b7fd86edaa22e204fcd8fcbbe5ae0ed"
    "2c9ad4e2afd0a9e8ad7abca8f2eeebf5a69928246c2b755df8d38617fbc07bb3"
    "58dbc74bff0450e98869c92aabfd5b1b8ad9ec27440e33c86b933248b63043a5")


def cbs_crypt(data):
    s, i, j, out = list(CBS_STATE), 0, 0, bytearray(data)
    for n in range(len(out)):
        i = (i + 1) & 255
        j = (j + s[i]) & 255
        s[i], s[j] = s[j], s[i]
        out[n] ^= s[(s[i] + s[j]) & 255]
    return bytes(out)


def read_cbs(data):
    _need(data, 0, 0x128)
    hlen, dsize = struct.unpack_from("<II", data, 0x08)
    if not 0x5C <= hlen <= len(data) or dsize > MAX_SIZE:
        raise FormatError("The file states an impossible size.")
    dirname = _name(data[0x14:0x34])
    created, modified = unpack_time(bytes(data[0x34:0x3C])), unpack_time(bytes(data[0x3C:0x44]))
    m48, m4c = struct.unpack_from("<II", data, 0x48)    # writers disagree where the folder's mode goes
    mode = _dir_mode(m48 & 0xFFFF if (m48 & (DF_DIR | DF_EXISTS)) == DF_DIR | DF_EXISTS else m4c & 0xFFFF)
    try:
        d = zlib.decompressobj()
        plain = d.decompress(cbs_crypt(bytes(data[hlen:])), dsize + 1)
    except zlib.error:
        raise FormatError("The file is damaged: its contents cannot be unpacked.") from None
    if len(plain) != dsize:
        raise FormatError("The file is damaged: it unpacks to a different size than it states.")
    files, off = [], 0
    while len(plain) - off >= 64:
        n, fmode = struct.unpack_from("<IH", plain, off + 0x10)
        name = _name(plain[off + 0x20:off + 0x40])
        _need(plain, off + 64, n)
        files.append(PsuFile(name, bytes(plain[off + 64:off + 64 + n]), _file_mode(fmode),
                             unpack_time(bytes(plain[off:off + 8])), unpack_time(bytes(plain[off + 8:off + 16]))))
        off += 64 + n
    if off != len(plain):
        raise FormatError("The file is damaged: its last entry is cut short.")
    return _check(Save(dirname, files, mode, created, modified))


# --- .xps / .sps -----------------------------------------------------------------------------------

def xps_sum(body):
    h = 0
    for c in body:
        h = (h + (c << (h % 24))) & 0xFFFFFFFF
    return h


def _xps_desc(data, off):
    _need(data, off, 0x62)
    size, = struct.unpack_from("<H", data, off)
    if size < 0x62:
        raise FormatError("The file is damaged: a file entry is too short.")
    _need(data, off, size)
    name = _name(data[off + 2:off + 0x42])
    length, = struct.unpack_from("<I", data, off + 0x42)
    mode, = struct.unpack_from(">H", data, off + 0x4E)
    created, modified = unpack_time(bytes(data[off + 0x52:off + 0x5A])), unpack_time(bytes(data[off + 0x5A:off + 0x62]))
    return size, name, length, mode, created, modified


def read_xps(data):
    _need(data, 0, 0x15)
    if struct.unpack_from("<I", data, 0x11)[0] != 0:
        raise FormatError("This SharkPort file is not a PS2 save.")
    off = 0x15
    for _ in range(3):                  # title, a date or a tool's name, and usually nothing
        _need(data, off, 4)
        n, = struct.unpack_from("<I", data, off)
        _need(data, off + 4, n)
        off += 4 + n
    _need(data, off, 4)
    blen, = struct.unpack_from("<I", data, off)
    body = off + 4
    _need(data, body, blen)
    end = body + blen
    if len(data) - end == 4:
        stored, = struct.unpack_from("<I", data, end)
        if stored and stored != xps_sum(data[body:end]):
            raise FormatError("The file is damaged: its checksum does not match.")
    size, dirname, count, dmode, created, modified = _xps_desc(data, body)
    if not 2 < count <= MAX_FILES + 2 or not dmode & DF_DIR:
        raise FormatError("This SharkPort file is not a PS2 save.")
    off, files = body + size, []
    for _ in range(count - 2):
        size, name, n, fmode, fc, fm = _xps_desc(data, off)
        _need(data, off + size, n)
        if off + size + n > end:
            raise FormatError("The file is damaged: a file goes past its end.")
        files.append(PsuFile(name, bytes(data[off + size:off + size + n]), _file_mode(fmode), fc, fm))
        off += size + n
    return _check(Save(dirname, files, _dir_mode(dmode), created, modified))


# --- .psv ----------------------------------------------------------------------------------------

PSV_IV = bytes.fromhex("b30ffeedb7dc5eb7133da60d1b6b2cdc")
PSV_KEY = {2: bytes.fromhex("ea02ceef5bb4d2998f611910d77f51c6"),        # PS2: the PS3 base key ^ its LAID/PAID
           1: bytes.fromhex("ab5abc9fc1f49de6a051dbaefa518859")}        # PS1
SEED = b"ps3mca-suite PSV v1\0"         # ours, fixed, as every tool's: the PS3 takes any


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def psv_hmac_key(kind, seed):
    k = PSV_KEY[kind]
    first = _xor(aes128.decrypt(k, seed[:16]), PSV_IV)
    if kind == 2:
        return first + _xor(aes128.decrypt(k, seed[16:20] + bytes(12))[:4], seed[:4])
    return first + _xor(aes128.encrypt(k, seed[:16])[:4], seed[16:20])


def psv_signature(data):
    kind, = struct.unpack_from("<I", data, 0x3C)
    body = bytes(data[:0x1C]) + bytes(20) + bytes(data[0x30:])
    return hmac.new(psv_hmac_key(kind, bytes(data[0x08:0x1C])), body, hashlib.sha1).digest()


def read_psv(data):
    _need(data, 0, 0x40)
    kind, = struct.unpack_from("<I", data, 0x3C)
    sig = bytes(data[0x1C:0x30])
    note = "unsigned" if sig == bytes(20) else "valid" if hmac.compare_digest(sig, psv_signature(data)) else "invalid"
    if kind == 1:
        _need(data, 0x40, 0x44)
        size, off = struct.unpack_from("<II", data, 0x40)
        if size % BLOCK or not 1 <= size // BLOCK <= 15:
            raise FormatError("The PS1 save has an impossible size.")
        _need(data, off, size)
        raw = bytes(data[0x64:0x78]).split(b"\0")[0]
        if not raw or not all(32 <= c < 127 for c in raw):
            raise FormatError("The PS1 save has no usable name.")
        blocks = bytes(data[off:off + size])
        if blocks[:2] != b"SC":
            raise FormatError("The PS1 save is damaged: its title is missing.")
        frame = bytearray(SEC)
        struct.pack_into("<IIH", frame, 0, 0x51, size, 0xFFFF)
        frame[0x0A:0x0A + len(raw)] = raw
        x = 0
        for c in frame[:0x7F]:
            x ^= c
        frame[0x7F] = x
        return Loaded("psv", "ps1", bytes(frame) + blocks, note)
    _need(data, 0x40, 0x60)
    n, = struct.unpack_from("<I", data, 0x64)
    created, modified = unpack_time(bytes(data[0x68:0x70])), unpack_time(bytes(data[0x70:0x78]))
    count, dmode = struct.unpack_from("<II", data, 0x78)
    dirname = _name(data[0x80:0xA0])
    if n != count - 2 or not 0 < n <= MAX_FILES:
        raise FormatError("The file is damaged: its file count does not add up.")
    _need(data, 0xA0, 0x3C * n)
    total = 0
    for i in range(n):          # sizes first: entries may all point at the same bytes, so copies could add up to far more
        size, = struct.unpack_from("<I", data, 0xA0 + 0x3C * i + 0x10)
        total += size
    if total > MAX_SIZE:
        raise FormatError("The save is larger than any memory card.")
    files = []
    for i in range(n):
        e = 0xA0 + 0x3C * i
        size, fmode = struct.unpack_from("<II", data, e + 0x10)
        name = _name(data[e + 0x18:e + 0x38])
        at, = struct.unpack_from("<I", data, e + 0x38)
        _need(data, at, size)
        files.append(PsuFile(name, bytes(data[at:at + size]), _file_mode(fmode & 0xFFFF),
                             unpack_time(bytes(data[e:e + 8])), unpack_time(bytes(data[e + 8:e + 16]))))
    return Loaded("psv", "ps2", _check(Save(dirname, files, _dir_mode(dmode & 0xFFFF), created, modified)), note)


def psv_filename(name):
    """What the PS3 looks for in USB:/PS3/EXPORT/PSV/: 12 characters, the rest in hex, .PSV."""
    return name[:12] + name[12:].encode("ascii").hex().upper() + ".PSV"


def _sign(out):
    out[0x08:0x1C] = SEED
    out[0x1C:0x30] = psv_signature(out)
    return bytes(out)


def write_psv(save):
    """A PS2 save (psu.Save) as a PS3 save file, signed."""
    _check(save)
    files = list(save.files)
    n = len(files)
    head = bytearray(0xA0 + 0x3C * n)
    head[0:4] = b"\0VSP"
    struct.pack_into("<II", head, 0x38, 0x2C, 2)
    at, offs = len(head), []
    for f in files:
        offs.append(at)
        at += len(f.data)
    icons = {f.name: (o, len(f.data)) for f, o in zip(files, offs)}
    sysf = next((f for f in files if f.name == "icon.sys"), None)
    clusters = sum((len(f.data) + 1023) // 1024 for f in files) + (n + 3) // 2
    struct.pack_into("<I", head, 0x40, clusters * 1024)
    if sysf is not None:
        struct.pack_into("<II", head, 0x44, *icons["icon.sys"])
        for k, at_name in enumerate((0x104, 0x144, 0x184)):
            ic = bytes(sysf.data[at_name:at_name + 64]).split(b"\0")[0].decode("ascii", "replace")
            if ic in icons:
                struct.pack_into("<II", head, 0x4C + 8 * k, *icons[ic])
    struct.pack_into("<I", head, 0x64, n)
    head[0x68:0x70], head[0x70:0x78] = pack_time(save.created), pack_time(save.modified)
    struct.pack_into("<II", head, 0x78, n + 2, _dir_mode(save.mode))
    head[0x80:0xA0] = save.name.encode("ascii").ljust(32, b"\0")
    for i, (f, o) in enumerate(zip(files, offs)):
        e = 0xA0 + 0x3C * i
        head[e:e + 8], head[e + 8:e + 16] = pack_time(f.created), pack_time(f.modified)
        struct.pack_into("<II", head, e + 0x10, len(f.data), _file_mode(f.mode))
        head[e + 0x18:e + 0x38] = f.name.encode("ascii").ljust(32, b"\0")
        struct.pack_into("<I", head, e + 0x38, o)
    return _sign(head + b"".join(bytes(f.data) for f in files))


def write_psv_ps1(mcs):
    """A PS1 save (.mcs) as a PS3 save file, signed. Returns (bytes, the save's name)."""
    from . import ps1
    s = ps1.parse_single(mcs)
    if len(mcs) % BLOCK != SEC:
        raise FormatError("Only a .mcs with its 128-byte header can be converted.")
    blocks = bytes(mcs[SEC:])
    head = bytearray(0x84)
    head[0:4] = b"\0VSP"
    struct.pack_into("<II", head, 0x38, 0x14, 1)
    struct.pack_into("<III", head, 0x40, len(blocks), 0x84, 0x200)
    struct.pack_into("<II", head, 0x5C, len(blocks), 0x9003)
    raw = s.name.encode("latin-1")[:20]
    head[0x64:0x64 + len(raw)] = raw
    return _sign(head + blocks), s.name
