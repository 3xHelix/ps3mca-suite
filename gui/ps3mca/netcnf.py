"""The PS2's own network settings: the "Your Network Configuration" save (BWNETCNF), as Sony's network setup
disc and games write it. Source: ps2sdk iop/network/netcnf (a reconstruction of Sony's netcnf.irx).

BWNETCNF/BWNETCNF    index, plain text: "type,1,file,name" per line (0 combination, 1 connection, 2 adaptor)
BWNETCNF/net000.cnf  a combination, plain text: interface "name" "ifc000.dat" "dev000.dat"
BWNETCNF/ifc000.dat  the connection (DHCP, address, DNS ...), scrambled
BWNETCNF/dev000.dat  the adaptor (vendor, product, link speed), scrambled
SYS_NET.ICO, icon.sys

The .dat files are scrambled with the console's i.LINK ID: each little-endian 16-bit word is inverted and
rotated by an amount from 1 to 8 (every third one 1 to 4) taken in a cycle of 24 from that ID. Only that PS2
reads them. Every file starts with a known line, so the amounts are learned from any file that PS2 wrote;
with them the app can read, change and write that PS2's settings, also on another card. The ID itself is
never rebuilt or shown."""

import hashlib
import itertools
import json
import os
import re
import time

from .ps2conf import ConfError

HEADER = b"# <Sony Computer Entertainment Inc.>\n\n"
CYCLE = 24
FOLDER = "BWNETCNF"
INDEX = FOLDER + "/" + FOLDER
ICON, ICON_SYS = "SYS_NET.ICO", "icon.sys"
ICON_SIZES = {ICON: 0x8398, ICON_SYS: 0x3C4}   # what netcnf keeps; other sizes it replaces with its own
DIR_MODE = 0x842F                              # as the PS2 leaves it: a save folder, copy-protected (0x0008)
FILE_MODE = 0x8497
MAX_FILE = 16 << 10
_KEYWORDS = {
    "type", "vendor", "product", "location", "dhcp", "dhcp_host_name", "dhcp_host_name_null_terminated",
    "dhcp_release_on_stop", "address", "netmask", "chat_additional", "redial_count", "redial_interval",
    "outside_number", "outside_delay", "answer_mode", "answer_timeout", "dialing_type", "chat_login", "auth_name",
    "auth_key", "peer_name", "peer_key", "lcp_timeout", "ipcp_timeout", "idle_timeout", "connect_timeout",
    "want.mru_nego", "want.accm_nego", "want.magic_nego", "want.prc_nego", "want.acc_nego", "want.address_nego",
    "want.vjcomp_nego", "want.dns1_nego", "want.dns2_nego", "want.mru", "want.accm", "want.auth", "want.ip_address",
    "want.ip_mask", "want.dns1", "want.dns2", "allow.mru_nego", "allow.accm_nego", "allow.magic_nego",
    "allow.prc_nego", "allow.acc_nego", "allow.address_nego", "allow.vjcomp_nego", "allow.dns1_nego",
    "allow.dns2_nego", "allow.mru", "allow.accm", "allow.auth", "allow.ip_address", "allow.ip_mask", "allow.dns1",
    "allow.dns2", "log_flags", "force_chap_type", "omit_empty_frame", "phy_config", "pppoe", "pppoe_host_uniq_auto",
    "pppoe_service_name", "pppoe_ac_name", "mtu", "auth_timeout", "lcp_max_terminate", "ipcp_max_terminate",
    "lcp_max_configure", "ipcp_max_configure", "auth_max_failure", "nameserver", "route", "interface",
    "chat_init", "chat_dial", "chat_answer", "redial_string"}
PHY = [("auto", "Automatic"), ("tx_fd", "100 Mbit full duplex"), ("tx", "100 Mbit half duplex"),
       ("10_fd", "10 Mbit full duplex"), ("10", "10 Mbit half duplex"),
       ("tx_fd_pause", "100 Mbit full duplex, flow control"), ("10_fd_pause", "10 Mbit full duplex, flow control")]
