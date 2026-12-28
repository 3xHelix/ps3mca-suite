"""Operations: multi-step work written as generators that yield Tasks.

Every operation that writes re-checks its Guard first, so a card, file or mount
that changed between confirmation and execution is never written to.
"""

import hashlib
import os
import time

from PySide6.QtCore import QObject, QTimer, Signal

from . import ident, netcnf, tool
from .guard import is_hw_name
from .model import CardInfo, parse_entries
from .tasks import FnTask, Outcome, Task, TaskError, failure
from .util import clean


class OpError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Try:
    """yield Try(task): get the Outcome back even if it failed."""

    def __init__(self, task):
        self.task = task


class Prompt(QObject):
    """yield Prompt(...): pause until the user answers (None = cancel)."""

    def __init__(self, kind, **data):
        super().__init__()
        self.kind, self.data = kind, data
        self.answered = False
        self._cb = None

    def answer(self, value):
        if not self.answered and self._cb:
            self.answered = True
            self._cb(value)


class Operation(QObject):
    changed = Signal()
    finished = Signal(object)
    prompted = Signal(object)

    def __init__(self, title, kind, body, devices=(), writes=False, background=False, written=None):
        super().__init__()
        self.title, self.kind, self.body = title, kind, body
        self.devices = list(devices)
        # The devices it changes; by default all of them when it writes at all.
        self.written = list(written) if written is not None else self.devices if writes else []
        self.writes, self.background = writes, background
        self.step = ""
        self.task = None
        self.pending = None
        self.outcome = None
        self.progress = None
        self.cancel_requested = False
        self.started = self.ended = 0.0
        self.notes = []
        self._phase = None
        self._phase_t0 = 0.0
        self._rate = None

    @property
    def running(self):
        return bool(self.started) and self.outcome is None

    @property
    def critical(self):
        return self.running and self.task is not None and self.task.critical

    @property
    def cancellable(self):
        if not self.running or self.cancel_requested:
            return False
        return self.pending is not None or self.task is None or self.task.cancellable

    @property
    def elapsed(self):
        return (self.ended or time.monotonic()) - self.started if self.started else 0

    @property
    def eta(self):
        """Seconds left in the current phase, or None."""
        p = self.progress
        if not p or not p.total or p.done <= 0:
            return None
        t = time.monotonic() - self._phase_t0
        if t < .7 or p.done < self._phase_d0 + max(1, p.total // 200):
            return None
        return max(0, (p.total - p.done) * t / (p.done - self._phase_d0))

    # -- engine --
    def start(self, studio):
        self.studio = studio
        self.started = time.monotonic()
        self.gen = self.body(self)
        self.changed.emit()
        self._advance(None)

    def _advance(self, value, error=None):
        try:
            if self.cancel_requested and error is None:
                error = OpError("cancelled")
            y = self.gen.throw(error) if error else self.gen.send(value)
        except StopIteration as e:
            return self._done(Outcome(True, data=e.value or {}))
        except OpError as e:
            return self._done(failure(e.code, e.msg))
        except TaskError as e:
            return self._done(failure(e.code, str(e)))
        except Exception as e:
            return self._done(failure("refused" if type(e).__name__ == "Refused" else "internal",
                                      f"{e}" if type(e).__name__ == "Refused"
                                      else f"{type(e).__name__}: {e}"))
        soft = isinstance(y, Try)
        if soft:
            y = y.task
        if isinstance(y, Prompt):
            self.pending = y
            y._cb = self._answered
            self.changed.emit()
            QTimer.singleShot(0, lambda: y.answered or self.prompted.emit(y))
        elif isinstance(y, Task):
            self.task = y
            self.progress = None
            y.progressed.connect(self._progress)
            y.finished.connect(lambda o: self._task_done(y, o, soft))
            self.studio.submit(y, self)
            self.changed.emit()
        else:
            self._done(failure("internal", "bad step"))

    def _progress(self, p):
        if p.phase != self._phase or (self.progress and p.done < self.progress.done):
            self._phase, self._phase_t0, self._phase_d0 = p.phase, time.monotonic(), p.done
        self.progress = p
        self.changed.emit()

    def _task_done(self, task, outcome, soft):
        if self.task is not task:
            return
        self.task = None
        # Break the recursion and let a late cancel be seen.
        def go():
            if outcome.ok or soft:
                # A success that arrives after a cancel request is still a success of
                # that step; the cancel takes effect at the next step.
                self._advance(outcome if soft else outcome.data)
            else:
                self._advance(None, OpError(outcome.code, outcome.msg))
        QTimer.singleShot(0, go)

    def _answered(self, value):
        self.pending = None
        if value is None:
            self._advance(None, OpError("cancelled"))
        else:
            self._advance(value)

    def _done(self, outcome):
        if self.outcome is not None:
            return
        self.ended = time.monotonic()
        self.outcome = outcome
        self.task = self.pending = None
        self.changed.emit()
        self.finished.emit(outcome)

    def cancel(self):
        """True if the request was accepted. Never interrupts a flash write."""
        if not self.running:
            return False
        if self.task is not None and not self.task.cancellable:
            return False
        self.cancel_requested = True
        if self.pending is not None:
            p, self.pending = self.pending, None
            p.answered = True
            self._advance(None, OpError("cancelled"))
        elif self.task is not None:
            self.task.request_cancel()
        self.changed.emit()
        return True

    def say(self, step):
        self.step = step
        self.progress = None
        self._phase = None
        self.changed.emit()

    _phase_d0 = 0


# --- building blocks (sub-generators) ----------------------------------------

def arg_of(st, key):
    """What the tool is given for a device: an adaptor by its port once that is known ("hw@1-2")."""
    dev = st.device(key)
    return dev.arg if dev is not None else key


def read_info(st, src):
    d = yield st.env.task(tool.build("info", src), "Reading card information")
    return CardInfo(d)


def check_guard(st, g, write=True):
    """Abort unless everything the user confirmed still holds."""
    dev = st.device(g.key)
    if dev is None or dev.generation != g.generation:
        raise OpError("stale")
    if g.mount is not None or dev.mount is not None:
        cur = next((m for m in st.env.probe.scan().mounts
                    if m.mountpoint == (g.mount or (None,))[0]), None)
        if cur is None or cur.identity != g.mount:
            raise OpError("stale", "The card was mounted, unmounted or remounted after you "
                          "confirmed. Nothing was written.")
        if write and cur.ro:
            raise OpError("readonly", "The card is mounted read-only.")
        if g.saves:
            d = yield st.env.mount_backend(cur).ls()
            _compare_saves(g, d)
        return None
    if dev.is_hw:
        if not g.card_id:
            raise OpError("confirm", "This card has no readable ID, so writing to it cannot be "
                          "made safe. Nothing was written.")
        info = yield from read_info(st, g.target)
        if info.card_id != g.card_id:
            st.card_swapped(dev)
            raise OpError("stale", "A different card is in the adaptor now. Nothing was written.")
        if g.saves:
            d = yield st.env.task(tool.build("ls", g.target), "Checking the card")
            _compare_saves(g, d)
        return info
    if st.env.sig(g.key) != g.file_sig or g.file_sig is None:
        raise OpError("stale", "The image file changed on disk after you confirmed. "
                      "Nothing was written.")
    return None


def _compare_saves(g, d):
    now = {s.name: s.fingerprint for s in parse_entries(d.get("entries"))[0]}
    for name, fp in g.saves.items():
        if now.get(name) != fp:
            raise OpError("stale", f"“{clean(name)}” changed after you confirmed. "
                          "Nothing was written.")


def src_of(dev_or_key):
    return getattr(dev_or_key, "key", dev_or_key)


def safety(st, g):
    """Cards whose ID says little (PS1, emulators): every write first makes a full, verified backup."""
    dev = st.device(g.key)
    if not is_hw_name(g.key) or g.mount is not None or dev is None or not (dev.ps1 or (dev.info and dev.info.volatile)):
        return None
    folder = st.settings.path_of("backup_dir")
    if not st.env.demo:
        os.makedirs(folder, exist_ok=True)
    n, base = 0, os.path.join(folder, f"{'ps1' if dev.ps1 else 'emulator'}-before-write-{time.strftime('%Y%m%d-%H%M%S')}")
    while True:
        p = base + (f"-{n}" if n else "") + (".mcr" if dev.ps1 else ".ps2")
        if not st.env.exists(p):
            return p
        n += 1


def touched(st, g, o=None):
    """Our own write changed the image; follow it so the next step does not abort."""
    if o is not None and o.ok and is_hw_name(g.key) and isinstance(o.data, dict):
        cid = o.data.get("card_id")     # a PS1 card's ID is a fingerprint of its contents
        dev = st.device(g.key)
        if dev is not None and (dev.ps1 or (dev.info and dev.info.volatile)) and isinstance(cid, str) and len(cid) == 16:
            g.card_id = cid
    if not is_hw_name(g.key) and g.mount is None:
        g.file_sig = st.env.sig(g.key)


def confirm_of(g):
    return g.card_id if is_hw_name(g.key) else None


def mount_of(st, g):
    if g.mount is None:
        return None
    m = next((m for m in st.env.probe.scan().mounts if m.mountpoint == g.mount[0]), None)
    if m is None or m.identity != g.mount:
        raise OpError("stale", "The card was unmounted or remounted.")
    return m


def t_export(st, g, name, out):
    m = mount_of(st, g)
    if m:
        return st.env.mount_backend(m).export(name, out)
    return st.env.task(tool.build("export", g.target, name, out), f"Exporting {clean(name)}")


def t_import(st, g, psu, as_name, overwrite):
    m = mount_of(st, g)
    if m:
        return st.env.mount_backend(m).import_(psu, as_name, overwrite)
    opts = (["--as", as_name] if as_name else []) + (["--overwrite"] if overwrite else [])
    # Cards that erase 32 pages at a time: the save's data goes straight into erase blocks nothing
    # uses (only the table and folders through the journal), about 3.7x faster there.
    dev = st.device(g.key)
    if is_hw_name(g.key) and dev is not None and dev.info and dev.info.pages_per_block == 32:
        opts.append("--fast")
    return st.env.task(tool.build("import", g.target, psu, confirm_id=confirm_of(g), opts=opts,
                                  pre_backup=safety(st, g)),
                       "Importing", writes=True)


def t_rm(st, g, name):
    m = mount_of(st, g)
    if m:
        return st.env.mount_backend(m).rm(name)
    return st.env.task(tool.build("rm", g.target, name, confirm_id=confirm_of(g), pre_backup=safety(st, g)),
                       f"Deleting {clean(name)}", writes=True)


def t_copy(st, sg, name, dg, as_name, overwrite):
    opts = (["--as", as_name] if as_name else []) + (["--overwrite"] if overwrite else [])
    return st.env.task(tool.build("copy", sg.target, name, dg.target, confirm_id=confirm_of(dg), opts=opts,
                                  pre_backup=safety(st, dg)),
                       f"Copying {clean(name)}", writes=True)


def _summary(results):
    """Outcome of a multi-item operation: only a success if every item is."""
    bad = [r for r in results if r[1] not in ("ok", "skipped")]
    done = sum(r[1] == "ok" for r in results)
    if bad:
        n = len(results)
        raise OpError(bad[0][1], f"{done} of {n} completed. {clean(bad[0][0])}: {bad[0][2]}")
    return {"results": results, "done": done}


FATAL = ("removed", "no_card", "not_ready", "confirm", "auth", "crash", "protocol", "stale", "cancelled",
         "refused", "busy", "badfs", "readonly", "io", "ecc")


# --- operations ---------------------------------------------------------------

def make_backup(st, g, out, fmt, verify, title="Backup"):
    def body(op):
        op.say("Checking the source")
        yield from check_guard(st, g, write=False) if not (is_hw_name(g.key) and not g.card_id) else ()
        if st.env.exists(out):
            raise OpError("exists", "The output file already exists.")
        op.say("Reading the card")
        dev = st.device(g.key)
        real = "raw" if dev is not None and dev.ps1 else fmt
        d = yield st.env.task(tool.build("backup", g.target, out, opts=["--format", real] +
                                         ([] if verify else ["--no-verify"])), "Backup")
        return {**d, "path": out, "verified": verify}
    return Operation(f"{title}: {g.label}", "backup", body, [g.key])


def make_restore(st, img_g, dst, pre_backup, whole=False):
    """whole: replace the whole card, layout included (for complete card images such as FreeMcBoot's)."""
    def body(op):
        op.say("Checking the card and the image")
        if st.env.sig(img_g.key) != img_g.file_sig:
            raise OpError("stale", "The image file changed after you confirmed. Nothing was written.")
        src = yield from read_info(st, img_g.target)
        info = yield from check_guard(st, dst)
        if info is None:
            info = yield from read_info(st, dst.target)
        if (src.total_bytes != info.total_bytes) if whole else (src.geometry != info.geometry):
            raise OpError("mismatch", "The image and the card have different sizes or layouts. "
                          "Nothing was written.")
        if dst.mount is not None:
            raise OpError("busy", "The card is mounted. Unmount it first.")
        op.say("Safety backup, then restore")
        d = yield st.env.task(tool.build("restore", img_g.target, dst.target, confirm_id=confirm_of(dst),
                                         pre_backup=pre_backup, opts=("--whole",) if whole else ()),
                              "Restore", writes=True)
        return {**d, "pre_backup": pre_backup}
    return Operation(f"Restore {img_g.label} to {dst.label}", "restore", body,
                     [img_g.key, dst.key], writes=True, written=[dst.key])


def make_clone_cards(st, g, temp, pre_backup_for):
    """Card to card with one adaptor."""
    def body(op):
        op.say("Checking the source card")
        yield from check_guard(st, g, write=False)
        op.say("Reading the source card")
        src = st.device(g.key)
        yield st.env.task(tool.build("backup", g.target, temp, opts=["--format", "raw" if src and src.ps1 else "ps2"]), "Backup")
        again = yield from read_info(st, g.target)
        if again.card_id != g.card_id:
            raise OpError("stale", "The card was swapped while it was being read.")
        error = ""
        while True:
            op.say("Waiting for the target card")
            st.arbiter.release(op)
            answer = yield Prompt("swap", source_id=g.card_id, error=error)
            st.arbiter.hold(op)
            op.say("Reading the target card")
            o = yield Try(st.env.task(tool.build("info", g.target), "Reading the target card"))
            if not o.ok:
                if o.code in ("no_card", "not_ready", "removed", "auth", "badfs"):
                    error = o.text
                    continue
                raise OpError(o.code, o.msg)
            target = CardInfo(o.data)
            if target.card_id == g.card_id:
                error = "This is still the source card. Insert a different card."
                continue
            if not target.card_id:
                error = "This card has no readable ID, so cloning to it cannot be made safe."
                continue
            if target.geometry != again.geometry:
                error = "This card has a different size or layout than the source."
                continue
            if target.bad_blocks or again.bad_blocks:
                raise OpError("mismatch", "One of the cards lists bad blocks, so a block-for-block "
                              "clone would not be safe.")
            answer = yield Prompt("clone_confirm", target=target, source_id=g.card_id)
            if answer == "again":
                error = ""
                continue
            break
        check = yield from read_info(st, g.target)
        if check.card_id != target.card_id:
            raise OpError("stale", "The card was swapped after you confirmed. Nothing was written.")
        op.say("Writing the target card")
        pre = pre_backup_for(target.card_id)
        d = yield st.env.task(tool.build("restore", temp, g.target, confirm_id=target.card_id,
                                         pre_backup=pre), "Restore", writes=True)
        return {**d, "target_id": target.card_id, "pre_backup": pre, "temp": temp}
    return Operation(f"Clone {g.label} to another card", "clone", body, [g.key], writes=True)


def make_format(st, g, pre_backup, rebuild=False, verify=True):
    def body(op):
        if pre_backup or not is_hw_name(g.key):
            op.say("Checking the card")
            yield from check_guard(st, g)
        else:       # straight to it: the helper compares the card ID itself before writing
            dev = st.device(g.key)
            if dev is None or dev.generation != g.generation or not g.card_id:
                raise OpError("stale")
        if g.mount is not None:
            raise OpError("busy", "The card is mounted. Unmount it first.")
        op.say("Safety backup, then format" if pre_backup else "Formatting")
        d = yield st.env.task(tool.build("format", g.target, confirm_id=confirm_of(g),
                                         pre_backup=pre_backup,
                                         opts=(["--rebuild"] if rebuild else []) + ([] if pre_backup else ["--no-pre-backup"]) +
                                         (["--no-verify"] if pre_backup and not verify else [])),
                              "Format", writes=True)
        return {**d, "pre_backup": pre_backup}
    return Operation(f"Format {g.label}", "format", body, [g.key], writes=True)


def make_create(st, path, mb, fmt):
    def body(op):
        if st.env.exists(path):
            raise OpError("exists", "That file already exists.")
        d = yield st.env.task(tool.build("create", path, opts=["--size", str(mb), "--format", fmt]),
                              "Creating an image")
        return {**d, "path": path}
    return Operation("New PS1 image" if mb == "ps1" else f"New {mb} MB image", "create", body)


def make_convert(st, src, out, fmt):
    def body(op):
        if st.env.exists(out):
            raise OpError("exists", "That file already exists.")
        d = yield st.env.task(tool.build("convert", arg_of(st, src), out, opts=["--format", fmt]), "Converting")
        return {**d, "path": out}
    return Operation("Convert image", "convert", body, [src])


def make_check(st, key, label):
    def body(op):
        d = yield st.env.task(tool.build("check", arg_of(st, key)), "Checking")
        errs = d.get("errors")
        errs = [clean(e, 200) for e in errs[:50]] if isinstance(errs, list) else ["unreadable result"]
        num = {k: d.get(k) if isinstance(d.get(k), int) else 0
               for k in ("ecc_corrected", "ecc_bad", "lost_clusters")}
        warns = d.get("warnings")
        warns = [clean(w, 200) for w in warns[:10] if isinstance(w, str)] if isinstance(warns, list) else []
        return {"errors": errs, "warnings": warns, **num}
    return Operation(f"Check {label}", "check", body, [key])


def _num(v, hi=1e9):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= hi else None


def _speed_part(p):
    if not isinstance(p, dict):
        return None
    cmds = p.get("cmds") if isinstance(p.get("cmds"), list) else []
    return {"ms": _num(p.get("ms_per_page")) if "ms_per_page" in p else (_num(p.get("seconds")) or 0) * 1000,
            "kb_s": _num(p.get("kb_s")), "full_s": _num(p.get("full_card_s")),
            "cmds": [{"cmd": c["cmd"], "n": int(_num(c.get("n")) or 0), "avg_us": _num(c.get("avg_us"))}
                     for c in cmds[:16] if isinstance(c, dict) and c.get("cmd") in tool.SPEED_NAMES]}


def make_speed(st, g, write):
    """Times reading, and with `write` one write into a block nothing on the card uses, put back exactly."""
    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g, write=write)
        d = yield st.env.task(tool.build("speed", g.target, confirm_id=confirm_of(g) if write else None,
                                         opts=("--write",) if write else ()), "Measuring", writes=write)
        return {"usb_mbps": _num(d.get("usb_mbps"), 1e5), "hubs": _num(d.get("hubs"), 8),
                "read": _speed_part(d.get("read")), "write": _speed_part(d.get("write")),
                "restored": isinstance(d.get("write"), dict) and d["write"].get("restored") is True,
                "readback": d.get("readback") is not False}
    return Operation(f"Speed test of {g.label}", "speed", body, [g.key], writes=write)


