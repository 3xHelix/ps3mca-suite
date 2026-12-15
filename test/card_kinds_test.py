#!/usr/bin/env python3
"""Sony, third-party and emulator cards, on the simulated adaptor. Never touches hardware."""
import json, hashlib, os, struct, subprocess, sys, tempfile, itertools
HERE = os.path.dirname(os.path.abspath(__file__)); D = tempfile.mkdtemp(prefix="kinds."); n_ = itertools.count(); fails, count = [], 0
def ok(n, c, info=""):
    global count
    count += 1
    if not c: fails.append(n); print("  FAIL:", n, str(info)[:400], flush=True)
usb = [x for x in subprocess.check_output(["pkg-config", "--cflags", "libusb-1.0"], text=True).split()]
san = "-g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -std=gnu11 -pthread -Wall -Wextra".split()
src = [f"{HERE}/../src/{x}.c" for x in "tool ps3mca_backend ecc superblock ps2fs_core sha256 ps1fs file_backend".split()]
subprocess.check_call(["gcc", *san, *usb, '-DHW_SRC="fakehw"', *src, HERE + "/fake_usb.c", "-o", D + "/fake"])
assert "libusb" not in subprocess.check_output(["ldd", D + "/fake"], text=True)
open(D + "/keys", "w").close()
def T(*a, **env):
    a = [str(x) for x in a]; assert "hw" not in a
    e = {"HOME": D, "PATH": os.environ["PATH"], "ASAN_OPTIONS": "detect_leaks=0", **{k: str(v) for k, v in env.items()}}
    if a[0] != "create" and "fakehw" in a: a += ["--keys", D + "/keys"]
    p = subprocess.run([D + "/fake", *a], capture_output=True, env=e, timeout=200, stdin=subprocess.DEVNULL)
    ev = [json.loads(x) for x in p.stdout.decode().splitlines()]; r = ev[-1] if ev else {"ev": "none"}
    if "Sanitizer" in p.stderr.decode() or "runtime error" in p.stderr.decode() or p.returncode not in (0, 1): ok("sane " + " ".join(a), False, p.stderr[-600:])
    return r
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def tmp(): return f"{D}/t{next(n_)}"
def num(p): return int(open(p).read()) if os.path.exists(p) else None
def psu():
    d = lambda m, l, n: struct.pack("<HHI8sII8sI28x32s416x", m, 0, l, b"\0" * 8, 0, 0, b"\0" * 8, 0, n)
    return d(0x8427, 3, b"SAVE") + d(0x8427, 0, b".") + d(0x8427, 0, b"..") + d(0x8497, 1500, b"file") + bytes(range(250)) * 6 + b"\xff" * 548
P = tmp(); open(P, "wb").write(psu()); IMG = tmp(); T("create", IMG, "--size", 8, "--format", "ps2"); ok("fixture", T("import", IMG, P)["ev"] == "result", T("import", IMG, P))
def hw(*a, img=None, **f):
    img = img or IMG; st, so, pi = tmp(), tmp(), tmp(); h = sha(img)
    r = T(*a, FAKE_CARD=img, FAKE_STATS=st, FAKE_SLOTOUT=so, FAKE_PINGS=pi, **{"FAKE_" + k.upper(): v for k, v in f.items()})
    r["ops"], r["slot"], r["pings"], r["same"] = int(open(st).read().split()[0]) if os.path.exists(st) else 0, num(so), num(pi) or 0, sha(img) == h
    r["illegal"] = int(open(st).read().split()[2]) if os.path.exists(st) else 0     # e.g. a page programmed twice without an erase
    r["reads"] = int(open(st).read().split()[1]) if os.path.exists(st) else 0
    return r
