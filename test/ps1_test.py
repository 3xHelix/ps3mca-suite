#!/usr/bin/env python3
"""PS1 tests for ps3mca-cli: image files and a simulated card. Never touches hardware.
The parser here is written separately from src/ps1fs.c, from the published format."""
import concurrent.futures as cf, hashlib, itertools, json, os, random, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); D = tempfile.mkdtemp(prefix="ps1test.")
os.mkdir(D + "/home"); n_ = itertools.count(); fails, count = [], 0
def ok(n, c, info=""):
    global count
    count += 1
    if not c: fails.append(n); print("  FAIL:", n, str(info)[:500], flush=True)
    return c
def build():
    usb = subprocess.check_output(["pkg-config", "--cflags", "--libs", "libusb-1.0"], text=True).split()
    cfl = [x for x in usb if not x.startswith("-l")]
    san = "-g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -std=gnu11 -pthread -Wall -Wextra".split()
    s = lambda *n: [f"{HERE}/../src/{x}.c" for x in n]
    c = s("tool", "ps3mca_backend", "ecc", "superblock", "ps2fs_core", "sha256", "ps1fs")
    subprocess.check_call(["gcc", *san, "-Dfwrite=cut_fwrite", "-c", *s("file_backend"), "-o", D + "/fb.o"])
    subprocess.check_call(["gcc", *san, *cfl, '-DHW_SRC="fakehw"', "-DPS1_BUSY_US=20", *c, f"{HERE}/fake_usb.c", D + "/fb.o", "-o", D + "/fake"])
    assert "libusb" not in subprocess.check_output(["ldd", D + "/fake"], text=True)
class R: pass
def T(*a, env=None, timeout=60):
    a = [str(x) for x in a]; assert "hw" not in a
    e = {"HOME": D + "/home", "PATH": os.environ["PATH"], "ASAN_OPTIONS": "detect_leaks=0", **(env or {})}
    p = subprocess.run([D + "/fake", *a], capture_output=True, env=e, timeout=timeout, stdin=subprocess.DEVNULL)
    r = R(); r.rc = p.returncode; r.err = p.stderr.decode(errors="replace"); ev = [json.loads(x) for x in p.stdout.decode().splitlines()]
    last = ev[-1] if ev else {}; r.res = last if last.get("ev") == "result" else None; r.code = last.get("code"); r.msg = last.get("msg")
    if "Sanitizer" in r.err or "runtime error" in r.err or (r.rc not in (0, 1)) or (not r.res and not r.code): ok("sane: " + " ".join(a), False, (r.rc, r.err[-600:]))
    return r
def tmp(x=""): return f"{D}/t{next(n_)}{x}"
def wr(p, b): open(p, "wb").write(b); return p
def rd(p): return open(p, "rb").read()
def sha(p): return hashlib.sha256(rd(p)).hexdigest()
def xor(f):
    x = 0
    for b in f[:127]: x ^= b
    return x
def seal(f): f = bytes(f[:127]); return f + bytes([xor(f)])
def blob(n, seed): return b"SC\x11" + bytes([n]) + random.Random(seed).randbytes(n * 8192 - 4)
def parse(d):
    """Independent reading: {name: data}, problems."""
    bad, out, owner = [], {}, set(); F = [d[i * 128:i * 128 + 128] for i in range(1024)]
    if F[0][:2] != b"MC" or xor(F[0]) != F[0][127]: return {}, ["header"]
    for b in range(1, 16):
        if xor(F[b]) != F[b][127]: bad.append(f"xor {b}")
        if struct.unpack("<I", F[b][:4])[0] != 0x51: continue
        size, nx = struct.unpack("<IH", F[b][4:10]); name = F[b][10:30].split(b"\0")[0]; data, c, k = b"", b, 0
        while True:
            if c in owner: bad.append(f"shared {c}"); break
            owner.add(c); data += d[c * 8192:c * 8192 + 8192]; k += 1; nx = struct.unpack("<H", F[c][8:10])[0]
            if nx == 0xffff: break
            if nx > 14: bad.append("ptr"); break
            c = nx + 1
            if F[c][0] not in (0x52, 0x53): bad.append(f"link {c}"); break
        if len(data) != size: bad.append(f"size {name}")
        if name in out: bad.append(f"dup {name}")
        out[name] = data
    orphans = [b for b in range(1, 16) if F[b][0] in (0x52, 0x53) and b not in owner]
    return out, bad + [f"orphan {b}" for b in orphans]
