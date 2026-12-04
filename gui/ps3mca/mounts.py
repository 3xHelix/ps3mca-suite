"""Mounting, adopting existing mounts, and file operations inside a mounted card."""

import errno
try:
    import fcntl
except ImportError:          # Windows: no launcher script to share a lock with
    fcntl = None
import os
import re
import shutil
import tempfile
import stat
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QProcess, QTimer

from . import guard, ident, plat
from .tasks import FnTask, Outcome, Progress, Task, TaskError, failure
from .util import CLUSTER, check_name, clean, redact, split_card_path, NameError_

FUSERMOUNT = "fusermount3"


@dataclass
class MountInfo:
    mountpoint: str
    ro: bool
    mount_id: int = 0
    dev: tuple = (0, 0)
    pid: int = 0
    source: str = ""        # "hw" or "hw@PORT", an absolute image path, or "" if unknown
    options: str = ""

    @property
    def identity(self):
        return (self.mountpoint, self.mount_id, self.dev, self.pid, self.ro)


@dataclass
class Scan:
    mounts: list = field(default_factory=list)
    daemons: list = field(default_factory=list)   # (pid, source, mountpoint or "")
    tools: list = field(default_factory=list)     # pids of ps3mca-cli processes using hw

    def hw_mount(self):
        return next((m for m in self.mounts if guard.is_hw_name(m.source)), None)

    def hw_users(self, own=()):
        """Processes other than ours that hold (or may hold) the adaptor."""
        return [p for p, s, _ in self.daemons if guard.is_hw_name(s)] + [p for p in self.tools if p not in own]


def resolve(path):
    """Like realpath, but never touches the last component (it may be a busy FUSE root)."""
    path = os.path.abspath(path)
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def _unescape(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), s)


def parse_mountinfo(text):
    out = []
    for line in text.splitlines():
        f = line.split(" ")
        try:
            sep = f.index("-", 6)
            fstype, source, sup = f[sep + 1], f[sep + 2], f[sep + 3]
            if fstype != "fuse" or source not in ("ps3mca", "ps2mc"):        # ps2mc: before the rename
                continue
            major, minor = f[2].split(":")
            opts = f[5].split(",")
            rw = "rw" in opts and "ro" not in opts and "ro" not in sup.split(",")
            out.append(MountInfo(_unescape(f[4]), not rw, int(f[0]), (int(major), int(minor)),
                                 options=f[5]))
        except (ValueError, IndexError):
            continue
    return out


def parse_driver_args(argv, cwd):
    """(source, mountpoint) from a ps3mca-fuse command line (getopt "fio:d:h")."""
    pos, i = [], 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            pos += argv[i + 1:]
            break
        if a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                if a[j] in "od":
                    if j + 1 == len(a):
                        i += 1
                    break
                j += 1
        else:
            pos.append(a)
        i += 1
    src = pos[0] if pos else ""
    mnt = pos[1] if len(pos) > 1 else ""
    if src and not guard.is_hw_name(src):
        src = resolve(os.path.join(cwd, src))
    return src, resolve(os.path.join(cwd, mnt)) if mnt else ""


class MountProbe:
    """Read-only view of the kernel's mounts and the driver processes."""

    def scan(self):
        if not guard.real_probe_allowed() or plat.IS_WIN:
            return Scan()
        s = Scan()
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
                s.mounts = parse_mountinfo(f.read())
        except OSError:
            pass
        uid = os.getuid()
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/comm") as f:
                    comm = f.read().strip()
                if comm not in ("ps3mca-fuse", "ps3mca-cli", "ps2mc-fuse", "ps2mc-tool"):    # also from before the rename
                    continue
                if os.stat(f"/proc/{pid}").st_uid != uid:
                    continue
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    argv = [os.fsdecode(a) for a in f.read().split(b"\0")[:-1]]
                if not argv:
                    continue
                if comm in ("ps3mca-cli", "ps2mc-tool"):
                    if guard.has_hw(argv[1:]) or "watch" in argv[1:2]:
                        s.tools.append(int(pid))
                    continue
                src, mnt = parse_driver_args(argv, os.readlink(f"/proc/{pid}/cwd"))
                s.daemons.append((int(pid), src, mnt))
            except OSError:
                continue
        if guard.testing():   # opted-in tests still may not see anything but their own mounts
            s.mounts = [m for m in s.mounts if guard._in_tmp(m.mountpoint)]
            s.daemons = [d for d in s.daemons if d[2] and guard._in_tmp(d[2])]
            s.tools = []
        for m in s.mounts:
            for pid, src, mnt in s.daemons:
                if mnt == m.mountpoint:
                    m.pid, m.source = pid, src
        return s

    def alive(self, pid):
        return pid > 0 and os.path.isdir(f"/proc/{pid}")


