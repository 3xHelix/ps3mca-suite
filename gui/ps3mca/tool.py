"""ps3mca-cli: argument building, protocol parsing and the process wrapper."""

import json
import os
import signal

from PySide6.QtCore import QProcess, QProcessEnvironment

from . import guard, plat
from .tasks import Outcome, Progress, Task, failure
from .util import clean, redact

MAX_LINE = 32 << 20
ERROR_CODES = {"usage", "no_card", "removed", "busy", "auth", "ecc", "io", "space", "exists",
               "notfound", "readonly", "mismatch", "badfs", "unsupported", "cancelled", "confirm",
               "not_ready", "notempty"}
HW_WRITERS = {"put": 0, "import": 0, "copy": 2, "rm": 0, "restore": 1, "format": 0, "undelete": 0, "sign": 0,
              "sd-put": 0, "sd-rm": 0, "sd-mkdir": 0}


class EventParser:
    """JSON lines in, events out. Any malformed line poisons the run."""

    def __init__(self):
        self.buf = bytearray()
        self.terminal = None
        self.bad = None

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > MAX_LINE:
                    self.bad = "line too long"
                    self.buf.clear()
                break
            line = bytes(self.buf[:i])
            del self.buf[: i + 1]
            if line.strip():
                ev = self._line(line)
                if ev:
                    out.append(ev)
        return out

    def _line(self, line):
        if self.terminal is not None:
            self.bad = "output after the final event"
            return None
        try:
            ev = json.loads(line.decode("utf-8", "strict"), parse_constant=self._const)
        except (ValueError, RecursionError):
            self.bad = "a line is not JSON"
            return None
        if not isinstance(ev, dict) or not isinstance(ev.get("ev"), str):
            self.bad = "a line is not an event"
            return None
        if ev["ev"] in ("result", "error"):
            self.terminal = ev
        return ev

    @staticmethod
    def _const(c):
        raise ValueError(c)

    def outcome(self, exit_code, crashed):
        """The only place that can turn a run into a success."""
        if self.buf.strip():
            self.bad = self.bad or "output ends in the middle of a line"
        t = self.terminal
        if crashed:
            return failure("crash")
        if self.bad:
            return failure("protocol", f"The tool gave an unreadable answer ({self.bad}).")
        if t is None:
            return failure("crash", f"The tool stopped without a result (exit code {exit_code}).")
        if t["ev"] == "result":
            if exit_code != 0:
                return failure("protocol", "The tool reported a result but exited with an error.")
            return Outcome(True, data={k: v for k, v in t.items() if k != "ev"})
        code = t.get("code")
        if code not in ERROR_CODES or exit_code == 0:
            return failure("protocol")
        return failure(code, clean(redact(str(t.get("msg") or "")), 500))


PHASES = {"read": "Reading", "write": "Writing", "verify": "Verifying", "compare": "Comparing",
          "check": "Checking", "export": "Reading", "backup": "Reading", "convert": "Converting"}
SPEED_NAMES = ("read_start", "read_data", "finish", "write_start", "write_data", "erase", "erase_confirm", "erase_wait")


def parse_progress(ev):
    def num(v):
        return max(0, min(int(v), 1 << 53)) if isinstance(v, int) and not isinstance(v, bool) else 0
    phase = clean(ev.get("phase") or "", 60)
    phase = PHASES.get(phase, phase[:1].upper() + phase[1:])
    return Progress(phase, num(ev.get("done")), num(ev.get("total")),
                    ev.get("cancellable") is True)


def build(cmd, *args, confirm_id=None, pre_backup=None, opts=()):
    """Arguments for one command, with the contract's requirements for `hw` enforced."""
    args = [str(a) for a in args]
    if cmd in HW_WRITERS:
        i = HW_WRITERS[cmd]
        if len(args) > i and guard.is_hw_name(args[i]):
            if not (isinstance(confirm_id, str) and len(confirm_id) == 16
                    and all(c in "0123456789abcdefABCDEF" for c in confirm_id)):
                raise guard.Refused("No confirmed card ID for a hardware write.")
            if cmd in ("restore", "format") and not pre_backup and not (
                    cmd == "format" and "--no-pre-backup" in opts):
                raise guard.Refused("A safety backup is required before this.")
    for a in args:
        if a.startswith("-") or not a or "\0" in a:
            raise guard.Refused("Unsafe argument.")
    out = [cmd, *args, *opts]
    if confirm_id:
        out += ["--confirm-id", confirm_id]
    if pre_backup:
        out += ["--pre-backup", pre_backup]
    return out