def img(saves=(), deleted=()):
    p = tmp(".mcr"); T("create", p, "--size", "ps1")
    for n, k, s in saves: ok("fixture", T("import", p, mcs(n, k, s)).res)
    for n in deleted: ok("fixture rm", T("rm", p, n).res)
    return p
def mcs(name, n, seed):
    h = struct.pack("<IIH", 0x51, n * 8192, 0xffff if n == 1 else 1) + name.encode().ljust(21, b"\0")
    return wr(tmp(".mcs"), seal(h.ljust(128, b"\0")) + blob(n, seed))
SAVES = [("BASCUS-94163FF7-S01", 1, 1), ("BASLUS-00594METAL", 3, 2), ("BESLES-01234X", 2, 3)]
FULL = {n.encode(): blob(k, s) for n, k, s in SAVES}
class HW:
    def __init__(s, src): s.img = wr(tmp(), rd(src)); s.st = s.img + ".st"
    def id(s): return s.run("info", "fakehw")[0].res["card_id"]
    def run(s, *a, confirm=None, vc=True, **f):
        a = (*a, "--verify-card") if vc and "--verify-card" not in a else a   # the pull/cancel points assume it
        e = {"FAKE_STATE": "ps1", "FAKE_CARD": s.img, "FAKE_STATS": s.st, **{"FAKE_" + k.upper(): str(v) for k, v in f.items()}}
        r = T(*a, *(["--confirm-id", confirm] if confirm is not None else []), env=e)
        o, rds, ill, _ = map(int, rd(s.st).split()); ok("no illegal command", ill == 0, a); return r, o, rds
def cmds(h):
    new, big = mcs("BASLUS-99999NEW", 2, 9), mcs("BASLUS-00594METAL", 2, 8); other = img([("BASLUS-11111O", 4, 5)])
    src = img([("BASLUS-22222C", 1, 6)])
    base = dict(FULL)
    return {"import": (("import", "fakehw", new), {**base, b"BASLUS-99999NEW": blob(2, 9)}),
        "overwrite": (("import", "fakehw", big, "--overwrite"), {**base, b"BASLUS-00594METAL": blob(2, 8)}),
        "copy": (("copy", src, "BASLUS-22222C", "fakehw"), {**base, b"BASLUS-22222C": blob(1, 6)}),
        "rm": (("rm", "fakehw", "BASLUS-00594METAL"), {k: v for k, v in base.items() if b"METAL" not in k}),
        "undelete": (("undelete", "fakehw", "BASLUS-33333DEL"), {**base, b"BASLUS-33333DEL": blob(3, 7)}),
        "restore": (("restore", other, "fakehw"), {b"BASLUS-11111O": blob(4, 5)}),
        "format": (("format", "fakehw"), {})}
def mk(): return img(SAVES + [("BASLUS-33333DEL", 3, 7)], ["BASLUS-33333DEL"])

