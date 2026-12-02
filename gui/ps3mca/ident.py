"""Agent-B parsers, loaded lazily, with small fallbacks so the app always starts."""

import importlib
import re

_cache = {}


def _load(name):
    if name not in _cache:
        try:
            _cache[name] = importlib.import_module("ps3mca." + name)
        except Exception:  # missing or broken: the UI falls back to drawn glyphs
            _cache[name] = None
    return _cache[name]


def _call(module, func, *args):
    m = _load(module)
    if m is None or not hasattr(m, func):
        return False, None
    try:
        return True, getattr(m, func)(*args)
    except Exception:
        return True, None


_CODE = re.compile(r"^[A-Z]{2}(S[LC][A-Z]{2}|PBPX|PSXC)-?(\d{5})")
_REGIONS = {"U": "NTSC-U", "E": "PAL", "P": "NTSC-J", "J": "NTSC-J", "M": "NTSC-J",
            "A": "NTSC-J", "K": "NTSC-K", "C": "NTSC-C"}


def product_code(folder):
    ok, v = _call("formats.titles", "product_code", folder)
    if ok:
        return v if isinstance(v, str) else None
    m = _CODE.match(folder)
    return f"{m[1]}-{m[2]}" if m else None


def region(code):
    if not code:
        return None
    ok, v = _call("formats.titles", "region", code)
    if ok:
        return v if isinstance(v, str) else None
    return _REGIONS.get(code[2:3])


def kind(folder, has_icon):
    ok, v = _call("formats.titles", "kind", folder, has_icon)
    if ok and v in ("save", "system", "app", "folder"):
        return v
    if re.match(r"^B[AEIRJ](EXEC|DATA)-SYSTEM$", folder) or folder in ("SYS-CONF",):
        return "system"
    if product_code(folder):
        return "save"
    return "app" if has_icon else "folder"


def parse_icon_sys(data):
    ok, v = _call("formats.icon_sys", "parse", data)
    return v if ok else None


def parse_icon_model(data):
    ok, v = _call("formats.icon_model", "parse", data)
    return v if ok else None


def make_renderer(size):
    m = _load("render3d")
    try:
        return m.IconRenderer(size) if m else None
    except Exception:
        return None


def parse_ps1_icon(data):
    ok, v = _call("formats.ps1", "parse_icon", data)
    return v if ok else None


def have_psu():
    m = _load("formats.psu")
    return m is not None and hasattr(m, "parse") and hasattr(m, "build")


def psu():
    return _load("formats.psu")