class LauncherLock:
    """The same lock desktop/ps3mca-card takes, so the two can never race."""

    def __init__(self):
        base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        self.path = os.path.join(base, f"ps3mca-card-{os.getuid() if hasattr(os, 'getuid') else 0}.lock")
        self.fd = -1

    def acquire(self):
        if self.fd >= 0 or fcntl is None:
            return True
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.release()
            return False

    def release(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


def check_mountpoint(path, scan):
    """Absolute, existing-or-creatable, empty, ours. Returns the path or raises TaskError."""
    if not path or "\0" in path or "," in path:
        raise TaskError("refused", "The mount folder name is not usable.")
    path = resolve(os.path.expanduser(path))
    if any(m.mountpoint == path for m in scan.mounts):
        raise TaskError("busy", "Something is already mounted there.")
    try:
        os.makedirs(path, exist_ok=True)
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode):
            raise TaskError("refused", "The mount folder is not a directory.")
        if st.st_uid != os.getuid():
            raise TaskError("refused", "The mount folder belongs to another user.")
        if os.listdir(path):
            raise TaskError("refused", "The mount folder is not empty; refusing to mount over it.")
    except OSError as e:
        raise TaskError("io", f"The mount folder cannot be used: {e.strerror}.") from None
    return path


class MountTask(Task):
    def __init__(self, driver, probe, source, mountpoint, rw=False, ecc="auto", keys=""):
        super().__init__("Mounting read-write" if rw else "Mounting read-only",
                         uses_hw=guard.is_hw_name(source), writes=rw)
        self.kind = "mount"
        self.driver, self.probe, self.source = driver, probe, source
        self.mountpoint, self.rw = mountpoint, rw
        self.ecc, self.keys = ecc, keys
        self._tail = []
        self._proc = None

    @property
    def cancellable(self):
        return self.state in ("new", "queued")

    @property
    def critical(self):
        return self.state == "running"

    def _start(self):
        guard.check_command(self.driver, [self.source])
        guard.check_mount(self.driver, self.source, self.mountpoint)
        try:
            self.mountpoint = check_mountpoint(self.mountpoint, self.probe.scan())
        except TaskError as e:
            return self._finish(failure(e.code, str(e)))
        opts = [] if self.rw else ["ro"]
        if guard.is_hw_name(self.source) and self.keys:
            if "," in self.keys:
                return self._finish(failure("refused", "The key file path must not contain a comma."))
            opts.append("mgkeys=" + self.keys)
        if not guard.is_hw_name(self.source) and self.ecc != "auto":
            opts.append(self.ecc)
        args = (["-o", ",".join(opts)] if opts else []) + [self.source, self.mountpoint]
        p = self._proc = QProcess(self)
        p.setStandardInputFile(QProcess.nullDevice())
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.readyReadStandardOutput.connect(self._read)
        p.errorOccurred.connect(self._error)
        p.finished.connect(self._exited)
        p.start(self.driver, args)

    def _read(self):
        for raw in bytes(self._proc.readAllStandardOutput().data()).splitlines():
            t = clean(redact(raw.decode("utf-8", "replace")), 300)
            if t.strip():
                self._tail = (self._tail + [t])[-6:]
                self.line.emit("driver", t)

    def _error(self, e):
        if e == QProcess.ProcessError.FailedToStart:
            self._finish(failure("notstarted", "ps3mca-fuse could not be started. Build it with "
                                 "“make” or set its path in Settings."))

    def _exited(self, code, status):
        self._read()
        if status == QProcess.ExitStatus.CrashExit or code != 0:
            return self._finish(failure("io", "Could not mount. " + " ".join(self._tail[-3:])))
        m = next((m for m in self.probe.scan().mounts if m.mountpoint == self.mountpoint), None)
        if m is None:
            return self._finish(failure("io", "The driver started, but the folder is not mounted."))
        if not self.rw and not m.ro:
            return self._finish(failure("mismatch", "The folder was mounted read-write although "
                                        "read-only was requested. Unmount it."))
        self._finish(Outcome(True, data={"mountpoint": self.mountpoint, "ro": m.ro}))


