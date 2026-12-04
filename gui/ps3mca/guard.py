"""Development guard: automated runs must never be able to reach the real card.

When the process is a test (offscreen platform, unittest loaded, or the
environment variable below), `hw` is refused unless the program being run is the
fake in gui/tests/.
"""

import os
import sys
import tempfile

ENV = "PS3MCA_SUITE_TESTING"
TESTS_DIR = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "tests"))


no_hardware = False        # set by --no-hardware


class Refused(RuntimeError):
    pass


def testing():
    return (bool(os.environ.get(ENV))
            or os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] in ("offscreen", "minimal")
            or "unittest" in sys.modules)


def is_fake(program):
    real = os.path.realpath(program)
    return os.path.dirname(real) == TESTS_DIR and os.path.basename(real).startswith("fake_")


def is_hw_name(a):
    """An adaptor as the tool names it: "hw" (the first one) or "hw@PORT"."""
    return isinstance(a, str) and (a == "hw" or a.startswith("hw@"))


def has_hw(args):
    return any(is_hw_name(a) for a in args)


def check_command(program, args):
    """Called before every process start. Raises Refused."""
    if has_hw(args) and no_hardware:
        raise Refused("Hardware access is disabled for this run.")
    if has_hw(args) and testing() and not is_fake(program):
        raise Refused("Refusing to touch hardware from a test run.")


def _in_tmp(path):
    tmp = os.path.realpath(tempfile.gettempdir())
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(t) + os.sep)
               for t in (tmp, "/tmp", "/var/tmp"))


def check_mount(program, source, mountpoint):
    if not testing() or is_fake(program):
        return
    if is_hw_name(source) or not _in_tmp(mountpoint):
        raise Refused("Refusing to mount or unmount this from a test run.")


def real_probe_allowed():
    """Reading /proc and the user's mounts is off in tests unless asked for."""
    return not testing() or os.environ.get("PS3MCA_SUITE_REAL_PROBE") == "tmp"


def network_allowed(url_host):
    return not testing() or url_host in ("127.0.0.1", "localhost")
