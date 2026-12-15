"""Validation and formatting. Everything that comes from a card is untrusted."""

import os
import re
import time
import unicodedata

MAX_NAME = 32      # the size of the on-card field; a mounted card accepts 31
CLUSTER = 1024


class NameError_(ValueError):
    """A name from a card (or the user) that must not reach a path."""


def check_name(name):
    """Return `name` if it is safe as one component of a card path."""
    if not isinstance(name, str) or not name:
        raise NameError_("The name is empty.")
    if len(name) > MAX_NAME:
        raise NameError_(f"The name is longer than {MAX_NAME} characters.")
    if name in (".", ".."):
        raise NameError_("The name is reserved.")
    for ch in name:
        if not 0x20 <= ord(ch) < 0x7F:
            raise NameError_("The name contains characters that are not plain ASCII.")
        if ch in "/\\?*":
            raise NameError_(f"The name contains “{ch}”.")
    if name != name.strip():
        raise NameError_("The name starts or ends with a space.")
    if name[0] == "-":
        # It would be parsed as an option by ps3mca-cli.
        raise NameError_("The name starts with “-”.")
    return name


def name_ok(name):
    try:
        check_name(name)
        return True
    except NameError_:
        return False


def split_card_path(path):
    """'A/B' -> ['A', 'B'], refusing anything that could escape the card root."""
    if not isinstance(path, str):
        raise NameError_("The path is not text.")
    if path.startswith("/"):
        path = path[1:]
    parts = path.split("/")
    if not 1 <= len(parts) <= 8:
        raise NameError_("The path has an unsupported depth.")
    return [check_name(p) for p in parts]


def host_filename(name, ext=""):
    """A harmless host file name derived from untrusted text."""
    base = re.sub(r"[^A-Za-z0-9._ +-]", "_", str(name)).strip(" .-") or "save"
    return base[:80] + ext


def image_path(path):
    """Absolute path for an image. Absolute, so it can never read as `hw` or an option."""
    if not isinstance(path, str) or not path or "\0" in path:
        raise ValueError("Not a file path.")
    return os.path.abspath(os.path.expanduser(path))


def clean(text, limit=160):
    """Untrusted text made safe to display: one line, no control or bidi characters."""
    out = []
    for ch in str(text)[: limit * 4]:
        cat = unicodedata.category(ch)
        if ch in "\n\r\t":
            out.append(" ")
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            out.append("·")
        else:
            out.append(ch)
    s = "".join(out)
    return s if len(s) <= limit else s[: limit - 1] + "…"


# Full-width forms (used by every icon.sys title) read badly in a Latin UI font.
def narrow(text):
    out = []
    for ch in text:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:
            ch = chr(o - 0xFEE0)
        elif o == 0x3000:
            ch = " "
        out.append(ch)
    return re.sub(r" {2,}", " ", "".join(out)).strip()


def fmt_kb(kb):
    if kb is None:
        return "–"
    if kb < 10000:
        return f"{int(kb):,} KB"
    return f"{kb / 1024:.1f} MB"


def fmt_bytes(n):
    if n is None:
        return "–"
    if n < 1024:
        return f"{n} B"
    return fmt_kb(round(n / 1024)) if n < 10 << 20 else f"{n / 1048576:.1f} MB"


def fmt_time(t):
    try:
        if not t or t < 0:
            return "–"
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    except (ValueError, OverflowError, OSError):
        return "–"


def fmt_date(t):
    s = fmt_time(t)
    return s[:10]


def fmt_span(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def short_path(path):
    from .plat import show_path
    return show_path(path)


def middle_elide(s, n):
    return s if len(s) <= n else s[: n // 2 - 1] + "…" + s[-(n - n // 2):]


_HEX = re.compile(r"[0-9A-Fa-f]{16,}")


def redact(text, keep=()):
    """Drop long hex runs (key material) from tool messages before logging them."""
    return _HEX.sub(lambda m: m.group() if m.group().lower() in keep else "[redacted]", text)


def unique_path(path):
    """`path`, or the first numbered variant that does not exist."""
    if not os.path.lexists(path):
        return path
    root, ext = os.path.splitext(path)
    for i in range(2, 10000):
        p = f"{root}-{i}{ext}"
        if not os.path.lexists(p):
            return p
    raise OSError("no free file name")


# Save files a card can import (by drop); the format is then told by the content.
SAVE_EXTS = (".psu", ".mcs", ".max", ".cbs", ".xps", ".sps", ".psv")