class UnmountTask(Task):
    """fusermount3 -u (never lazy), then wait until the daemon has flushed and gone."""

    POLL_MS, LIMIT_S = 200, 120

    def __init__(self, mount, probe, fusermount=FUSERMOUNT, uses_hw=False):
        super().__init__("Unmounting", uses_hw=uses_hw, writes=True)
        self.kind = "unmount"
        self.mount, self.probe, self.fusermount = mount, probe, fusermount
        self._out = b""
        self._t0 = 0

    @property
    def cancellable(self):
        return self.state in ("new", "queued")

    @property
    def critical(self):
        return self.state == "running"

    def _start(self):
        guard.check_mount(self.fusermount, self.mount.source, self.mount.mountpoint)
        cur = next((m for m in self.probe.scan().mounts
                    if m.mountpoint == self.mount.mountpoint), None)
        if cur is None:
            return self._finish(Outcome(True, data={"already": True}))
        self.mount = cur
        self._since = time.strftime("%Y-%m-%d %H:%M:%S")
        p = self._proc = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.errorOccurred.connect(self._error)
        p.finished.connect(self._unmounted)
        p.start(self.fusermount, ["-u", self.mount.mountpoint])

    def _error(self, e):
        if e == QProcess.ProcessError.FailedToStart:
            self._finish(failure("notstarted", "fusermount3 could not be started."))

    def _unmounted(self, code, status):
        out = clean(bytes(self._proc.readAll().data()).decode("utf-8", "replace"), 300)
        if code != 0 or status == QProcess.ExitStatus.CrashExit:
            return self._finish(failure("busy", "Could not unmount. Close any window, file or "
                                        f"terminal using the folder and try again. {out}".strip()))
        if not self.mount.pid:
            return self._finish(failure("io", "Unmounted, but the driver process was not found. "
                                        "Wait a minute before unplugging."))
        self._t0 = time.monotonic()
        self._set_progress(Progress("Writing cached data to the card", 0, 0, False))
        self._wait()

    def _wait(self):
        if self.probe.alive(self.mount.pid):
            if time.monotonic() - self._t0 > self.LIMIT_S:
                return self._finish(failure("io", "Still writing to the card. Do NOT unplug it yet."))
            return QTimer.singleShot(self.POLL_MS, self._wait)
        if guard.testing():
            return self._finish(Outcome(True))
        p = self._proc = QProcess(self)
        p.finished.connect(self._journal)
        p.errorOccurred.connect(lambda e: self._finish(Outcome(True, data={"journal": False}))
                                if e == QProcess.ProcessError.FailedToStart else None)
        p.start("journalctl", ["-q", "-t", "ps3mca-fuse", f"_PID={self.mount.pid}",
                               "--since", self._since, "--no-pager"])

    def _journal(self, *_):
        text = bytes(self._proc.readAllStandardOutput().data()).decode("utf-8", "replace")
        for ln in text.splitlines()[-20:]:
            self.line.emit("driver", clean(redact(ln), 300))
        if "NOT saved" in text or "write error" in text:
            return self._finish(failure("io", "Some changes were NOT saved to the card. "
                                        "See the log for what the driver reported."))
        self._finish(Outcome(True))


# --- file operations inside a mount -----------------------------------------

def _oserr(e, what):
    if e.errno in (errno.ENODEV, errno.ENOTCONN, errno.ESHUTDOWN):
        return TaskError("removed", "The card was removed or the driver has stopped.")
    if e.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        return TaskError("readonly", "The card is mounted read-only.")
    if e.errno in (errno.ENOSPC, errno.EDQUOT):
        return TaskError("space")
    if e.errno in (errno.EEXIST, errno.ENOTEMPTY):
        return TaskError("exists")
    if e.errno == errno.ENOENT:
        return TaskError("notfound")
    return TaskError("io", f"{what}: {os.strerror(e.errno) if e.errno else e}.")


_DIR = os.O_RDONLY | plat.O_DIRECTORY | plat.O_NOFOLLOW | plat.O_CLOEXEC
_FILE = plat.READ | plat.O_NONBLOCK
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | plat.O_BINARY | plat.O_NOFOLLOW | plat.O_CLOEXEC
MAX_FILE = 128 << 20


