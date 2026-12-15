"""Settings files of PS2 homebrew (OPL, FreeMcBoot, uLaunchELF): `key=value` text, edited in place.

Everything that is not a value being changed stays byte for byte as it was: comments, unknown keys, order,
spacing around '=', line endings. Files are treated as Latin-1 so that any byte survives a round trip."""

import ipaddress
import re
from dataclasses import dataclass, field as dfield

_LINE = re.compile(r"^(?P<pre>[ \t]*)(?P<key>[A-Za-z0-9_.\-$]+)(?P<sep>[ \t]*=[ \t]*)(?P<val>.*?)(?P<post>[ \t]*)$")
_SAFE = re.compile(r"[\x20-\x7e\xa0-\xff]*")
MAX_FILE = 64 << 10


class ConfError(ValueError):
    pass


class ConfFile:
    def __init__(self, data=b"", default_sep="="):
        if len(data) > MAX_FILE:
            raise ConfError("The file is too large to be a settings file.")
        text = data.decode("latin-1")
        self.nl = "\r\n" if "\r\n" in text else "\n"
        self.final_nl = text.endswith(("\n", "\r"))
        self.lines = text.split(self.nl) if text else []
        if self.final_nl and self.lines and self.lines[-1] == "":
            self.lines.pop()
        seps = [m["sep"] for m in map(_LINE.match, self.lines) if m]
        self.sep = max(set(seps), key=seps.count) if seps else default_sep
        self.original = bytes(data)

    def _find(self, key):
        for i, line in enumerate(self.lines):
            m = _LINE.match(line)
            if m and m["key"] == key:
                return i, m
        return None, None

    def keys(self):
        return [m["key"] for m in map(_LINE.match, self.lines) if m]

    def get(self, key, default=None):
        _, m = self._find(key)
        return m["val"] if m else default

    def items(self):
        seen, out = set(), []
        for m in map(_LINE.match, self.lines):
            if m and m["key"] not in seen:
                seen.add(m["key"])
                out.append((m["key"], m["val"]))
        return out

    def set(self, key, value):
        value = str(value)
        if not _SAFE.fullmatch(value) or value != value.strip(" \t"):
            raise ConfError(f"{key}: the value has characters that cannot be stored.")
        i, m = self._find(key)
        if m:
            if m["val"] != value:
                self.lines[i] = f"{m['pre']}{key}{m['sep']}{value}{m['post']}"
        else:
            self.lines.append(f"{key}{self.sep}{value}")
            self.final_nl = True

    def remove(self, key):
        i, _ = self._find(key)
        if i is not None:
            del self.lines[i]

    def to_bytes(self):
        if not self.lines:
            return b""
        return (self.nl.join(self.lines) + (self.nl if self.final_nl else "")).encode("latin-1")

    @property
    def changed(self):
        return self.to_bytes() != self.original

    def changes(self):
        """[(key, old or None, new or None)] against the file as it was read."""
        old = dict(ConfFile(self.original).items())
        new = dict(self.items())
        return [(k, old.get(k), new.get(k)) for k in list(old) + [k for k in new if k not in old]
                if old.get(k) != new.get(k)]


def cnf_problems(data, signed=False):
    """Parse like FreeMcBoot / uLaunchELF's get_CNF_string. signed=True is FreeMcBoot 1.966's build, which loops for
    ever on a byte above 127 at the start of a line or in a comment. Returns a list of problems, [] if none."""
    b, i, n, first = data, 0, len(data), None
    while True:
        while i < n and 0 < b[i] <= 0x20:
            i += 1
        if i >= n or b[i] == 0:
            break
        c = b[i]
        if c >= 0x80 and signed:
            return [f"Byte {i}: a character FreeMcBoot 1.966 cannot read. The console would hang at start-up."]
        if c < 0x41:                                    # comment line
            j = i
            while j < n and b[j] not in (10, 13, 0):
                if b[j] >= 0x80 and signed:
                    return [f"Byte {j}: a character FreeMcBoot 1.966 cannot read, in a comment. "
                            "The console would hang at start-up."]
                j += 1
            i = j
            continue
        j = i
        while j < n and (0x41 <= b[j] <= 0x7f or 0x30 <= b[j] <= 0x39):
            j += 1
        name = b[i:j].decode("latin-1")
        while j < n and 0 < b[j] <= 0x20:
            j += 1
        if j >= n or b[j] != 0x3d:
            return [f"After {name!r}: not a 'name = value' line. Everything after it would be ignored."]
        j += 1
        while j < n and 0 < b[j] <= 0x20 and b[j] not in (10, 13, 7):
            j += 1
        if j >= n:
            break
        while j < n and b[j] not in (10, 13, 0):
            j += 1
        if first is None:
            first = name
        i = j
    if first != "CNF_version":
        return ["The first setting must be CNF_version, or the whole file is ignored."]
    return []