for kind, start, maker, login, ping, ro in (("sony", 0, "sony", "developer", 0, False), ("sony", 1, "sony", "developer 0", 0, False), ("sony", 3, "sony", "developer 0", 0, False),
        ("third", 0, "third-party", "retail 1", 1, False), ("third", 1, "third-party", "retail 1", 1, False), ("mmce", 0, "mmce", "retail 1", 1, False)):
    N = f"{kind} from slot {start}"; i = hw("info", "fakehw", kind=kind, slot=start)
    ok(N + " identified", (i.get("maker"), i.get("login"), i.get("readonly")) == (maker, login, ro), i); ok(N + " has an id", i.get("card_id")); ok(N + " pings", i["pings"] == ping, i["pings"])
    ok(N + " slot left at 0", i["slot"] in (None, 0), i["slot"]); ok(N + " mmce", i.get("mmce") == ("8b2700" if kind == "mmce" else ""))
    ok(N + " ls", len(hw("ls", "fakehw", kind=kind, slot=start).get("entries", [])) == 2); o = tmp(); ok(N + " export", hw("export", "fakehw", "SAVE", o, kind=kind, slot=start)["ev"] == "result")
    b = tmp(); ok(N + " backup", hw("backup", "fakehw", b, kind=kind, slot=start)["ev"] == "result" and sha(b) == sha(IMG)); cid = i["card_id"]
    for cmd in (("import", "fakehw", P, "--as", "NEW"), ("rm", "fakehw", "SAVE"), ("copy", IMG, "SAVE", "fakehw", "--as", "B"), ("restore", IMG, "fakehw", "--pre-backup", tmp()), ("format", "fakehw", "--pre-backup", tmp()), ("format", "fakehw", "--rebuild", "--pre-backup", tmp())):
        c = tmp(); open(c, "wb").write(open(IMG, "rb").read()); r = hw(*cmd, "--confirm-id", cid, img=c, kind=kind, slot=start)
        if ro: ok(f"{N} {cmd[0]} refused, zero writes", r.get("code") == "readonly" and r["ops"] == 0 and r["same"] and r["slot"] in (None, 0), r)
        elif kind == 'mmce': pass       # below
        elif cmd[2:3] != ("--rebuild",): ok(f"{N} {cmd[0]} still works", r["ev"] == "result", r)
r = hw("ls", "fakehw", kind="third", state="noauth"); ok("no login: refused", r.get("code") == "auth", r)
# 32 pages per erase block
big = tmp(); T("create", big, "--size", 32, "--format", "ps2"); T("import", big, P); raw = tmp(); T("convert", big, raw, "--format", "raw")
d = bytearray(open(raw, "rb").read()); struct.pack_into("<H", d, 44, 32); bl = len(d) // 16384; struct.pack_into("<II", d, 64, bl - 1, bl - 2); ap = struct.unpack_from("<I", d, 56)[0]; struct.pack_into("<I", d, 56, ap - 32); open(raw, "wb").write(d)
def to528(raw_bytes):
    """528-byte pages with ECC computed here, independently of the C code."""
    out = []
    for p in range(0, len(raw_bytes), 512):
        pg = bytes(raw_bytes[p:p + 512]); out.append(pg)
        if pg == b"\xff" * 512: out.append(b"\xff" * 16); continue
        sp = b""
        for k in range(4):
            cp, l0, l1 = 0x77, 0x7f, 0x7f
            for i, b in enumerate(pg[k * 128:k * 128 + 128]):
                c = CT[b]; cp ^= c
                if PAR[b]: l0 ^= ~i & 0x7f; l1 ^= i
            sp += bytes([cp & 0x77, l0 & 0x7f, l1])
        out.append(sp + b"\0" * 4)
    return b"".join(out)
PAR = [bin(b).count("1") & 1 for b in range(256)]; CT = [sum((bin(b & m).count("1") & 1) << k for k, m in ((0, 0x55), (1, 0x33), (2, 0x0f), (4, 0xaa), (5, 0xcc), (6, 0xf0))) for b in range(256)]
e32 = tmp(); open(e32, "wb").write(to528(d)); small = tmp(); open(small, "wb").write(b"")
for name, f in (("raw", raw), ("ecc", e32)):
    h = sha(f); i = T("info", f); ok(f"32 {name} info", i.get("readonly") is False and i.get("pages_per_block") == 32 and i.get("free_kb"), i)
    ok(f"32 {name} ls", len(T("ls", f).get("entries", [])) == 2); c = T("check", f); ok(f"32 {name} check", c.get("error_count") == 0 and c.get("files") == 1, c); ok(f"32 {name} export", T("export", f, "SAVE", tmp())["ev"] == "result")
    ok(f"32 {name} backup", T("backup", f, tmp(), "--format", "raw")["ev"] == "result"); ok(f"32 {name} verify", T("verify", f, raw).get("equal") is True)
    for cmd in (("import", "@", P, "--as", "N"), ("rm", "@", "SAVE"), ("format", "@"), ("format", "@", "--rebuild"), ("restore", f, "@"), ("copy", IMG, "SAVE", "@", "--as", "Z")):
        c = tmp(); open(c, "wb").write(open(f, "rb").read()); r = T(*[c if x == "@" else x for x in cmd]); i2 = T("info", c); k2 = T("check", c)
        if "--rebuild" in cmd: ok(f"32 {name} rebuild of an undamaged image refused", r.get("code") == "unsupported" and sha(f) == h, r); continue
        ok(f"32 {name} {cmd[0]} works", r["ev"] == "result" and i2.get("pages_per_block") == 32 and i2.get("readonly") is False and k2.get("error_count") == 0 and sha(f) == h, (r, i2, k2))
