#!/usr/bin/env python3
"""SD cards (a microSD in an MC2SIO or MX4SIO, through the adaptor one byte at a time): sd-info, sd-ls and sd-get
on disk images made by mkfs.fat/mtools (FAT12, FAT16, FAT32; whole card, MBR and GPT) and on exFAT images built
here and checked by fsck.exfat; then the same through the simulated adaptor (FAKE_STATE=sd). Never hardware."""
import hashlib, itertools, json, os, random, shutil, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); D = tempfile.mkdtemp(prefix="sdtest."); n_ = itertools.count(); fails, count = [], 0
def ok(n, c, info=""):
    global count
    count += 1
    if not c: fails.append(n); print("  FAIL:", n, str(info)[:500], flush=True)
    return c
for t in ("mkfs.fat", "mcopy", "mmd", "mkfs.exfat", "fsck.exfat", "sfdisk"):
    if not shutil.which(t): sys.exit(f"needs {t}")
usb = [x for x in subprocess.check_output(["pkg-config", "--cflags", "libusb-1.0"], text=True).split()]
san = "-g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -std=gnu11 -pthread -Wall -Wextra".split()
src = [f"{HERE}/../src/{x}.c" for x in "tool ps3mca_backend ecc superblock ps2fs_core sha256 ps1fs file_backend".split()]
subprocess.check_call(["gcc", *san, *usb, '-DHW_SRC="fakehw"', *src, HERE + "/fake_usb.c", "-o", D + "/fake"])
os.mkdir(D + "/home")
def T(*a, **env):
    a = [str(x) for x in a]
    e = {"HOME": D + "/home", "PATH": os.environ["PATH"], "ASAN_OPTIONS": "detect_leaks=0", "MTOOLS_SKIP_CHECK": "1",
         **{k: str(v) for k, v in env.items()}}
    p = subprocess.run([D + "/fake", *a], capture_output=True, env=e, timeout=300, stdin=subprocess.DEVNULL)
    ev = [json.loads(x) for x in p.stdout.decode().splitlines()]; r = ev[-1] if ev else {"ev": "none"}
    err = p.stderr.decode(errors="replace")
    if "Sanitizer" in err or "runtime error" in err or p.returncode not in (0, 1): ok("sane " + " ".join(a), False, err[-800:])
    r["_progress"] = [x for x in ev if x.get("ev") == "progress"]
    return r