def _slurp(st, path, limit=1 << 20):
    if st.env.demo:
        return st.env.world.read_file(path)[:limit + 1]
    with open(path, "rb") as f:
        return f.read(limit + 1)


def _spill(st, path, data):
    if st.env.demo:
        st.env.world.write_file(path, data)
    else:
        with open(path, "wb") as f:
            f.write(data)


def make_read_settings(st, g, paths):
    """{path: bytes or None (not on the card)} for the settings editor. Nothing is written."""
    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g, write=False)
        out = {}
        todo = list(paths)
        for i, p in enumerate(todo):            # grows: a network index adds the files it lists
            op.say(f"Reading {p}")
            tmp = st.temp_path(f"settings-{i}")
            o = yield Try(st.env.task(tool.build("cat", g.target, p, tmp), "Reading"))
            try:
                if o.ok:
                    out[p] = _slurp(st, tmp)
                elif o.code == "notfound":
                    out[p] = None
                else:
                    raise OpError(o.code, o.text)
            finally:
                if not st.env.demo and os.path.lexists(tmp):
                    os.unlink(tmp)
            if p == netcnf.INDEX and out.get(p):
                todo += [q for q in netcnf.listed(out[p]) if q not in todo]
        return {"files": out}
    return Operation(f"Read the settings on {g.label}", "settings_read", body, [g.key])