# a finished journal copy must be seen when reading
j = bytearray(d); t = j.index(bytes(range(250))) // 16384; assert j[t * 16384:(t + 1) * 16384] != b"\xff" * 16384
j[(bl - 1) * 16384:bl * 16384] = j[t * 16384:(t + 1) * 16384]; m = struct.pack("<I", t | 1 << 31) + bytes(508); j[(bl - 2) * 16384:(bl - 2) * 16384 + 1024] = m + m; good = tmp(); T("export", raw, "SAVE", good); j[t * 16384:(t + 1) * 16384] = b"\x5a" * 16384
jf = tmp(); open(jf, "wb").write(j); o = tmp(); h = sha(jf); r = T("export", jf, "SAVE", o); ok("32 journal is applied in memory", r["ev"] == "result" and sha(o) == sha(good) and sha(jf) == h, r); ok("32 journal pending", T("info", jf).get("journal") == "pending")
i = hw("info", "fakehw", img=e32, kind="third", ppb=32); ok("32 hardware info", i.get("readonly") is False and i.get("maker") == "third-party" and i.get("pages_per_block") == 32, i); ok("32 hardware ls", len(hw("ls", "fakehw", img=e32, kind="third", ppb=32).get("entries", [])) == 2)
def files(img):
    r = T("ls", img); return None if r.get("entries") is None else frozenset(e["path"] for e in r["entries"] if not e["dir"])
BEFORE = files(e32)
for kind in ("third", "sony"):
    i = hw("info", "fakehw", img=e32, kind=kind, ppb=32); ok(f"32 {kind} writable", i.get("readonly") is False, i)
    for cmd in (("rm", "fakehw", "SAVE"), ("import", "fakehw", P, "--as", "N"), ("copy", IMG, "SAVE", "fakehw", "--as", "C"), ("format", "fakehw", "--pre-backup", tmp()), ("restore", e32, "fakehw", "--pre-backup", tmp())):
        c = tmp(); open(c, "wb").write(open(e32, "rb").read()); r = hw(*cmd, "--confirm-id", i["card_id"], img=c, kind=kind, ppb=32); k2 = T("check", c)
        ok(f"32 {kind} {cmd[0]}: works, no page programmed twice", r["ev"] == "result" and r["illegal"] == 0 and k2.get("error_count") == 0 and T("info", c).get("journal") == "clean", (r, k2))
    r = hw("format", "fakehw", "--rebuild", "--pre-backup", tmp(), "--confirm-id", i["card_id"], img=e32, kind=kind, ppb=32); ok(f"32 {kind} rebuild refused, zero writes", r.get("code") == "unsupported" and r["ops"] == 0 and r["same"], r)
    r = hw("speed", "fakehw", "--write", "--confirm-id", i["card_id"], img=e32, kind=kind, ppb=32); ok(f"32 {kind} write speed test refused, zero writes", r.get("code") == "unsupported" and r["ops"] == 0 and r["same"], r)