class ToolTask(Task):
    def __init__(self, program, args, label, writes=False, keys=""):
        super().__init__(label, uses_hw=guard.has_hw(args[1:]), writes=writes)
        self.program, self.args = program, list(args)
        if keys and self.uses_hw:
            self.args += ["--keys", keys]
        self._parser = EventParser()
        self._proc = None
        self._err = b""
        self._lines = 0

    def on_event(self, ev):
        """Non-terminal, non-progress events (watch overrides this)."""

    def _start(self):
        guard.check_command(self.program, self.args)
        p = self._proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", "C.UTF-8")
        p.setProcessEnvironment(env)
        if plat.IS_WIN:
            # No signals: stdin stays a pipe, and cancelling writes "q" to it (the helper still refuses while
            # writing). No console window, and a group of its own so a Ctrl+C elsewhere cannot reach it.
            def flags(a):
                a.flags |= plat.CREATE_NO_WINDOW | plat.CREATE_NEW_PROCESS_GROUP
            try:
                p.setCreateProcessArgumentsModifier(flags)
            except AttributeError:
                pass
        else:
            p.setStandardInputFile(QProcess.nullDevice())
            try:  # our Ctrl+C or a closing terminal must not reach a process writing flash
                params = QProcess.UnixProcessParameters()
                params.flags = QProcess.UnixProcessFlag.CreateNewSession
                p.setUnixProcessParameters(params)
            except (AttributeError, TypeError):
                pass
        p.readyReadStandardOutput.connect(self._stdout)
        p.readyReadStandardError.connect(self._stderr)
        p.errorOccurred.connect(self._error)
        p.finished.connect(self._exited)
        p.start(self.program, self.args)

    def pid(self):
        return self._proc.processId() if self._proc else 0

    def _cancel(self):
        pid = self.pid()
        if pid > 0 and plat.IS_WIN:
            self._proc.write(b"q\n")     # the helper's stdin watcher: same as SIGTERM, the tool decides
        elif pid > 0:
            os.kill(pid, signal.SIGTERM)  # never SIGKILL: the tool decides when it is safe

    def _stdout(self):
        for ev in self._parser.feed(bytes(self._proc.readAllStandardOutput().data())):
            if ev["ev"] == "progress":
                self._set_progress(parse_progress(ev))
            elif ev["ev"] not in ("result", "error"):
                self.on_event(ev)
        if self._parser.bad and self._parser.buf:
            self._parser.buf.clear()

    def _stderr(self):
        self._err += bytes(self._proc.readAllStandardError().data())
        *lines, self._err = self._err.replace(b"\r", b"\n").split(b"\n")
        self._err = self._err[-4096:]
        for raw in lines:
            self._log(raw)

    def _log(self, raw):
        text = clean(redact(raw.decode("utf-8", "replace")), 400)
        if text.strip() and self._lines < 5000:
            self._lines += 1
            self.line.emit("tool", text)

    def _error(self, e):
        if e == QProcess.ProcessError.FailedToStart:
            self._finish(failure("notstarted", f"{os.path.basename(self.program)} could not be "
                                 "started. Check its path in Settings."))

    def _exited(self, code, status):
        self._stdout()
        self._stderr()
        if self._err.strip():
            self._log(self._err)
        self._finish(self._parser.outcome(code, status == QProcess.ExitStatus.CrashExit))


def _port_ok(p):
    """A USB port as the tool names it, e.g. "3-1.2"."""
    return isinstance(p, str) and 0 < len(p) < 32 and all(c in "0123456789-." for c in p)


class WatchTask(ToolTask):
    """`watch`: long-running, hardware presence only."""

    def __init__(self, program, on_card, on_adaptor, keys="", skip=(), on_ports=None):
        skip = [p for p in skip if _port_ok(p)]
        super().__init__(program, ["watch", *(["--skip", ",".join(skip)] if skip else [])], "Watching for cards")
        self.uses_hw = True
        self._on_card, self._on_adaptor, self._on_ports = on_card, on_adaptor, on_ports

    @property
    def cancellable(self):
        return self.state == "running"

    def _start(self):
        # `watch` has no `hw` argument, so it is checked explicitly.
        guard.check_command(self.program, ["watch", "hw"])
        super()._start()

    def on_event(self, ev):
        port = ev.get("port")
        if port is not None and not _port_ok(port):
            return
        if ev["ev"] == "card" and isinstance(ev.get("present"), bool):
            t = ev.get("type")
            self._on_card(ev["present"], t if t in (0, 1, 2, 3, 4) else 0, port)  # 3: no card ready, 4: a microSD adapter
        elif ev["ev"] == "adaptor" and isinstance(ev.get("present"), bool):
            self._on_adaptor(ev["present"], port, ev.get("busy") is True)
        elif ev["ev"] == "adaptors" and isinstance(ev.get("ports"), list) and self._on_ports:
            kinds = ev.get("kinds") if isinstance(ev.get("kinds"), list) else []
            pairs = [(p, kinds[i] if i < len(kinds) and kinds[i] in ("sony", "emulator") else "unknown")
                     for i, p in enumerate(ev["ports"][:16]) if _port_ok(p)]
            self._on_ports([p for p, _ in pairs], [k for _, k in pairs])