def HW(*a, sdimg, **env): return T(*a, FAKE_STATE="sd", FAKE_CARD=sdimg, **env)
def tmp(x=""): return f"{D}/t{next(n_)}{x}"
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def tree(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        for f in fn: out[os.path.relpath(os.path.join(dp, f), root)] = sha(os.path.join(dp, f))
        for d in dn: out[os.path.relpath(os.path.join(dp, d), root) + "/"] = None
    return out
rnd = random.Random(7)
# the files every image holds
SRC = D + "/src"
FILES = {"OPL/CFG/conf_opl.cfg": b"hello\n", "OPL/CFG/a long name with spaces.bin": rnd.randbytes(5000),
         "DVD/SLUS_123.45.Some Game.iso": rnd.randbytes(70000), "short.txt": b"x\n", "Ünïcödé ✓.txt": b"utf\n",
         "VMC/empty.bin": b"", "deep/a/b/c/d/leaf.dat": rnd.randbytes(1500)}
for p, d in FILES.items():
    os.makedirs(os.path.dirname(os.path.join(SRC, p)) or SRC, exist_ok=True); open(os.path.join(SRC, p), "wb").write(d)

def fat_image(fat, mb, part=None):
    """part: None (whole card), "mbr" or "gpt" (a partition starting at 2048)."""
    vol = tmp(".vol"); open(vol, "wb").truncate(mb << 20)
    subprocess.check_call(["mkfs.fat", "-F", str(fat), "-n", f"SD{fat}", vol], stdout=subprocess.DEVNULL)
    for top in sorted(os.listdir(SRC)):
        subprocess.check_call(["mcopy", "-s", "-i", vol, os.path.join(SRC, top), "::/"], env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
    if not part: return vol
    img = tmp(".img"); open(img, "wb").truncate((mb << 20) + (4 << 20))
    t = {"mbr": "label: dos\nstart=2048, type=c\n", "gpt": "label: gpt\nstart=2048, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\n"}[part]
    subprocess.run(["sfdisk", "-q", img], input=t.encode(), check=True, stdout=subprocess.DEVNULL)
    with open(img, "r+b") as f, open(vol, "rb") as v: f.seek(2048 * 512); f.write(v.read())
    return img

# ---- exFAT, built here (no tool copies files into one without mounting it) ----
def up(s): return "".join(c.upper() if len(c.upper()) == 1 else c for c in s)
def exfat_image(mb=64):
    img = tmp(".exfat"); open(img, "wb").truncate(mb << 20)
    subprocess.check_call(["mkfs.exfat", "-L", "EXSD", "-c", "4K", img], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    d = bytearray(open(img, "rb").read())
    fat, heap, ncl, root = (struct.unpack_from("<I", d, o)[0] for o in (80, 88, 92, 96)); spc = 1 << d[109]; cs = spc * 512
    cl = lambda c: (heap + (c - 2) * spc) * 512
    bitmap = next(struct.unpack_from("<IQ", d, cl(root) + i + 20) for i in range(0, cs, 32) if d[cl(root) + i] == 0x81)
    nxt = [max(c for c in range(2, ncl + 2) if d[cl(bitmap[0]) + (c - 2) // 8] >> ((c - 2) % 8) & 1) + 1]
    def alloc(n, chain):
        first = nxt[0]; nxt[0] += n
        for c in range(first, first + n):
            d[cl(bitmap[0]) + (c - 2) // 8] |= 1 << ((c - 2) % 8)
            if chain: struct.pack_into("<I", d, fat * 512 + c * 4, c + 1 if c < first + n - 1 else 0xFFFFFFFF)
        return first
    def entries(name, attr, first, size, contig):
        u = name.encode("utf-16-le"); n = len(u) // 2; parts = [u[i:i + 30] for i in range(0, len(u), 30)]
        h = 0
        for c in up(name).encode("utf-16-le"): h = (((h & 1) << 15) | (h >> 1)) + c & 0xFFFF
        e = bytearray(32 * (2 + len(parts)))
        e[0] = 0x85; e[1] = 1 + len(parts); struct.pack_into("<H", e, 4, attr)
        struct.pack_into("<IIi", e, 8, 0x5A215A21, 0x5A215A21, 0x5A215A21)          # 2025-01-01 11:09:42
        e[32] = 0xC0; e[33] = 1 | (2 if contig else 0); e[35] = n; struct.pack_into("<H", e, 36, h)
        struct.pack_into("<QIIQ", e, 40, size, 0, first, size)
        for k, p in enumerate(parts): e[64 + 32 * k] = 0xC1; e[64 + 32 * k + 2:64 + 32 * k + 2 + len(p)] = p
        s = 0
        for i, b in enumerate(e):
            if i not in (2, 3): s = (((s & 1) << 15) | (s >> 1)) + b & 0xFFFF
        struct.pack_into("<H", e, 2, s); return bytes(e)
    def write_dir(first, nclus, body):
        assert len(body) <= nclus * cs; d[cl(first):cl(first) + len(body)] = body
    def add(dirc, dirn, path, at):                    # files and folders of SRC/path into a directory at cluster dirc
        body = bytearray(at)
        for name in sorted(os.listdir(os.path.join(SRC, path))):
            full = os.path.join(SRC, path, name)
            if os.path.isdir(full):
                sub = alloc(1, False); write_dir(sub, 1, add(sub, 1, os.path.join(path, name), b""))
                body += entries(name, 0x10, sub, cs, True)
            else:
                data = open(full, "rb").read(); n = -(-len(data) // cs)
                chain = len(data) > 20000                  # big ones by the FAT, small ones contiguous
                first = alloc(n, chain) if n else 0
                d[cl(first):cl(first) + len(data)] = data if n else b""
                body += entries(name, 0x20, first, len(data), n > 0 and not chain)
        return bytes(body)
    used = next(i for i in range(0, cs, 32) if d[cl(root) + i] == 0)
    body = add(root, 1, "", bytes(d[cl(root):cl(root) + used]))
    write_dir(root, 1, body)
    open(img, "wb").write(d)
    return img

def check_image(label, img, fs, want_label, run=T, **kw):
    i = run("sd-info", img if run is T else "fakehw", **kw)
    ok(f"{label}: info", i.get("ev") == "result" and i.get("fs") == fs and i.get("label") == want_label, i)
    s = lambda p: run("sd-ls", img if run is T else "fakehw", p, **kw)
    top = s("/"); names = {e["name"]: e for e in top.get("entries", [])}
    ok(f"{label}: top folder", set(names) == {"OPL", "DVD", "short.txt", "Ünïcödé ✓.txt", "VMC", "deep"} and names["OPL"]["dir"]
       and names["short.txt"]["size"] == 2, top)
    c = s("/opl/cfg")
    ok(f"{label}: names any case, long names", {e["name"]: e["size"] for e in c.get("entries", [])} ==
       {"conf_opl.cfg": 6, "a long name with spaces.bin": 5000}, c)
    ok(f"{label}: file is not a folder", s("/short.txt").get("code") == "unsupported")
    ok(f"{label}: missing", s("/nope").get("code") == "notfound" and s("/OPL/nope/x").get("code") == "notfound")
    ok(f"{label}: no ..", s("/OPL/..").get("code") == "usage")
    o = tmp(); r = run("sd-get", img if run is T else "fakehw", "/", o, **kw)
    ok(f"{label}: whole card copied", r.get("ev") == "result" and r.get("files") == len(FILES) and tree(o) == tree(SRC), (r, set(tree(o)) ^ set(tree(SRC))))
    ok(f"{label}: progress to the end", r["_progress"] and r["_progress"][-1]["done"] == r["_progress"][-1]["total"] == sum(map(len, FILES.values())))
    f = tmp(); r = run("sd-get", img if run is T else "fakehw", "/DVD/SLUS_123.45.Some Game.iso", f, **kw)
    ok(f"{label}: one file", r.get("ev") == "result" and open(f, "rb").read() == FILES["DVD/SLUS_123.45.Some Game.iso"], r)
    r = run("sd-get", img if run is T else "fakehw", "/short.txt", f, **kw)
    ok(f"{label}: never over a file", r.get("code") == "exists" and open(f, "rb").read() == FILES["DVD/SLUS_123.45.Some Game.iso"], r)
    return i

for fat, mb in ((12, 4), (16, 32), (32, 64)):
    check_image(f"FAT{fat}", fat_image(fat, mb), f"FAT{fat}", f"SD{fat}")
for part in ("mbr", "gpt"):
    i = check_image(f"FAT32 {part}", fat_image(32, 64, part), "FAT32", "SD32")
    ok(f"FAT32 {part}: partition found", i.get("partition_start") == 2048, i)
ex = exfat_image()
p = subprocess.run(["fsck.exfat", "-n", ex], capture_output=True, text=True)
ok("exFAT image is sound (fsck.exfat)", p.returncode == 0, p.stdout + p.stderr)
check_image("exFAT", ex, "exFAT", "EXSD")

# ---- damaged and hostile images ----
img = fat_image(16, 32); d = bytearray(open(img, "rb").read())
bs = d[:512]; rsvd, nf, fsz = struct.unpack_from("<H", bs, 14)[0], bs[16], struct.unpack_from("<H", bs, 22)[0]
rootents = struct.unpack_from("<H", bs, 17)[0]; root = (rsvd + nf * fsz) * 512; heap = root + rootents * 32; spc = bs[13]
iso = next(i for i in range(0, 1 << 20, 32) if d[heap + i + 11] == 0x20 and struct.unpack_from("<I", d, heap + i + 28)[0] == 70000)
first = struct.unpack_from("<H", d, heap + iso + 26)[0]
def damaged(fn):
    x = bytearray(d); fn(x); p = tmp(".img"); open(p, "wb").write(x); return p
loop = damaged(lambda x: struct.pack_into("<H", x, rsvd * 512 + first * 2, first))
r = T("sd-get", loop, "/DVD/SLUS_123.45.Some Game.iso", tmp())
ok("FAT loop refused", r.get("code") == "badfs", r)
far = damaged(lambda x: struct.pack_into("<H", x, rsvd * 512 + first * 2, 0xFFF0 - 1))
r = T("sd-get", far, "/DVD/SLUS_123.45.Some Game.iso", tmp()); ok("cluster past the end refused", r.get("code") == "badfs", r)
big = damaged(lambda x: struct.pack_into("<I", x, heap + iso + 28, 0xFFFFFFF0))
r = T("sd-get", big, "/DVD/SLUS_123.45.Some Game.iso", tmp()); ok("size past the card refused", r.get("code") == "badfs", r)
slash = damaged(lambda x: x.__setitem__(slice(root, root + 11), b"A/B     TXT"))
r = T("sd-ls", slash, "/"); ok("a / in a name is not a path", all("/" not in e["name"] for e in r.get("entries", [])) and r.get("ev") == "result", r)
o = tmp(); r = T("sd-get", slash, "/", o)
ok("copying it stays inside", r.get("ev") == "result" and all(not os.path.relpath(os.path.join(dp, f), o).startswith("..")
   for dp, _, fs in os.walk(o) for f in fs), r)
for what, b in (("blank", bytes(1 << 20)), ("random", rnd.randbytes(1 << 20)), ("tiny", b"x" * 100)):
    p = tmp(); open(p, "wb").write(b); r = T("sd-info", p); ok(f"{what} image refused", r.get("code") in ("badfs", "unsupported", "io"), r)
r = T("sd-info", tmp()); ok("missing image", r.get("code") == "notfound", r)
for n in range(0, 512, 3):         # every byte of the boot sector broken in turn: refused or read, never a crash
    x = bytearray(d[:1 << 20]); x[n] ^= 0xFF; p = tmp(); open(p, "wb").write(x); T("sd-ls", p, "/"); os.unlink(p)

# ---- through the simulated adaptor ----
img = fat_image(32, 64, "mbr")
i = check_image("adaptor", img, "FAT32", "SD32", run=HW, sdimg=img)
ok("adaptor: card details", i.get("kind") == "hw" and i.get("product") == "FAKE1" and i.get("sdhc") is True, i)
st = tmp(); r = HW("sd-ls", "fakehw", "/OPL/CFG", sdimg=img, FAKE_SDFLIP=2, FAKE_SDREADS=st)
ok("adaptor: a byte arriving wrong is read again", r.get("ev") == "result" and len(r["entries"]) == 2, r)
r = HW("sd-info", "fakehw", sdimg=img, FAKE_SDMUTE=1); ok("adaptor: nothing answering", r.get("code") == "no_card", r)
r = T("sd-info", "fakehw", FAKE_CARD=img, FAKE_STATE="none"); ok("adaptor: none plugged in", r.get("code") == "no_card", r)
card = tmp(); T("create", card, "--size", 8, "--format", "ps2")
r = T("sd-info", "fakehw", FAKE_CARD=card, FAKE_KIND="sony"); ok("adaptor: a memory card is refused", r.get("code") == "unsupported", r)
r = HW("info", "fakehw", sdimg=img); ok("adaptor: card commands see no card", r.get("code") == "no_card", r)
st = tmp(); r = HW("sd-ls", "fakehw", "/", sdimg=img, FAKE_SDREADS=st)
ok("adaptor: the top folder in a few sectors", r.get("ev") == "result" and int(open(st).read().split()[0]) <= 12, (r, open(st).read()))
# ---- writing: sd-put, sd-mkdir, sd-rm ----
def fsck(img, fs):
    """(clean, output): fsck.fat or fsck.exfat, reading only. For a partitioned image, the volume is copied out."""
    vol, start = img, 0
    if fs != "exFAT" or True:
        d = open(img, "rb").read(512)
        if d[510:512] == b"\x55\xaa" and d[3:11] not in (b"EXFAT   ",) and d[0] not in (0xEB, 0xE9):
            e = d[446:462]
            start = 2048 if e[4] == 0xEE else int.from_bytes(e[8:12], "little")
    if start:
        vol = tmp(".vol")
        with open(img, "rb") as f, open(vol, "wb") as o:
            f.seek(start * 512); o.write(f.read())
    p = subprocess.run(["fsck.exfat" if fs == "exFAT" else "fsck.fat", "-n", vol], capture_output=True, text=True)
    return p.returncode == 0, p.stdout + p.stderr

def write_suite(label, img, fs, run=T, card=None, **kw):
    tgt = img if run is T else "fakehw"
    R = (lambda *a, **e: run(*a, **kw, **e)) if run is T else (lambda *a, **e: run(*a, sdimg=card, **kw, **e))
    cid = R("sd-info", tgt).get("card_id")
    ok(f"{label} w: card id", isinstance(cid, str) and len(cid) == 16)
    W = lambda *a, **e: R(*a, "--confirm-id", cid, **e)
    want = dict(FILES)
    def put(path, data, over=False):
        f = tmp(); open(f, "wb").write(data); r = W("sd-put", tgt, path, f, *(["--overwrite"] if over else []))
        if r.get("ev") == "result": want[path.lstrip("/")] = data
        return r
    r = put("/NEW.TXT", b"A" * 100); ok(f"{label} w: new short name", r.get("ev") == "result" and r.get("replaced") is False, r)
    r = put("/OPL/CFG/Ünïcödé long name ✓.cfg", b"uni\r\n"); ok(f"{label} w: new long name", r.get("ev") == "result", r)
    big = rnd.randbytes(150000)
    for n, data in (("bigger", big), ("smaller", rnd.randbytes(3000)), ("empty", b""), ("again", rnd.randbytes(5000))):
        r = put("/DVD/SLUS_123.45.Some Game.iso", data, True); ok(f"{label} w: replace {n}", r.get("ev") == "result" and r.get("replaced") is True, r)
    h = open(img if run is T else card, "rb").read()
    r = put("/NEW.TXT", b"B", False); ok(f"{label} w: never over without --overwrite", r.get("code") == "exists" and open(img if run is T else card, "rb").read() == h, r)
    f = tmp(); open(f, "wb").write(b"x")
    r = R("sd-put", tgt, "/x.txt", f, "--confirm-id", "0" * 16); ok(f"{label} w: wrong card refused", r.get("code") == "confirm" and open(img if run is T else card, "rb").read() == h, r)
    r = R("sd-put", tgt, "/x.txt", f); ok(f"{label} w: no card id refused", r.get("code") == "confirm", r)
    for bad in ("a:b.txt", "trail.", "sp ", "q?.txt"):
        r = W("sd-put", tgt, "/" + bad, f); ok(f"{label} w: name {bad!r} refused", r.get("code") == "unsupported", r)
    r = W("sd-put", tgt, "/nope/x.txt", f); ok(f"{label} w: missing folder", r.get("code") == "notfound", r)
    r = W("sd-put", tgt, "/OPL", f, "--overwrite"); ok(f"{label} w: not over a folder", r.get("code") == "exists", r)
    r = W("sd-mkdir", tgt, "/NEWDIR"); ok(f"{label} w: mkdir", r.get("ev") == "result", r)
    want["NEWDIR/"] = None
    r = W("sd-mkdir", tgt, "/newdir"); ok(f"{label} w: mkdir any case exists", r.get("code") == "exists", r)
    for i in range(3):
        put(f"/NEWDIR/file {i}.bin", rnd.randbytes(700 * i))
    W("sd-mkdir", tgt, "/NEWDIR/sub"); want["NEWDIR/sub/"] = None
    r = W("sd-rm", tgt, "/NEWDIR"); ok(f"{label} w: folder with things in refused", r.get("code") == "notempty", r)
    r = W("sd-rm", tgt, "/NEWDIR/sub"); ok(f"{label} w: rm empty folder", r.get("ev") == "result", r); want.pop("NEWDIR/sub/")
    r = W("sd-rm", tgt, "/short.txt"); ok(f"{label} w: rm file", r.get("ev") == "result", r); want.pop("short.txt")
    r = W("sd-rm", tgt, "/short.txt"); ok(f"{label} w: rm missing", r.get("code") == "notfound", r)
    o = tmp(); R("sd-get", tgt, "/", o)
    got = tree(o)
    exp = {k: (hashlib.sha256(v).hexdigest() if v is not None else None) for k, v in want.items() if not k.endswith("/")}
    files_got = {k: v for k, v in got.items() if not k.endswith("/")}
    ok(f"{label} w: every file as written", files_got == exp, (set(files_got.items()) ^ set(exp.items())))
    ok(f"{label} w: folders", {k for k in got if k.endswith("/")} >= {"NEWDIR/", "OPL/", "OPL/CFG/"} and "NEWDIR/sub/" not in got)
    c, out = fsck(img if run is T else card, fs); ok(f"{label} w: fsck clean", c, out[-800:])
    if fs != "exFAT" and run is T and " " not in label:      # mtools: whole-card images only
        p = subprocess.run(["mtype", "-i", img, "::/DVD/SLUS_123.45.Some Game.iso"], capture_output=True, env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
        ok(f"{label} w: mtools reads the same", p.stdout == want["DVD/SLUS_123.45.Some Game.iso"], len(p.stdout))
    # a folder that has to grow: names long enough to need several entries each
    W("sd-mkdir", tgt, "/GROW")
    for i in range(45):
        put(f"/GROW/a rather long file name number {i:03d}.cfg", b"%d" % i)
    l = R("sd-ls", tgt, "/GROW")
    ok(f"{label} w: folder grew", len(l.get("entries", [])) == 45, len(l.get("entries", [])))
    c, out = fsck(img if run is T else card, fs); ok(f"{label} w: fsck clean after growing", c, out[-800:])

for fat, mb, extra in ((12, 4, []), (16, 32, ["-s", "1"]), (32, 64, [])):
    img = fat_image(fat, mb)
    if extra:                                       # small clusters, so folders must grow
        vol = tmp(".vol"); open(vol, "wb").truncate(mb << 20)
        subprocess.check_call(["mkfs.fat", "-F", str(fat), *extra, "-n", f"SD{fat}", vol], stdout=subprocess.DEVNULL)
        for top in sorted(os.listdir(SRC)):
            subprocess.check_call(["mcopy", "-s", "-i", vol, os.path.join(SRC, top), "::/"], env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
        img = vol
    write_suite(f"FAT{fat}", img, f"FAT{fat}")
write_suite("FAT32 gpt", fat_image(32, 64, "gpt"), "FAT32")
ex = exfat_image(); write_suite("exFAT", ex, "exFAT")
card = fat_image(32, 64, "mbr"); write_suite("adaptor FAT32", card, "FAT32", run=HW, card=card)
card = exfat_image(); write_suite("adaptor exFAT", card, "exFAT", run=HW, card=card)

# faults through the adaptor
card = fat_image(32, 64, "mbr"); h = sha(card)
cid = HW("sd-info", "fakehw", sdimg=card)["card_id"]; f = tmp(); open(f, "wb").write(rnd.randbytes(9000))
r = HW("sd-put", "fakehw", "/ro.bin", f, "--confirm-id", cid, sdimg=card, FAKE_SDRO=1)
ok("adaptor w: write-protected", r.get("code") == "readonly" and sha(card) == h, r)
r = HW("sd-put", "fakehw", "/bad.bin", f, "--confirm-id", cid, sdimg=card, FAKE_SDBAD=3)
o = tmp(); HW("sd-get", "fakehw", "/bad.bin", o, sdimg=card)
ok("adaptor w: a sector stored wrongly is written again", r.get("ev") == "result" and open(o, "rb").read() == open(f, "rb").read(), r)
# power lost at every write of a replacement and of a new file: the old contents or the new, never a broken card
for what, path, over in (("replace", "/DVD/SLUS_123.45.Some Game.iso", True), ("new", "/OPL/CFG/brand new long name.cfg", False)):
    base = fat_image(32, 64, "mbr"); cid = HW("sd-info", "fakehw", sdimg=base)["card_id"]
    st = tmp(); c0 = tmp(); command = ["sd-put", "fakehw", path, f, "--confirm-id", cid] + (["--overwrite"] if over else [])
    shutil.copy(base, c0); HW(*command, sdimg=c0, FAKE_SDREADS=st); total = int(open(st).read().split()[1])
    old = FILES.get(path.lstrip("/"))
    bad = []
    for k in range(1, total + 1):
        c = tmp(); shutil.copy(base, c)
        r = HW(*command, sdimg=c, FAKE_SDCUT=k)
        o = tmp(); g = HW("sd-get", "fakehw", path, o, sdimg=c)
        content = open(o, "rb").read() if g.get("ev") == "result" else None
        okc, out = fsck(c, "FAT32")
        leak_only = all(any(w in line for w in ("Reclaim", "unused cluster", "Free cluster summary", "fsck.fat", "files,", "Leaving filesystem",
                                                   "Logical sector size", "Dirty bit", "Perform changes", "Reclaimed", "leaving", "free", "Cluster",
                                                   "FATs differ but appear to be intact", "Using first FAT",
                                                   "Orphaned long file name part", "Auto-deleting"))
                        or not line.strip() for line in out.splitlines())
        fine = r.get("ev") == "error" and (content == old or content == open(f, "rb").read() or (old is None and content is None)) and (okc or leak_only)
        if not fine: bad.append((k, r.get("code"), None if content is None else len(content), out[-300:]))
        os.unlink(c)
    ok(f"adaptor w: power lost at each of {total} writes ({what})", not bad, bad[:3])

# the watch: an empty slot that answers as an SD card is reported as type 4, one that does not as empty
import signal, time
def watch(**env):
    e = {"HOME": D + "/home", "PATH": os.environ["PATH"], "ASAN_OPTIONS": "detect_leaks=0", **{k: str(v) for k, v in env.items()}}
    p = subprocess.Popen([D + "/fake", "watch"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e)
    time.sleep(1.5); p.send_signal(signal.SIGINT); out, err = p.communicate(timeout=30)
    if b"Sanitizer" in err or b"runtime error" in err: ok("sane watch", False, err[-600:])
    return [json.loads(x) for x in out.decode().splitlines() if x.startswith("{")]
ev = [x for x in watch(FAKE_STATE="sd", FAKE_CARD=img) if x.get("ev") == "card"]
ok("watch: SD adapter reported", ev and ev[-1].get("type") == 4 and ev[-1].get("present") is False, ev)
ev = [x for x in watch(FAKE_STATE="sd", FAKE_CARD=img, FAKE_SDMUTE=1) if x.get("ev") == "card"]
ok("watch: silent slot is empty", ev and ev[-1].get("type") == 0, ev)
st = tmp(); ev = [x for x in watch(FAKE_CARD=card, FAKE_KIND="sony", FAKE_STATS=st) if x.get("ev") == "card"]
ok("watch: a memory card is still a memory card", ev and ev[-1].get("type") == 2 and ev[-1].get("present") is True, ev)
ok("watch: and gets no SD command", os.path.exists(st) and open(st).read().split()[2] == "0", open(st).read() if os.path.exists(st) else "")
print(f"RESULT: {'all passed' if not fails else 'FAILED'} ({count} checks, {len(fails)} failed)")
shutil.rmtree(D, ignore_errors=True)
sys.exit(1 if fails else 0)