# the other half of an erase block is kept: fill a card, then change a little
full = tmp(); open(full, "wb").write(open(e32, "rb").read()); cid = hw("info", "fakehw", img=full, kind="third", ppb=32)["card_id"]
for k in range(6): hw("import", "fakehw", P, "--as", f"F{k}", "--confirm-id", cid, img=full, kind="third", ppb=32)
keep = {}
for k in range(6): o = tmp(); T("export", full, f"F{k}", o); keep[k] = open(o, "rb").read()
r = hw("rm", "fakehw", "F2", "--confirm-id", cid, img=full, kind="third", ppb=32); ok("32 rm among others", r["ev"] == "result" and r["illegal"] == 0, r)
for k in (0, 1, 3, 4, 5):
    o = tmp(); T("export", full, f"F{k}", o); ok(f"32 neighbour F{k} intact", os.path.exists(o) and open(o, "rb").read() == keep[k], k)
ok("32 card checks clean", T("check", full).get("error_count") == 0)
# power lost at every flash operation: afterwards the card is as before or as after, never in between
for n, cmd in (("rm", ("rm", "fakehw", "SAVE")), ("import", ("import", "fakehw", P, "--as", "NEW"))):
    c = tmp(); open(c, "wb").write(open(e32, "rb").read()); r = hw(*cmd, "--confirm-id", cid, img=c, kind="third", ppb=32); AFTER = files(c); total = r["ops"]
    ok(f"32 {n} fixture", r["ev"] == "result" and AFTER != BEFORE, (r, AFTER))
    for k in sorted(set(range(1, total + 1)) if n == "rm" else set(list(range(1, 40)) + list(range(40, total, 9)) + list(range(total - 40, total + 1)))):
        c = tmp(); open(c, "wb").write(open(e32, "rb").read()); r = hw(*cmd, "--confirm-id", cid, img=c, kind="third", ppb=32, cut=k); got = files(c); k2 = T("check", c)
        tmpdir = got is not None and {p for p in got if not p.startswith("~ps3mca-tmp")} == BEFORE    # an unfinished import's folder
        ok(f"32 {n} cut {k}/{total}: old or new, clean", r.get("code") in ("removed", "io") and (got in (BEFORE, AFTER) or tmpdir) and k2.get("error_count") == 0, (r, got, k2))
        x = hw("ls", "fakehw", img=c, kind="third", ppb=32); y = hw("rm", "fakehw", "SAVE", "--confirm-id", cid, img=c, kind="third", ppb=32) if "SAVE/file" in (got or ()) else {"ev": "result", "illegal": 0}
        ok(f"32 {n} cut {k}: writable again", y["ev"] == "result" and y["illegal"] == 0 and T("check", c).get("error_count") == 0, y); os.unlink(c)
# a 16-page layout on a card that erases 32 pages: read only
r = hw("info", "fakehw", img=IMG, kind="third", ppb=32); ok("16 on 32: read-only", r.get("readonly") is True, r)
for cmd in (("rm", "fakehw", "SAVE"), ("import", "fakehw", P, "--as", "N")):
    q = tmp(); open(q, "wb").write(open(IMG, "rb").read()); x = hw(*cmd, "--confirm-id", r["card_id"], img=q, kind="third", ppb=32); ok(f"16 on 32: {cmd[0]} refused, zero writes", x.get("code") == "readonly" and x["ops"] == 0 and x["same"], x)
for ppb in (8, 64, 1): r = hw("info", "fakehw", ppb=ppb); ok(f"{ppb} pages per block refused", r["ev"] == "error", r)
# --- events from before ---
for kind in ("sony", "mmce", "third"):
    for k in (1, 2, 5): r = hw("ls", "fakehw", kind=kind, stale=k); ok(f"{kind}: {k} stale events are not a removal", len(r.get("entries", [])) == 2, r)
def fsck_replayed(img):
    """fsck of what a console would see: a finished journal copy is applied first."""
    c = tmp(); d = bytearray(open(img, "rb").read()); B = 8448; m1, m2 = (struct.unpack_from("<I", d, 1022 * B + k * 528)[0] for k in (0, 1))
    if m1 == m2 and m1 != 0xffffffff and (m1 & 0x7fffffff) < 1022: t = m1 & 0x7fffffff; d[t * B:(t + 1) * B] = d[1023 * B:1024 * B]
    open(c, "wb").write(d); f, e = fsck(c); os.unlink(c); return f, [x for x in e if x != "lost"]      # space still marked used is allowed