class MountRoot:
    """An open directory handle on the mounted card; everything is relative to it.

    Opening re-checks that the folder is still *that* mount, so a write can never
    land in the plain directory underneath, and that it is read-write if needed.
    """

    def __init__(self, probe, mount, write=False):
        self.probe, self.mount, self.write = probe, mount, write

    def __enter__(self):
        self.check()
        try:
            self.fd = os.open(self.mount.mountpoint, _DIR)
        except OSError as e:
            raise _oserr(e, "The card folder cannot be opened") from None
        st = os.fstat(self.fd)
        if (os.major(st.st_dev), os.minor(st.st_dev)) != tuple(self.mount.dev):
            os.close(self.fd)
            raise TaskError("stale", "The folder is no longer the mounted card.")
        return self

    def check(self):
        cur = next((m for m in self.probe.scan().mounts
                    if m.mountpoint == self.mount.mountpoint), None)
        if cur is None or cur.identity != self.mount.identity:
            raise TaskError("stale", "The card was unmounted or remounted. Nothing was written.")
        if self.write and cur.ro:
            raise TaskError("readonly", "The card is mounted read-only.")

    def __exit__(self, *a):
        os.close(self.fd)

    def opendir(self, name):
        return os.open(check_name(name), _DIR, dir_fd=self.fd)

    def free_kb(self):
        if not hasattr(os, "fstatvfs"):
            u = shutil.disk_usage(self.mount.mountpoint)
            return u.free // 1024, u.total // 1024
        v = os.fstatvfs(self.fd)
        return v.f_bavail * v.f_frsize // 1024, v.f_blocks * v.f_frsize // 1024


def _guarded(what, fn):
    def run(ctx):
        try:
            return fn(ctx)
        except NameError_ as e:
            raise TaskError("refused", f"Unsafe name on the card: {e}") from None
        except OSError as e:
            raise _oserr(e, what) from None
    return run


def _listing(root, ctx):
    entries = []

    def walk(fd, prefix, depth):
        for n in sorted(os.listdir(fd)):
            ctx.check()
            if len(entries) >= 20000:
                return
            st = os.stat(n, dir_fd=fd, follow_symlinks=False)
            isdir = stat.S_ISDIR(st.st_mode)
            if not isdir and not stat.S_ISREG(st.st_mode):
                continue
            entries.append({"path": prefix + n, "dir": isdir, "size": 0 if isdir else st.st_size,
                            "mode": 0, "created": 0, "modified": int(st.st_mtime),
                            "protected": False})
            if isdir and depth < 4:
                sub = os.open(n, _DIR, dir_fd=fd)
                try:
                    walk(sub, prefix + n + "/", depth + 1)
                finally:
                    os.close(sub)
    walk(root.fd, "", 0)
    return entries


def _read_all(fd_dir, name, ctx, limit=MAX_FILE):
    fd = os.open(check_name(name), _FILE, dir_fd=fd_dir)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise TaskError("unsupported", "Not a regular file.")
        out = bytearray()
        while len(out) <= limit:
            ctx.check()
            b = f.read(65536)
            if not b:
                return bytes(out)
            out += b
    raise TaskError("unsupported", "The file is too large.")


