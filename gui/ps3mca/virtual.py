"""Virtual memory cards: the engine behind --demo and the tests' fake ps3mca-cli.

`run(world, args)` is a generator of (delay_seconds, event) speaking the contract.
No hardware, no processes.
"""

import base64
import copy
import hashlib
import json
import math
import os
import struct

from .guard import is_hw_name

MAGIC = b"FAKEPS2\n"
DIRENT = 512


# --- a minimal, independent PSU codec ---------------------------------------

def _dirent(mode, length, name, t):
    return (struct.pack("<HHI8sII8sI", mode, 0, length, b"\0" * 8, 0, 0, b"\0" * 8, 0)
            .ljust(64, b"\0") + name.encode("ascii").ljust(32, b"\0")).ljust(DIRENT, b"\0")


def psu_build(name, files):
    out = [_dirent(0x8427, len(files) + 2, name, 0), _dirent(0x8427, 0, ".", 0),
           _dirent(0x8427, 0, "..", 0)]
    for n, data in files.items():
        out += [_dirent(0x8497, len(data), n, 0), data + b"\0" * (-len(data) % 1024)]
    return b"".join(out)


def psu_parse(b):
    def ent(o):
        mode, _, length = struct.unpack_from("<HHI", b, o)
        return mode, length, b[o + 64:o + 96].split(b"\0")[0].decode("ascii")
    mode, n, name = ent(0)
    if not mode & 0x20:
        raise ValueError("not a PSU")
    files, o = {}, DIRENT * 3
    for _ in range(n - 2):
        _, length, fn = ent(o)
        o += DIRENT
        files[fn] = b[o:o + length]
        o += (length + 1023) // 1024 * 1024
    return name, files


# --- icons -------------------------------------------------------------------

