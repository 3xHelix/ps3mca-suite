"""FreeMcBoot: the files of the official package and where they go on a card.

The layout is the package's own cross-region installation, as found in its installer's
file table and in the prebuilt 1.966 image. Files marked S must be signed by the card."""

import os

REGIONS = {"I": "Japan", "E": "Europe", "A": "America", "C": "China"}
_FMCB = "SYSTEM/FMCB.XLF"


def _sysdir(r, osd, extra=()):
    return (f"B{r}EXEC-SYSTEM", 0x842F, [(n, _FMCB, True) for n in osd] + list(extra) +
            [("FMCB.icn", "SYSTEM/FMCB.ICN", False), ("icon.sys", f"SYSTEM/B{r}ICON.SYS", False)])


LAYOUT = [
    ("APPS", 0x8427, [("APPS.icn", "APPS/APPS.icn", False), ("OPNPS2LD.ELF", "APPS/OPNPS2LD.ELF", False),
                      ("icon.sys", "APPS/icon.sys", False)]),
    ("BOOT", 0x8427, [("BOOT.ELF", "BOOT/BOOT.ELF", False), ("BOOT.icn", "BOOT/BOOT.icn", False),
                      ("icon.sys", "BOOT/icon.sys", False)]),
    ("SYS-CONF", 0x8427, [("endvdpl.irx", "SYSTEM/ENDVDPL.XRX", True), ("FMCB_CFG.ELF", "SYS-CONF/FMCB_CFG.ELF", False),
                          ("FREEMCB.CNF", "SYS-CONF/FREEMCB.CNF", False), ("icon.sys", "SYS-CONF/ICON.SYS", False),
                          ("sysconf.icn", "SYS-CONF/SYSCONF.ICN", False), ("USBD.IRX", "SYS-CONF/USBD.IRX", False),
                          ("USBHDFSD.IRX", "SYS-CONF/USBHDFSD.IRX", False)]),
    _sysdir("I", ("osdmain.elf", "osd130.elf"), [
        ("osdsys.elf", "SYSTEM/OSDSYS.XLF", True), ("osd110.elf", "SYSTEM/OSD110.XLF", True),
        ("dev9.irx", "SYSTEM/DEV9.IRX", False), ("atad.irx", "SYSTEM/ATAD.IRX", False),
        ("hddload.irx", "SYSTEM/HDDLOAD.IRX", False), ("xosdmain.elf", "SYSTEM/XFMCB.XLF", True),
        ("xosdmain.irx", "SYSTEM/XUDNL.XRX", True), ("xendvdpl.irx", "SYSTEM/XENDVDPL.XRX", True)]),
    _sysdir("E", ("osd130.elf", "osdmain.elf")),
    _sysdir("A", ("osd120.elf", "osd130.elf", "osdmain.elf")),
    _sysdir("C", ("osdmain.elf",)),
]
# Boot folders last: until they are there the card simply is not a FreeMcBoot card.


class PackageError(ValueError):
    pass


class Package:
    def __init__(self, folder):
        self.root = self._install(folder)
        self.data = {}
        for _d, _m, files in LAYOUT:
            for _n, src, signed in files:
                if src not in self.data:
                    self.data[src] = self._read(src, signed)

    @staticmethod
    def _install(folder):
        for base in (folder, *sorted(e.path for e in os.scandir(folder) if e.is_dir(follow_symlinks=False))):
            for p in (base, os.path.join(base, "INSTALL")):
                if os.path.isfile(os.path.join(p, "SYSTEM", "FMCB.XLF")):
                    return p
        raise PackageError("This folder does not contain the FreeMcBoot package (INSTALL/SYSTEM/FMCB.XLF).")

    def _read(self, src, signed):
        p = os.path.join(self.root, *src.split("/"))
        try:
            if os.path.islink(p) or not os.path.isfile(p):
                raise PackageError(f"The package is incomplete: {src} is missing.")
            if os.path.getsize(p) > 8 << 20:
                raise PackageError(f"{src} is too large.")
            with open(p, "rb") as f:
                b = f.read()
        except OSError as e:
            raise PackageError(f"{src} could not be read: {e.strerror}") from None
        if not b or signed and (len(b) < 128 or int.from_bytes(b[20:22], "little") not in (112, 128)):
            raise PackageError(f"{src} is not what it should be.")
        return b

    @property
    def to_sign(self):
        return sorted({src for _d, _m, fs in LAYOUT for _n, src, s in fs if s})

    def path(self, src):
        return os.path.join(self.root, *src.split("/"))

    @property
    def kb(self):
        return sum(1 + (len(fs) + 3) // 2 + sum((len(self.data[s]) + 1023) // 1024 for _n, s, _x in fs)
                   for _d, _m, fs in LAYOUT) + 8


def signed_ok(original, signed):
    """Only the 32 bytes of the content key may differ, and they must."""
    return len(original) == len(signed) and original[:40] == signed[:40] and original[72:] == signed[72:] and \
        original[40:72] != signed[40:72]