def write_new_file(path, data):
    """Create `path` with `data`, never replacing anything and never leaving half a file."""
    tmp = f"{path}.part-{os.getpid()}"
    fd = os.open(tmp, _NEW, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise TaskError("exists", "The output file already exists.") from None
        except OSError:
            if os.path.lexists(path):
                raise TaskError("exists", "The output file already exists.") from None
            os.rename(tmp, path)
            return
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


class MountBackend:
    """File operations on a mounted card. Writes only when it is mounted RW *now*."""

    def __init__(self, probe, mount):
        self.probe, self.mount = probe, mount

    def _task(self, label, fn, writes=False):
        return FnTask(label, _guarded(label, fn), writes=writes)

    def ls(self):
        def run(ctx):
            with MountRoot(self.probe, self.mount) as r:
                e = _listing(r, ctx)
                free, total = r.free_kb()
                return {"entries": e, "free_kb": free, "total_kb": total}
        return self._task("Reading the mounted card", run)

    def read(self, path, limit=4 << 20):
        def run(ctx):
            parts = split_card_path(path)
            with MountRoot(self.probe, self.mount) as r:
                fd = os.dup(r.fd)
                try:
                    for p in parts[:-1]:
                        nxt = os.open(p, _DIR, dir_fd=fd)
                        os.close(fd)
                        fd = nxt
                    return {"data": _read_all(fd, parts[-1], ctx, limit)}
                finally:
                    os.close(fd)
        return self._task("Reading a file", run)

    def export(self, name, out):
        def run(ctx):
            if not ident.have_psu():
                raise TaskError("unsupported", "The PSU module is not installed.")
            check_name(name)
            if os.path.lexists(out):
                raise TaskError("exists", "The output file already exists.")
            with MountRoot(self.probe, self.mount) as r:
                d = r.opendir(name)
                try:
                    files = []
                    names = sorted(os.listdir(d))
                    if names == ["icon.ps1", "save.mcs"]:
                        write_new_file(out, _read_all(d, "save.mcs", ctx))
                        return {"path": out, "files": 1}
                    for i, n in enumerate(names):
                        ctx.progress("Reading files", i, len(names), True)
                        st = os.stat(n, dir_fd=d, follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode):
                            raise TaskError("unsupported", "The folder contains something that a "
                                            "PSU file cannot hold.")
                        t = int(st.st_mtime)
                        files.append((n, _read_all(d, n, ctx), 0x8497, t, t))
                finally:
                    os.close(d)
            m = ident.psu()
            write_new_file(out, m.build(m.Save(name, files)))
            return {"path": out, "files": len(files)}
        return self._task(f"Exporting {clean(name)}", run)

    def import_(self, psu_path, as_name=None, overwrite=False):
        def run(ctx):
            if not ident.have_psu():
                raise TaskError("unsupported", "The PSU module is not installed.")
            with open(psu_path, "rb") as f:
                data = f.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise TaskError("unsupported", "The file is too large.")
            try:
                save = ident.psu().parse(data)
            except Exception:
                raise TaskError("badfs", "This is not a readable PSU file.") from None
            name = check_name(as_name or save.name)
            files = [(check_name(f[0]), bytes(f[1]), f[-1]) for f in save.files]
            if len({f[0].lower() for f in files}) != len(files):
                raise TaskError("badfs", "The PSU file lists the same file twice.")
            return self._write_save(ctx, name, files, overwrite)
        return self._task("Importing", run, writes=True)

    def _write_save(self, ctx, name, files, overwrite):
        with MountRoot(self.probe, self.mount, write=True) as r:
            names = os.listdir(r.fd)
            if name in names and not overwrite:
                raise TaskError("exists")
            need = sum((len(d) + CLUSTER - 1) // CLUSTER + 1 for _, d, _ in files) + 4
            if need > r.free_kb()[0]:
                raise TaskError("space")
            tmp = next(t for t in (f"_PS3MCA_TMP{i}" for i in range(1000)) if t not in names)
            old = next(t for t in (f"_PS3MCA_OLD{i}" for i in range(1000)) if t not in names)
            ctx.check()
            ctx.progress("Writing files", 0, len(files), True, force=True)
            os.mkdir(tmp, dir_fd=r.fd)
            placed = False
            try:
                d = os.open(tmp, _DIR, dir_fd=r.fd)
                try:
                    for i, (n, data, t) in enumerate(files):
                        ctx.check()
                        ctx.progress("Writing files", i, len(files), True)
                        fd = os.open(n, _NEW, 0o644, dir_fd=d)
                        with os.fdopen(fd, "wb") as f:
                            f.write(data)
                            f.flush()
                            os.fsync(f.fileno())
                        if isinstance(t, int) and 0 < t < 1 << 32:
                            try:
                                os.utime(n, (t, t), dir_fd=d)
                            except OSError:
                                pass
                    for i, (n, data, _) in enumerate(files):
                        ctx.progress("Reading back", i, len(files), True)
                        if _read_all(d, n, ctx) != data:
                            raise TaskError("mismatch", "Data read back from the card differs.")
                finally:
                    os.close(d)
                ctx.progress("Putting the save in place", 0, 1, False, force=True)
                r.check()
                swapped = name in os.listdir(r.fd)
                if swapped:
                    if not overwrite:
                        raise TaskError("exists")
                    os.rename(name, old, src_dir_fd=r.fd, dst_dir_fd=r.fd)
                try:
                    os.rename(tmp, name, src_dir_fd=r.fd, dst_dir_fd=r.fd)
                    placed = True
                except OSError:
                    if swapped:
                        os.rename(old, name, src_dir_fd=r.fd, dst_dir_fd=r.fd)
                    raise
                if swapped:
                    self._rmtree(r, old)
            finally:
                if not placed:
                    try:
                        self._rmtree(r, tmp)
                    except OSError:
                        pass
        return {"name": name}

    @staticmethod
    def _rmtree(r, name):
        d = os.open(name, _DIR, dir_fd=r.fd)
        try:
            for n in os.listdir(d):
                st = os.stat(n, dir_fd=d, follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    raise TaskError("unsupported", "The save contains a folder; delete it by hand.")
            for n in os.listdir(d):
                os.unlink(n, dir_fd=d)
        finally:
            os.close(d)
        os.rmdir(name, dir_fd=r.fd)

    def rm(self, name):
        def run(ctx):
            check_name(name)
            with MountRoot(self.probe, self.mount, write=True) as r:
                ctx.progress("Deleting", 0, 1, False, force=True)
                self._rmtree(r, name)
            return {}
        return self._task(f"Deleting {clean(name)}", run, writes=True)