def _tex(c1, c2, style):
    out = bytearray()
    for y in range(128):
        for x in range(128):
            if style == 0:
                t = ((x // 16 + y // 16) & 1) * .55 + y / 320
            elif style == 1:
                t = .5 + .5 * math.sin(x / 10 + 4 * math.sin(y / 20))
            elif style == 2:
                t = min(1, math.hypot(x - 64, y - 64) / 70)
            else:
                t = 1.0 if (x + y) % 32 < 10 else y / 180
            r, g, b = (int(min(255, a + (c - a) * t)) >> 3 for a, c in zip(c1, c2))
            out += struct.pack("<H", 0x8000 | b << 10 | g << 5 | r)
    return bytes(out)


def _tris(shape):
    """[(three (pos, uv)), ...] for a few closed solids."""
    out = []

    def quad(a, b, c, d, u0=0.0, v0=0.0, u1=1.0, v1=1.0):
        uv = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
        out.append([(a, uv[0]), (b, uv[1]), (c, uv[2])])
        out.append([(a, uv[0]), (c, uv[2]), (d, uv[3])])

    if shape == "card":
        x, y, z = 1.0, 1.3, .22
        p = [[(sx * x, sy * y, sz * z) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
             for sz in (-1, 1)]
        quad(*p[0])
        quad(*reversed(p[1]))
        for i in range(4):
            j = (i + 1) % 4
            quad(p[0][i], p[1][i], p[1][j], p[0][j])
    elif shape == "gem":
        n, r = 8, 1.15
        ring = [(r * math.cos(i * 2 * math.pi / n), -.25, r * math.sin(i * 2 * math.pi / n))
                for i in range(n)]
        top = [(x * .6, -.95, z * .6) for x, _, z in ring]
        for i in range(n):
            j = (i + 1) % n
            quad(ring[i], ring[j], top[j], top[i])
            out.append([(ring[j], (1, 0)), (ring[i], (0, 0)), ((0, 1.4, 0), (.5, 1))])
            out.append([(top[i], (0, 0)), (top[j], (1, 0)), ((0, -.95, 0), (.5, .5))])
    elif shape == "torus":
        R, r, n, m = 1.0, .42, 18, 10

        def pt(i, j):
            a, b = i * 2 * math.pi / n, j * 2 * math.pi / m
            return ((R + r * math.cos(b)) * math.cos(a), (R + r * math.cos(b)) * math.sin(a),
                    r * math.sin(b))
        for i in range(n):
            for j in range(m):
                quad(pt(i, j), pt(i + 1, j), pt(i + 1, j + 1), pt(i, j + 1),
                     i / n, j / m, (i + 1) / n, (j + 1) / m)
    elif shape == "orb":
        n, m = 16, 10

        def pt(i, j):
            a, b = i * 2 * math.pi / n, j * math.pi / m
            return (1.15 * math.sin(b) * math.cos(a), -1.15 * math.cos(b),
                    1.15 * math.sin(b) * math.sin(a))
        for i in range(n):
            for j in range(m):
                quad(pt(i, j), pt(i + 1, j), pt(i + 1, j + 1), pt(i, j + 1),
                     i / n, j / m, (i + 1) / n, (j + 1) / m)
    elif shape == "star":
        n = 5
        rim = []
        for i in range(n * 2):
            a, r = i * math.pi / n - math.pi / 2, 1.35 if i % 2 == 0 else .58
            rim.append((r * math.cos(a), r * math.sin(a), 0))
        for i in range(n * 2):
            a, b = rim[i], rim[(i + 1) % (n * 2)]
            out.append([(a, (0, 0)), (b, (1, 0)), ((0, 0, -.42), (.5, .5))])
            out.append([(b, (1, 0)), (a, (0, 0)), ((0, 0, .42), (.5, .5))])
    else:  # tower
        for k, (w, y0, y1) in enumerate(((1.0, 1.3, .6), (.72, .6, -.3), (.42, -.3, -1.4))):
            c = [(-w, -w), (w, -w), (w, w), (-w, w)]
            lo = [(x, y0, z) for x, z in c]
            hi = [(x * .82, y1, z * .82) for x, z in c]
            for i in range(4):
                j = (i + 1) % 4
                quad(lo[i], lo[j], hi[j], hi[i])
            quad(*hi)
    return out


def make_icn(shape, c1, c2, style=0, bob=True):
    tris = _tris(shape)
    verts = [v for t in tris for v in t]
    shapes = 2 if bob else 1
    out = [struct.pack("<IIIfI", 0x00010000, shapes, 0x07, 1.0, len(verts))]
    for t in tris:
        a, b, c = (v[0] for v in t)
        u = [b[i] - a[i] for i in range(3)]
        w = [c[i] - a[i] for i in range(3)]
        n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]
        mid = [(a[i] + b[i] + c[i]) / 3 for i in range(3)]
        ln = math.sqrt(sum(x * x for x in n)) or 1
        s = 1 if sum(n[i] * mid[i] for i in range(3)) >= 0 else -1
        n = [s * x / ln for x in n]
        for (pos, uv) in t:
            for k in range(shapes):
                m = 1.0 + .07 * k
                out.append(struct.pack("<4h", *(int(max(-32767, min(32767, (
                    x * m - (0 if i != 1 else 1.4)) * 4096 * 1.5))) for i, x in enumerate(pos)), 1024))
            out.append(struct.pack("<4h", *(int(x * 4095) for x in n), 1024))
            out.append(struct.pack("<2h", int(uv[0] * 4095), int(uv[1] * 4095)))
            out.append(bytes((128, 128, 128, 128)))
    out.append(struct.pack("<IIfII", 1, 60, 1.0, 0, shapes))
    for k in range(shapes):
        keys = [(1.0, 1.0 - k), (30.0, float(k)), (60.0, 1.0 - k)] if shapes > 1 else [(0.0, 1.0)]
        out.append(struct.pack("<II", k, len(keys)))
        out += [struct.pack("<ff", *kv) for kv in keys]
    out.append(_tex(c1, c2, style))
    return b"".join(out)


def make_icon_sys(line1, line2, bg):
    def wide(s):
        return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else "　" if c == " " else c
                       for c in s)
    t1 = wide(line1).encode("shift_jis", "replace")
    title = t1 + wide(line2).encode("shift_jis", "replace")
    out = b"PS2D" + struct.pack("<HHII", 0, len(t1), 0, 0x20)
    for i in range(4):
        k = (1.0, .75, .4, .25)[i]
        out += struct.pack("<4I", *(int(c * k / 2) for c in bg), 0)
    for d in ((.5, -.6, .6), (-.6, -.3, .4), (0, .5, -.6)):
        out += struct.pack("<4f", *d, 0)
    for c in ((.62, .62, .66), (.22, .26, .36), (.15, .15, .2)):
        out += struct.pack("<4f", *c, 0)
    out += struct.pack("<4f", .36, .36, .4, 0)
    out += title[:67].ljust(68, b"\0") + b"icon.icn".ljust(64, b"\0") * 3
    return out.ljust(964, b"\0")


# --- cards -------------------------------------------------------------------

class VSave:
    def __init__(self, files, modified=1700000000, created=None, protected=False):
        self.files, self.modified = files, modified
        self.created = created or modified - 86400
        self.protected = protected

    def kb(self):
        return sum((len(d) + 1023) // 1024 for d in self.files.values()) + 2 + len(self.files) // 2


class VCard:
    def __init__(self, card_id=None, total_kb=8000, fmcb=False, saves=None, fmt="ps2", bad=()):
        self.card_id, self.total_kb, self.fmcb = card_id, total_kb, fmcb
        self.saves = saves or {}
        self.format, self.bad = fmt, list(bad)
        self.formatted, self.present = True, True
        self.journal, self.auth = "clean", "magicgate" if card_id else "none"

    def used(self):
        return 49 + sum(s.kb() for s in self.saves.values())

    def to_json(self):
        d = {k: v for k, v in self.__dict__.items() if k != "saves"}
        d["saves"] = {n: {"files": {f: base64.b64encode(b).decode() for f, b in s.files.items()},
                          "modified": s.modified, "created": s.created, "protected": s.protected}
                      for n, s in self.saves.items()}
        return d

    @classmethod
    def from_json(cls, d):
        c = cls()
        saves = d.pop("saves")
        c.__dict__.update(d)
        c.saves = {n: VSave({f: base64.b64decode(b) for f, b in s["files"].items()}, s["modified"],
                            s["created"], s["protected"]) for n, s in saves.items()}
        return c

    def clone_content(self, other):
        self.saves = copy.deepcopy(other.saves)
        self.fmcb = other.fmcb


class ToolFail(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg)
        self.code, self.msg = code, msg or code


class World:
    """In-memory world used by --demo."""

    speed = 1.0
    blob_size = 8650752

    def __init__(self):
        self.hw = None
        self.images = {}
        self.adaptor = True
        self.sd = None                  # a microSD in an adapter in the adaptor: {name: bytes | {..}}, when no card is in

    def load(self, src):
        if is_hw_name(src):
            if not self.hw or not self.hw.present:
                raise ToolFail("no_card", "no memory card in the adaptor")
            return self.hw
        if src not in self.images:
            raise ToolFail("notfound", "no such image")
        return self.images[src]

    def store(self, src, card):
        if not is_hw_name(src):
            self.images[src] = card

    def exists(self, path):
        return path in self.images or os.path.lexists(path)

    def read_file(self, path):
        with open(path, "rb") as f:
            return f.read()

    def sd_tree(self):
        return self.sd

    def sd_store(self, tree):
        self.sd = tree

    def write_file(self, path, data):
        with open(path, "xb") as f:
            f.write(data)


def _kb(card):
    return max(0, card.total_kb - card.used())


def info(card, src):
    mb = max(8, round(card.total_kb / 1000 / 8) * 8) if card.total_kb >= 8000 else 8
    clusters = mb * 1024
    return {"kind": "hw" if is_hw_name(src) else "image", "path": src, "format": card.format,
            "total_bytes": clusters * 1024, "pages": clusters * 2, "page_size": 512,
            "pages_per_cluster": 2, "cluster_size": 1024, "pages_per_block": 16,
            "clusters": clusters, "alloc_offset": 49, "alloc_end": clusters - 65,
            "max_alloc": clusters - 191, "rootdir": 0, "ifc": [8 + i for i in range(mb // 8)],
            "bad_blocks": card.bad, "backup_blocks": [clusters // 8 - 1, clusters // 8 - 2],
            "version": "1.2.0.0", "flags": 0x2B, "ecc": card.format == "ps2" or is_hw_name(src),
            "card_type": 2, "free_kb": _kb(card), "used_kb": card.used(),
            "total_kb": card.total_kb, "card_id": card.card_id if is_hw_name(src) else None,
            "auth": card.auth if is_hw_name(src) else "none", "system": "ps2",
            "maker": getattr(card, "maker", "sony") if is_hw_name(src) else "", "mmce": getattr(card, "mmce", ""),
            "login": "developer" if is_hw_name(src) else "", "readonly": getattr(card, "readonly", False),
            "volatile": getattr(card, "volatile", False), "journal": card.journal,
            "formatted": card.formatted, "fault": "" if card.formatted else "superblock", "fmcb": card.fmcb,
            "keyfile": "~/.config/ps3mca/ps3mca.ini" if is_hw_name(src) else ""}


def entries(card):
    out = []
    for n, s in card.saves.items():
        out.append({"path": n, "dir": True, "size": 0, "mode": 0x8427, "created": s.created,
                    "modified": s.modified, "protected": s.protected})
        for f, d in s.files.items():
            out.append({"path": f"{n}/{f}", "dir": False, "size": len(d), "mode": 0x8497,
                        "created": s.created, "modified": s.modified, "protected": s.protected})
    return out


def digest(card):
    h = hashlib.sha256()
    for n in sorted(card.saves):
        for f in sorted(card.saves[n].files):
            h.update(n.encode() + f.encode() + card.saves[n].files[f])
    return h.hexdigest()


def _steps(world, phase, total, seconds, cancellable):
    n = max(2, int(seconds * 12 / max(world.speed, .01))) if seconds else 2
    n = min(n, 60)
    for i in range(n + 1):
        yield (seconds / (n + 1) / world.speed,
               {"ev": "progress", "phase": phase, "done": total * i // n, "total": total,
                "cancellable": cancellable})


def _opt(args, name, value=True):
    if name in args:
        i = args.index(name)
        v = args[i + 1] if value else True
        del args[i:i + (2 if value else 1)]
        return v
    return None


def run(world, argv):
    args = list(argv)
    o = {n: _opt(args, "--" + n) for n in ("confirm-id", "pre-backup", "format", "as", "size", "keys", "only")}
    overwrite = _opt(args, "--overwrite", False)
    blind = _opt(args, "--no-readback", False)
    by_card = _opt(args, "--verify-card", False)
    expect = _opt(args, "--expect-sha")
    noverify = _opt(args, "--no-verify", False)
    cmd, a = args[0], args[1:]

    def confirm(dst):
        if is_hw_name(dst):
            c = world.load(dst)
            if o["confirm-id"] != c.card_id:
                raise ToolFail("confirm", "the card in the adaptor is not the confirmed one")

    def prebackup(dst):
        if is_hw_name(dst) and not o["pre-backup"] and not (cmd == "format" and "--no-pre-backup" in args):
            raise ToolFail("usage", "--pre-backup is required")
        p = o["pre-backup"]
        if p:
            if world.exists(p):
                raise ToolFail("exists", "the safety backup file already exists")
            yield from _steps(world, "Safety backup", 8192, 2.0, True)
            b = copy.deepcopy(world.load(dst))
            b.card_id, b.auth = None, "none"
            world.store(p, b)
            yield from _steps(world, "Verifying safety backup", 8192, 1.0, True)

    if cmd == "version":
        yield 0, {"ev": "result", "name": "ps3mca-cli", "version": "1.0-fake"}
    elif cmd == "info":
        c = world.load(a[0])
        yield .25 / world.speed, {"ev": "result", **info(c, a[0])}
    elif cmd == "ls":
        c = world.load(a[0])
        extra = {"info": {"ev": "info", **info(c, a[0])}} if _opt(args, "--info", False) or "--info" in argv else {}
        yield .25 / world.speed, {"ev": "result", "entries": entries(c), **extra}
    elif cmd == "cat":
        c = world.load(a[0])
        d, _, f = a[1].partition("/")
        if d not in c.saves or f not in c.saves[d].files:
            raise ToolFail("notfound", "no such file")
        if world.exists(a[2]):
            raise ToolFail("exists", "output exists")
        yield .03 / world.speed, {"ev": "progress", "phase": "Reading", "done": 1, "total": 1,
                                  "cancellable": True}
        world.write_file(a[2], c.saves[d].files[f])
        yield 0, {"ev": "result", "size": len(c.saves[d].files[f])}
    elif cmd == "icons":
        c = world.load(a[0])
        want = None
        if o["only"]:
            with open(o["only"], encoding="utf-8") as f:
                want = set(f.read().splitlines())
        out = []
        for i, (d, s) in enumerate(c.saves.items()):
            if want is not None and d not in want:
                continue
            e = {"folder": d}
            sys_name = next((f for f in s.files if f.lower() == "icon.sys"), None)
            if sys_name:
                data = s.files[sys_name]
                p = os.path.join(a[1], f"{i}.sys")
                with open(p, "wb") as f:
                    f.write(data)
                e.update(sys_path=f"{d}/{sys_name}", sys_file=p)
                n = data[260:324].split(b"\0")[0].decode("ascii", "replace") if len(data) >= 324 else ""
                ico = next((f for f in s.files if n and f.lower() == n.lower()), None)
                if ico:
                    p = os.path.join(a[1], f"{i}.ico")
                    with open(p, "wb") as f:
                        f.write(s.files[ico])
                    e.update(icon_path=f"{d}/{ico}", icon_file=p)
            out.append(e)
        yield .03 / world.speed, {"ev": "progress", "phase": "read", "done": 1, "total": 1, "cancellable": True}
        yield 0, {"ev": "result", "icons": out}
    elif cmd == "put":
        confirm(a[0])
        c = world.load(a[0])
        d, _, f = a[1].strip("/").partition("/")
        if d not in c.saves:
            raise ToolFail("notfound", "the folder: not found")
        if not f or "/" in f:
            raise ToolFail("usage", "give the file as FOLDER/NAME")
        old = c.saves[d].files.get(f)
        if old is not None and not overwrite:
            raise ToolFail("exists", "already on the card")
        have = hashlib.sha256(old).hexdigest() if old is not None else "none"
        if expect and expect != have:
            raise ToolFail("mismatch", "changed since it was read")
        data = world.read_file(a[2])
        yield from _steps(world, "Writing", 2, .3, False)
        c = world.load(a[0])
        c.saves[d].files[f] = data
        world.store(a[0], c)
        yield 0, {"ev": "result", "path": f"{d}/{f}", "bytes": len(data), "replaced": old is not None,
                  "verified": not (blind and is_hw_name(a[0])), "sha256": hashlib.sha256(data).hexdigest()}
    elif cmd == "export":
        c = world.load(a[0])
        if a[1] not in c.saves:
            raise ToolFail("notfound", "no such save")
        if world.exists(a[2]):
            raise ToolFail("exists", "output exists")
        yield from _steps(world, "Reading", c.saves[a[1]].kb(), .5, True)
        world.write_file(a[2], psu_build(a[1], c.saves[a[1]].files))
        yield 0, {"ev": "result", "path": a[2]}
    elif cmd in ("import", "copy"):
        if cmd == "import":
            dst, data = a[0], world.read_file(a[1])
            try:
                name, files = psu_parse(data)
            except Exception:
                raise ToolFail("badfs", "not a PSU file") from None
            s = VSave(files)
        else:
            src, name, dst = a
            c = world.load(src)
            if name not in c.saves:
                raise ToolFail("notfound", "no such save")
            s = copy.deepcopy(c.saves[name])
        name = o["as"] or name
        confirm(dst)
        d = world.load(dst)
        if name in d.saves and not overwrite:
            raise ToolFail("exists", "the save already exists")
        if s.kb() > _kb(d):
            raise ToolFail("space", "not enough free space")
        yield from _steps(world, "Reading", s.kb(), .4, True)
        yield from _steps(world, "Writing", s.kb(), 1.0, False)
        d = world.load(dst)
        d.saves[name] = s
        world.store(dst, d)
        yield 0, {"ev": "result", "name": name}
    elif cmd == "rm":
        confirm(a[0])
        d = world.load(a[0])
        if a[1] not in d.saves:
            raise ToolFail("notfound", "no such save")
        yield from _steps(world, "Deleting", d.saves[a[1]].kb(), .5, False)
        d = world.load(a[0])
        del d.saves[a[1]]
        world.store(a[0], d)
        yield 0, {"ev": "result"}
    elif cmd == "backup":
        c = world.load(a[0])
        if world.exists(a[1]):
            raise ToolFail("exists", "output exists")
        n = info(c, a[0])["pages"]
        yield from _steps(world, "Reading card", n, 4.0, True)
        b = copy.deepcopy(world.load(a[0]))
        b.card_id, b.auth, b.format = None, "none", o["format"] or "ps2"
        if not noverify:
            yield from _steps(world, "Verifying", n, 2.0, True)
        world.store(a[1], b)
        yield 0, {"ev": "result", "path": a[1], "sha256": digest(b), "verified": not noverify,
                  "verified_by": "" if noverify else "card" if by_card else "file"}
    elif cmd == "restore":
        img, dst = world.load(a[0]), a[1]
        confirm(dst)
        d = world.load(dst)
        if img.total_kb != d.total_kb:
            raise ToolFail("mismatch", "the image and the card have different geometry")
        if img.bad or d.bad:
            raise ToolFail("mismatch", "bad blocks are listed")
        yield from prebackup(dst)
        yield from _steps(world, "Comparing", 1024, 1.0, True)
        yield from _steps(world, "Writing", 1024, 3.0, False)
        d = world.load(dst)
        d.clone_content(img)
        world.store(dst, d)
        yield from _steps(world, "Verifying", 1024, 1.0, False)
        yield 0, {"ev": "result", "blocks_written": 212, "verified": not (blind and is_hw_name(a[1])), "sha256": digest(d)}
    elif cmd == "verify":
        x, y = world.load(a[0]), world.load(a[1])
        yield from _steps(world, "Comparing", 8192, 1.5, True)
        yield 0, {"ev": "result", "equal": digest(x) == digest(y),
                  "blocks_differ": [] if digest(x) == digest(y) else [3, 17],
                  "sha256_a": digest(x), "sha256_b": digest(y)}
    elif cmd == "speed":
        c = world.load(a[0])
        if "--write" in args:
            confirm(a[0])
        yield from _steps(world, "read", 256, 1.0, True)
        part = lambda ms, kb, full, w: {"ms_per_page": ms, "seconds": ms / 1000, "kb_s": kb, "full_card_s": full, "cmds": [
            {"cmd": "read_start", "n": 256, "avg_us": 225, "min_us": 205, "max_us": 300},
            {"cmd": "read_data", "n": 1280, "avg_us": 1120, "min_us": 326, "max_us": 1490},
            {"cmd": "finish", "n": 256, "avg_us": 170, "min_us": 158, "max_us": 240}] +
            ([{"cmd": "write_data", "n": 80, "avg_us": 1124, "min_us": 328, "max_us": 1470}] if w else [])}
        r = {"ev": "result", "readback": not blind, "usb_mbps": 12, "hubs": 0, "pages": 16384, "read": part(6.0, 83.3, 98, False)}
        if "--write" in args:
            r["write"] = {**part(198.0, 40.5, 202, True), "block": 1021, "restored": True}
            del r["write"]["ms_per_page"]
        yield 0, r
    elif cmd == "check":
        world.load(a[0])
        yield from _steps(world, "Scanning", 16384, 2.0, True)
        yield 0, {"ev": "result", "errors": [], "ecc_corrected": 0, "ecc_bad": 0, "lost_clusters": 0}
    elif cmd == "convert":
        c = copy.deepcopy(world.load(a[0]))
        if world.exists(a[1]):
            raise ToolFail("exists", "output exists")
        c.format = o["format"]
        yield from _steps(world, "Converting", 8192, .8, True)
        world.store(a[1], c)
        yield 0, {"ev": "result", "path": a[1]}
    elif cmd == "create":
        if world.exists(a[0]):
            raise ToolFail("exists", "output exists")
        mb = int(o["size"])
        yield from _steps(world, "Creating", mb, .5, True)
        world.store(a[0], VCard(total_kb=mb * 1000, fmt=o["format"]))
        yield 0, {"ev": "result", "path": a[0]}
    elif cmd == "format":
        confirm(a[0])
        yield from prebackup(a[0])
        yield from _steps(world, "Formatting", 64, 1.5, False)
        d = world.load(a[0])
        d.saves, d.fmcb, d.formatted = {}, False, True
        world.store(a[0], d)
        yield 0, {"ev": "result"}
    elif cmd in ("sd-info", "sd-ls", "sd-get", "sd-put", "sd-rm", "sd-mkdir"):
        yield from _sd(world, cmd, a, o["confirm-id"], overwrite)
    else:
        raise ToolFail("usage", "unknown command")


SD_CARD_ID = "5d0000000000d3e0"         # the simulated microSD's sd-info card_id
SD_BAD = set('/\\:*?"<>|')


def sd_name_ok(n):
    """A name a FAT file system can hold (as ps3mca-cli checks it)."""
    return (0 < len(n) <= 255 and n not in (".", "..") and not n.endswith((" ", "."))
            and not any(c in SD_BAD or ord(c) < 32 or ord(c) == 127 for c in n))


def _sd(world, cmd, a, confirm_id=None, overwrite=False):
    if not is_hw_name(a[0]):
        raise ToolFail("unsupported", "the demo has SD cards only in the adaptor")
    try:
        card = world.load(a[0])
    except ToolFail:
        card = None
    if card is not None and card.present:
        raise ToolFail("unsupported", "a memory card is in the adaptor, not an SD card adapter")
    tree = world.sd_tree()
    if tree is None:
        raise ToolFail("no_card", "no SD card answered (an MC2SIO or MX4SIO with a microSD in it)")

    def node(path):
        n = tree
        for part in [p for p in path.split("/") if p]:
            if part in (".", ".."):
                raise ToolFail("usage", "paths on the SD card are written in full, without . or ..")
            if not isinstance(n, dict):
                raise ToolFail("notfound", f"{part}: not found on the SD card")
            k = next((k for k in n if k.casefold() == part.casefold()), None)
            if k is None:
                raise ToolFail("notfound", f"{part}: not found on the SD card")
            n = n[k]
        return n

    def size(n):
        return len(n) if isinstance(n, bytes) else sum(size(x) for x in n.values())

    def parent(path):
        """The folder holding `path`, and the name in it (as given, or as already on the card)."""
        parts = [p for p in path.split("/") if p]
        if not parts:
            raise ToolFail("usage", "not for the top folder")
        d = node("/".join(parts[:-1]))
        if not isinstance(d, dict):
            raise ToolFail("notfound", f"{parts[-2]} is a file, not a folder")
        name = parts[-1]
        return d, next((k for k in d if k.casefold() == name.casefold()), None), name

    if cmd in ("sd-put", "sd-rm", "sd-mkdir"):
        if confirm_id != SD_CARD_ID:
            raise ToolFail("confirm", "the SD card in the adaptor is not the confirmed one")
        d, have, name = parent(a[1])
        if cmd == "sd-rm":
            if have is None:
                raise ToolFail("notfound", f"{name}: not found on the SD card")
            if isinstance(d[have], dict) and d[have]:
                raise ToolFail("notempty", f"{have} is a folder that is not empty")
            del d[have]
            world.sd_store(tree)
            yield .2 / world.speed, {"ev": "result", "path": a[1], "card_id": SD_CARD_ID}
            return
        if have is None and not sd_name_ok(name):
            raise ToolFail("unsupported", f"{name}: the file system cannot hold this name")
        if cmd == "sd-mkdir":
            if have is not None:
                raise ToolFail("exists", f"{have} already exists")
            d[name] = {}
            world.sd_store(tree)
            yield .2 / world.speed, {"ev": "result", "path": a[1], "card_id": SD_CARD_ID}
            return
        if have is not None and (isinstance(d[have], dict) or not overwrite):
            raise ToolFail("exists", f"{have} already exists" + (" and is a folder" if isinstance(d[have], dict) else ""))
        try:
            data = world.read_file(a[2])
        except OSError as e:
            raise ToolFail("notfound", f"{a[2]}: {e.strerror}") from None
        yield from _steps(world, "write", len(data), 0.5, True)
        d[have or name] = data
        world.sd_store(tree)
        yield 0, {"ev": "result", "path": a[1], "bytes": len(data), "card_id": SD_CARD_ID}
        return
    if cmd == "sd-info":
        yield .3 / world.speed, {"ev": "result", "kind": "hw", "bytes": 32 << 30, "fs": "FAT32", "label": "PS2SD",
                                 "free_bytes": (20 << 30) - size(tree), "product": "DEMO1", "sdhc": True,
                                 "card_id": SD_CARD_ID}
    elif cmd == "sd-ls":
        n = node(a[1])
        if not isinstance(n, dict):
            raise ToolFail("unsupported", f"{a[1]} is a file, not a folder")
        yield .2 / world.speed, {"ev": "result", "path": a[1], "entries": [
            {"name": k, "dir": True, "mtime": 1700000000} if isinstance(v, dict) else
            {"name": k, "dir": False, "size": len(v), "mtime": 1700000000} for k, v in n.items()]}
    else:
        n, out = node(a[1]), a[2]
        if os.path.lexists(out):
            raise ToolFail("exists", f"{out} already exists")
        total, files = size(n), [0]
        yield from _steps(world, "read", total, 0.5, True)

        def put(n, out):
            if isinstance(n, bytes):
                world.write_file(out, n)
                files[0] += 1
            else:
                os.mkdir(out)
                for k, v in n.items():
                    put(v, os.path.join(out, k))
        put(n, out)
        yield 0, {"ev": "result", "path": out, "files": files[0], "bytes": total}


# --- fixtures ----------------------------------------------------------------

_SPEC = [
    ("BASLUS-29001AURORA", "AURORA DRIFT", "Circuit Data", "orb", (40, 130, 255), (150, 235, 255), 1, 182),
    ("BASLUS-29002VK", "Vantablack Keep", "Slot 1", "tower", (90, 70, 160), (205, 160, 255), 0, 96),
    ("BASCUS-97901SKY", "Skyward Relay", "File A", "gem", (20, 190, 170), (190, 255, 220), 2, 415),
    ("BESLES-59003HX", "HEXFIELD", "Campaign", "torus", (255, 120, 40), (255, 220, 120), 3, 64),
    ("BISLPM-69004TSK", "月の庭園", "セーブデータ", "star", (255, 200, 60), (255, 245, 190), 2, 238),
    ("BASLUS-29005NGT", "Nightline GT", "Garage", "orb", (200, 30, 70), (255, 150, 160), 3, 730),
    ("BESCES-59906PB", "Paper Birds", "Autosave", "star", (230, 230, 245), (120, 160, 220), 2, 51),
    ("BASLUS-29007MER", "MERIDIAN TACTICS", "Save 03", "gem", (210, 60, 230), (255, 190, 250), 1, 144),
    ("BASLUS-29008OCT", "Octave Runner", "Profile", "torus", (60, 220, 120), (210, 255, 190), 1, 37),
    ("BADATA-SYSTEM", "Your System", "Configuration", "card", (70, 80, 100), (150, 170, 200), 2, 5),
    ("BOOT", "uLaunchELF", "", "tower", (40, 60, 110), (120, 190, 255), 0, 660),
]


def _blob(seed, kb):
    out = hashlib.sha256(seed.encode()).digest()
    return (out * (kb * 32 + 1))[: kb * 1024]


_icn_cache = {}


def demo_saves(names=None):
    saves = {}
    for i, (name, l1, l2, shape, c1, c2, style, kb) in enumerate(_SPEC):
        if names is not None and name not in names:
            continue
        key = (shape, c1, c2, style)
        if key not in _icn_cache:
            _icn_cache[key] = make_icn(*key)
        files = {"icon.sys": make_icon_sys(l1, l2, c1), "icon.icn": _icn_cache[key]}
        files[name[2:12].replace("-", "") if kb > 5 else "system.cnf"] = \
            _blob(name, max(1, kb - len(files["icon.icn"]) // 1024))
        saves[name] = VSave(files, 1699900000 - i * 1234567, 1690000000 - i * 1300000,
                            protected=(name == "BADATA-SYSTEM"))
    saves_ = dict(saves)
    return saves_


DEMO_OPL = (b"scrolling=1\r\ntheme=<OPL>\r\nlanguage_text=English (internal)\r\nbg_color=#28C5F9\r\n"
            b"text_color=#FFFFFF\r\nui_text_color=#5868B4\r\nsel_text_color=#00AEFF\r\nenable_notifications=0\r\n"
            b"enable_coverart=0\r\nwide_screen=0\r\nvmode=0\r\nxoff=0\r\nyoff=0\r\noverscan=0\r\ndisable_debug=1\r\n"
            b"ps2logo=0\r\nhdd_game_list_cache=0\r\nexit_path=\r\nautosort=1\r\nautorefresh=0\r\ndefault_device=3\r\n"
            b"enable_delete_rename=0\r\nhdd_spindown=20\r\ncheck_usb_frag=1\r\nusb_prefix=\r\neth_prefix=\r\n"
            b"remember_last=0\r\nautostart_last=9\r\nbdm_mode=2\r\nhdd_mode=0\r\neth_mode=0\r\napp_mode=1\r\n"
            b"enable_sfx=0\r\nenable_boot_snd=0\r\nsfx_volume=80\r\nboot_snd_volume=80\r\nswap_select_btn=1\r\n")
DEMO_NET = (b"ps2_ip_addr=192.168.0.10\r\nps2_netmask=255.255.255.0\r\nps2_gateway=192.168.0.1\r\n"
            b"ps2_dns=192.168.0.1\r\neth_linkmode=0\r\nps2_ip_use_dhcp=1\r\nsmb_share_use_nbns=0\r\n"
            b"smb_share_nb_addr=\r\nsmb_ip=192.168.0.2\r\nsmb_port=445\r\nsmb_share=PS2SMB\r\nsmb_user=guest\r\n"
            b"smb_pass=\r\n")
DEMO_ULE = (b"CNF_version = 3\r\nLK_auto_E1 = \r\nLK_Circle_E1 = MISC/FileBrowser\r\nLK_Cross_E1 = MISC/PS2Disc\r\n"
            b"LK_Square_E1 = MISC/PS2Browser\r\nLK_Triangle_E1 = MISC/Configure\r\nLK_Start_E1 = MISC/OSDSYS\r\n"
            b"LK_Select_E1 = MISC/Configure\r\nMisc = MISC/\r\nMisc_PS2Disc = PS2Disc\r\n"
            b"GUI_Col_1_ABGR = 00808080\r\nTV_mode = 0\r\nScreen_Offset_X = 0\r\nScreen_Offset_Y = 0\r\n"
            b"LK_auto_Timer = 10\r\nMenu_Pages = 1\r\nMenu_Title = \r\nJpgView_Timer = -1\r\nPathPad_Lock = 0\r\n")


DEMO_FMCB = (b"CNF_version = 1\nDebug_Screen = 0\nFastBoot = 1\nESR_Path_E1 = mc?:/BOOT/ESR.ELF\npad_delay = 0\n"
             b"LK_Auto_E1 = mc?:/BOOT/BOOT.ELF\nLK_Auto_E2 = OSDSYS\nLK_R1_E1 = mc?:/BOOT/OPNPS2LD.ELF\n"
             b"LK_Start_E1 = OSDSYS\nhacked_OSDSYS = 1\nOSDSYS_video_mode = AUTO\nOSDSYS_Skip_Disc = 0\n"
             b"OSDSYS_Skip_Logo = 1\nOSDSYS_Inner_Browser = 2\nOSDSYS_selected_color = 0x10,0x80,0xE0,0x80\n"
             b"OSDSYS_unselected_color = 0x33,0x33,0x33,0x80\nOSDSYS_scroll_menu = 1\nOSDSYS_menu_x = 320\n"
             b"OSDSYS_menu_y = 110\nOSDSYS_enter_x = 30\nOSDSYS_enter_y = -1\nOSDSYS_version_x = -1\n"
             b"OSDSYS_version_y = -1\nOSDSYS_cursor_max_velocity = 1000\nOSDSYS_cursor_acceleration = 100\n"
             b"OSDSYS_left_cursor = \x07o009\nOSDSYS_right_cursor = \x07o008\n"
             b"OSDSYS_menu_top_delimiter = \x07y-99Free McBoot %VER%\nOSDSYS_menu_bottom_delimiter = \x07c0\n"
             b"OSDSYS_num_displayed_items = 7\nOSDSYS_Skip_MC = 1\nOSDSYS_Skip_HDD = 1\n"
             b"name_OSDSYS_ITEM_1 = Open PS2 Loader\npath1_OSDSYS_ITEM_1 = mc?:/BOOT/OPNPS2LD.ELF\n"
             b"name_OSDSYS_ITEM_2 = uLaunchELF\npath1_OSDSYS_ITEM_2 = mc?:/BOOT/BOOT.ELF\n"
             b"name_OSDSYS_ITEM_100 = Restart System\npath1_OSDSYS_ITEM_100 = OSDSYS\n")


def demo_homebrew():
    """OPL and SYS-CONF folders with settings files, as on a FreeMcBoot card."""
    ic = make_icon_sys("OPL", "Settings", (40, 120, 220))
    return {"OPL": VSave({"icon.sys": ic, "conf_opl.cfg": DEMO_OPL, "conf_network.cfg": DEMO_NET}, 1700000000),
            "SYS-CONF": VSave({"icon.sys": make_icon_sys("FreeMcBoot", "Configuration", (90, 60, 200)),
                               "LAUNCHELF.CNF": DEMO_ULE, "FREEMCB.CNF": DEMO_FMCB}, 1700000000)}


def demo_world():
    w = World()
    w.hw = VCard("9f3ac27be1504d68", fmcb=True, saves={**demo_saves(), **demo_homebrew()})
    n = [s[0] for s in _SPEC]
    w.images["/home/demo/PS2 Backups/card-20261128-2114.ps2"] = \
        VCard(saves=demo_saves(n[:9]), fmt="ps2")
    w.images["/home/demo/PS2 Backups/speedruns-64MB.mc2"] = \
        VCard(saves=demo_saves([n[1], n[6], n[8]]), total_kb=64000, fmt="raw")
    w.images["/home/demo/vmc/blank.vmc"] = VCard(fmt="raw")
    return w


# --- on-disk world (fake_tool.py) ---------------------------------------------

class DiskWorld(World):
    """hw is STATE/hw.json; images are files starting with MAGIC."""

    def __init__(self, state):
        super().__init__()
        self.state = state

    def ports(self):
        """The adaptors plugged in, if the test names them (adaptors.json); the first one's card is hw.json."""
        try:
            with open(os.path.join(self.state, "adaptors.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def kinds(self):
        """kinds.json: {port: "sony" | "emulator"} (default sony)."""
        try:
            with open(os.path.join(self.state, "kinds.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def sd_tree(self):
        """sd.json: {name: text | {"__b64__": data} | {..}}, the microSD in an adapter in the adaptor."""
        def tree(n):
            return {k: (base64.b64decode(v["__b64__"]) if list(v) == ["__b64__"] else tree(v)) if isinstance(v, dict)
                    else v.encode() for k, v in n.items()}
        try:
            with open(os.path.join(self.state, "sd.json")) as f:
                return tree(json.load(f))
        except (OSError, ValueError):
            return None

    def sd_store(self, tree):
        """Back to sd.json: text as text, anything else in base64."""
        def plain(n):
            if isinstance(n, dict):
                return {k: plain(v) for k, v in n.items()}
            try:
                return n.decode("utf-8")
            except UnicodeDecodeError:
                return {"__b64__": base64.b64encode(n).decode()}
        p = os.path.join(self.state, "sd.json")
        with open(p + ".tmp", "w") as f:
            json.dump(plain(tree), f)
        os.replace(p + ".tmp", p)

    def hw_path(self, src="hw"):
        ports = self.ports()
        port = src[3:] if src.startswith("hw@") else None
        if port is None or (ports and port == ports[0]):
            return os.path.join(self.state, "hw.json")
        return os.path.join(self.state, f"hw@{port}.json")

    def load(self, src):
        try:
            if is_hw_name(src):
                with open(self.hw_path(src)) as f:
                    return VCard.from_json(json.load(f))
            with open(src, "rb") as f:
                if f.read(len(MAGIC)) != MAGIC:
                    raise ToolFail("badfs", "not a memory card image")
                return VCard.from_json(json.loads(f.read()))
        except FileNotFoundError:
            raise ToolFail("no_card" if is_hw_name(src) else "notfound",
                           "no memory card" if is_hw_name(src) else "no such file") from None

    def store(self, src, card):
        path = self.hw_path(src) if is_hw_name(src) else src
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write((b"" if is_hw_name(src) else MAGIC) + json.dumps(card.to_json()).encode())
        os.replace(tmp, path)

    def exists(self, path):
        return os.path.lexists(path)