class IpconfigFile:
    """SYS-CONF/IPCONFIG.DAT: `IP NETMASK GATEWAY` on one line, read by uLaunchELF, ps2link and SMS
    (OPL only when it has no conf_network.cfg). Written with single spaces and no line end."""

    KEYS = ("ip", "netmask", "gateway")
    MAX = 47

    def __init__(self, data=b"", default_sep=None):
        self.original = bytes(data)
        head = data.split(b"\0")[0].decode("latin-1")
        parts = head.split()
        self.values = dict(zip(self.KEYS, parts[:3]))
        self.extra = parts[3:]

    def get(self, key, default=None):
        return self.values.get(key, default)

    def items(self):
        return [(k, self.values[k]) for k in self.KEYS if k in self.values]

    def keys(self):
        return [k for k, _ in self.items()]

    def set(self, key, value):
        if key not in self.KEYS:
            raise ConfError(f"{key}: not part of IPCONFIG.DAT.")
        self.values[key] = str(ipaddress.IPv4Address(str(value).strip()))

    def to_bytes(self):
        if all(self.values.get(k) for k in self.KEYS):
            out = " ".join(self.values[k] for k in self.KEYS).encode()
            if out == b" ".join(self.original.split(b"\0")[0].split()[:3]):
                return self.original
            return out
        return self.original

    @property
    def changed(self):
        return self.to_bytes() != self.original

    def changes(self):
        old = dict(IpconfigFile(self.original).items())
        return [(k, old.get(k), self.values.get(k)) for k in self.KEYS if old.get(k) != self.values.get(k)]


# --- what the editor knows about a key -----------------------------------------------------------

@dataclass
class Field:
    key: str
    label: str
    kind: str = "text"                 # text | int | bool | choice | ip | ip_opt (may be empty) | color | path | secret
    group: str = ""
    help: str = ""
    choices: list = dfield(default_factory=list)      # [(value, label)]
    lo: int = None
    hi: int = None
    maxlen: int = 255
    default: str = None
    bool_values: tuple = ("0", "1")
    required: bool = False          # an empty value would be harmful (e.g. disables a button)
    only: tuple = ()                # program versions this applies to; empty: all
    no_space: bool = False
    ascii: bool = False             # plain ASCII only (FreeMcBoot hangs on some bytes above 127)
    keywords: tuple = ()            # for "launch": words accepted besides paths
    prefixes: tuple = ()            # for "launch": accepted path starts

    def check(self, value):
        """The value as it will be stored, or ConfError."""
        v = str(value).strip()
        if self.kind == "bool":
            if v in self.bool_values:
                return v
            raise ConfError(f"{self.label}: on or off.")
        if self.kind == "int":
            try:
                n = int(v, 0)
            except ValueError:
                raise ConfError(f"{self.label}: a whole number.") from None
            if (self.lo is not None and n < self.lo) or (self.hi is not None and n > self.hi):
                raise ConfError(f"{self.label}: from {self.lo} to {self.hi}.")
            return str(n)
        if self.kind == "choice":
            if v in [c[0] for c in self.choices]:
                return v
            raise ConfError(f"{self.label}: not one of the choices.")
        if self.kind == "ip_opt" and not v:
            return ""
        if self.kind in ("ip", "ip_opt"):
            try:
                return str(ipaddress.IPv4Address(v))
            except ValueError:
                raise ConfError(f"{self.label}: an address like 192.168.0.10.") from None
        if self.kind == "color":
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", v):
                return v.upper()
            raise ConfError(f"{self.label}: a colour like #1EA0FF.")
        if self.kind == "rgba":
            if re.fullmatch(r"0x[0-9A-Fa-f]{2}(,0x[0-9A-Fa-f]{2}){3}", v):
                return ",".join("0x" + p[2:].upper() for p in v.split(","))
            raise ConfError(f"{self.label}: four values like 0x10,0x80,0xE0,0x80 (red, green, blue, alpha).")
        if self.kind == "odd":
            if v.isdigit() and int(v) % 2 == 1 and (self.lo or 1) <= int(v) <= (self.hi or 15):
                return str(int(v))
            raise ConfError(f"{self.label}: an odd number from {self.lo} to {self.hi}.")
        if self.kind == "abgr":
            if re.fullmatch(r"[0-9A-Fa-f]{8}", v):
                return v.upper()
            raise ConfError(f"{self.label}: 8 hex digits, AABBGGRR.")
        if self.ascii and not re.fullmatch(r"[\x20-\x7e]*", v):
            raise ConfError(f"{self.label}: plain letters, digits and punctuation only.")
        if self.kind == "launch" and v and v not in self.keywords and not v.startswith(self.prefixes):
            raise ConfError(f"{self.label}: one of {', '.join(self.keywords)}, or a path starting "
                            f"{', '.join(self.prefixes)}.")
        if self.no_space and " " in v:
            raise ConfError(f"{self.label}: no spaces.")
        if self.required and not v:
            raise ConfError(f"{self.label}: cannot be empty.")
        if len(v) > self.maxlen:
            raise ConfError(f"{self.label}: at most {self.maxlen} characters.")
        if not _SAFE.fullmatch(v):
            raise ConfError(f"{self.label}: only plain characters.")
        return v
