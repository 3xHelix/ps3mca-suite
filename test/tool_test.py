#!/usr/bin/env python3
"""Tests for ps3mca-cli. Standard library only; never touches hardware.

usage: tool_test.py [--fuzz N] [--step N] [--card BACKUP.ps2] [-k NAME]

Builds into a temporary directory, with ASan and UBSan:
  ps3mca-cli   the real thing, only ever run on image files (T refuses `hw`)
  fake         the same sources against fake_usb.c (simulated adaptor and flash)
               instead of libusb; its hardware source is called `fakehw`
"""
import argparse, concurrent.futures as cf, fcntl, hashlib, itertools, json, os, random, resource
import shutil, signal, struct, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--fuzz", type=int, default=150)
ap.add_argument("--step", type=int, default=0, help="test every N-th power cut (0: about 60 per case)")
ap.add_argument("--card"), ap.add_argument("-k", default="")
A = ap.parse_args()
D = tempfile.mkdtemp(prefix="tooltest.")
os.mkdir(D + "/home")
open(D + "/home/keys", "w").close()
CODES = set("usage no_card removed busy auth ecc io space exists notfound readonly mismatch "
            "badfs unsupported cancelled confirm not_ready".split())
fails, count = [], 0

def ok(name, cond, info=""):
    global count
    count += 1
    if not cond:
        fails.append(name)
        print("  FAIL:", name, str(info)[:600], flush=True)
    return cond

def build():
    usb = subprocess.check_output(["pkg-config", "--cflags", "--libs", "libusb-1.0"], text=True).split()
    cflags = [x for x in usb if not x.startswith("-l")]
    san = "-g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -std=gnu11 -pthread -Wall -Wextra".split()
    src = lambda *n: [f"{HERE}/../src/{x}.c" for x in n]
    common = src("tool", "ps3mca_backend", "ecc", "superblock", "ps2fs_core", "sha256", "ps1fs")
    jobs = [["gcc", *san, *cflags, *common, *src("file_backend", "cipher", "mecha_emu", "ini", "config", "util"),
             *usb, "-o", D + "/ps3mca-cli"],
            ["gcc", *san, *cflags, '-DHW_SRC="fakehw"', "-DPS1_BUSY_US=20", *common, f"{HERE}/fake_usb.c", D + "/fb.o", "-o", D + "/fake"]]
    subprocess.check_call(["gcc", *san, "-Dfwrite=cut_fwrite", "-c", *src("file_backend"), "-o", D + "/fb.o"])
    for p in [subprocess.Popen(j) for j in jobs]:
        assert p.wait() == 0
    assert "libusb" not in subprocess.check_output(["ldd", D + "/fake"], text=True)

class R:
    pass

