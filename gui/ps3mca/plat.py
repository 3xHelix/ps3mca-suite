"""Where Windows and Linux differ. Everything else is the same code."""

import os

IS_WIN = os.name == "nt"

# os.open() on Windows defaults to text mode, which turns CR LF into LF and would change card data.
O_BINARY = getattr(os, "O_BINARY", 0)
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
READ = os.O_RDONLY | O_BINARY | O_NOFOLLOW | O_CLOEXEC

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200

NO_MOUNT = "Mounting is not available on Windows yet. Everything else works without it."


def exe(name):
    return name + ".exe" if IS_WIN and not name.lower().endswith(".exe") else name


def app_dir(kind):
    """config, data or cache folder of the app. Settings, profiles and downloads from before the rename
    (ps2mc-studio) are copied over the first time; the old folders are left as they were."""
    new = _app_dir(kind, "ps3mca-suite")
    if kind != "cache" and not os.path.exists(new):
        old = _app_dir(kind, "ps2mc-studio")
        if os.path.isdir(old) and not os.path.islink(old):
            import shutil
            try:
                shutil.copytree(old, new, symlinks=True)
            except OSError:
                pass
    return new


def _app_dir(kind, name):
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA" if kind == "cache" else "APPDATA") or os.path.expanduser("~")
        return os.path.join(base, name, "cache") if kind == "cache" else os.path.join(base, name)
    var, default = {"config": ("XDG_CONFIG_HOME", "~/.config"), "data": ("XDG_DATA_HOME", "~/.local/share"),
                    "cache": ("XDG_CACHE_HOME", "~/.cache")}[kind]
    v = os.environ.get(var, "")
    return os.path.join(v if os.path.isabs(v) else os.path.expanduser(default), name)


def documents():
    """The user's Documents folder; on Windows wherever it really is (it may be moved to OneDrive)."""
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes
            guid = (ctypes.c_byte * 16).from_buffer_copy(bytes.fromhex("d0 9a d3 fd 8f 23 af 46 ad b4 6c 85 48 03 69 c7"
                                                                       .replace(" ", "")))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0:
                p = out.value
                ctypes.windll.ole32.CoTaskMemFree(out)
                return p
        except (OSError, AttributeError, ValueError):
            pass
        return os.path.join(os.path.expanduser("~"), "Documents")
    return "~/Documents"


def default_backup_dir():
    return os.path.join(documents(), "PS2 Backups") if IS_WIN else "~/Documents/PS2 Backups"


def default_mountpoint():
    return os.path.join(os.path.expanduser("~"), "ps3mca-card") if IS_WIN else "~/ps3mca-card"


def show_path(path):
    """How a path is shown: ~/… on Linux, the full path with backslashes on Windows."""
    if IS_WIN:
        return os.path.normpath(path)
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def keys_hint():
    if IS_WIN:
        return (os.path.join(os.environ.get("APPDATA", ""), "ps3mca", "ps3mca.ini") + ", then " +
                os.path.join(os.environ.get("APPDATA", ""), "ps2mc-fuse", "ps3mca.ini") + ", then " +
                os.path.join(os.environ.get("USERPROFILE", ""), "ps3mca.ini"))
    return "~/.config/ps3mca/ps3mca.ini, then ~/.config/ps2mc-fuse/ps3mca.ini, then ~/ps3mca.ini"


def adaptor_help():
    if IS_WIN:
        return ("Windows needs the WinUSB driver for the adaptor, once: run Zadig, choose the device 054C 02EA "
                "(Options → List All Devices) and install WinUSB.")
    return "Install the device rule once: sudo make install, then plug the adaptor in again."