def make_write_settings(st, g, writes):
    """writes: [(path, new bytes, bytes as read or None)]. Each file is only replaced if it still holds
    what was read, and is written whole under a temporary name first. A path ending in "/" is a whole new
    folder: its data is a .psu, imported (never over a folder that is there)."""
    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g)
        results = []
        for i, (path, data, old) in enumerate(writes):
            pre = safety(st, g)         # PS1 cards and emulators: a verified backup before each write
            op.say(f"Writing {path} ({i + 1} of {len(writes)})")
            tmp = st.temp_path(f"put-{i}" + (".psu" if path.endswith("/") else ""))
            _spill(st, tmp, data)
            if path.endswith("/"):
                o = yield Try(t_import(st, g, tmp, None, False))
                if not st.env.demo and os.path.lexists(tmp):
                    os.unlink(tmp)
                touched(st, g, o)
                results.append((path, "ok" if o.ok else o.code, o.text))
                if not o.ok:
                    break
                continue
            expect = hashlib.sha256(old).hexdigest() if old is not None else "none"
            o = yield Try(st.env.task(tool.build("put", g.target, path, tmp, confirm_id=confirm_of(g),
                                                 pre_backup=pre,
                                                 opts=(("--overwrite",) if old is not None else ()) +
                                                 ("--expect-sha", expect)), "Writing", writes=True))
            if not st.env.demo and os.path.lexists(tmp):
                os.unlink(tmp)
            touched(st, g, o)
            results.append((path, "ok" if o.ok else o.code, o.text))
            if not o.ok:
                break
        return _summary(results)
    return Operation(f"Save settings on {g.label}", "settings", body, [g.key], writes=True)