_VALUE = re.compile(r"[\x20-\x7e]*")


# --- the scrambling -------------------------------------------------------------------------------

def _hi(pos):
    return 4 if pos % 3 == 2 else 8


def _rotr16(w, k):
    k %= 16
    return ((w >> k) | (w << (16 - k))) & 0xFFFF


def _rotr8(b, k):
    k %= 8
    return ((b >> k) | (b << (8 - k))) & 0xFF


def decode(data, key):
    out = bytearray()
    for i in range(len(data) // 2):
        w = (data[2 * i] | data[2 * i + 1] << 8) ^ 0xFFFF
        w = _rotr16(w, key[i % CYCLE])
        out += bytes((w & 0xFF, w >> 8))
    if len(data) & 1:
        out.append(_rotr8(data[-1] ^ 0xFF, key[(len(data) // 2) % CYCLE]))
    return bytes(out)


def encode(text, key):
    out = bytearray()
    for i in range(len(text) // 2):
        w = text[2 * i] | text[2 * i + 1] << 8
        w = _rotr16(w, 16 - key[i % CYCLE] % 16) ^ 0xFFFF
        out += bytes((w & 0xFF, w >> 8))
    if len(text) & 1:
        out.append(_rotr8(text[-1], 8 - key[(len(text) // 2) % CYCLE] % 8) ^ 0xFF)
    return bytes(out)


def _plausible(text):
    """Text as netcnf writes it: the header, then lines of known keywords."""
    if not text.startswith(HEADER) or not all(b in (9, 10) or 32 <= b < 127 for b in text):
        return False
    for line in text.decode("ascii").split("\n"):
        word = line.split(" ", 1)[0].lstrip("-")
        if line and not line.startswith("#") and word not in _KEYWORDS and not word.startswith("phone_number"):
            return False
    return True


def learn_key(datas):
    """The 24 rotation amounts from files one PS2 scrambled (any of its .dat files), or None. Only an
    answer that turns every given file into plausible text, and the only such answer, is returned."""
    datas = [bytes(d) for d in datas if len(d) >= 2 * CYCLE]
    if not datas or any(len(d) > MAX_FILE for d in datas):   # larger than the PS2 writes: not worth the time
        return None
    key = []
    for pos in range(len(HEADER) // 2):
        want = HEADER[2 * pos:2 * pos + 2]
        ks = [k for k in range(1, _hi(pos) + 1) if decode(datas[0][2 * pos:2 * pos + 2], [k] * CYCLE) == want]
        if len(ks) != 1:
            return None
        key.append(ks[0])
    rest = range(len(key), CYCLE)
    options = []
    for pos in rest:
        ks = []
        for k in range(1, _hi(pos) + 1):
            trial = key + [k] * (CYCLE - len(key))
            texts = [decode(d, trial) for d in datas]           # once per trial, not once per position
            if all(all(b in (9, 10) or 32 <= b < 127 for b in t[2 * i:2 * i + 2])
                   for t in texts for i in range(pos, len(t) // 2, CYCLE)):
                ks.append(k)
        if not ks:
            return None
        options.append(ks)
    found = None
    for combo in itertools.product(*options):
        k = key + list(combo)
        if all(_plausible(decode(d, k)) for d in datas):
            if found is not None and any(decode(d, k) != decode(d, found) for d in datas):
                return None             # two readings: not sure which
            found = found or k
    return found


def key_text(key):
    return "".join(map(str, key))


def key_from_text(s):
    if not isinstance(s, str) or len(s) != CYCLE or not s.isdigit():
        return None
    k = [int(c) for c in s]
    return k if all(1 <= v <= _hi(p) for p, v in enumerate(k)) else None


def console_tag(key):
    """A short, stable name for a console's key, not its ID."""
    return hashlib.sha256(b"ps3mca netcnf console 1" + key_text(key).encode()).hexdigest()[:6]


# --- consoles this computer has learned -----------------------------------------------------------

class Consoles:
    """Keys learned from cards, and the folder's icons, kept on this computer only (never in profiles or logs)."""

    def __init__(self, folder):
        self.folder = folder
        self.path = os.path.join(folder, "consoles.json")

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, RecursionError):
            return []
        out = []
        for c in raw if isinstance(raw, list) else []:
            if isinstance(c, dict) and key_from_text(c.get("key")) and isinstance(c.get("label"), str):
                out.append({"key": c["key"], "label": c["label"][:80], "seen": str(c.get("seen", ""))[:10]})
        return out

    def remember(self, key, label):
        """Adds the console; True if it was new."""
        have = self.load()
        kt = key_text(key)
        if any(c["key"] == kt for c in have):
            return False
        have.append({"key": kt, "label": label[:80], "seen": time.strftime("%Y-%m-%d")})
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(have, f, indent=1)
        os.replace(tmp, self.path)
        return True

    def keep_icons(self, files):
        """The folder's own icons, the first time they are seen with the sizes netcnf keeps."""
        for name, size in ICON_SIZES.items():
            data = files.get(f"{FOLDER}/{name}")
            p = os.path.join(self.folder, name)
            if data and len(data) == size and not os.path.exists(p):
                os.makedirs(self.folder, mode=0o700, exist_ok=True)
                with open(p, "wb") as f:
                    f.write(data)

    def icons(self):
        out = {}
        for name, size in ICON_SIZES.items():
            try:
                with open(os.path.join(self.folder, name), "rb") as f:
                    data = f.read()
            except OSError:
                return None
            if len(data) != size:
                return None
            out[name] = data
        return out


_SAFE_NAME = re.compile(r"[A-Za-z0-9_.]{1,32}")


def listed(index):
    """The card paths an index refers to, and the folder's icons: what the editor reads."""
    out = []
    for line in bytes(index).decode("latin-1").split("\n"):
        parts = line.split(",", 3)
        if len(parts) == 4 and _SAFE_NAME.fullmatch(parts[2]) and parts[2] != FOLDER:
            out.append(f"{FOLDER}/{parts[2]}")
    return list(dict.fromkeys(out + [f"{FOLDER}/{ICON}", f"{FOLDER}/{ICON_SYS}"]))[:24]


# --- the text inside ------------------------------------------------------------------------------

def _words(line):
    out, cur, quoted, any_ = [], "", False, False
    for ch in line:
        if ch == '"':
            quoted, any_ = not quoted, True
        elif ch in " \t" and not quoted:
            if cur or any_:
                out.append(cur)
            cur, any_ = "", False
        else:
            cur += ch
    if cur or any_:
        out.append(cur)
    return out


class _Text:
    """A netcnf text file as lines, changed one line at a time."""

    def __init__(self, data):
        text = data.decode("latin-1")
        self.final_nl = text.endswith("\n")
        self.lines = text.split("\n")
        if self.final_nl:
            self.lines.pop()

    def to_bytes(self):
        return ("\n".join(self.lines) + ("\n" if self.final_nl else "")).encode("latin-1")

    def find(self, test):
        return [i for i, line in enumerate(self.lines) if test(_words(line))]

    def value(self, key):
        hits = self.find(lambda w: len(w) >= 2 and w[0] == key)
        return _words(self.lines[hits[-1]])[1] if hits else None

    def flag(self, key):
        hits = self.find(lambda w: len(w) == 1 and w[0] in (key, "-" + key))
        return None if not hits else _words(self.lines[hits[-1]])[0] == key

    def put(self, test, line, after=()):
        """Replace the lines that pass test with line (None: remove them); else insert after the last line
        starting with one of after, or at the end."""
        hits = self.find(test)
        if hits:
            for i in reversed(hits[1:]):
                del self.lines[i]
            if line is None:
                del self.lines[hits[0]]
            else:
                self.lines[hits[0]] = line
            return
        if line is None:
            return
        at = len(self.lines)
        for i, ln in enumerate(self.lines):
            w = _words(ln)
            if w and w[0].lstrip("-") in after:
                at = i + 1
        self.lines.insert(at, line)


def _is_default_route(w):
    return len(w) >= 3 and w[:2] == ["route", "add"] and "gw" in w and \
        any(x in ("0.0.0.0", "default") for x in w[2:4])


def _gw(w):
    return w[w.index("gw") + 1] if "gw" in w and w.index("gw") + 1 < len(w) else None


class NetConfig:
    """The first combination of a BWNETCNF folder, as fields: dhcp, address, netmask, gateway, dns1, dns2,
    phy_config, auth_name, auth_key, name. Lines not changed stay byte for byte."""

    KEYS = ("name", "dhcp", "address", "netmask", "gateway", "dns1", "dns2", "phy_config", "auth_name", "auth_key")

    def __init__(self, files, key, new=False):
        self.files = {k: bytes(v) for k, v in files.items()}
        self.key = key
        self.new = new
        idx = self.files.get(INDEX)
        if idx is None:
            raise ConfError("The folder has no index.")
        self.index = _Text(idx)
        entries = [ln.split(",", 3) for ln in self.index.lines if ln.count(",") >= 3]
        combos = [e for e in entries if e[0].strip() == "0"]
        if not combos:
            raise ConfError("The folder lists no network configuration.")
        self.count = len(combos)
        self.combo_name = combos[0][3]
        net = self.files.get(f"{FOLDER}/{combos[0][2]}")
        if net is None:
            raise ConfError(f"{combos[0][2]} is listed but missing.")
        iface = [w for w in map(_words, net.decode("latin-1").split("\n")) if w and w[0] == "interface"]
        if not iface or len(iface[0]) < 3:
            raise ConfError("The configuration names no connection.")
        self.ifc_file = f"{FOLDER}/{iface[0][2]}"
        self.dev_file = f"{FOLDER}/{iface[0][3]}" if len(iface[0]) > 3 else None
        self.ifc_entry = next((i for i, ln in enumerate(self.index.lines)
                               if ln.split(",", 3)[:1] == ["1"] and ln.count(",") >= 3
                               and f"{FOLDER}/{ln.split(',', 3)[2]}" == self.ifc_file), None)
        self.ifc = self._read(self.ifc_file)
        self.dev = self._read(self.dev_file) if self.dev_file else None
        self.original = self._all()

    def _read(self, path):
        data = self.files.get(path)
        if data is None:
            raise ConfError(f"{path.split('/')[-1]} is missing.")
        if len(data) > MAX_FILE:
            raise ConfError(f"{path.split('/')[-1]} is too large.")
        if path.endswith(".cnf"):
            text = data
        else:
            if self.key is None:
                raise ConfError("This PS2's settings could not be unscrambled.")
            text = decode(data, self.key)
        if not text.startswith(HEADER):
            raise ConfError(f"{path.split('/')[-1]} was written by another PS2.")
        return _Text(text)

    @classmethod
    def from_card(cls, files):
        """(NetConfig, key learned from these files). ConfError when it cannot be read."""
        datas = [v for k, v in files.items() if k.startswith(FOLDER + "/") and k.endswith(".dat")]
        key = learn_key(datas)
        if key is None and datas:
            raise ConfError("This PS2's settings could not be unscrambled: they do not look like any the PS2 "
                            "writes.")
        return cls(files, key), key

    @classmethod
    def blank(cls, key, icons, name="Network"):
        """A new folder for the Sony Network Adaptor, automatic address: what the PS2 itself writes."""
        h = HEADER.decode()
        index = (f"0,1,net000.cnf,Combination1\n1,1,ifc000.dat,{name}\n"
                 f"2,1,dev000.dat,SCE/Ethernet (Network Adaptor)\n")
        net = h + 'interface "ifc000.dat + dev000.dat" "ifc000.dat" "dev000.dat"\n'
        ifc = h + "type nic\ndhcp\n"
        dev = h + 'type nic\nvendor "SCE"\nproduct "Ethernet (Network Adaptor)"\nphy_config auto\n'
        files = {INDEX: index.encode(), f"{FOLDER}/net000.cnf": net.encode(),
                 f"{FOLDER}/ifc000.dat": encode(ifc.encode(), key), f"{FOLDER}/dev000.dat": encode(dev.encode(), key)}
        for n, data in (icons or {}).items():
            files[f"{FOLDER}/{n}"] = data
        c = cls(files, key, new=True)
        c.original = {}
        return c

    def copy(self):
        c = NetConfig(self.to_files(), self.key, self.new)
        c.original = self.original
        return c

    # -- values ---------------------------------------------------------------------------------
    @property
    def type(self):
        return self.ifc.value("type") or (self.dev.value("type") if self.dev else None) or ""

    def get(self, key, default=None):
        t = self.ifc
        if key == "name":
            v = self.index.lines[self.ifc_entry].split(",", 3)[3] if self.ifc_entry is not None else None
        elif key == "dhcp":
            v = "1" if t.flag("dhcp") else "0"
        elif key in ("address", "netmask", "auth_name", "auth_key"):
            v = t.value(key)
        elif key == "gateway":
            hits = t.find(_is_default_route)
            v = _gw(_words(t.lines[hits[-1]])) if hits else None
        elif key in ("dns1", "dns2"):
            dns = [_words(t.lines[i])[2] for i in t.find(lambda w: w[:2] == ["nameserver", "add"] and len(w) > 2)]
            n = 0 if key == "dns1" else 1
            v = dns[n] if len(dns) > n else None
        elif key == "phy_config":
            v = self.dev.value("phy_config") if self.dev else None
        else:
            raise KeyError(key)
        return default if v is None else v

    def items(self):
        return [(k, self.get(k)) for k in self.KEYS if self.get(k) is not None]

    def keys(self):
        return [k for k, _ in self.items()]

    def set(self, key, value):
        value = "" if value is None else str(value)
        if not _VALUE.fullmatch(value) or '"' in value or "\\" in value:
            raise ConfError(f"{key}: plain letters, digits and punctuation only, without quotes or backslashes.")
        t = self.ifc
        after = ("type", "vendor", "product", "location", "dhcp")
        if key == "name":
            if not value or "," in value or len(value) > 32:
                raise ConfError("Name: 1 to 32 characters, without commas.")
            if self.ifc_entry is not None:
                parts = self.index.lines[self.ifc_entry].split(",", 3)
                self.index.lines[self.ifc_entry] = ",".join(parts[:3] + [value])
        elif key == "dhcp":
            on = value == "1"
            t.put(lambda w: len(w) == 1 and w[0] in ("dhcp", "-dhcp"), "dhcp" if on else "-dhcp",
                  ("type", "vendor", "product", "location"))
            if on:                      # the router gives these
                for k in ("address", "netmask"):
                    t.put(lambda w, k=k: len(w) >= 1 and w[0] == k, None)
                t.put(_is_default_route, None)
        elif key in ("address", "netmask", "auth_name", "auth_key"):
            t.put(lambda w, k=key: len(w) >= 1 and w[0] == k, f'{key} "{value}"' if value else None,
                  after + ("address", "netmask"))
        elif key == "gateway":
            t.put(_is_default_route, f"route add -net 0.0.0.0 gw {value} netmask 0.0.0.0" if value else None,
                  after + ("address", "netmask", "nameserver"))
        elif key in ("dns1", "dns2"):
            d1, d2 = (value, self.get("dns2", "")) if key == "dns1" else (self.get("dns1", ""), value)
            self.set_dns(d1, d2)
        elif key == "phy_config":
            if self.dev is None:
                raise ConfError("This configuration has no adaptor file.")
            if value not in dict(PHY):
                raise ConfError("Link speed: not one of the choices.")
            self.dev.put(lambda w: len(w) >= 1 and w[0] == "phy_config", f"phy_config {value}")
        else:
            raise ConfError(f"{key}: not a network setting.")

    def set_dns(self, dns1, dns2):
        """Both DNS servers at once: set one by one, clearing DNS 1 would move DNS 2 into its place."""
        dns1, dns2 = dns1 or "", dns2 or ""
        for v in (dns1, dns2):
            if v and (not _VALUE.fullmatch(v) or '"' in v or "\\" in v):
                raise ConfError("DNS: plain letters, digits and punctuation only, without quotes or backslashes.")
        if dns2 and not dns1:
            raise ConfError("DNS 2 needs DNS 1: the PS2 takes them in order.")
        t = self.ifc
        hits = t.find(lambda w: w[:2] == ["nameserver", "add"] and len(w) > 2)
        at = hits[0] if hits else None
        for i in reversed(hits):
            del t.lines[i]
        new = [f"nameserver add {v}" for v in (dns1, dns2) if v]
        if not new:
            return
        if at is None:
            t.put(lambda w: False, new[0], ("type", "vendor", "product", "location", "dhcp", "address", "netmask"))
            at = t.find(lambda w: w[:2] == ["nameserver", "add"])[0]
            new = new[1:]
            at += 1
        t.lines[at:at] = new

    def problems(self):
        out = []
        if self.get("dhcp") == "0":
            if not self.get("address") or not self.get("netmask"):
                out.append("A manual address needs the IP address and the netmask.")
            if not self.get("gateway"):
                out.append("A manual address needs the gateway (the router's address).")
            if not self.get("dns1"):
                out.append("A manual address needs a DNS server.")
        return out

    # -- writing --------------------------------------------------------------------------------
    def _all(self):
        out = {INDEX: self.index.to_bytes(), self.ifc_file: self._out(self.ifc_file, self.ifc)}
        if self.dev is not None:
            out[self.dev_file] = self._out(self.dev_file, self.dev)
        return out

    def _out(self, path, text):
        raw = text.to_bytes()
        if path.endswith(".cnf"):
            return raw
        old = self.files.get(path)
        if old is not None and decode(old, self.key) == raw:
            return old                  # unchanged: the very bytes that were read
        return encode(raw, self.key)

    def to_files(self):
        return {**self.files, **self._all()}

    def to_bytes(self):
        return b"".join(k.encode() + b"\0" + v for k, v in sorted(self._all().items()))

    @property
    def changed(self):
        return self.new or self._all() != self.original

    def changes(self):
        if self.new:
            return [(k, None, v) for k, v in self.items()]
        old = NetConfig({**self.files, **self.original}, self.key)
        return [(k, old.get(k), self.get(k)) for k in self.KEYS if old.get(k) != self.get(k)]

    def file_writes(self):
        """[(path, new bytes, bytes as read)] for the files that change."""
        new = self._all()
        return [(p, new[p], self.original[p]) for p in sorted(new) if new[p] != self.original.get(p)]

    def psu(self):
        """The whole folder as a .psu, for a card that has none."""
        from .formats import psu
        now = int(time.time())
        order = [INDEX, f"{FOLDER}/{ICON}", f"{FOLDER}/{ICON_SYS}"]
        files = self.to_files()
        names = [p for p in order if p in files] + sorted(p for p in files if p not in order)
        return psu.build(psu.Save(FOLDER, [psu.PsuFile(p.split("/", 1)[1], files[p], FILE_MODE, now, now)
                                           for p in names], DIR_MODE, now, now))