def t_image():
    p = img(SAVES); s, b = parse(rd(p)); ok("contents", s == FULL and not b, b); ok("check", T("check", p).res["error_count"] == 0)
    i = T("info", p).res; ok("info", i["system"] == "ps1" and i["free_kb"] == 72 and i["total_kb"] == 120, i)
    for n, k, sd in SAVES:
        o = tmp(); T("export", p, n, o); ok("export", rd(o)[128:] == blob(k, sd) and rd(o)[10:30].rstrip(b"\0") == n.encode() and xor(rd(o)) == rd(o)[127])
        o2 = tmp(); T("cat", p, n + "/icon.ps1", o2); ok("icon", rd(o2) == blob(k, sd)[:512]); o3 = tmp(); T("cat", p, n + "/save.mcs", o3); ok("cat", rd(o3) == rd(o))
    ok("paths", [e["path"] for e in T("ls", p).res["entries"]][:3] == ["BASCUS-94163FF7-S01", "BASCUS-94163FF7-S01/icon.ps1", "BASCUS-94163FF7-S01/save.mcs"])
    h = sha(p)
    for a, c in ((("import", p, mcs(*SAVES[0])), "exists"), (("import", p, mcs("BASLUS-1", 10, 1)), "space"), (("rm", p, "NOPE"), "notfound"), (("undelete", p, "NOPE"), "notfound"),
                 (("import", p, mcs("x", 1, 1), "--as", "a?b"), "unsupported"), (("import", p, mcs("x", 1, 1), "--as", "y" * 21), "unsupported"), (("export", p, SAVES[0][0], h and p), "exists"),
                 (("import", p, wr(tmp(), b"x" * 8320)), "unsupported"), (("import", p, wr(tmp(), b"")), "unsupported"), (("backup", p, tmp(), "--format", "ps2"), "unsupported"), (("cat", p, SAVES[0][0] + "/x", tmp()), "notfound")):
        r = T(*a); ok(f"{a[0]} refused {c}", r.code == c and sha(p) == h, (r.code, r.msg))
    ps2 = tmp(); T("create", ps2, "--size", "8", "--format", "raw")
    for a in (("copy", p, SAVES[0][0], ps2), ("restore", p, ps2), ("restore", ps2, p), ("verify", p, ps2), ("import", ps2, mcs("a", 1, 1))): ok("never mixed " + a[0], T(*a).code == "unsupported", T(*a).code)
    ok("overwrite", T("import", p, mcs("BASLUS-00594METAL", 2, 8), "--overwrite").res["replaced"]); s, b = parse(rd(p)); ok("overwritten", s[b"BASLUS-00594METAL"] == blob(2, 8) and not b)
    ok("rm", T("rm", p, "BESLES-01234X").res); d = T("ls", p).res["deleted"]; ok("deleted listed", any(x["name"] == "BESLES-01234X" and x["recoverable"] for x in d), d)
    ok("undelete", T("undelete", p, "BESLES-01234X").res); s, b = parse(rd(p)); ok("undeleted", s[b"BESLES-01234X"] == blob(2, 3) and not b, b)
    ok("copy as", T("copy", p, "BESLES-01234X", p, "--as", "BESLES-2").code in ("busy", None)); q = img(); ok("copy", T("copy", p, "BESLES-01234X", q).res and parse(rd(q))[0] == {b"BESLES-01234X": blob(2, 3)})
    bk = tmp(); ok("backup", T("backup", p, bk).res and sha(bk) == sha(p)); ok("verify", T("verify", p, bk).res["equal"]); ok("restore", T("restore", bk, q).res and sha(q) == sha(bk))
    gme = wr(tmp(".gme"), b"123-456-STD\0".ljust(3904, b"\0") + rd(p)); vgs = wr(tmp(), b"VgsM".ljust(64, b"\0") + rd(p)); psx = wr(tmp(), b"PSV".ljust(256, b"\0") + rd(p))
    for f in (gme, vgs, psx): ok("container read", T("ls", f).res["entries"] and T("rm", f, "BESLES-01234X").code == "unsupported"); o = tmp(); ok("container convert", T("convert", f, o, "--format", "raw").res and sha(o) == sha(p))
    ar = wr(tmp(), b"BASLUS-54AR".ljust(54, b"\0") + blob(2, 4)); ok("54-byte import", T("import", q, ar).res and parse(rd(q))[0][b"BASLUS-54AR"] == blob(2, 4))
    ok("fill", T("import", img(), mcs("BASLUS-FULL", 15, 1)).res); ok("format", T("format", q).res and parse(rd(q)) == ({}, []))
    bad = bytearray(rd(p)); bad[16 * 128:17 * 128] = seal(struct.pack("<I", 70).ljust(128, b"\0")); bad[36 * 128:37 * 128] = b"R" * 128; bp = wr(tmp(), bad); h = sha(bp)
    for a in (("rm", bp, "BESLES-01234X"), ("format", bp), ("import", bp, mcs("q", 1, 1))): ok("bad sectors: read-only", T(*a).code == "unsupported" and sha(bp) == h)
    ok("not formatted", T("ls", wr(tmp(), bytes(131072))).code == "badfs" and T("info", wr(tmp(), bytes(131072))).res["formatted"] is False)