# --- writing to an emulator ---
IMG2 = tmp(); T("create", IMG2, "--size", 8, "--format", "ps2")
for k in range(5): T("import", IMG2, P, "--as", f"SAVE{k}")
def fsck(img):
    d = open(img, "rb").read(); raw = tmp(); open(raw, "wb").write(b"".join(d[i:i + 512] for i in range(0, len(d), 528)))
    p = subprocess.run([sys.executable, "-I", HERE + "/fsck.py", raw, raw + ".json"], capture_output=True, text=True)
    return json.load(open(raw + ".json")) if os.path.exists(raw + ".json") else {}, [l for l in p.stdout.splitlines() if l.startswith("ERR")] + ([] if "lost 0" in p.stdout else ["lost"])
def fresh(src=IMG2): c = tmp(); open(c, "wb").write(open(src, "rb").read()); return c
other = tmp(); T("create", other, "--size", 8, "--format", "ps2"); T("import", other, P, "--as", "ELSE"); FULL = fsck(IMG2)[0]; ok("fixture sane", len(FULL) == 5 and not fsck(IMG2)[1], fsck(IMG2))
c = fresh(); ok("sony unaffected: no pre-backup needed", hw("rm", "fakehw", "SAVE1", "--confirm-id", hw("info", "fakehw", img=c)["card_id"], img=c)["ev"] == "result")
# a PRO2 behind the Sony adaptor (mmce) and one plugged in as the adaptor itself (bridge: pages by AA 52/57)
for E, EK in (("mmce", {"kind": "mmce"}), ("bridge", {"kind": "third", "state": "pro2"})):
    i1, i2 = hw("info", "fakehw", img=IMG, **EK), hw("info", "fakehw", img=IMG2, **EK); ID = i2["card_id"]
    ok(E + ": every virtual card has its own id", i1["card_id"] != ID and len(ID) == 16 and i2["volatile"] and not i2["readonly"], (i1, i2)); ok(E + ": id is stable", hw("info", "fakehw", img=IMG2, **EK)["card_id"] == ID)
    ok(E + ": device matters too", hw("info", "fakehw", img=IMG2, **EK, id=1)["card_id"] != ID); ok("sony id does not depend on contents", hw("info", "fakehw", img=IMG)["card_id"] == hw("info", "fakehw", img=IMG2)["card_id"])
    ops_ = {"import": ("import", "fakehw", P, "--as", "NEW"), "overwrite": ("import", "fakehw", P, "--as", "SAVE2", "--overwrite"), "copy": ("copy", IMG, "SAVE", "fakehw", "--as", "B"), "rm": ("rm", "fakehw", "SAVE1"),
            "restore": ("restore", other, "fakehw"), "format": ("format", "fakehw")}
    for n, a in ops_.items():
        def ref(what, code, *x, img=None, **f):
            q = fresh(img or IMG2); h = sha(q); r = hw(*x, img=q, **EK, **f); ok(f"{E} {n} {what}", r.get("code") == code and r["ops"] == 0 and sha(q) == h, r); return r
        pb = lambda: ("--pre-backup", tmp())
        ref("without backup", "usage", *a, "--confirm-id", ID); ref("without id", "confirm", *a, *pb()); ref("wrong id", "confirm", *a, *pb(), "--confirm-id", "0" * 16)
        ref("another virtual card", "confirm", *a, *pb(), "--confirm-id", ID, img=IMG); ref("another device", "confirm", *a, *pb(), "--confirm-id", ID, id=1); ref("the device's own id", "confirm", *a, *pb(), "--confirm-id", hw("info", "fakehw", img=IMG2)["card_id"])
        for k in (1, 120, 5000, 16000):     # the bridge's first read is the wake-up: pulled then, it has no card ready
            ref(f"pulled at read {k}", "not_ready" if E == "bridge" and k == 1 else "removed", *a, *pb(), "--confirm-id", ID, pull_read=k)
        q, p = fresh(), tmp(); r = hw(*a, "--pre-backup", p, "--confirm-id", ID, img=q, **EK); files, errs = fsck(q); ok(f"{E} {n} works", r["ev"] == "result" and sha(p) == sha(IMG2) and not errs, (r, errs)); total = r["ops"]
        ok(f"{E} {n} returns the new id", r.get("card_id") == hw("info", "fakehw", img=q, **EK)["card_id"] and r.get("card_id") != ID or n == "overwrite" and r.get("card_id"), r)
        for k in sorted(set([1, 2, 3, total - 1, total] + list(range(1, total, max(1, total // 14))))):
            q, p = fresh(), tmp(); r = hw(*a, "--pre-backup", p, "--confirm-id", ID, img=q, **EK, cut=k); ok(f"{E} {n} cut {k}: reported, backup kept", r.get("code") in ("removed", "io") and sha(p) == sha(IMG2), r)
            x = T("backup", q, tmp()); y = T("check", q); z = T("ls", q); f2 = {e["path"] for e in z.get("entries", []) if not e["dir"]}
            if n in ("import", "copy"): ok(f"{E} {n} cut {k}: nothing lost", {f"SAVE{m}/file" for m in range(5)} <= {e.lstrip("/") for e in f2}, z)
            os.unlink(q); os.unlink(p)
    if E == "bridge":   # its erase is blank pages written one by one: a stop between any two must leave the journal readable
        a = ("rm", "fakehw", "SAVE1"); total = hw(*a, "--pre-backup", tmp(), "--confirm-id", ID, img=fresh(), **EK)["ops"]
        for k in range(1, total + 1):
            q = fresh(); r = hw(*a, "--pre-backup", tmp(), "--confirm-id", ID, img=q, **EK, cut=k, notear=1); c = T("check", q)
            ok(f"bridge rm cut {k}/{total}, page not written: journal fine", r.get("code") in ("removed", "io") and c.get("journal") in ("clean", "pending") and not c.get("errors"), (r, c))
            y = hw("rm", "fakehw", "SAVE3", "--pre-backup", tmp(), "--confirm-id", hw("info", "fakehw", img=q, **EK)["card_id"], img=q, **EK)
            ok(f"bridge rm cut {k}: writable again", y["ev"] == "result" and T("check", q).get("error_count") == 0, y); os.unlink(q)
# --- format without a backup ---
for kind in ("sony", "mmce"):
    cid = hw("info", "fakehw", img=IMG2, kind=kind)["card_id"]; NB = ("format", "fakehw", "--no-pre-backup")
    for what, code, x in (("no id", "confirm", NB), ("wrong id", "confirm", (*NB, "--confirm-id", "0" * 16)), ("both", "usage", (*NB, "--pre-backup", tmp(), "--confirm-id", cid)), ("neither", "usage", ("format", "fakehw", "--confirm-id", cid)),
                           ("rm", "usage", ("rm", "fakehw", "SAVE1", "--no-pre-backup", "--confirm-id", cid)), ("restore", "usage", ("restore", other, "fakehw", "--no-pre-backup", "--confirm-id", cid)), ("import", "usage", ("import", "fakehw", P, "--no-pre-backup", "--confirm-id", cid))):
        q = fresh(); h = sha(q); r = hw(*x, img=q, kind=kind); ok(f"{kind} no-backup {what}", r.get("code") == code and r["ops"] == 0 and sha(q) == h, r)
    q = fresh(); st = tmp(); r = hw(*NB, "--confirm-id", cid, img=q, kind=kind); files, errs = fsck(q); ok(f"{kind} no-backup format", r["ev"] == "result" and files == {} and not errs and r["pre_backup"] is None, (r, errs)); tot = r["ops"]
    ok(f"{kind} no-backup result checks clean", T("check", q).get("error_count") == 0); ok(f"{kind} usable afterwards", T("import", q, P)["ev"] == "result" and not fsck(q)[1])
    w = fresh(); hw("format", "fakehw", "--pre-backup", tmp(), "--confirm-id", cid, img=w, kind=kind); ok(f"{kind} same result as with a backup", T("check", w).get("error_count") == 0 and fsck(w) == ({}, []))
    for k in range(1, tot + 1):
        q = fresh(); r = hw(*NB, "--confirm-id", cid, img=q, kind=kind, cut=k); f3, e3 = fsck_replayed(q); ok(f"{kind} no-backup cut {k}", r.get("code") in ("removed", "io") and not e3 and (f3 == {} or f3 == FULL), (r, e3)); os.unlink(q)
    # a write that lost power earlier, for any block, must be finished first
    for k in range(5, 60, 6):
        q = fresh(); hw("rm", "fakehw", "SAVE1", *(("--pre-backup", tmp()) if kind == "mmce" else ()), "--confirm-id", cid, img=q, kind=kind, cut=k); i = hw("info", "fakehw", img=q, kind=kind)
        r = hw(*NB, "--confirm-id", i["card_id"], img=q, kind=kind); ok(f"{kind} no-backup after a cut at {k}", r["ev"] == "result" and fsck(q) == ({}, []), (r, fsck(q)[1]))
    for off, v in ((52, 60), (56, 9000), (64, 1021), (80, 9), (0xd0, 77), (60, 5000)):
        raw2 = tmp(); T("convert", IMG2, raw2, "--format", "raw"); dd = bytearray(open(raw2, "rb").read()); struct.pack_into("<I", dd, off, v); open(raw2, "wb").write(dd); q = tmp(); open(q, "wb").write(to528(dd)); h = sha(q)
        i = hw("info", "fakehw", img=q, kind=kind); r = hw(*NB, "--confirm-id", i.get("card_id") or "0" * 16, img=q, kind=kind); ok(f"{kind} no-backup odd superblock {off:#x}", r["ev"] == "result" and off in (56, 64) or r["ev"] == "error" and r["ops"] == 0 and sha(q) == h or fsck(q)[0] == {}, r)
# --- fast import (no journal for blocks that are free on the card) ---
big = tmp(); D_ = [(f"f{k}", os.urandom(90000 + k * 777)) for k in range(5)]
dent = lambda m, l, n: struct.pack("<HHI8sII8sI28x32s416x", m, 0, l, b"\0" * 8, 0, 0, b"\0" * 8, 0, n)
open(big, "wb").write(dent(0x8427, len(D_) + 2, b"BIG") + dent(0x8427, 0, b".") + dent(0x8427, 0, b"..") + b"".join(dent(0x8497, len(x), n.encode()) + x + bytes(-len(x) % 1024) for n, x in D_))
cid = hw("info", "fakehw", img=IMG2)["card_id"]; a_, b_ = fresh(), fresh(); r1 = hw("import", "fakehw", big, "--confirm-id", cid, img=a_); r2 = hw("import", "fakehw", big, "--fast", "--confirm-id", cid, img=b_)
ok("fast: same files as the journalled way", r1["ev"] == r2["ev"] == "result" and fsck(a_)[0] == fsck(b_)[0] and not fsck(b_)[1], (r1, r2)); ok("fast: far fewer flash operations", r2["ops"] < r1["ops"] * .62, (r1["ops"], r2["ops"])); print("  ops journalled", r1["ops"], "fast", r2["ops"])
# --- what an import reads: the table only as far as needed, blocks to be filled not at all, the save not again ---
qq = tmp(); open(qq, "wb").write(open(full, "rb").read()); cid2 = hw("info", "fakehw", img=qq, kind="third", ppb=32)["card_id"]
rr1 = hw("import", "fakehw", big, "--fast", "--confirm-id", cid2, img=qq, kind="third", ppb=32); ww = sum(len(x) for _, x in D_) // 512
ok("reads: import works", rr1["ev"] == "result" and rr1["illegal"] == 0 and T("check", qq).get("error_count") == 0, rr1)
ok("reads: about one read per page written", rr1["reads"] < ww * 1.25 + 700, (rr1["reads"], ww)); print("  import of", ww, "pages read", rr1["reads"])
qq = tmp(); open(qq, "wb").write(open(full, "rb").read())
rr2 = hw("import", "fakehw", big, "--fast", "--verify-card", "--confirm-id", cid2, img=qq, kind="third", ppb=32)
ok("reads: --verify-card reads the save again", rr2["ev"] == "result" and rr2["reads"] > rr1["reads"] + ww * .8, (rr1["reads"], rr2["reads"]))
for x in (("rm", "fakehw", "SAVE1", "--fast"), ("format", "fakehw", "--fast"), ("copy", IMG, "SAVE", "fakehw", "--fast")): ok("fast only for import", hw(*x, "--confirm-id", cid, img=fresh()).get("code") == "usage")
for k in sorted(set(list(range(1, 40)) + list(range(40, r2["ops"], 23)) + list(range(r2["ops"] - 30, r2["ops"] + 1)))):
    q = fresh(); r = hw("import", "fakehw", big, "--fast", "--confirm-id", cid, img=q, cut=k); f3, e3 = fsck_replayed(q)
    ok(f"fast cut {k}: reported, old saves intact", r["ev"] == "error" and {p: h for p, h in f3.items() if "SAVE" in p} == FULL and not e3, (r, e3, sorted(f3)))
    y = hw("format", "fakehw", "--no-pre-backup", "--confirm-id", cid, img=q); ok(f"fast cut {k}: formats again", y["ev"] == "result" and fsck_replayed(q) == ({}, []), y); os.unlink(q)
# fragmented and nearly full: shared blocks must still go through the journal
fr = fresh(); [T("import", fr, big, "--as", f"B{k}") for k in range(8)]; [T("rm", fr, f"B{k}") for k in (1, 3, 5)]; T("rm", fr, "SAVE2"); keep = fsck(fr)[0]
for k in [None] + list(range(3, 400, 17)):
    q = fresh(fr); r = hw("import", "fakehw", big, "--fast", "--as", "NEW", "--confirm-id", cid, img=q, **({} if k is None else {"cut": k})); f3, e3 = fsck_replayed(q); ok(f"fast fragmented cut {k}", all(f3.get(p) == h for p, h in keep.items()) and not e3 and (k is None) <= (r["ev"] == "result"), (r, e3)); os.unlink(q)
# --- signing ---
kelf = tmp(); H = bytearray(os.urandom(5000)); H[20:22] = struct.pack("<H", 128); H[26:28] = struct.pack("<H", 0); open(kelf, "wb").write(H); want = bytes(H[40 + j] ^ 0x33 ^ (0xC5 + 7 - j % 8) for j in range(32))
for kind, sl in (("sony", 0), ("sony", 1), ("mmce", 0)):
    q = fresh(); cid = hw("info", "fakehw", img=q, kind=kind)["card_id"]; o = tmp(); r = hw("sign", "fakehw", kelf, o, "--confirm-id", cid, img=q, kind=kind, slot=sl); ok(f"sign {kind} {sl}", r["ev"] == "result" and r["ops"] == 0 and r["same"] and r["slot"] == 0, r)
    g = open(o, "rb").read() if os.path.exists(o) else b""; ok(f"sign {kind} {sl}: only 32 bytes differ", g[:40] == H[:40] and g[72:] == H[72:] and g[40:72] == want, g[40:72].hex() + " " + want.hex())
    for what, code, args, env in (("no id", "confirm", ("sign", "fakehw", kelf), {}), ("wrong id", "confirm", ("sign", "fakehw", kelf), {"cid": "0" * 16}), ("bad signature", "mismatch", ("sign", "fakehw", kelf), {"cid": cid, "badsign": 1}), ("not a program", "unsupported", ("sign", "fakehw", P), {"cid": cid}), ("missing", "notfound", ("sign", "fakehw", D + "/nope"), {"cid": cid}), ("image", "unsupported", ("sign", q, kelf), {"cid": cid})):
        o = tmp(); e = dict(env); cc = e.pop("cid", None); r = hw(*args, o, *(("--confirm-id", cc) if cc else ()), img=q, kind=kind, slot=sl, **e); ok(f"sign {kind} {what}", r.get("code") == code and not os.path.exists(o) and r["ops"] == 0 and r["slot"] in (None, 0), r)
r = hw("sign", "fakehw", kelf, tmp(), "--confirm-id", hw("info", "fakehw", img=IMG2, kind="third")["card_id"], img=IMG2, kind="third", slot=1); ok("third-party does not sign", r.get("code") == "readonly" and r["ops"] == 0, r)
ok("two cards sign differently", (lambda a, b: a != b)(*[(lambda o: (hw("sign", "fakehw", kelf, o, "--confirm-id", hw("info", "fakehw", img=IMG2, id=x)["card_id"], img=IMG2, id=x), open(o, "rb").read())[1])(tmp()) for x in (0, 1)]) if True else 0)
print(f"RESULT: {'FAILURES' if fails else 'all passed'} ({count} checks, {len(fails)} failed)"); subprocess.run(["rm", "-rf", D]); sys.exit(bool(fails))