def run(binary, args, env=(), timeout=120, sig_after=None, pre=None):
    args = [str(a) for a in args]
    assert not any(a == "hw" or a.startswith("hw@") for a in args), "never run on hardware"
    e = {"HOME": D + "/home", "PATH": os.environ["PATH"], "ASAN_OPTIONS": "detect_leaks=0", **dict(env)}
    p = subprocess.Popen([f"{D}/{binary}", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e,
                         stdin=subprocess.DEVNULL, preexec_fn=pre)
    r = R()
    try:
        if sig_after is not None:       # a watch that nothing else ends
            try:
                so, se = p.communicate(timeout=sig_after)
            except subprocess.TimeoutExpired:
                p.send_signal(signal.SIGTERM)
                so, se = p.communicate(timeout=timeout)
        else:
            so, se = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill(); p.communicate()
        ok("no hang: " + " ".join(args), False)
        so, se = b'{"ev":"error","code":"HANG"}\n', b""
    r.rc, r.err, r.out = p.returncode, se.decode(errors="replace"), so.decode()
    r.ev = [json.loads(x) for x in r.out.splitlines()]
    if r.rc == 77:
        return r
    last = r.ev[-1] if r.ev else {}
    r.res, r.code = (last, None) if last.get("ev") == "result" else (None, last.get("code"))
    finals = [x for x in r.ev if x["ev"] in ("result", "error")]
    if not (len(finals) == 1 and finals[0] is last and "Sanitizer" not in r.err and "runtime error" not in r.err
            and (r.rc == 0 if r.res else r.rc == 1 and r.code in CODES)):
        ok("protocol/sanitizer: " + " ".join(args), False, (r.rc, r.out[-200:], r.err[-900:]))
    return r

def T(*a, **k): return run("ps3mca-cli", a, **k)
def good(*a, **k):
    r = T(*a, **k)
    ok("succeeds: " + " ".join(map(str, a)), r.res, (r.code, r.out[-300:], r.err[-200:]))
    return r.res or {}
def bad(code, *a, **k):
    r = T(*a, **k)
    ok(f"{code}: " + " ".join(map(str, a)), r.code == code, r.out[-300:])
    return r
def rd(p):
    with open(p, "rb") as f: return f.read()
def wr(p, b):
    with open(p, "wb") as f: f.write(b)
def sha(p): return hashlib.sha256(rd(p)).hexdigest()
n_ = itertools.count()
def tmp(ext=""): return f"{D}/t{next(n_)}{ext}"

def fsck(img):
    """({path: sha256}, ERR lines, lost) from the independent checker. Raw copy: skips its slow ECC part."""
    raw = img
    if os.path.getsize(img) % 528 == 0:
        raw = tmp(".raw"); b = rd(img)
        wr(raw, b"".join(b[i:i + 512] for i in range(0, len(b), 528)))
    p = subprocess.run([sys.executable, "-I", HERE + "/fsck.py", raw, raw + ".json"], capture_output=True, text=True)
    errs = [l for l in p.stdout.splitlines() if l.startswith("ERR")]
    if "lost" not in p.stdout: errs.append("fsck crashed " + p.stderr[-300:])
    lost = int(p.stdout.split("lost ")[1].split()[0]) if "lost " in p.stdout else -1
    files = json.load(open(raw + ".json")) if os.path.exists(raw + ".json") else {}
    for f in {raw, raw + ".json"} - {img}:
        if os.path.exists(f): os.unlink(f)
    return files, errs, lost
def clean(name, img):
    files, errs, lost = fsck(img)
    ok(name + " fsck-clean", not errs and lost == 0, (errs[:3], lost))
    c = good("check", img)
    ok(name + " check clean", c.get("errors") == [] and c.get("lost_clusters") == 0 and c.get("ecc_bad") == 0, c)
    return files

TS1, TS2 = bytes([0, 1, 2, 3, 4, 5, 0xd5, 7]), bytes([0, 59, 58, 23, 28, 2, 0xe8, 7])
import calendar
STAMPS = tuple(calendar.timegm(x) - 9 * 3600 for x in ((2005, 5, 4, 3, 2, 1), (2024, 2, 28, 23, 58, 59)))
def ent(mode, ln, name, attr=0): return struct.pack("<HHI8sII8sI28s32s416s", mode, 0, ln, TS1, 0, 0, TS2, attr, b"", name, b"")
def psu(name, files, attr=0):
    o = [ent(0x8427, len(files) + 2, name, attr), ent(0x8427, 0, b".", attr), ent(0x8427, 0, b"..", attr)]
    for n, d in files:
        o += [ent(0x8497, len(d), n), d, b"\0" * (-len(d) % 1024)]
    return b"".join(o)
def blob(n, seed=1): return random.Random(seed).randbytes(n)
FILES = [(b"icon.sys", blob(964)), (b"empty", b""), (b"one", b"x"), (b"k", blob(1024, 2)), (b"k1", blob(1025, 3)),
         (b"view.ico", blob(49082, 4)), (b"a" * 31, blob(5736, 5)), (b"b" * 32, blob(99, 8)), (b"big", blob(300001, 6))]
def mkpsu(name=b"BASLUS-00001", files=FILES, attr=0):
    p = tmp(".psu"); wr(p, psu(name, files, attr)); return p
def mkimg(size=8, fmt="ps2"):
    p = tmp("." + fmt); good("create", p, "--size", size, "--format", fmt); return p
def want(name, files): return {f"/{name.decode()}/{n.decode()}": hashlib.sha256(d).hexdigest() for n, d in files}
def page(b, n): return n * 528
def flip(img, pg, *bits):
    b = bytearray(rd(img))
    for x in bits: b[pg * 528 + x // 8] ^= 1 << x % 8
    wr(img, b)

# ---- images -----------------------------------------------------------
def t_matrix():
    def one(x):
            size, fmt = x
            N = f"{size}/{fmt}"; img = mkimg(size, fmt); p = mkpsu(attr=7); other = "raw" if fmt == "ps2" else "ps2"
            i = good("info", img)
            ok(N + " info", i.get("format") == fmt and i.get("total_bytes") == size << 20 and i.get("formatted") and
               i.get("card_id") is None and i.get("kind") == "image" and i.get("auth") == "none" and i.get("journal") == "clean"
               and i.get("pages") == size * 2048 and len(i.get("backup_blocks", [])) == 2 and not i.get("fmcb"), i)
            clean(N + " empty", img)
            r = good("import", img, p); ok(N + " import", r.get("files") == 9 and not r.get("replaced") and r.get("verified"), r)
            ok(N + " content", clean(N + " import", img) == want(b"BASLUS-00001", FILES))
            h = sha(img)
            o = tmp(".psu"); good("export", img, "BASLUS-00001", o); ok(N + " psu round trip identical", rd(o) == rd(p))
            e = good("ls", img)["entries"]
            ok(N + " ls", len(e) == 10 and e[0]["path"] == "BASLUS-00001" and e[0]["dir"] and
               {x["path"]: x["size"] for x in e if not x["dir"]} == {"BASLUS-00001/" + n.decode(): len(d) for n, d in FILES}
               and all((x["created"], x["modified"]) == STAMPS for x in e), e[:2])
            o = tmp(); good("cat", img, "BASLUS-00001/big", o); ok(N + " cat", rd(o) == FILES[-1][1])
            b2 = tmp(); r = good("backup", img, b2); ok(N + " backup", r.get("verified") and r.get("format") == "ps2" and r.get("sha256") == sha(b2))
            b3 = tmp(); good("backup", img, b3, "--format", "raw", "--no-verify")
            c = tmp(); good("convert", img, c, "--format", other); c2 = tmp(); good("convert", c, c2, "--format", fmt)
            ok(N + " convert back is identical", fmt == "ps2" or sha(c2) == h)   # ps2: blank pages get blank spares; compared below
            for x in (b2, b3, c, c2):
                v = good("verify", img, x); ok(N + " verify equal", v.get("equal") and v.get("blocks_differ") == [] and v["sha256_a"] == v["sha256_b"], v)
            ok(N + " read commands wrote nothing", sha(img) == h)
            bad("exists", "import", img, p); ok(N + " refused import wrote nothing", sha(img) == h)
            p2 = mkpsu(files=FILES[:3] + [(b"new", blob(5000, 9))])
            ok(N + " overwrite", good("import", img, p2, "--overwrite").get("replaced"))
            ok(N + " overwritten", clean(N + " overwrite", img) == want(b"BASLUS-00001", FILES[:3] + [(b"new", blob(5000, 9))]))
            good("copy", img, "BASLUS-00001", img, "--as", "COPY"); dst = mkimg(size, other)
            good("copy", img, "COPY", dst, "--as", "B"); clean(N + " copy", dst)
            ok(N + " verify differs", good("verify", img, dst).get("equal") is False)
            good("rm", img, "COPY"); ok(N + " rm", len(clean(N + " rm", img)) == 4)
            pb = tmp(); was = sha(dst); r = good("restore", img, dst, "--pre-backup", pb)
            ok(N + " restore", good("verify", img, dst).get("equal") and r.get("blocks_written", 0) > 0)
            v = good("verify", pb, dst); ok(N + " pre-backup is the old state", not v.get("equal"))
            clean(N + " restore", dst); good("format", dst); ok(N + " format", clean(N + " format", dst) == {})
            ok(N + " format keeps geometry", good("info", dst).get("free_kb") == i.get("free_kb"))
            if fmt == "ps2": ok(N + " backup is byte-identical", sha(b2) == h)
            # free space never leaks
            good("rm", img, "BASLUS-00001"); ok(N + " all space back but for the root directory growing", 0 <= i["free_kb"] - good("info", img)["free_kb"] <= 2); clean(N + " emptied", img)
    pool(one, [(s, f) for s in (128, 64, 32, 16, 8) for f in ("ps2", "raw")])

def t_usage():
    img, p = mkimg(), mkpsu()
    ok("version", good("version").get("contract") == 1)
    for a in ([], ["nonsense"], ["info"], ["info", img, "x"], ["ls", img, "--bogus"], ["import", img, p, "--as"],
              ["create", tmp(), "--size", "9", "--format", "raw"], ["create", tmp(), "--size", "8"], ["convert", img, tmp()],
              ["backup", img, tmp(), "--format", "zip"], ["rm", img, ""], ["rm", img, "/"], ["rm", img, "."], ["rm", img, ".."],
              ["rm", img, "a/b"], ["export", img, "..", tmp()]):
        bad("usage", *a)
    h = sha(img)
    bad("notfound", "info", D + "/nope"); bad("notfound", "rm", img, "NOPE"); bad("notfound", "export", img, "NOPE", tmp())
    bad("notfound", "cat", img, "NOPE/x", tmp()); bad("notfound", "import", img, D + "/nope.psu")
    bad("exists", "backup", img, img); bad("exists", "create", img, "--size", "8", "--format", "raw"); bad("exists", "convert", img, p, "--format", "raw")
    bad("exists", "restore", img, img, "--pre-backup", p)
    for n in ("x" * 32, "a/b", "..", "a?b", "a*b", "é", "", "a\x01"): bad("unsupported", "import", img, p, "--as", n)
    bad("badfs", "info", p) if os.path.getsize(p) % 8192 else None
    os.mkfifo(D + "/fifo"); bad("unsupported", "info", D + "/fifo"); bad("unsupported", "import", img, D + "/fifo"); bad("unsupported", "ls", D)
    ok("refusals wrote nothing", sha(img) == h)
    big = mkpsu(files=[(b"f", blob(9 << 20))]); bad("space", "import", img, big); ok("no space: nothing written", sha(img) == h)
    img2 = mkimg(16); bad("mismatch", "restore", img, img2); bad("mismatch", "verify", img, img2)
    os.chmod(img, 0o444); bad("readonly", "import", img, p); good("ls", img); os.chmod(img, 0o644)
    for mode, rcode, wcode in ((fcntl.LOCK_EX, "busy", "busy"), (fcntl.LOCK_SH, None, "busy")):
        with open(img, "rb") as f:
            fcntl.flock(f, mode)
            ok("lock: read", T("info", img).code == rcode); ok("lock: write", T("import", img, p).code == wcode)
    wr(D + "/zero", bytes(8 << 20)); ok("unformatted info", good("info", D + "/zero").get("formatted") is False)
    for c in ("ls", "check", "format"): bad("badfs", c, D + "/zero")
    good("import", img, mkpsu(b"-dash", FILES[:1])); good("rm", img, "--", "-dash")
    # exact fit: overwrite needs room for both copies, and the old one survives a refusal
    i = good("info", img); p1 = mkpsu(b"S", [(b"f", blob((i["free_kb"] * 2 // 3) * 1024))]); good("import", img, p1); h = sha(img)
    bad("space", "import", img, p1, "--overwrite"); ok("old save kept", sha(img) == h)
    # card bytes >= 0x80 and control characters in names
    b = bytearray(rd(img)); k = b.find(b"S\0\0\0\0\0\0\0", 0x1000)
    b2 = tmp(); good("convert", img, b2, "--format", "raw"); b = bytearray(rd(b2)); k = b.rfind(b"S" + bytes(31)); b[k:k + 3] = b"\x83\x01<"; wr(b2, b)
    e = good("ls", b2)["entries"]; nm = e[0]["path"]; ok("latin-1 names", nm == "\x83\x01<", nm)
    good("cat", b2, nm + "/f", tmp()); good("rm", b2, nm); clean("odd name removed", b2)
    # output removed on failure
    o = tmp(); lim = lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
    r = T("backup", img, o, pre=lim); ok("failed output is removed", r.code == "io" and not os.path.exists(o), r.out)
    # a save with sub-folders: make one by moving a root folder below another (raw image edit)
    n = mkimg(8, "raw"); good("import", n, mkpsu(b"TOP", FILES[:2])); good("import", n, mkpsu(b"SUB", FILES[:5])); b = bytearray(rd(n))
    ao = struct.unpack_from("<I", b, 52)[0]; sub = b.index(b"SUB" + bytes(29)) - 64; top = b.index(b"TOP" + bytes(29)) - 64; last = b.index(b"empty" + bytes(27)) - 64
    tc, sc = (struct.unpack_from("<I", b, x + 16)[0] for x in (top, sub)); b[last:last + 512] = b[sub:sub + 512]; b[sub] = b[sub + 1] = 0
    struct.pack_into("<II", b, (ao + sc) * 1024 + 16, tc, 3); wr(n, b); m = fsck(n)[0]; ok("nested fixture", len(m) == 6 and not fsck(n)[1], m)
    o = mkimg(); good("copy", n, "TOP", o); ok("nested copy", clean("nested copy", o) == m); good("copy", n, "TOP", o, "--overwrite"); ok("nested overwrite", clean("nested overwrite", o) == m)
    bad("unsupported", "export", n, "TOP", tmp()); good("rm", o, "TOP"); ok("nested rm", clean("nested rm", o) == {} and good("info", o)["free_kb"] == 7999)

def t_ecc():
    base = mkimg(); good("import", base, mkpsu(files=FILES)); raw = rd(base)
    pg = next(i for i in range(16384) if raw[i * 528:i * 528 + 512] == FILES[-1][1][10240:10752])
    root = next(i for i in range(16, 16384) if raw[i * 528 + 64:i * 528 + 72] == b"BASLUS-0")
    one = tmp(); wr(one, raw); flip(one, pg, 77)
    c = good("check", one); ok("ecc corrected", c["ecc_corrected"] == 1 and c["ecc_bad"] == 0 and not c["errors"], c)
    o = tmp(); good("cat", one, "BASLUS-00001/big", o); ok("ecc corrected data", rd(o) == FILES[-1][1])
    v = good("verify", one, base); ok("corrected equals", v["equal"]); o = tmp(); good("convert", one, o, "--format", "raw"); ok("raw is corrected", good("verify", o, base)["equal"])
    two = tmp(); wr(two, raw); flip(two, pg, 77, 800); h = sha(two); dst = mkimg(); hd = sha(dst)
    c = good("check", two); ok("ecc bad counted", c["ecc_bad"] == 1 and len(c["errors"]) == 1, c)
    for a in (["cat", two, "BASLUS-00001/big", o + "x"], ["export", two, "BASLUS-00001", o + "x"], ["copy", two, "BASLUS-00001", dst],
              ["verify", two, base], ["verify", base, two], ["restore", two, dst], ["backup", two, o + "x", "--format", "raw"],
              ["convert", two, o + "x", "--format", "raw"]):
        bad("ecc", *a)
    ok("ecc: no partial output", not os.path.exists(o + "x")); ok("ecc: dst untouched", sha(dst) == hd)
    r = good("backup", two, o + "y"); ok("ps2 backup keeps damage, reports it", r["ecc_bad"] == 1 and sha(o + "y") == h)
    bad("ecc", "restore", base, two, "--pre-backup", o + "z"); ok("damaged: nothing written", sha(two) == h and not os.path.exists(o + "z"))
    good("restore", base, two); ok("restore repairs an image", good("check", two)["ecc_bad"] == 0)
    d = tmp(); wr(d, raw); flip(d, root, 8, 900); h = sha(d)
    i = good("info", d); ok("info reports the damage", i.get("fault") == "filesystem" and i["damaged"], i)
    for a in (["ls", d], ["import", d, mkpsu(b"N")], ["rm", d, "BASLUS-00001"]): bad("ecc", *a)
    s = tmp(); wr(s, raw); flip(s, 0, 8, 900)
    i = good("info", s); ok("info reports the superblock", i.get("fault") == "superblock" and i["damaged"] and not i["formatted"], i)
    c = good("check", s); ok("check locates the damage", c["ecc_bad"] == 1 and "pages 0 to 0" in c["errors"][1], c)
    bad("badfs", "format", s); o = tmp(); hs = sha(s); good("format", s, "--rebuild", "--pre-backup", o)
    ok("rebuild: raw pre-backup", sha(o) == hs); ok("rebuild: empty card", clean("rebuilt", s) == {} and not good("check", s)["errors"])
    good("import", s, mkpsu(files=FILES[:3])); clean("rebuilt, used", s); bad("unsupported", "format", s, "--rebuild")
    s = tmp(); wr(s, raw); flip(s, 0, 8, 900)
    for a in (["ls", s], ["restore", s, dst], ["import", s, mkpsu()]): bad("ecc", *a)
    ok("ecc: no writes", sha(d) == h and sha(dst) == hd)

def t_journal():
    """A write that was interrupted: copy in block 1023, marks in 1022."""
    base = mkimg(8, "raw"); good("import", base, mkpsu(files=FILES[:3])); b0 = rd(base); B = 8192
    tgt = b0.index(FILES[0][1][:100]) // B
    def mk(state):
        b = bytearray(b0)
        b[1023 * B:1024 * B] = b0[tgt * B:(tgt + 1) * B]; m = struct.pack("<I", tgt | 1 << 31) + bytes(508)
        b[1022 * B:1022 * B + 512] = m
        if state != "partial": b[tgt * B:(tgt + 1) * B] = b"\x5a" * B
        if state == "ready": b[1022 * B + 512:1022 * B + 1024] = m
        if state == "broken": b[1022 * B + 512:1022 * B + 1024] = b"\1" * 512
        p = tmp(); wr(p, b); return p
    for st in ("ready", "partial"):
        for cmd in ("import", "rm", "restore-to", "restore-from", "format"):
            p = mk(st); h = sha(p); ok("journal info", good("info", p)["journal"] == "pending")
            ok("journal verify", good("verify", p, base)["equal"]); ok("journal check", good("check", p)["errors"] == []); ok("ro: no replay on disk", sha(p) == h)
            d = p
            if cmd == "import": good("import", p, mkpsu(b"NEW", FILES[:4]))
            elif cmd == "rm": good("rm", p, "BASLUS-00001")
            elif cmd == "restore-to": good("restore", base, p); ok("restored over journal", good("verify", p, base)["equal"])
            elif cmd == "restore-from": d = mkimg(8, "raw"); good("restore", p, d); ok("pending image restored", good("verify", d, base)["equal"])
            else: good("format", p)
            clean(f"journal {st} {cmd}", d); ok("journal cleared", good("info", d)["journal"] == "clean")
    p = mk("broken"); h = sha(p)
    bad("badfs", "import", p, mkpsu(b"N")); bad("badfs", "verify", p, base); bad("badfs", "restore", p, mkimg(8, "raw")); ok("broken journal untouched", sha(p) == h)
    good("restore", base, p); ok("restore over broken journal", good("verify", p, base)["equal"] and good("info", p)["journal"] == "clean")

def t_card():
    src = A.card or ""
    if not os.path.isfile(src): return print("  (no --card)")
    c = tmp(".ps2"); wr(c, rd(src)); h = sha(c); files = clean("card", c); i = good("info", c)
    ok("card info", i["fmcb"] and i["alloc_offset"] == 49 and i["alloc_end"] == 8127 and i["backup_blocks"] == [1023, 1022] and i["free_kb"] == 101, i)
    e = good("ls", c)["entries"]; ok("card ls", sum(not x["dir"] for x in e) == len(files)); ok("card protected", any(x["protected"] and x["path"] == "BAEXEC-SYSTEM" for x in e))
    for x in e:
        if not x["dir"]:
            o = tmp(); good("cat", c, x["path"], o); ok("card cat " + x["path"], sha(o) == files["/" + x["path"]]); os.unlink(o)
    blank = mkimg()
    for x in e:
        if x["dir"]:
            p = tmp(".psu"); good("export", c, x["path"], p); good("import", blank, p); p2 = tmp(".psu"); good("export", blank, x["path"], p2)
            ok("card psu round trip " + x["path"], rd(p) == rd(p2)); good("rm", blank, x["path"])
            good("copy", c, x["path"], blank); good("rm", blank, x["path"])
    clean("card copies", blank); o = tmp(); good("backup", c, o); ok("card backup identical", sha(o) == h)
    o2 = tmp(); good("convert", c, o2, "--format", "raw"); o3 = tmp(); good("convert", o2, o3, "--format", "ps2"); ok("card raw equal", good("verify", c, o3)["equal"])
    ok("card untouched", sha(c) == h); p = mkpsu(b"NEW", FILES[:6]); good("import", c, p); good("rm", c, "NEW"); ok("card content unchanged", clean("card import+rm", c) == files)
    good("import", c, mkpsu(b"OPL", FILES[:3]), "--overwrite"); clean("card overwrite", c)
    good("restore", src, c); ok("card restored", good("verify", c, src)["equal"] and clean("card restored", c) == files)
    bad("mismatch", "restore", c, blank); good("format", c); ok("card format", clean("card format", c) == {}); ok("card format geometry", good("info", c)["alloc_offset"] == 49 and good("info", c)["free_kb"] == 8000)

# ---- fuzz -------------------------------------------------------------
def pool(fn, items):
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex: list(ex.map(fn, items))

def t_fuzz_psu():
    base = mkimg(8, "raw"); good("import", base, mkpsu(b"KEEP", FILES[:4])); b = rd(base); keep = fsck(base)[0]
    seed = psu(b"BASLUS-00001", FILES[:7])
    def one(n):
        r = random.Random(n); p = bytearray(seed)
        for _ in range(r.choice((1, 1, 2, 5, 40))):
            k = r.random()
            if k < .7:  # headers are where the structure is
                o = 512 * r.randrange(0, 4) + r.choice((0, 1, 4, 5, 6, 7, 64, 65, 94, 95, r.randrange(512)))
            else: o = r.randrange(len(p))
            p[min(o, len(p) - 1)] = r.choice((0, 1, 2, 127, 128, 255, r.randrange(256)))
        if r.random() < .3: p = p[:r.randrange(len(p))]
        if r.random() < .1: p = bytearray(r.randbytes(r.randrange(1, 5000)))
        w = f"{D}/fz{n}"; os.mkdir(w); wr(w + "/i", b); wr(w + "/p", p); h = sha(w + "/p")
        x = T("import", w + "/i", w + "/p", timeout=60)
        ok("fuzz psu: only dst", sorted(os.listdir(w)) == ["i", "p"] and sha(w + "/p") == h, n)
        if x.code: ok("fuzz psu: refused => untouched", rd(w + "/i") == b, (n, x.out))
        f, e, lost = fsck(w + "/i"); ok("fuzz psu: fsck", not e and not lost, (n, e)); ok("fuzz psu: other save intact", keep.items() <= f.items(), n)
        shutil.rmtree(w)
    pool(one, range(A.fuzz * 4))

def t_fuzz_image():
    base = mkimg(8, "raw")
    for k in range(3): good("import", base, mkpsu(b"SAVE%d" % k, FILES[:4]))
    b = rd(base); sb = b[:512]; ao = struct.unpack_from("<I", sb, 52)[0]
    p0 = mkpsu(b"NEW", FILES[:3])
    def one(n):
        r = random.Random(n); m = bytearray(b)
        for _ in range(r.choice((1, 2, 3, 8, 30))):
            k = r.random()
            if k < .25: o = r.randrange(40, 340)                                   # superblock
            elif k < .6: o = 8192 + r.choice((r.randrange(64), 1024 + r.randrange(800)))   # indirect FAT, FAT
            elif k < .95: o = (ao + r.choice((0, 1, 2, 3, r.randrange(40)))) * 1024 + r.choice((0, 512)) + r.choice((r.randrange(96), 4, 16, 17, 20))
            else: o = r.randrange(len(m))
            if r.random() < .5: m[o] = r.choice((0, 1, 2, 255, r.randrange(256)))
            else: m[o & ~3:(o & ~3) + 4] = struct.pack("<I", r.choice((0, 1, 2, 0xffffffff, 0x80000000, 0x80000001, 0x7fffffff, r.randrange(1 << 32), 0x80000000 | r.randrange(60))))
        if r.random() < .05: m = m[:8192 * r.randrange(1, 1024)]
        if r.random() < .05: m[8192 * 1022:] = r.randbytes(16384)
        if r.random() < .05: m = bytearray(r.randbytes(8192 * 4))
        if r.random() < .4:     # 528-byte pages: valid ECC over damaged contents, then some raw damage
            wr(f"{D}/fx{n}", m); T("convert", f"{D}/fx{n}", f"{D}/fy{n}", "--format", "ps2"); m = bytearray(rd(f"{D}/fy{n}")); os.unlink(f"{D}/fx{n}"); os.unlink(f"{D}/fy{n}")
            for _ in range(r.choice((0, 0, 1, 2, 10))): m[r.choice((r.randrange(len(m)), r.randrange(min(len(m), 60 * 1056))))] ^= 1 << r.randrange(8)
        w = f"{D}/fi{n}"; os.mkdir(w); i = w + "/i"; wr(i, m); h = hashlib.sha256(m).hexdigest(); p = w + "/p"; shutil.copy(p0, p)
        g = w + "/g"; wr(g, b)
        for a in (["info", i], ["ls", i], ["check", i], ["cat", i, "SAVE0/icon.sys", w + "/o1"], ["export", i, "SAVE1", w + "/o2"],
                  ["backup", i, w + "/o3"], ["convert", i, w + "/o4", "--format", "ps2"], ["verify", i, g], ["copy", i, "SAVE2", g, "--as", "C"], ["restore", i, w + "/g2"]):
            if a[0] == "restore": wr(w + "/g2", b)
            T(*a, timeout=60); ok("fuzz image: source unchanged " + a[0], sha(i) == h, n)
        ok("fuzz image: copy destination consistent", not fsck(g)[1], n)
        for a in (["import", i, p, "--overwrite"], ["import", i, p, "--as", "SAVE0", "--overwrite"], ["rm", i, "SAVE1"], ["format", i], ["restore", g, i]):
            wr(i, m); hp, hg = sha(p), sha(g); T(*a, timeout=60); ok("fuzz image: only dst " + a[0], sha(p) == hp and sha(g) == hg, n)
        ok("fuzz image: no stray files", set(os.listdir(w)) <= set("i p g g2 o1 o2 o3 o4".split()), os.listdir(w)); shutil.rmtree(w)
    pool(one, range(A.fuzz))

def t_hostile():
    """Structures that loop or point at themselves."""
    base = mkimg(128, "raw"); good("import", base, mkpsu(b"SAVE", FILES[:4])); b = bytearray(rd(base)); ao = struct.unpack_from("<I", b, 52)[0]
    k = b.find(b"SAVE" + bytes(28)) - 64; first = struct.unpack_from("<I", b, k + 16)[0]
    ifc = struct.unpack_from("<I", b, 80)[0]; fat = struct.unpack_from("<I", b, ifc * 1024)[0] * 1024
    def case(name, edits):
        m = bytearray(b)
        for o, v in edits: struct.pack_into("<I", m, o, v)
        p = tmp(); wr(p, m); h = sha(p)
        for a in (["ls", p], ["check", p], ["info", p], ["export", p, "SAVE", tmp()], ["cat", p, "SAVE/nope", tmp()], ["import", p, mkpsu(b"N")], ["rm", p, "SAVE"]):
            t = time.time(); T(*a, timeout=60); ok(f"hostile {name} {a[0]} is fast", time.time() - t < 20, time.time() - t)
            ok(f"hostile {name} {a[0]}: untouched", sha(p) == h)
        os.unlink(p)
    case("circular directory, huge length", [(fat + first * 4, 0x80000000 | first), (k + 4, 0xffffffff)])
    case("circular root", [(fat, 0x80000000), (ao * 1024 + 4, 0xffffffff)])
    case("directory inside itself", [(k + 16, 0)])
    f0 = struct.unpack_from("<I", b, b.find(b"icon.sys" + bytes(24)) - 48)[0]
    case("circular file, 4 GB", [(fat + f0 * 4, 0x80000000 | f0), (b.find(b"icon.sys" + bytes(24)) - 60, 0xffffffff)])
    case("circular file, 100 MB", [(fat + f0 * 4, 0x80000000 | f0), (b.find(b"icon.sys" + bytes(24)) - 60, 100 << 20)])

# ---- simulated hardware -----------------------------------------------
class HW:
    def __init__(s, img): s.img = tmp(".nand"); wr(s.img, rd(img)); s.stats = s.img + ".st"; s.id = "baf859abe60d2fbf"
    def run(s, *a, confirm=True, vc=True, term=None, **env):
        # vc: verify backups by reading the card twice, as these tests were written for (pull/cancel points)
        a = (*a, "--verify-card") if vc and "--verify-card" not in a else a
        if os.path.exists(s.stats): os.unlink(s.stats)
        e = {"FAKE_CARD": s.img, "FAKE_STATS": s.stats, **{"FAKE_" + k.upper(): str(v) for k, v in env.items()}}
        r = run("fake", [*a, *([] if "--keys" in a else ["--keys", D + "/home/keys"]), *(["--confirm-id", s.id] if confirm is True else ["--confirm-id", confirm] if confirm else [])], env=e.items(), timeout=300, sig_after=term)
        r.ops, r.reads, ill, r.unanswered = map(int, rd(s.stats).split()) if os.path.exists(s.stats) else (0, 0, 0, 0)
        ok("hw protocol legal: " + a[0], ill == 0, r.err[-300:]); return r
    def copy(s): return HW(s.img)
    def drop(s):
        for f in (s.img, s.stats):
            if os.path.exists(f): os.unlink(f)

_cards = {}
import threading
_lock = threading.Lock()
def hwcard():
  with _lock:
    if "c" not in _cards:
        i = mkimg()
        for n, k in ((b"KEEP", 4), (b"OLD", 9)): good("import", i, mkpsu(n, FILES[:k]))
        _cards["c"] = i
        j = tmp(".ps2"); shutil.copy(i, j); good("rm", j, "KEEP"); good("import", j, mkpsu(b"OTHER", [(b"z", blob(200000, 77))])); _cards["other"] = j
    return HW(_cards["c"])

NEW = FILES[:5] + [(b'c' * 32, b'q')] + [(b"n%d" % k, blob(700 * k, k)) for k in range(1, 9)]
def hw_ops():
    p, pn = mkpsu(b"OLD", NEW), mkpsu(b"FRESH", NEW); src = mkimg(); good("import", src, mkpsu(b"SRC", NEW))
    hwcard(); other = _cards["other"]
    pb = lambda h: h.img + ".pre"
    return {"import": lambda h: ("import", "fakehw", pn), "overwrite": lambda h: ("import", "fakehw", p, "--overwrite"),
            "copy": lambda h: ("copy", src, "SRC", "fakehw"), "copy-overwrite": lambda h: ("copy", src, "SRC", "fakehw", "--as", "OLD", "--overwrite"),
            "rm": lambda h: ("rm", "fakehw", "OLD"), "restore": lambda h: ("restore", other, "fakehw", "--pre-backup", pb(h)),
            "format": lambda h: ("format", "fakehw", "--pre-backup", pb(h))}

def t_hw_basic():
    h = hwcard(); i = h.run("info", "fakehw", confirm=None); ok("hw info", i.res and i.res["kind"] == "hw" and i.res["card_id"] == h.id and i.res["auth"] == "magicgate" and i.ops == 0, i.out)
    ok("identity not printed", "4141" not in i.out + i.err); h0 = sha(h.img)
    ok("other card, other id", h.run("info", "fakehw", id=1, confirm=None).res["card_id"] != h.id)
    for a in (["ls", "fakehw"], ["check", "fakehw"], ["cat", "fakehw", "OLD/big", tmp()], ["export", "fakehw", "OLD", tmp()], ["backup", "fakehw", tmp()],
              ["backup", "fakehw", tmp(), "--format", "raw"], ["verify", "fakehw", _cards["c"]], ["verify", _cards["c"], "fakehw"], ["copy", "fakehw", "OLD", mkimg()]):
        r = h.run(*a, confirm=None); ok("hw read-only " + a[0], r.res and r.ops == 0 and sha(h.img) == h0, r.out[-300:])
    o = tmp(); h.run("backup", "fakehw", o); ok("hw backup keeps spare bytes", sha(o) == h0)
    o2 = tmp(); r = h.run("backup", "fakehw", o2, short=1, confirm=None)
    ok("card that reads 128 bytes at most: same backup", r.res and sha(o2) == h0 and "128-byte pieces" in r.err, r.err[-300:])
    for st, code in (("none", "no_card"), ("nocard", "no_card"), ("busy", "busy"), ("noauth", "auth"), ("notready", "not_ready"),
                     ("mute", "not_ready")):
        r = h.run("info", "fakehw", state=st); ok("hw state " + st, r.code == code, r.out)
    r = h.run("info", "fakehw", state="notready"); ok("not ready: no card command, only wake-up reads (PS1 check, open)", r.unanswered == 2, r.unanswered)
    ok("mute: gives up after two unanswered commands", h.run("info", "fakehw", state="mute").unanswered == 2)
    r = h.run("info", "fakehw", state="pro2", kind="third", confirm=None); i = r.res or {}
    ok("pro2 as adaptor: woken and read", (i.get("maker"), i.get("mmce"), i.get("volatile"), i.get("readonly")) == ("mmce", "bridge", True, False)
       and r.ops == 0, r.out[-300:] + r.err[-500:])
    r = h.run("ls", "fakehw", state="pro2", kind="third", confirm=None); ok("pro2 as adaptor: ls", r.res is not None and r.ops == 0, r.out[-300:])
    w = h.copy(); r = w.run("rm", "fakehw", "OLD", "--pre-backup", tmp(), state="pro2", kind="third", confirm=i.get("card_id"))
    ok("pro2 as adaptor: writes", r.res and r.ops > 0 and good("check", w.img)["error_count"] == 0 and "OLD" not in str(good("ls", w.img)), r.out[-300:] + r.err[-300:]); w.drop()
    kf = tmp(); wr(kf, bytes(5000)); r = h.run("sign", "fakehw", kf, tmp(), state="pro2", kind="third", confirm=i.get("card_id"))
    ok("pro2 as adaptor: no signing", r.code == "unsupported" and "plugged in as the adaptor" in r.out + r.err and r.ops == 0, r.out[-300:])
    o1, o2 = tmp(), tmp(); r1 = h.run("backup", "fakehw", o1, kind="third", confirm=None); r2 = h.run("backup", "fakehw", o2, state="pro2", kind="third", confirm=None)
    ok("pro2 as adaptor: backup equals one through the Sony adaptor", r1.res and r2.res and sha(o1) == sha(o2) and r2.unanswered <= 2, (r2.out[-300:], r2.unanswered))
    ok("pro2 as adaptor: backup has the card's spare bytes", sha(o2) == sha(h.img))
    ok("both hw", h.run("copy", "fakehw", "OLD", "fakehw").code == "unsupported" and h.run("verify", "fakehw", "fakehw").code == "unsupported")
    for name, mk in hw_ops().items():
        h = hwcard(); a = mk(h); tr = tmp(); r = h.run(*a, trace=tr); ok("hw " + name, r.res and r.ops > 0, r.out[-300:] + r.err[-300:])
        files = clean("hw " + name, h.img)
        if name != "format" and name != "restore": ok("hw keeps others " + name, want(b"KEEP", FILES[:4]).items() <= files.items())
        if name in ("restore", "format"): ok("pre-backup exact " + name, sha(h.img + ".pre") == h0)
        if name == "format": ok("hw format empty", files == {})
        if name == "restore":
            ok("hw restore equal", good("verify", h.img, _cards["other"])["equal"])
            order = list(dict.fromkeys(int(x) // 16 for x in rd(tr).split() if int(x) // 16 < 1022)); sysb = [b for b in order if b < 2]
            lost = order.index(min(sysb)) if sysb else -1
            ok("restore: superblock/FAT area last", sysb and all(order.index(b) >= len(order) - 8 for b in sysb), order)
            same = h.run("restore", _cards["other"], "fakehw", "--pre-backup", tmp()); ok("restore again writes nothing", same.res and same.res["blocks_written"] == 0 and same.ops == 0)
        ph = [(e["phase"], e["cancellable"]) for e in r.ev if e["ev"] == "progress"]; ok("writes are not cancellable", all(not c for p, c in ph if p == "write") and any(p == "write" for p, _ in ph))

def t_hw_gates():
    for pend in (False, True):
        for name, mk in hw_ops().items():
            base = hwcard()
            if pend:    # power was lost in the middle of an earlier write
                base.run("rm", "fakehw", "KEEP", cut=40); ok("pending journal made", good("info", base.img)["journal"] == "pending")
            h0 = sha(base.img)
            def refused(what, code, *a, **k):
                r = base.run(*a, **k); ok(f"{name} {what}: {code}, zero writes", r.code == code and r.ops == 0 and sha(base.img) == h0, (r.ops, r.out))
                return r
            a = mk(base)
            for c in (None, "", "0" * 16, base.id[:15], base.id + "0", base.id.upper()): refused(f"confirm {c!r}", "confirm", *a, confirm=c)
            refused("other card", "confirm", *a, id=1); refused("no login", "auth", *a, state="noauth")
            ok("gates: no pre-backup left", not os.path.exists(base.img + ".pre"))
            # pulled while reading: at the first reads, and at the 20th or the last read before the first
            # erase or program, whichever comes first (a pending journal is finished early in a write)
            dry = base.copy(); rl = tmp(); dry.run(*mk(dry), rlog=rl); seq = rd(rl).decode().split()
            k = min(20, next((i for i in range(0, len(seq), 2) if seq[i] in ("e", "w")), len(seq)) // 2); dry.drop()
            if os.path.exists(dry.img + ".pre"): os.unlink(dry.img + ".pre")
            for n in sorted({1, 5, k} - {0}): refused(f"pulled at read {n}", "removed", *a, pull_read=n)
            ok("gates: partial pre-backup removed", not os.path.exists(base.img + ".pre"))
            if name in ("restore", "format"):
                refused("without --pre-backup", "usage", *a[:-2]); wr(base.img + ".pre", b"x")
                refused("pre-backup exists", "exists", *a); ok("existing file kept", rd(base.img + ".pre") == b"x"); os.unlink(base.img + ".pre")
                refused("pre-backup impossible", "io", *a[:-1], D + "/nodir/x"); refused("pulled in pre-backup", "removed", *a, pull_read=9000)
                refused("pulled in pre-backup verify", "removed", *a, pull_read=25000); ok("partial removed", not os.path.exists(base.img + ".pre"))
                refused("bad key file", "auth", *a, "--keys", "/nonexistent")
                d = base.copy(); flip(d.img, 5000, 8, 900); hd = sha(d.img); r = d.run(*mk(d)); ok(name + " damaged page: ecc, zero writes", r.code == "ecc" and r.ops == 0 and sha(d.img) == hd and not os.path.exists(d.img + ".pre"), r.out)
            base.drop()
    h = hwcard(); h0 = sha(h.img); i16 = mkimg(16); r = h.run("restore", i16, "fakehw", "--pre-backup", tmp()); ok("geometry: size", r.code == "mismatch" and r.ops == 0)
    for off, v in ((52, 60), (56, 8000), (64, 1021), (68, 1020), (80, 9), (0xd0, 77)):
        for side in ("image", "card"):
            src = tmp(); b = bytearray(rd(_cards["other"] if side == "image" else h.img)); struct.pack_into("<I", b, off, v)
            # recompute the ECC of page 0 by letting the tool convert through raw
            rw = tmp(); wr(rw, b"".join(bytes(b[k:k + 512]) for k in range(0, len(b), 528))); T("convert", rw, src, "--format", "ps2")
            g = HW(src) if side == "card" else h; hg = sha(g.img); r = g.run("restore", _cards["other"] if side == "card" else src, "fakehw", "--pre-backup", tmp())
            ok(f"geometry {side} {off:#x}: refused, zero writes", r.code in ("mismatch", "badfs") and r.ops == 0 and sha(g.img) == hg, r.out[-200:])
            if off == 0xd0 and side == "card": r = g.run("format", "fakehw", "--pre-backup", tmp()); ok("format with bad blocks refused", r.code == "unsupported" and r.ops == 0)
    ok("card never written", sha(h.img) == h0)

def settle(img):
    """Finish the interrupted write the way the next read-write mount would."""
    with _lock:
        if "settle" not in _cards: _cards["settle"] = mkpsu(b"SETTLE", FILES[2:3])
    r = T("import", img, _cards["settle"]); q = T("rm", img, "SETTLE")
    return bool(r.res and q.res) and T("info", img).res["journal"] == "clean", r

def points(total, per=60):
    s = A.step or max(1, total // per); return sorted(set(range(1, total + 1, s)) | set(range(max(1, total - 3), total + 1)) | {1, 2, 3})

def expected(name):
    """What the card must hold afterwards, worked out without asking the tool."""
    OLD, KEEP = want(b"OLD", FILES), want(b"KEEP", FILES[:4])
    return {"import": KEEP | OLD | want(b"FRESH", NEW), "copy": KEEP | OLD | want(b"SRC", NEW), "rm": KEEP, "format": {},
            "overwrite": KEEP | want(b"OLD", NEW), "copy-overwrite": KEEP | want(b"OLD", NEW),
            "restore": OLD | want(b"OTHER", [(b"z", blob(200000, 77))])}[name]

def t_hw_cut():
    OLD, KEEP = want(b"OLD", FILES), want(b"KEEP", FILES[:4])
    for name, mk in hw_ops().items():
        h = hwcard(); r0 = h.run(*mk(h)); total = r0.ops; done = fsck(h.img)[0]; ok(f"{name}: uninterrupted result is right", r0.res and done == expected(name), sorted(done)); h.drop(); pts = points(total); print(f"  {name}: {total} flash operations, {len(pts)} cuts", flush=True)
        def one(n):
            h = hwcard(); r = h.run(*mk(h), cut=n); N = f"{name} cut {n}"
            ok(N + ": removed", r.code == "removed" or (n == total and r.res), r.out[-200:]); ok(N + ": nothing sent afterwards", r.ops == n, r.ops)
            if name in ("restore", "format"): ok(N + ": pre-backup survives", sha(h.img + ".pre") == sha(_cards["c"]))
            if name == "restore":
                x = h.run("restore", _cards["other"], "fakehw", "--pre-backup", tmp(".pre2")); ok(N + ": repeating it succeeds", x.res and good("verify", h.img, _cards["other"])["equal"], x.out[-300:])
                clean(N, h.img); y = h.run("restore", h.img + ".pre", "fakehw", "--pre-backup", tmp(".pre3")); ok(N + ": pre-backup goes back", y.res and fsck(h.img)[0] == OLD | KEEP, y.out[-300:])
            else:
                c = tmp(".ps2"); wr(c, rd(h.img)); s, x = settle(c)
                # A block write is 38 operations; the first and last erase the journal marker. If that erase is torn the marker
                # is unreadable and the core refuses to write (by design, as before). The target is whole then, either way: the
                # card must be consistent as it is, readable, and restorable.
                if n % 38 in (0, 1) and x.code == "ecc":
                    t = HW(h.img); ok(N + ": torn marker: readable", t.run("ls", "fakehw").res and T("info", h.img).res["journal"] == "pending")
                    q = t.run("restore", _cards["other"], "fakehw", "--pre-backup", tmp(".pre")); ok(N + ": torn marker: restorable", q.res and good("verify", t.img, _cards["other"])["equal"], q.out[-200:]); t.drop()
                else: ok(N + ": next mount accepts the card", s, x.out[-300:])
                torn = not s
                f, e, lost = fsck(c); ok(N + ": fsck", not e, e)
                if name == "format": ok(N + ": empty or untouched", f in ({}, OLD | KEEP), list(f))
                else:
                    ok(N + ": other save intact", KEEP.items() <= f.items())
                    o = {k: v for k, v in f.items() if k.startswith("/OLD/")}; new = {k: v for k, v in done.items() if k.startswith("/OLD/")}
                    ok(N + ": old save whole, old or new", o in (OLD, new), sorted(o))
                    for d in ("FRESH", "SRC"):
                        o = {k: v for k, v in f.items() if k.startswith(f"/{d}/")}; ok(N + f": {d} whole or absent", o in ({}, {k: v for k, v in done.items() if k.startswith(f"/{d}/")}), sorted(o))
                y = HW(c); x = y.run(*mk(y)); ok(N + ": can be repeated", x.res or x.code in ("notfound", "exists") or (torn and x.code == "ecc"), x.out[-200:]); y.drop(); os.unlink(c)
            h.drop()
        pool(one, pts)

def t_image_cut():
    """The process dies between two block writes to an image."""
    OLD, KEEP = want(b"OLD", FILES), want(b"KEEP", FILES[:4]); hwcard(); src = mkimg(); good("import", src, mkpsu(b"SRC", NEW))
    po, pf = mkpsu(b"OLD", NEW), mkpsu(b"FRESH", NEW)
    ops = {"import": lambda i: ("import", i, pf), "overwrite": lambda i: ("import", i, po, "--overwrite"), "copy": lambda i: ("copy", src, "SRC", i),
           "copy-overwrite": lambda i: ("copy", src, "SRC", i, "--as", "OLD", "--overwrite"), "rm": lambda i: ("rm", i, "OLD"), "format": lambda i: ("format", i)}
    for name, mk in ops.items():
        i = tmp(); shutil.copy(_cards["c"], i); r0 = run("fake", mk(i)); done = fsck(i)[0]; ok(f"image {name}: uninterrupted result is right", r0.res and done == expected(name), sorted(done))
        def one(n):
            i = tmp(); shutil.copy(_cards["c"], i); r = run("fake", mk(i), env={"FAKE_KILL": str(n)}.items())
            f, e, lost = fsck(i); ok(f"image {name} kill {n}: fsck", not e, e)
            o = {k: v for k, v in f.items() if k.startswith("/OLD/")}
            if name == "format": ok(f"image {name} kill {n}", f in ({}, OLD | KEEP))
            else: ok(f"image {name} kill {n}: saves intact", KEEP.items() <= f.items() and o in (OLD, {k: v for k, v in done.items() if k.startswith("/OLD/")}))
            os.unlink(i); return r.rc == 77
        n = 1
        with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
            while any(list(ex.map(one, range(n, n + 64)))): n += 64

def t_silent_corruption():
    """The medium stores something else and reports success: a result must never vouch for it."""
    base = mkimg(8, "raw"); good("import", base, mkpsu(b"KEEP", FILES[:4])); good("import", base, mkpsu(b"OLD", FILES)); p = mkpsu(b"OLD", NEW); w = want(b"OLD", NEW); seen = []
    def one(x):
        n, at = x; i = tmp(); shutil.copy(base, i); r = run("fake", ("import", i, p, "--overwrite"), env={"FAKE_FLIP": str(n), "FAKE_AT": str(at)}.items()); f = fsck(i)[0]; os.unlink(i)
        if r.res: ok(f"flip {x}: result is true", w.items() <= f.items())
        else: seen.append(r.code)
    pool(one, [(n, at) for n in range(1, 110) for at in (4, 530, 4100, 7000)]); ok("flip: some were caught by the comparison", "mismatch" in seen, set(seen)); print("  ", {c: seen.count(c) for c in set(seen)})

def t_format_order():
    """The root directory's chain runs through several FAT clusters, in both directions."""
    base = mkimg(); gone = [b"A%d" % k for k in range(3)]
    for n in gone: good("import", base, mkpsu(n, [(b"f", blob(1500000, 1))]))
    for k in range(6): good("import", base, mkpsu(b"S%d" % k, [(b"f", blob(300000, k))]))
    good("rm", base, "A0")
    for k in range(9): good("import", base, mkpsu(b"T%d" % k, FILES[:2]))
    b = rd(base); raw = b"".join(b[i:i + 512] for i in range(0, len(b), 528)); ao = struct.unpack_from("<I", raw, 52)[0]
    fat = lambda c: struct.unpack_from("<I", raw, struct.unpack_from("<I", raw, 8192 + c // 256 * 4)[0] * 1024 + c % 256 * 4)[0]
    c, chain = 0, [0]
    while fat(c) != 0xffffffff: c = fat(c) & 0x7fffffff; chain.append(c)
    ok("root chain spans FAT clusters", len({c // 256 for c in chain}) > 2, chain); all_ = fsck(base)[0]
    def one(n):
        i = tmp(); shutil.copy(base, i); r = run("fake", ("format", i), env={"FAKE_KILL": str(n)}.items()); f, e, _ = fsck(i)
        ok(f"format kill {n}: empty or untouched, fsck", not e and f in ({}, all_), e); os.unlink(i); return r.rc == 77
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex: ok("format was interrupted", sum(ex.map(one, range(1, 40))) >= 3)

def t_hw_rebuild():
    """Worst-case format of a damaged card, on the simulated adaptor."""
    h = hwcard(); flip(h.img, 0, 8, 900); flip(h.img, 5000, 8, 900); h0 = sha(h.img); a = lambda h: ("format", "fakehw", "--rebuild", "--pre-backup", h.img + ".pre")
    for c in (None, "", "0" * 16, h.id[:15]): r = h.run(*a(h), confirm=c); ok(f"rebuild confirm {c!r}", r.code == "confirm" and r.ops == 0 and sha(h.img) == h0, r.out)
    r = h.run(*a(h), id=1); ok("rebuild other card", r.code == "confirm" and r.ops == 0 and sha(h.img) == h0)
    r = h.run("format", "fakehw", "--rebuild"); ok("rebuild without pre-backup", r.code == "usage" and r.ops == 0)
    for n in (5, 9000, 25000): r = h.run(*a(h), pull_read=n); ok("rebuild pulled", r.code == "removed" and r.ops == 0 and sha(h.img) == h0, r.out)
    g = hwcard(); r = g.run(*a(g)); ok("rebuild healthy refused", r.code == "unsupported" and r.ops == 0, r.out); g.drop()
    d = h.copy(); r = d.run(*a(d)); total = r.ops; ok("rebuild works", r.res and sha(d.img + ".pre") == h0 and fsck(d.img)[0] == {} and not fsck(d.img)[1], r.out[-300:])
    ok("rebuild leaves no damage", good("check", d.img)["error_count"] == 0)
    def cut(n):
        x = h.copy(); x.run(*a(x), cut=n); y = x.run("format", "fakehw", "--rebuild", "--pre-backup", x.img + ".pre2")
        done = y.res or (y.code == "unsupported" and not fsck(x.img)[1])
        ok(f"rebuild cut {n}: can be finished", done and fsck(x.img)[0] == {} and not fsck(x.img)[1], y.out[-300:]); x.drop()
    pool(cut, range(1, total + 1))      # every one: the last few are the delicate ones

def t_hw_signal():
    for name, mk in hw_ops().items():
        h = hwcard(); r = h.run(*mk(h)); total, reads = r.ops, r.reads; end = fsck(h.img)[0]; ok(name + ": uninterrupted result is right", r.res and end == expected(name)); h.drop(); h0 = sha(_cards["c"])
        def check(N, h, r):
            pre = h.img + ".pre"
            if r.code == "cancelled": ok(N + ": cancelled, card untouched", r.ops == 0 and sha(h.img) == h0 and not os.path.exists(pre), (r.ops, os.path.exists(pre)))
            else: ok(N + ": completed", r.res and fsck(h.img)[0] == end and (name not in ("restore", "format") or sha(pre) == h0), r.out[-200:])
            h.drop(); return r.code == "cancelled"
        def rd_(n): h = hwcard(); return check(f"{name} SIGTERM at read {n}", h, h.run(*mk(h), sig_read=n))
        def op_(n): h = hwcard(); ok(f"{name} SIGTERM at write {n} deferred", not check(f"{name} SIGTERM at write {n}", h, h.run(*mk(h), sig_op=n)))
        with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
            got = list(ex.map(rd_, points(reads, 40))); list(ex.map(op_, points(total, 25)))
        ok(name + ": both outcomes seen", True in got and False in got)
    h = hwcard(); o = tmp()
    for n in (1, 3000, 16384, 16385, 30000):
        r = h.run("backup", "fakehw", o, sig_read=n); ok(f"backup SIGTERM at {n}", r.code == "cancelled" and not os.path.exists(o), r.out[-200:])

def t_hw_fail():
    """A block that cannot be programmed: reported, card stays recoverable, old save kept."""
    tr = tmp()
    for name, mk in hw_ops().items():
        h = hwcard(); h.run(*mk(h), trace=tr); blocks = sorted({int(x) // 16 for x in rd(tr).split()} - {1023, 1022}); h.drop()
        def one(bl):
            h = hwcard(); r = h.run(*mk(h), badblock=bl); ok(f"{name} bad block {bl}: io", r.code in ("io", "mismatch"), r.out[-200:])
            if name in ("restore", "format"): return ok("pre-backup kept", sha(h.img + ".pre") == sha(_cards["c"]))
            s, x = settle(h.img); f, e, _ = fsck(h.img); ok(f"{name} bad block {bl}: old data recoverable", s and not e and want(b"KEEP", FILES[:4]).items() <= f.items(), (x.out[-200:], e))
            h.drop()
        pool(one, blocks[:: max(1, len(blocks) // 12)])

def t_watch():
    h = hwcard(); h0 = sha(h.img); ev = lambda s, **k: (lambda r: ([(e["ev"], e.get("present"), e.get("type")) for e in r.ev if e["ev"] != "adaptors"], r))(h.run("watch", confirm=None, events=s, **k))
    A1, C2, C0 = ("adaptor", True, None), ("card", True, 2), ("card", False, 0); end = ("result", None, None)
    e, r = ev("300:2,900:3,1500:15"); ok("watch remove/insert", e == [A1, C2, C0, C2, end] and r.rc == 0 and r.ops == 0 and r.reads == 0, e)
    e, r = ev("200:15", state="nocard"); ok("watch empty", e == [A1, C0, end], e)
    e, r = ev("200:15", state="notready"); ok("watch not ready", e == [A1, ("card", False, 3), end], e); e, r = ev("200:15", state="ps1"); ok("watch ps1", e == [A1, ("card", True, 1), end], e)
    e, r = ev("200:9,700:15"); ok("watch unplug", e[:4] == [A1, C2, ("adaptor", False, None), C0] and e[-1] == end, e)
    r = h.run("watch", confirm=None, state="busy", term=2.5); e = [(x["ev"], x.get("present"), x.get("type")) for x in r.ev if x["ev"] != "adaptors"]
    ok("watch busy: said, and kept watching", e == [("adaptor", True, None), C0, end] and r.ev[1].get("busy") is True and r.rc == 0, r.out)
    ok("watch touched nothing", sha(h.img) == h0)

def t_two_adaptors():
    """A second adaptor (port 1-2): listed, watched by port, opened by name, copied between."""
    a, b = hwcard(), hwcard().copy(); a0, b0 = sha(a.img), sha(b.img); ID2 = "731f718d5cbb3691"
    two = dict(card2=b.img, id2=1, stats2=b.img + ".st")
    ports = lambda **k: [x["port"] for x in (a.run("adaptors", confirm=None, **k).res or {}).get("adaptors", [])]
    ok("adaptors: two, in port order", ports(**two) == ["1-1", "1-2"]); ok("adaptors: one", ports() == ["1-1"])
    ok("adaptors: only the second", ports(state="none", **two) == ["1-2"]); ok("adaptors: none", ports(state="none") == [])
    r = a.run("adaptors", confirm=None, **two); ok("adaptors: names", [x["name"] for x in r.res["adaptors"]] == ["fakehw@1-1", "fakehw@1-2"], r.out)
    ok("adaptors opens nothing", r.reads == 0 and r.unanswered == 0 and r.ops == 0)
    evall = lambda *x, **k: [(e["ev"], e.get("present"), e.get("type"), e.get("port"), e.get("busy")) for e in a.run("watch", *x, confirm=None, **k).ev]
    ev = lambda *x, **k: [e for e in evall(*x, **k) if e[0] != "adaptors"]
    r = a.run("watch", confirm=None, events="300:9,1200:15", **two)
    ok("watch: the list of ports first", [e.get("ports") for e in r.ev if e["ev"] == "adaptors"][:1] == [["1-1", "1-2"]] and r.ev[0]["ev"] == "adaptors", r.out)
    e = ev(events="1200:15", events2="300:2", state2="nocard", **two)
    ok("watch two: each by port", {x for x in e if x[3] == "1-1"} == {("adaptor", True, None, "1-1", None), ("card", True, 2, "1-1", None)}
       and {x for x in e if x[3] == "1-2"} == {("adaptor", True, None, "1-2", None), ("card", False, 0, "1-2", None)} and e[-1][0] == "result", e)
    e = ev("--skip", "1-1", term=1.5, **two); ok("watch --skip", {x[3] for x in e[:-1]} == {"1-2"} and len(e) == 3, e)
    e = evall("--skip", "1-1,1-2", term=1.5, **two)
    ok("watch --skip all: only the list of ports", e == [("adaptors", None, None, None, None), ("result", None, None, None, None)], e)
    e = ev(term=2.5, state="busy", **two)
    ok("watch: one busy, the other watched", ("adaptor", True, None, "1-1", True) in e and ("card", True, 2, "1-2", None) in e
       and ("adaptor", True, None, "1-2", None) in e, e)
    e = ev(events="300:9,2600:15", **two)
    ok("watch: one unplugged, the other unchanged", ("adaptor", False, None, "1-1", None) in e and ("card", False, 0, "1-1", None) in e
       and not any(x[3] == "1-2" and x[1] is False for x in e), e)
    e = evall(term=1.5, state="none")
    ok("watch: no adaptor has no port", e[:3] == [("adaptors", None, None, None, None), ("adaptor", False, None, None, None), ("card", False, 0, None, None)], e)
    bad("usage", "watch", "--skip", "1-1;x")
    for name in ("fakehw@", "fakehw@1-1/x", "fakehw@" + "1" * 40, "fakehw@1-1 "):
        r = a.run("ls", name, confirm=None, **two); ok("bad adaptor name: " + name, r.code == "usage", r.out[-200:])
    bad("usage", "info", _cards["c"], "--skip", "1-1")
    r = a.run("ls", "fakehw@1-3", confirm=None, **two); ok("no adaptor on that port", r.code == "no_card" and "1-3" in r.out, r.out)
    r = a.run("ls", "fakehw@1-2", confirm=None, state="none", **two)
    st2 = list(map(int, rd(b.img + ".st").split())) if os.path.exists(b.img + ".st") else []
    ok("the second alone, by name", r.res is not None and st2[1:] and st2[1] > 0 and st2[2:] == [0, 0], (r.out[-300:], st2))
    names = lambda r: sorted(x["path"] for x in r.res["entries"]) if r.res else r.out
    ok("first and second are their own cards", names(a.run("ls", "fakehw@1-1", confirm=None, **two)) == names(a.run("ls", "fakehw", confirm=None)), "")
    i1 = a.run("info", "fakehw@1-2", confirm=None, **two).res or {}; ok("second card's ID", i1.get("card_id") == ID2, i1)
    for args, why in ((("copy", "fakehw", "OLD", "fakehw@1-2"), "unnamed"), (("copy", "fakehw@1-1", "OLD", "fakehw@1-1"), "same"),
                      (("verify", "fakehw@1-2", "fakehw@1-2"), "same verify")):
        r = a.run(*args, confirm=ID2, **two); ok("one adaptor as both refused: " + why, r.code == "unsupported", r.out[-200:])
    ok("refusals touched nothing", sha(a.img) == a0 and sha(b.img) == b0)
    r = a.run("verify", "fakehw@1-1", "fakehw@1-2", confirm=None, **two); ok("verify between adaptors", r.res and r.res.get("equal") is True, r.out[-300:])
    r = a.run("copy", "fakehw@1-1", "KEEP", "fakehw@1-2", "--as", "MOVED", confirm=ID2, **two)
    ok("copy between adaptors", r.res is not None, r.out[-300:]); ok("source untouched", sha(a.img) == a0)
    f, e, _ = fsck(b.img); ok("copied onto the second card", not e and {k.replace("/KEEP/", "/MOVED/"): v for k, v in want(b"KEEP", FILES[:4]).items()}.items() <= f.items(), e)
    r = a.run("copy", "fakehw@1-1", "KEEP", "fakehw@1-2", "--as", "MOVED2", confirm=True, **two)
    ok("the second card's ID is checked, not the first's", r.code == "confirm", r.out[-200:])
    o = tmp(); r = a.run("backup", "fakehw@1-2", o, confirm=None, **two); ok("backup of the second", r.res and rd(o) == rd(b.img), r.out[-200:])
    a.drop(); b.drop()

def t_ls_info():
    """ls --info: what info and ls give, in one call."""
    def same(name, src, run=lambda *a: T(*a)):
        a, i, l = run("ls", src, "--info").res or {}, run("info", src).res or {}, run("ls", src).res or {}
        inf = dict(a.get("info") or {}); inf.pop("ev", None); i.pop("ev", None)
        ok("ls --info = info + ls: " + name, inf == i and inf and a.get("entries") == l.get("entries") and a.get("damaged") == l.get("damaged"), (inf, i))
    img = mkimg(); good("import", img, mkpsu())
    same("ps2 image", img)
    p1 = tmp(".mcr"); good("create", p1, "--size", "ps1"); same("ps1 image", p1)
    h = hwcard(); same("hw", "fakehw", lambda *a: h.run(*a, confirm=None)); h.drop()
    blank = tmp(".ps2"); wr(blank, b"\xff" * (16384 * 528))
    r = good("ls", blank, "--info"); ok("ls --info, unformatted: info, no entries", r.get("entries") is None and r["info"]["fault"] == "unformatted", r)
    bad("usage", "info", img, "--info")

def t_icons():
    """icons: icon.sys and the icon it names, per save, as `cat` would give them."""
    sysb = bytearray(blob(964, 11)); sysb[260:324] = b"View.ICO".ljust(64, b"\0")
    named = [(b"icon.sys", bytes(sysb)), (b"view.ico", blob(49082, 4)), (b"x", b"1")]
    img = mkimg()
    for n, files in ((b"ONE", named), (b"TWO", named), (b"NOSYS", [(b"x", b"1")]),
                     (b"BADNAME", [(b"icon.sys", bytes(sysb[:260]) + b"../x".ljust(64, b"\0") + bytes(sysb[324:]))]),
                     (b"SHORT", [(b"icon.sys", b"PS2D" + bytes(100))])):
        good("import", img, mkpsu(n, files))
    out = tmp(); os.mkdir(out); r = good("icons", img, out)
    by = {e["folder"]: e for e in r.get("icons", [])}
    ok("icons: every folder", set(by) == {"ONE", "TWO", "NOSYS", "BADNAME", "SHORT"}, by)
    ok("icons: icon.sys and the icon it names, any case", by["ONE"].get("sys_path") == "ONE/icon.sys" and by["ONE"].get("icon_path") == "ONE/view.ico", by["ONE"])
    for f in ("ONE", "TWO"):
        c1, c2 = tmp(), tmp(); good("cat", img, f + "/icon.sys", c1); good("cat", img, f + "/view.ico", c2)
        ok("icons equal cat: " + f, rd(by[f]["sys_file"]) == rd(c1) and rd(by[f]["icon_file"]) == rd(c2))
    ok("icons: none, a bad name, a short icon.sys", "sys_file" not in by["NOSYS"] and "icon_file" not in by["BADNAME"]
       and "icon_file" not in by["SHORT"] and "sys_file" in by["SHORT"], by)
    only = tmp(); wr(only, b"TWO\nNOPE\nON\n"); out2 = tmp(); os.mkdir(out2)
    r = good("icons", img, out2, "--only", only); ok("icons --only", [e["folder"] for e in r["icons"]] == ["TWO"], r)
    bad("notfound", "icons", img, tmp()); bad("notfound", "icons", img, out2, "--only", tmp()); bad("usage", "ls", img, "--only", only)
    h0 = sha(img); ok("icons wrote nothing to the card", sha(img) == h0)
    # the simulated adaptor: the same, in one login
    h = hwcard(); out3 = tmp(); os.mkdir(out3); r = h.run("icons", "fakehw", out3, confirm=None)
    c = tmp(); good("cat", _cards["c"], "OLD/icon.sys", c)
    e = {x["folder"]: x for x in (r.res or {}).get("icons", [])}
    ok("icons on hw", r.res and rd(e["OLD"]["sys_file"]) == rd(c) and r.ops == 0, r.out[-300:]); h.drop()

def wtmp(b):
    p = tmp(); wr(p, b); return p

def t_put():
    img = mkimg(); good("import", img, mkpsu(b"OPL", [(b"conf_opl.cfg", b"theme=old\r\n"), (b"icon.sys", blob(964, 3))]))
    ent0 = {e["path"]: e for e in good("ls", img)["entries"]}["OPL/conf_opl.cfg"]
    new, other = wtmp(b"theme=new\r\nvmode=1\r\n"), wtmp(b"x" * 3000)
    old_sha = hashlib.sha256(b"theme=old\r\n").hexdigest()
    h0 = sha(img)
    for args, code in ((("put", img, "OPL/conf_opl.cfg", new), "exists"), (("put", img, "OPL/conf_opl.cfg", new, "--overwrite", "--expect-sha", "0" * 64), "mismatch"),
                       (("put", img, "OPL/conf_opl.cfg", new, "--overwrite", "--expect-sha", "none"), "mismatch"), (("put", img, "NOPE/x.cfg", new), "notfound"),
                       (("put", img, "OPL/a/b", new), "usage"), (("put", img, "x.cfg", new), "usage"), (("put", img, "OPL/" + "n" * 40, new), "unsupported"),
                       (("put", img, "OPL", new), "usage"), (("put", img, "OPL/c", D + "/nofile"), "notfound"), (("put", img, "OPL/c", new, "--expect-sha", "12"), "usage")):
        bad(code, *args); ok("put refused, untouched " + code, sha(img) == h0)
    r = good("put", img, "OPL/conf_opl.cfg", new, "--overwrite", "--expect-sha", old_sha)
    ok("put replaced", r["replaced"] and r["verified"] and r["sha256"] == hashlib.sha256(rd(new)).hexdigest(), r)
    files = clean("put", img); ok("put content", files.get("/OPL/conf_opl.cfg") == hashlib.sha256(rd(new)).hexdigest() and "/OPL/icon.sys" in files, files)
    e = {x["path"]: x for x in good("ls", img)["entries"]}
    ok("put keeps attributes and creation time", e["OPL/conf_opl.cfg"]["mode"] == ent0["mode"] and e["OPL/conf_opl.cfg"]["created"] == ent0["created"], (e["OPL/conf_opl.cfg"], ent0))
    ok("no temporary file left", not any("~put" in p for p in e))
    r = good("put", img, "OPL/conf_network.cfg", other, "--expect-sha", "none"); ok("put creates", not r["replaced"])
    ok("new file mode as the PS2 writes it", {x["path"]: x for x in good("ls", img)["entries"]}["OPL/conf_network.cfg"]["mode"] == 0x8497)
    ok("put new file", clean("put new", img).get("/OPL/conf_network.cfg") == hashlib.sha256(b"x" * 3000).hexdigest())
    empty = wtmp(b""); good("put", img, "OPL/empty.cfg", empty); clean("put empty", img)
    big = wtmp(b"y" * (1 << 20 + 1)); bad("unsupported", "put", img, "OPL/big", big)
    h = hwcard(); hw = h.copy(); good("import", hw.img, mkpsu(b"SYS-CONF", [(b"FREEMCB.CNF", b"a=1\r\n")]))
    ok("hw put needs the card id", hw.run("put", "fakehw", "SYS-CONF/FREEMCB.CNF", new, "--overwrite", confirm=None).code == "confirm")
    ok("hw put wrong card", hw.run("put", "fakehw", "SYS-CONF/FREEMCB.CNF", new, "--overwrite", confirm="0" * 16).code == "confirm")
    r = hw.run("put", "fakehw", "SYS-CONF/FREEMCB.CNF", new, "--overwrite", vc=False); ok("hw put", r.res and r.res["replaced"] and r.res["verified"], r.out[-300:])
    r2 = hw.run("put", "fakehw", "SYS-CONF/FREEMCB.CNF", other, "--overwrite", "--no-readback", vc=False); ok("hw put blind", r2.res and r2.res["verified"] is False and r2.reads < r.reads, (r.reads, r2.reads))
    files = clean("hw put", hw.img); ok("hw put content", files.get("/SYS-CONF/FREEMCB.CNF") == hashlib.sha256(b"x" * 3000).hexdigest() and want(b"KEEP", FILES[:4]).items() <= files.items())
    hw.drop()

def t_restore_whole():
    """An image with another layout replaces the whole card only with --whole (FreeMcBoot card images use the
    console's own layout, which differs from what create makes)."""
    import struct as st_
    src = mkimg(fmt="raw"); good("import", src, mkpsu(b"SRC", NEW))
    raw = bytearray(rd(src)); end = st_.unpack_from("<I", raw, 56)[0]
    st_.pack_into("<I", raw, 56, end - 40)             # alloc_end: same files, another layout
    wr(src, bytes(raw)); clean("other layout image", src)
    other = mkimg(fmt="raw"); good("import", other, mkpsu(b"OTHER", FILES[:3])); h0 = sha(other)
    bad("mismatch", "restore", src, other, "--pre-backup", tmp())
    ok("whole: refused without it, untouched", sha(other) == h0)
    bad("usage", "info", other, "--whole")
    r = good("restore", src, other, "--pre-backup", tmp(), "--whole")
    ok("whole restore", r["verified"] and r["blocks_written"] > 0, r)
    ok("whole: the card is the image, byte for byte", sha(other) == sha(src))
    clean("whole", other)
    h = hwcard().copy()
    r = h.run("restore", src, "fakehw", "--pre-backup", tmp(), "--whole")
    ok("hw whole restore", r.res and r.res["verified"], r.out[-300:])
    ok("hw whole: card equals the image", good("verify", h.img, src)["equal"])
    clean("hw whole", h.img); h.drop()

def t_blind_and_file_verify():
    h = hwcard(); h0 = sha(h.img); pages = os.path.getsize(h.img) // 528
    o1, o2 = tmp(), tmp()
    a = h.run("backup", "fakehw", o1, confirm=None, vc=False); b = h.run("backup", "fakehw", o2, "--verify-card", confirm=None)
    ok("verify by file: one reading of the card", a.res and a.res["verified"] and a.res["verified_by"] == "file" and a.reads < b.reads, (a.reads, b.reads))
    ok("verify by card: two readings", b.res and b.res["verified_by"] == "card" and b.reads >= 2 * pages, b.reads)
    ok("both backups exact", sha(o1) == h0 and sha(o2) == h0 and a.res["sha256"] == h0)
    n = h.run("backup", "fakehw", tmp(), "--no-verify", confirm=None, vc=False); ok("no verify", n.res and not n.res["verified"] and n.res["verified_by"] == "")
    for name, mk in hw_ops().items():
        h1, h2 = hwcard().copy(), hwcard().copy()
        r1, r2 = h1.run(*mk(h1), vc=False), h2.run(*mk(h2), "--no-readback", vc=False)
        ok("blind " + name, r2.res and r2.res.get("verified", False) is False and r1.res.get("verified", True) is True, r2.out[-300:])
        ok("blind reads less " + name, r2.reads < r1.reads, (r1.reads, r2.reads))
        ok("blind same card " + name, clean("a " + name, h1.img) == clean("b " + name, h2.img))
        clean("blind " + name, h2.img); h1.drop(); h2.drop()

# ---- what a PS2 makes of a card (Sony's mcman) -------------------------
def t_ps2_rules():
    base = mkimg(8, "raw"); good("import", base, mkpsu(files=FILES[:3])); b0 = rd(base); B = 8192
    ao = struct.unpack_from("<I", b0, 52)[0]; root = ao * 1024
    def img(edit, fmt="raw"):
        b = bytearray(b0); edit(b); p = tmp("." + fmt); wr(p, b)
        if fmt == "raw": return p
        q = tmp(".ps2"); good("convert", p, q, "--format", "ps2"); return q
    def ver(v): return lambda b: b.__setitem__(slice(28, 35), v)
    # version 1.0: unformatted to a PS2; read, never written; a quick format refuses, a rebuild mends it
    p = img(ver(b"1.0.0.0")); h = sha(p)
    c = good("check", p); ok("v1.0 check", any("version 1.0" in e for e in c["errors"]), c)
    ok("v1.0 still readable", len(good("ls", p)["entries"]) >= 1)
    bad("badfs", "import", p, mkpsu(b"NEW")); bad("badfs", "format", p); ok("v1.0 untouched", sha(p) == h)
    good("format", p, "--rebuild"); ok("v1.0 rebuilt", good("check", p)["errors"] == [] and rd(p)[28:35] == b"1.2.0.0")
    # the second root entry must be ".."
    p = img(lambda b: b.__setitem__(slice(root + 512 + 64, root + 512 + 67), b".x\0")); h = sha(p)
    c = good("check", p); ok("root .. check", any('".."' in e for e in c["errors"]), c)
    ok("root .. still readable", len(good("ls", p)["entries"]) >= 1)
    bad("badfs", "import", p, mkpsu(b"NEW")); ok("root .. untouched", sha(p) == h)
    good("format", p); ok("root .. formatted", good("check", p)["errors"] == [])
    p = img(lambda b: b.__setitem__(slice(root + 64, root + 66), b".a")); ok("root . exact", any('".."' in e for e in good("check", p)["errors"]))
    # version 1.1 with alloc_end counted from cluster 0
    def v11(b): ver(b"1.1.0.0")(b); struct.pack_into("<I", b, 56, 8 * 1022)
    p = img(v11); i = good("info", p); ok("v1.1 alloc_end corrected", i["alloc_end"] == 8 * 1022 - ao, i["alloc_end"])
    ok("v1.1 check clean", good("check", p)["errors"] == []); good("import", p, mkpsu(b"NEW")); c = good("check", p)   # test/fsck.py does not know the 1.1 rule
    ok("v1.1 import check clean", c["errors"] == [] and c["lost_clusters"] == 0, c)
    p = img(lambda b: (ver(b"1.2.0.0")(b), struct.pack_into("<I", b, 56, 8 * 1022))); ok("v1.2 alloc_end kept", good("info", p)["alloc_end"] == 8192 - ao)
    # "erases to zeroes" comes from the card, not the superblock: marks of zero are a finished copy of block 0
    def zero_marks(b):
        b[0x151] = 0x3b; b[1023 * B:1024 * B] = b[0:B]; b[1022 * B:1023 * B] = bytes(B)
    p = img(zero_marks); ok("image: superblock says zeroes, journal clean", good("info", p)["journal"] == "clean" and good("check", p)["errors"] == [])
    h = HW(img(zero_marks, "ps2")); r = h.run("info", "fakehw", confirm=None)
    ok("hw: the card erases to ff, so zero marks are pending", r.res and r.res["journal"] == "pending", r.out[-300:])
    r = h.run("check", "fakehw", confirm=None); ok("hw check: pending, no errors", r.res and r.res["journal"] == "pending" and r.res["errors"] == [], r.out[-300:]); h.drop()
    h = HW(img(lambda b: b, "ps2")); r = h.run("info", "fakehw", confirm=None); ok("hw: normal card clean", r.res and r.res["journal"] == "clean", r.out[-300:]); h.drop()
    # warnings: where a PS2 would see the card differently
    ok("no warnings on a normal card", good("check", base)["warnings"] == [])
    p = img(lambda b: struct.pack_into("<I", b, 48, 8192 - 512)); w = good("check", p)["warnings"]
    ok("warning: size", any("different size" in x for x in w), w)
    h = HW(img(lambda b: b, "ps2")); r = h.run("check", "fakehw", confirm=None, ppb=32)
    ok("warning: erase block size", r.res and any("erase block" in x for x in r.res.get("warnings", [])), r.out[-300:]); h.drop()
    def lost0(b):
        b[1023 * B:1024 * B] = b[0:B]; m = struct.pack("<I", 1 << 31) + bytes(508); b[1022 * B:1022 * B + 512] = m; b[1022 * B + 512:1022 * B + 1024] = m
    p = img(lost0, "ps2"); flip(p, 0, 0, 1, 2, 9, 17, 33)
    c = good("check", p); ok("warning: page 0 from the journal", any("page 0" in x for x in c["warnings"]) and c["journal"] == "pending", c)

# ---- live signals, real binary, image files ---------------------------
def t_signal_image():
    img = mkimg(128); o = tmp()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        p = subprocess.Popen([D + "/ps3mca-cli", "backup", img, o], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"HOME": D + "/home"})
        p.stdout.readline(); p.send_signal(s); out = p.communicate(timeout=60)[0].decode().splitlines()
        ok(f"backup cancelled by {s.name}", json.loads(out[-1]).get("code") == "cancelled" and p.returncode == 1 and not os.path.exists(o), out[-1:])
    p = subprocess.Popen([D + "/ps3mca-cli", "backup", img, o], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"HOME": D + "/home"})
    ts = [time.time() for l in p.stdout]; p.wait(); ok("progress rate", len(ts) < 12 * (ts[-1] - ts[0]) + 8, len(ts)); os.unlink(o)
    p = subprocess.Popen([D + "/ps3mca-cli", "import", mkimg(), mkpsu()], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"HOME": D + "/home"})
    p.stdout.close(); p.wait(); ok("closed stdout does not stop a write", p.returncode == 0, p.returncode)

try:
    build()
    for name, fn in [(k, v) for k, v in list(globals().items()) if k.startswith("t_") and callable(v)]:
        if A.k and A.k not in name: continue
        c, f, t = count, len(fails), time.time(); print("==", name, flush=True); fn()
        print(f"   {count - c} checks, {len(fails) - f} failed, {time.time() - t:.0f}s", flush=True)
finally:
    shutil.rmtree(D, ignore_errors=True)
print(f"RESULT: {'all passed' if not fails else 'FAILURES'} ({count} checks, {len(fails)} failed)")
sys.exit(bool(fails))