def t_hw():
    b = mk(); h = HW(b); ID = h.id(); h0 = sha(h.img); r, o, _ = h.run("info", "fakehw"); ok("info hw", r.res["sony_id"] and r.res["kind"] == "hw" and o == 0)
    r, o, _ = h.run("backup", "fakehw", tmp()); ok("backup hw", r.res and o == 0); ok("noise retried", h.run("ls", "fakehw", noise=100)[0].res)
    for name, (a, want) in cmds(h).items():
        def refused(what, code, *x, **k):
            r, o, _ = h.run(*x, **k); ok(f"{name} {what}", r.code == code and o == 0 and sha(h.img) == h0, (r.code, r.msg, o))
        pre = tmp(); A = (*a, "--pre-backup", pre)
        for c in (None, "", "0" * 16, ID[:15], ID.upper() if ID.upper() != ID else "x"): refused(f"confirm {c!r}", "confirm", *A, confirm=c)
        refused("no pre-backup", "usage", *a, confirm=ID); wr(pre, b"x"); refused("pre-backup exists", "exists", *A, confirm=ID); os.unlink(pre)
        refused("pre-backup impossible", "io", *a, "--pre-backup", D + "/no/x", confirm=ID)
        for n in (1, 500, 1500): refused(f"pulled at read {n}", "removed", *A, confirm=ID, pull_read=n); ok("no partial backup", not os.path.exists(pre))
        for n in (1, 500, 1500): refused(f"cancelled at {n}", "cancelled", *A, confirm=ID, sig_read=n); ok("no partial backup", not os.path.exists(pre))
        w = HW(b); r, ops, rds = w.run(*A, confirm=ID); s, bad = parse(rd(w.img)); ok(name + " works", r.res and s == want and not bad and sha(pre) == h0, (r.code, r.msg, bad)); ok("new id", r.res and r.res["card_id"] == w.id())
        ok("old id now refused", w.run("rm", "fakehw", "x", "--pre-backup", tmp(), confirm=ID)[0].code in ("confirm", "notfound"))
        old = set(FULL.items()); tr = tmp()
        def cut(x):
            n, torn = x; w = HW(b); p2 = tmp(); r, _, _ = w.run(*a, "--pre-backup", p2, confirm=ID, cut=n, torn=torn); s, bad = parse(rd(w.img)); N = f"{name} cut {n} torn {torn}"
            ok(N + " reported", r.code == "removed", (r.code, r.msg)); ok(N + " backup kept", sha(p2) == h0)
            if name in ("restore", "format"): ok(N + " unformatted or final", bad == ["header"] or s == want or (n == 1 and sha(w.img) == h0), bad)
            else:
                for k, v in FULL.items():
                    touched = k == b"BASLUS-00594METAL" and name in ("rm", "overwrite")
                    if not touched: ok(N + f" keeps {k}", s.get(k) == v, bad)
                    elif name == "overwrite": ok(N + " old or new", [y for y in versions(rd(w.img), k) if y in (v, blob(2, 8))], bad)
            # and it can be carried on from there: restore the safety backup
            r, _, _ = w.run("restore", p2, "fakehw", "--pre-backup", tmp(), confirm=w.id()); ok(N + " restorable", r.res and sha(w.img) == h0, (r.code, r.msg)); os.unlink(w.img); os.unlink(p2)
        pts = list(range(1, ops + 1)) if ops <= 250 else sorted(set(list(range(1, 40)) + list(range(ops - 40, ops + 1)) + list(range(1, ops, ops // 120))))
        with cf.ThreadPoolExecutor(os.cpu_count()) as ex: list(ex.map(cut, [(n, t) for n in pts for t in (0, 1)]))
        print(f"  {name}: {ops} writes, {len(pts)} cut points x2", flush=True)
        for n in (2, ops // 2, ops):
            w = HW(b); r, o, _ = w.run(*a, "--pre-backup", tmp(), confirm=ID, sig_op=n); ok(f"{name} SIGTERM at write {n} finishes", r.res and parse(rd(w.img))[0] == want, r.code)
        w = HW(b); w.run(*a, "--pre-backup", tmp(), confirm=ID, trace=tr); sec = [int(x) for x in rd(tr).split()]
        for s in sorted({sec[0], sec[-1], sec[len(sec) // 2]}):
            w = HW(b); p2 = tmp(); r, _, _ = w.run(*a, "--pre-backup", p2, confirm=ID, badsec=s); ok(f"{name} bad sector {s}", r.code == "io" and sha(p2) == h0, r.code)
        w = HW(b); r, o, _ = w.run(*a, "--pre-backup", tmp(), confirm=ID, swap=2048 + 8); ok(f"{name} unnoticed power cycle stops it", ops < 6 or (r.code == "removed" and o < ops), (r.code, o, ops))
    w = HW(b); r, o, rd_ = w.run("format", "fakehw", "--no-pre-backup", confirm=ID); s, bad = parse(rd(w.img)); ok("quick format", r.res and s == {} and not bad and o < 80 and rd(w.img)[8192:] == rd(b)[8192:], (r.code, o, bad)); ok("quick format: one full read", rd_ < 1024 + 200, rd_)
    for c, x, k in (("confirm", (), {"confirm": "0" * 16}), ("confirm", (), {}), ("usage", ("--pre-backup", tmp()), {"confirm": ID})): r, o, _ = h.run("format", "fakehw", "--no-pre-backup", *x, **k); ok("quick format refused", r.code == c and o == 0 and sha(h.img) == h0, r.code)
    for k in range(1, 45):
        w = HW(b); r, _, _ = w.run("format", "fakehw", "--no-pre-backup", confirm=ID, cut=k); s, bad = parse(rd(w.img)); ok(f"quick format cut {k}", k > 41 or bad == ["header"] or s == {} or sha(w.img) == h0, (k, bad))
    w = HW(b); p = tmp(); r, _, n = w.run("format", "fakehw", "--pre-backup", p, "--no-verify", confirm=ID); ok("backup without verifying", r.res and sha(p) == h0 and n < 3 * 1024, n)
    ok("base never changed", sha(h.img) == h0)
    for n, t in (("nocard", "no_card"), ("none", "no_card"), ("busy", "busy")): ok("state " + n, T("ls", "fakehw", env={"FAKE_STATE": n, "FAKE_CARD": b}).code == t)
def versions(d, name):
    """Every save with this name whose chain is intact (a cut overwrite may leave both)."""
    out = []
    for b in range(1, 16):
        f = d[b * 128:b * 128 + 128]
        if f[0] != 0x51 or f[10:30].rstrip(b"\0") != name: continue
        c, data = b, b""
        for _ in range(15):
            data += d[c * 8192:c * 8192 + 8192]; nx = struct.unpack("<H", d[c * 128 + 8:c * 128 + 10])[0]
            if nx > 14: break
            c = nx + 1
        out.append(data)
    return out

def t_blind_and_file_verify():
    b = mk(); h = HW(b); ID = h.id(); h0 = sha(h.img)
    o1, o2 = tmp(), tmp()
    r1, _, n1 = h.run("backup", "fakehw", o1, vc=False); r2, _, n2 = h.run("backup", "fakehw", o2)
    ok("PS1 verify by file: one reading", r1.res and r1.res["verified"] and n1 < n2 and rd(o1) == rd(h.img), (n1, n2))
    for name, (a, want) in cmds(h).items():
        x, y = HW(b), HW(b)
        rx, _, nx = x.run(*a, "--pre-backup", tmp(), confirm=ID, vc=False)
        ry, _, ny = y.run(*a, "--pre-backup", tmp(), "--no-readback", confirm=ID, vc=False)
        sx, _ = parse(rd(x.img)); sy, bad = parse(rd(y.img))
        ok("PS1 blind " + name, ry.res and ry.res.get("verified", False) is False and sy == sx == want and not bad and ny < nx, (ry.code, ry.msg, nx, ny))

def t_fuzz():
    base = rd(mk())
    def one(seed):
        r = random.Random(seed); d = bytearray(base)
        for _ in range(r.randint(1, 30)):
            o = r.randrange(64 * 128); d[o] = r.choice([0, 255, 0x51, 0x52, 0x53, 0xa1, r.randrange(256)])
        if r.random() < .6:
            d[0:128] = seal(b"MC".ljust(128, b"\0"))
            for b in range(1, 16): d[b * 128:b * 128 + 128] = seal(d[b * 128:b * 128 + 128])
        p = wr(tmp(), d)
        for a in (("info", p), ("ls", p), ("check", p)): T(*a)
        L = T("ls", p).res
        for e in (L or {}).get("entries", [])[:3]:
            if e["dir"]: T("export", p, e["path"], tmp())
        before = parse(bytes(d))[0] if not parse(bytes(d))[1] else None
        r2 = T("import", p, mcs("BASLUS-FUZZ", r.randint(1, 3), seed))
        if r2.res and before is not None: s, bad = parse(rd(p)); ok(f"fuzz {seed}", not bad and all(s[k] == v for k, v in before.items()), bad)
        if not r2.res: ok(f"fuzz {seed} refused untouched", rd(p) == bytes(d))
        f = bytearray(rd(mcs("X", 2, 1)))
        for _ in range(5): f[r.randrange(140)] = r.randrange(256)
        T("import", img(), wr(tmp(), f[:r.choice([len(f), 8192, 8320, 100, 54 + 8192])])); os.unlink(p)
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex: list(ex.map(one, range(400)))

build()
for f in (t_image, t_hw, t_blind_and_file_verify, t_fuzz): print("==", f.__name__, flush=True); f()
print(f"RESULT: {'FAILURES' if fails else 'all passed'} ({count} checks, {len(fails)} failed)")
subprocess.run(["rm", "-rf", D]); sys.exit(bool(fails))
