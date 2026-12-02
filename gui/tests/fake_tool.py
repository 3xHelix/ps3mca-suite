#!/usr/bin/env python3
"""A fake ps3mca-cli for the GUI tests: the contract, on fake cards. Never touches USB.

$FAKE_TOOL_STATE holds hw.json (the inserted card; absent = no card), inject.json
(failure injection, {command: {...}}) and calls.log (one JSON argv per line).
inject: {"mode": "error", "code": C} | "crash" | "garbage" | "noresult" | "twice" |
        "badexit" | "truncated" | "slow", "seconds": N | "hang" | "swap", "card_id": ID
"""
import json
import os
import signal
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
sys.dont_write_bytecode = True
from ps3mca import virtual  # noqa: E402

STATE = os.environ["FAKE_TOOL_STATE"]
stop = False
may_cancel = True


def emit(ev):
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def on_term(*_):
    global stop
    stop = True


def inject_for(cmd):
    try:
        with open(os.path.join(STATE, "inject.json")) as f:
            return json.load(f).get(cmd) or {}
    except (OSError, ValueError):
        return {}


def stat_sig(p):
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return None


def watch(world):
    last = adaptor = object()
    parent = os.getppid()
    while not stop and os.getppid() == parent:
        a = not os.path.exists(os.path.join(STATE, "no_adaptor"))
        if a != adaptor:
            adaptor = a
            emit({"ev": "adaptor", "present": a})
        p = a and os.path.exists(world.hw_path())
        if p != last:
            last = p
            emit({"ev": "card", "present": bool(p), "type": 2 if p else 0})
        time.sleep(.03)
    if inject_for("watch").get("mode") == "stubborn":
        time.sleep(3)
    emit({"ev": "result"})


def main():
    global may_cancel
    argv = sys.argv[1:]
    world = virtual.DiskWorld(STATE)
    cmd = argv[0]
    inj = inject_for(cmd)
    mode = inj.get("mode")
    # Only one process may use the adaptor at a time: overlap is a bug in the GUI.
    uses_hw = "hw" in argv[1:] or cmd == "watch"
    lock = os.path.join(STATE, "hw.lock")
    with open(os.path.join(STATE, "calls.log"), "a") as f:
        f.write(json.dumps(argv) + "\n")
    if uses_hw:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            with open(os.path.join(STATE, "OVERLAP"), "a") as f:
                f.write(json.dumps(argv) + "\n")
            emit({"ev": "error", "code": "busy", "msg": "adaptor in use"})
            return 1
    signal.signal(signal.SIGTERM, on_term)
    try:
        return body(world, cmd, argv, mode, inj)
    finally:
        if uses_hw:
            os.unlink(lock)


def body(world, cmd, argv, mode, inj):
    global may_cancel
    if mode == "swap":
        c = world.load("hw")
        c.card_id = inj["card_id"]
        world.store("hw", c)
    if mode == "error":
        emit({"ev": "error", "code": inj["code"], "msg": inj.get("msg", "injected " + inj["code"])})
        return 1
    if mode == "garbage":
        print("\x00\xff{not json]\n[1,2]\nSegmentation fault", flush=True)
        return 0
    if mode == "noresult":
        return 0
    if mode == "hang":
        while not stop:
            time.sleep(.02)
        emit({"ev": "error", "code": "cancelled", "msg": "cancelled"})
        return 1
    if cmd == "watch":
        watch(world)
        return 0
    world.speed = 60.0
    if mode == "slow":
        world.speed = 3.0 / inj.get("seconds", 3)
    try:
        n = 0
        for delay, ev in virtual.run(world, argv):
            end = time.monotonic() + delay
            while time.monotonic() < end and not (stop and may_cancel):
                time.sleep(.005)
            if ev["ev"] == "progress":
                may_cancel = ev["cancellable"]
                n += 1
                if n == 2 and mode == "key-leak":
                    print("key = 00112233445566778899aabbccddeeff", file=sys.stderr, flush=True)
                if mode == "crash" and (n >= 3 or not ev["cancellable"]):
                    if os.path.exists(os.path.join(STATE, "hw.lock")) and "hw" in argv[1:]:
                        os.unlink(os.path.join(STATE, "hw.lock"))
                    os.kill(os.getpid(), signal.SIGABRT if inj.get("abort") else signal.SIGKILL)
                if mode == "removed" and not ev["cancellable"]:
                    os.path.exists(world.hw_path()) and os.unlink(world.hw_path())
                    raise virtual.ToolFail("removed", "the card was pulled out")
                if stop and may_cancel:
                    raise virtual.ToolFail("cancelled", "cancelled")
            elif mode == "truncated":
                sys.stdout.write(json.dumps(ev)[:-5])
                sys.stdout.flush()
                return 0
            emit(ev)
            if ev["ev"] == "result" and mode == "twice":
                emit(ev)
        return 3 if mode == "badexit" else 0
    except virtual.ToolFail as e:
        emit({"ev": "error", "code": e.code, "msg": e.msg})
        return 1


if __name__ == "__main__":
    sys.exit(main())