def make_verify(st, a, b):
    def body(op):
        d = yield st.env.task(tool.build("verify", arg_of(st, a), arg_of(st, b)), "Comparing")
        diff = d.get("blocks_differ")
        return {"equal": d.get("equal") is True, "differ": len(diff) if isinstance(diff, list) else 0}
    return Operation("Compare", "verify", body, [a, b])


def make_delete(st, g):
    names = list(g.saves)

    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g)
        results = []
        for i, n in enumerate(names):
            op.say(f"Deleting {clean(n)} ({i + 1} of {len(names)})")
            o = yield Try(t_rm(st, g, n))
            touched(st, g, o)
            results.append((n, "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return _summary(results)
    what = clean(names[0]) if len(names) == 1 else f"{len(names)} saves"
    return Operation(f"Delete {what} from {g.label}", "delete", body, [g.key], writes=True)


def make_fmcb(st, g, pkg, pre_backup, verify=True):
    """Install FreeMcBoot: back up, let the card sign its files, copy, read everything back."""
    from . import fmcb, ident as _ident

    def body(op):
        op.say("Checking the card")
        info = yield from check_guard(st, g)
        if info is None or info.maker != "sony" or info.readonly or info.volatile:
            raise OpError("unsupported", "FreeMcBoot is only installed on cards that answer like a Sony card.")
        d = yield st.env.task(tool.build("ls", g.target), "Reading the card")
        have = {s.name.upper() for s in parse_entries(d.get("entries"))[0]}
        clash = [n for n, _m, _f in fmcb.LAYOUT if n.upper() in have]
        if clash:
            raise OpError("exists", f"The card already has {clean(', '.join(clash), 120)}. Format it or delete them first. "
                          "Nothing was written.")
        if info.free_kb < pkg.kb:
            raise OpError("space", f"{pkg.kb} KB are needed, {info.free_kb} KB are free. Nothing was written.")
        if pre_backup:
            op.say("Safety backup")
            yield st.env.task(tool.build("backup", g.target, pre_backup, opts=["--format", "ps2"] +
                                         ([] if verify else ["--no-verify"])), "Backup")
        m, temp, signed = _ident.psu(), [], {}
        try:
            for i, src in enumerate(pkg.to_sign):
                op.say(f"Signing {src.split('/')[1]} ({i + 1} of {len(pkg.to_sign)})")
                raw, out = st.temp_path(f"fmcb-{i}.in"), st.temp_path(f"fmcb-{i}.out")
                temp += [raw, out]
                with open(raw, "wb") as f:      # what was checked is what gets signed
                    f.write(pkg.data[src])
                yield st.env.task(tool.build("sign", g.target, raw, out, confirm_id=confirm_of(g)), "Signing")
                with open(out, "rb") as f:
                    signed[src] = f.read()
                if not fmcb.signed_ok(pkg.data[src], signed[src]):
                    raise OpError("mismatch", f"The card's signature for {src} is not usable. Nothing was written.")
            for i, (name, mode, files) in enumerate(fmcb.LAYOUT):
                op.say(f"Copying {name} ({i + 1} of {len(fmcb.LAYOUT)})")
                now = int(time.time())
                data = [(n, signed[s] if sig else pkg.data[s], 0x8497, now, now) for n, s, sig in files]
                p = st.temp_path(f"fmcb-{name}.psu")
                temp += [p]
                with open(p, "wb") as f:
                    f.write(m.build(m.Save(name, data, mode, now, now)))
                # The helper reads every block back as it writes it, and the whole folder at the end.
                yield st.env.task(tool.build("import", g.target, p, confirm_id=confirm_of(g), opts=["--fast"]),
                                  "Copying", writes=True)
        finally:
            for t in temp:
                if os.path.lexists(t):
                    os.unlink(t)
        return {"pre_backup": pre_backup, "folders": len(fmcb.LAYOUT), "signed": len(signed)}
    return Operation(f"Install FreeMcBoot on {g.label}", "fmcb", body, [g.key], writes=True)


def make_undelete(st, g, names):
    """PS1 only: a deleted save keeps its data until its blocks are reused."""
    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g)
        results = []
        for i, n in enumerate(names):
            op.say(f"Recovering {clean(n)} ({i + 1} of {len(names)})")
            o = yield Try(st.env.task(tool.build("undelete", g.target, n, confirm_id=confirm_of(g),
                                                 pre_backup=safety(st, g)), "Recovering", writes=True))
            touched(st, g, o)
            results.append((n, "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return _summary(results)
    return Operation(f"Recover saves on {g.label}", "undelete", body, [g.key], writes=True)


def make_export(st, g, outs):
    """outs: [(save name, output path)]"""
    def body(op):
        op.say("Checking the card")
        if not (is_hw_name(g.key) and not g.mount and not g.card_id):
            yield from check_guard(st, g, write=False)
        results = []
        for i, (n, out) in enumerate(outs):
            op.say(f"Exporting {clean(n)} ({i + 1} of {len(outs)})")
            o = yield Try(t_export(st, g, n, out))
            results.append((n, "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return {**_summary(results), "paths": [o for _, o in outs]}
    return Operation(f"Export from {g.label}", "export", body, [g.key])


def native_save(path, ps1):
    """False only for a save in another tool's format (.max .cbs .xps .sps .psv), which is converted first.
    Anything else goes to the usual import, which says at once what is wrong with it."""
    from .formats import saves
    with open(path, "rb") as f:
        return saves.detect(f.read(0x100)) not in ("max", "cbs", "xps", "psv")


def make_convert_saves(st, dev_key, paths, ps1):
    """Save files in other formats (.max .cbs .xps .sps .psv) turned into what the card takes (.psu, or .mcs for
    PS1), in the app's temp folder. Nothing is written to a card. The result: paths (converted or as they were),
    notes, and the files that could not be read."""
    from .formats import psu as _psu, saves

    def work(ctx):
        out, notes, bad = [], [], []
        for i, p in enumerate(paths):
            ctx.check()
            ctx.progress("read", i, len(paths), True)
            name = os.path.basename(p)
            try:
                if native_save(p, ps1):     # the app's own formats go to the usual import as they are
                    out.append(p)
                    continue
                with open(p, "rb") as f:
                    data = f.read(_psu.MAX_SIZE + 1)
                if len(data) > _psu.MAX_SIZE:
                    raise saves.FormatError("The file is larger than any save.")
                got = saves.load(data)
                if (got.system == "ps1") != ps1:
                    raise saves.FormatError("This is a PS1 save: it goes on a PS1 card." if got.system == "ps1"
                                            else "This is a PS2 save: it goes on a PS2 card.")
                if got.kind in ("psu", "mcs"):
                    out.append(p)
                    continue
                tmp = st.temp_path(f"convert-{i}" + (".mcs" if ps1 else ".psu"))
                with open(tmp, "wb") as f:
                    f.write(got.save if ps1 else _psu.build(got.save))
                out.append(tmp)
                if got.note == "invalid":
                    notes.append((name, "Its PS3 signature does not match: it was changed after the PS3 made it. "
                                        "Imported as it is."))
            except (OSError, ValueError) as e:
                bad.append((name, str(e)))
        return {"paths": out, "notes": notes, "bad": bad, "dev": dev_key}

    def body(op):
        op.say("Reading save files")
        d = yield FnTask("Reading save files", work)
        return d
    return Operation("Read save files", "save_convert", body, [])


def make_export_psv(st, g, outs, ps1):
    """outs: [(save name, output path)]: each save exported as usual, then written as a signed PS3 save (.psv)."""
    from .formats import psu as _psu, saves

    def body(op):
        op.say("Checking the card")
        if not (is_hw_name(g.key) and not g.mount and not g.card_id):
            yield from check_guard(st, g, write=False)
        results = []
        for i, (n, out) in enumerate(outs):
            op.say(f"Exporting {clean(n)} ({i + 1} of {len(outs)})")
            tmp = st.temp_path(f"psv-{i}" + (".mcs" if ps1 else ".psu"))
            o = yield Try(t_export(st, g, n, tmp))
            if o.ok:
                def conv(ctx, tmp=tmp, out=out):
                    with open(tmp, "rb") as f:
                        data = f.read()
                    psv = saves.write_psv_ps1(data)[0] if ps1 else saves.write_psv(_psu.parse(data))
                    with open(out, "xb") as f:
                        f.write(psv)
                    return {}
                o = yield Try(FnTask("Writing the PS3 save", conv))
            if not st.env.demo and os.path.lexists(tmp):
                os.unlink(tmp)
            results.append((n, "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return {**_summary(results), "paths": [o for _, o in outs]}
    return Operation(f"Export for PS3 from {g.label}", "export", body, [g.key])


def make_import(st, g, items):
    """items: [(psu path, as_name or None, overwrite)]"""
    def body(op):
        op.say("Checking the card")
        yield from check_guard(st, g)
        results = []
        for i, (p, as_name, over) in enumerate(items):
            op.say(f"Importing {clean(os.path.basename(p))} ({i + 1} of {len(items)})")
            o = yield Try(t_import(st, g, p, as_name, over))
            touched(st, g, o)
            results.append((os.path.basename(p), "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return _summary(results)
    return Operation(f"Import to {g.label}", "import", body, [g.key], writes=True)


def same_files(a, b):
    """Compare two PSU files by content."""
    m = ident.psu()

    def load(p):
        with open(p, "rb") as f:
            b = f.read()
        if b[:4] == b"\x51\0\0\0":     # a PS1 save: one file
            return b
        with open(p, "rb") as f:
            return {x[0]: bytes(x[1]) for x in m.parse(f.read()).files}
    return load(a) == load(b)


def make_transfer(st, sg, dg, items, move=False):
    """items: [(name, as_name or None, overwrite)]. Move = copy, verify, then delete."""
    def body(op):
        if move and not ident.have_psu():
            raise OpError("unsupported", "Moving needs the PSU module to verify the copy.")
        op.say("Checking both sides")
        if not (is_hw_name(sg.key) and not sg.mount and not sg.card_id and not move):
            yield from check_guard(st, sg, write=move)
        yield from check_guard(st, dg)
        results = []
        for i, (n, as_name, over) in enumerate(items):
            pos = f"({i + 1} of {len(items)})"
            tmp = st.temp_path(f"{i}-src.psu")
            tmp2 = st.temp_path(f"{i}-dst.psu")
            try:
                o = yield from _one(op, n, as_name, over, pos, tmp, tmp2)
            finally:
                for t in (tmp, tmp2):
                    if os.path.lexists(t):
                        os.unlink(t)
            results.append((n, "ok" if o.ok else o.code, o.text))
            if not o.ok and o.code in FATAL:
                break
        return _summary(results)

    def _one(op, n, as_name, over, pos, tmp, tmp2):
        via_file = sg.mount is not None or dg.mount is not None
        if via_file or move:
            op.say(f"Reading {clean(n)} {pos}")
            o = yield Try(t_export(st, sg, n, tmp))
            if not o.ok:
                return o
        op.say(f"Copying {clean(n)} {pos}")
        if via_file:
            o = yield Try(t_import(st, dg, tmp, as_name, over))
        else:
            o = yield Try(t_copy(st, sg, n, dg, as_name, over))
        touched(st, dg, o)
        if not o.ok or not move:
            return o
        op.say(f"Verifying {clean(n)} {pos}")
        o = yield Try(t_export(st, dg, as_name or n, tmp2))
        if not o.ok:
            return o
        o = yield Try(FnTask("Comparing", lambda ctx: {"same": same_files(tmp, tmp2)}))
        if not o.ok or not o.data.get("same"):
            return failure("mismatch", "The copy does not match the original, so the original "
                           "was not deleted.")
        op.say(f"Deleting the original {clean(n)} {pos}")
        o = yield Try(t_rm(st, sg, n))
        touched(st, sg, o)
        return o

    verb = "Move" if move else "Copy"
    what = clean(items[0][0]) if len(items) == 1 else f"{len(items)} saves"
    return Operation(f"{verb} {what} to {dg.label}", "move" if move else "copy", body,
                     [sg.key, dg.key], writes=True, written=[sg.key, dg.key] if move else [dg.key])


def make_mount(st, g, mountpoint, rw):
    """rw only ever comes from an explicit confirmation in the UI."""
    def body(op):
        dev = st.device(g.key)
        if dev is None or dev.mount:
            raise OpError("busy", "It is already mounted.")
        if rw and dev.info and dev.info.mount_ro_only:
            raise OpError("readonly", dev.info.why_mount_ro)
        if rw and dev.ps1:
            raise OpError("readonly", "PS1 cards can only be mounted read-only. Use this window to change them.")
        if rw:
            op.say("Checking the card")
            if is_hw_name(g.key) and not g.card_id and dev.info is not None and dev.info.auth == "none":
                # Cards without MagicGate have no ID; the driver itself refuses a changed session.
                if dev.generation != g.generation:
                    raise OpError("stale")
                yield from read_info(st, g.target)
            else:
                yield from check_guard(st, g)
        elif dev.generation != g.generation:
            raise OpError("stale")
        op.say("Starting the driver")
        d = yield st.env.mount_task(g.target, mountpoint, rw)
        return d
    return Operation(f"Mount {g.label} {'read-write' if rw else 'read-only'}", "mount", body,
                     [g.key], writes=rw)


def make_unmount(st, dev):
    mount = dev.mount

    def body(op):
        op.say("Unmounting")
        return (yield st.env.unmount_task(mount, dev.is_hw))
    return Operation(f"Unmount {dev.name}", "unmount", body, [dev.key], writes=True)
