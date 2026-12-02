"""User settings: a small validated JSON file, written atomically."""

import json
import os
import tempfile

from . import plat

ACCENTS = {"blue": "#1ea0ff", "cyan": "#22c7e6", "violet": "#8f7bff", "green": "#2fcf95",
           "rose": "#ff6b93"}

DEFAULTS = {
    "mountpoint": plat.default_mountpoint(),
    "mount_mode": "ro",            # ro | rw (rw still always asks)
    "mount_ecc": "auto",           # auto | ecc | noecc  (images only)
    "automount": "off",            # off | ro | ask_rw
    "autoload": True,              # read contents when a card appears
    "notify": True,
    "backup_dir": plat.default_backup_dir(),
    "backup_format": "ps2",        # ps2 | raw
    "verify": True,
    "readback": True,              # read back what was written to a card (off: blind, about twice as fast)
    "verify_card": False,          # verify backups by reading the card again instead of the file
    "accent": "blue",
    "reduce_motion": False,
    "tool_path": "",
    "driver_path": "",
    "keys_path": "",
    "recent": [],
    "mcp_device": "",              # MemCard PRO2 device ID (its MAC); only if the user asked to keep it
    "view": "grid",                # grid | table
}
_CHOICES = {"mount_mode": ("ro", "rw"), "automount": ("off", "ro", "ask_rw"),
            "backup_format": ("ps2", "raw"), "accent": tuple(ACCENTS),
            "view": ("grid", "table"), "mount_ecc": ("auto", "ecc", "noecc")}


def xdg(var, default):
    v = os.environ.get(var, "")
    return v if os.path.isabs(v) else os.path.expanduser(default)


# The folders keep the earlier name, so existing settings, backups paths and caches stay where they are.
# Windows: %APPDATA%\ps3mca-suite and %LOCALAPPDATA%\ps3mca-suite\cache.
def config_dir():
    return plat.app_dir("config")


def data_dir():
    return plat.app_dir("data")


def cache_dir():
    return plat.app_dir("cache")


class Settings:
    def __init__(self, path=None, persist=True):
        self.path = path or os.path.join(config_dir(), "settings.json")
        self.persist = persist
        self._d = dict(DEFAULTS, recent=[])
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, RecursionError):
            raw = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in DEFAULTS and self._valid(k, v):
                    self._d[k] = v

    @staticmethod
    def _valid(k, v):
        if k in _CHOICES:
            return v in _CHOICES[k]
        if k == "recent":
            return isinstance(v, list) and all(isinstance(x, str) for x in v)
        if k == "mcp_device":
            return isinstance(v, str) and (v == "" or len(v) == 12 and all(c in "0123456789abcdef" for c in v))
        return type(v) is type(DEFAULTS[k])

    def __getattr__(self, k):
        try:
            return self.__dict__["_d"][k]
        except KeyError:
            raise AttributeError(k) from None

    def get(self, k):
        return self._d[k]

    def set(self, **kw):
        for k, v in kw.items():
            if not self._valid(k, v):
                raise ValueError(f"bad value for {k}")
            self._d[k] = v
        self.save()

    def path_of(self, k):
        return os.path.expanduser(self._d[k])

    def add_recent(self, path):
        r = [path] + [p for p in self._d["recent"] if p != path]
        self.set(recent=r[:10])

    def save(self):
        if not self.persist:
            return
        d = os.path.dirname(self.path)
        try:
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".settings-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._d, f, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass
