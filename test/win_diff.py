#!/usr/bin/env python3
"""The Windows ps3mca-cli.exe, under Wine, against the Linux build: same commands on card images, results and
output files compared byte for byte. Usage: test/win_diff.py LINUX_TOOL WINDOWS_EXE"""
import hashlib, json, os, random, shutil, subprocess, sys, tempfile

LIN, EXE = map(os.path.abspath, sys.argv[1:3])
D = tempfile.mkdtemp(prefix="windiff.", dir=os.environ.get("WINDIFF_DIR"))
env = dict(os.environ, PS3MCA_NOW="1764547200", WINEDEBUG="-all", WINEPREFIX=os.environ.get("WINEPREFIX", os.path.join(D, "prefix")), HOME=D)
fails, n = [], 0


def run(tool, args, cwd):
    cmd = (["wine", EXE] if tool == "win" else [LIN]) + [str(a) for a in args]
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=300)
    lines = [l for l in p.stdout.decode("latin-1").replace("\r", "").splitlines() if l.startswith("{")]
    res = json.loads(lines[-1]) if lines else {"ev": "none", "err": p.stderr[-300:].decode("latin-1")}
    return res, p.stdout


def files(d):
    return {f: hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest() for f in sorted(os.listdir(d))
            if os.path.isfile(os.path.join(d, f))}


def norm(r):
    r = dict(r)
    for k in ("path", "pre_backup"):
        if isinstance(r.get(k), str):
            r[k] = os.path.basename(r[k].replace("\\", "/"))
    return r


def same(name, steps):
    global n
    out = {}
    for t in ("lin", "win"):
        d = os.path.join(D, f"{name}-{t}")
        os.makedirs(d)
        shutil.copytree(os.path.join(D, "seed"), d, dirs_exist_ok=True)
        rs = [norm(run(t, a, d)[0]) for a in steps]
        out[t] = (rs, files(d))
    n += 1
    if out["lin"] != out["win"]:
        fails.append(name)
        print("FAIL", name)
        for a, b in zip(out["lin"][0], out["win"][0]):
            if a != b:
                print("  linux  ", json.dumps(a)[:300]); print("  windows", json.dumps(b)[:300])
        for f in set(out["lin"][1]) | set(out["win"][1]):
            if out["lin"][1].get(f) != out["win"][1].get(f):
                print("  file differs:", f)
    else:
        print("ok  ", name, "|", ", ".join(r.get("code", r.get("ev")) if r.get("ev") != "result" else "ok" for r in out["lin"][0]))


seed = os.path.join(D, "seed"); os.makedirs(seed)
rnd = random.Random(7)
open(os.path.join(seed, "data.bin"), "wb").write(bytes(rnd.randrange(256) for _ in range(200000)) + b"\r\n\n\x1a\r")
open(os.path.join(seed, "cfg.txt"), "wb").write(b"a=1\r\nb=2\n")
subprocess.run([LIN, "create", os.path.join(seed, "a.ps2"), "--size", "8", "--format", "ps2"], capture_output=True)
subprocess.run([LIN, "create", os.path.join(seed, "c.mcr"), "--size", "ps1"], capture_output=True)
# a save to import: export one from an image made with the Linux tool
tmp = os.path.join(D, "mk"); os.makedirs(tmp)
subprocess.run([LIN, "create", os.path.join(tmp, "m.ps2"), "--size", "8", "--format", "ps2"], capture_output=True)

same("create", [["create", "n.ps2", "--size", "8", "--format", "ps2"], ["create", "r.mc2", "--size", "8", "--format", "raw"],
                ["create", "p.mcr", "--size", "ps1"], ["create", "n.ps2", "--size", "8", "--format", "ps2"]])
same("info-check-ls", [["info", "a.ps2"], ["check", "a.ps2"], ["ls", "a.ps2"], ["info", "c.mcr"], ["info", "nofile"]])
same("format-backup", [["format", "a.ps2"], ["backup", "a.ps2", "b.ps2"], ["backup", "a.ps2", "b.raw", "--format", "raw"],
                       ["verify", "a.ps2", "b.ps2"], ["convert", "a.ps2", "c.mc2", "--format", "raw"], ["verify", "a.ps2", "c.mc2"]])
# a folder with a file in it, made with the Linux tool through a PSU: export from a card that has it
import struct
TS = bytes([0, 1, 2, 3, 4, 5, 0xd5, 7])
def ent(mode, ln, name): return struct.pack("<HHI8sII8sI28s32s416s", mode, 0, ln, TS, 0, 0, TS, 0, b"", name, b"")
def psu(name, items):
    out = ent(0x8427, len(items) + 2, name) + ent(0x8427, 0, b".") + ent(0x8427, 0, b"..")
    for nm, data in items:
        out += ent(0x8497, len(data), nm) + data + b"\0" * (-len(data) % 1024)
    return out
open(os.path.join(seed, "s.psu"), "wb").write(psu(b"OPL", [(b"conf_opl.cfg", b"theme=x\r\n"), (b"big.bin", bytes(range(256)) * 300)]))

same("saves", [["import", "a.ps2", "s.psu"], ["ls", "a.ps2"], ["export", "a.ps2", "OPL", "o.psu"], ["cat", "a.ps2", "OPL/big.bin", "big.out"],
               ["import", "a.ps2", "s.psu"], ["import", "a.ps2", "s.psu", "--overwrite"], ["copy", "a.ps2", "OPL", "c2.ps2"],
               ["rm", "a.ps2", "OPL"], ["check", "a.ps2"]])
same("put", [["import", "a.ps2", "s.psu"], ["put", "a.ps2", "OPL/conf_opl.cfg", "cfg.txt"],
             ["put", "a.ps2", "OPL/conf_opl.cfg", "cfg.txt", "--overwrite", "--expect-sha", "0" * 64],
             ["put", "a.ps2", "OPL/conf_opl.cfg", "cfg.txt", "--overwrite"], ["put", "a.ps2", "OPL/data.bin", "data.bin"],
             ["cat", "a.ps2", "OPL/data.bin", "data.out"], ["cat", "a.ps2", "OPL/conf_opl.cfg", "cfg.out"], ["check", "a.ps2"]])
same("ps1", [["format", "c.mcr"], ["backup", "c.mcr", "c2.mcr", "--format", "raw"], ["verify", "c.mcr", "c2.mcr"], ["check", "c.mcr"]])
same("errors", [["bogus"], ["info"], ["import", "a.ps2", "nofile.psu"], ["create", "x.ps2", "--size", "7", "--format", "ps2"],
                ["put", "a.ps2", "NOPE/x", "cfg.txt"]])

print(f"RESULT: {'all passed' if not fails else 'FAILURES: ' + ', '.join(fails)} ({n} groups)")
shutil.rmtree(D, ignore_errors=True)
sys.exit(bool(fails))
