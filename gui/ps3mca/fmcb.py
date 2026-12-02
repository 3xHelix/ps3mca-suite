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


# --- Prebuilt images for the MemCard PRO2 ---------------------------------------------------------------------
# github.com/israpps/FreeMcBoot-Installer, release "mcpro2-img". The release publishes no checksums; these were taken
# from the files on 2026-12-02, each checked as a consistent card with FreeMcBoot. The 1.966 image's signed boot files
# are identical to those on a MemCard PRO2 card that boots. They boot on a MemCard PRO2 only: Sony cards need the
# signing install, because the boot files are bound to one physical card.

PRO2_BASE = "https://github.com/israpps/FreeMcBoot-Installer/releases/download/mcpro2-img/"
PRO2_IMAGES = [
    ("1.966", "FreeMcBoot-1966.mc2", "8386d421653150c1a17ba394907aa1fe76331febaaf26728b381d9ae4d6cc550"),
    ("1.965", "FreeMcBoot-1965.mc2", "383615bd000a3a8486b88ea95386d309da247b5ad5ac026995f320a433304eb8"),
    ("1.964", "FreeMcBoot-1964.mc2", "23c1c3eb9a71e8fe213bdce6657668e5863e94bbb4c6fe8caff691d4a145000b"),
    ("1.963", "FreeMcBoot-1963.mc2", "9e25f5af08ac02ab72691e8bdda8f056c044fb39921f974551427d0ca5e48762"),
    ("1.953", "FreeMcBoot-1953.mc2", "30568479689c7023287831b1556504fd754bffec479bc0307d9302572a9e3c3c"),
]
PRO2_SIZE = 8 << 20
_seen = {}


def pro2_image_path(name):
    from .settings import data_dir
    return os.path.join(data_dir(), "freemcboot", "mcpro2-img", name)


def is_pro2_image(path):
    """True if the file is one of the prebuilt PRO2 images (by its exact contents)."""
    try:
        st = os.stat(path)
    except (OSError, TypeError):
        return False
    if st.st_size != PRO2_SIZE:
        return False
    key = (path, st.st_size, st.st_mtime_ns)
    if key not in _seen:
        import hashlib
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        _seen[key] = h.hexdigest() in {s for _v, _n, s in PRO2_IMAGES}
    return _seen[key]


# --- The USB Installer and the Apps package -------------------------------------------------------------------
# Same repository. Releases publish no checksums; these were taken on 2026-12-02. FMCB-1966.7z equals the package
# that installed a working FreeMcBoot from this app.

REPO = "https://github.com/israpps/FreeMcBoot-Installer"
INSTALLER_BASE = REPO + "/releases/download/latest/"
INSTALLERS = [
    ("1.966", "FMCB-1966.7z", 7910994, "46fe60a4c4c4195de0570dd0b8d6c1cd30232311b08c27ada315518617a87ab1"),
    ("1.965", "FMCB-1965.7z", 7902597, "3dad41f78fd5d41413cd5d20c60d3bb7f4da45c24d196fc6d3fc663ceab642b9"),
    ("1.964", "FMCB-1964.7z", 7891840, "4ac4d0ca35a31eb607f95981e148e3e27208572f8795ed8cabc3b12add99b1f7"),
    ("1.963", "FMCB-1963.7z", 7892776, "21bfa18728ed48dff471dcc1f2c272a22fc91aba8e116e0c0f8496a08aede5fa"),
    ("1.953", "FMCB-1953.7z", 7944844, "0597ac55784b2a045c7cdd82e07d5efa011b62f22fce7c4e94d57c7162f8dae7"),
]
APPS_BASE = REPO + "/releases/download/APPS/"
APPS = ("APPS.7z", 55283760, "e37fad1567ee7e431a483f1717a14669841767cb49d1990770daf662aabdeff4")


def download_path(tag, name):
    from .settings import data_dir
    return os.path.join(data_dir(), "freemcboot", tag, name)


def seven_zip():
    """A 7-Zip program, or None."""
    import shutil
    for n in ("7z", "7zz", "7za"):
        p = shutil.which(n)
        if p:
            return p
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
            p = os.path.join(base, "7-Zip", "7z.exe")
            if base and os.path.isfile(p):
                return p
    return None


def unpacked_dir(archive):
    return os.path.splitext(archive)[0]


def unpack(archive):
    """fn(ctx): the archive into a new folder next to it (unpacked into a temporary folder, then renamed)."""
    import shutil
    import subprocess

    def run(ctx):
        from .tasks import TaskError
        exe = seven_zip()
        if not exe:
            raise TaskError("notstarted", "7-Zip was not found. Install it (7-zip.org), or unpack the file yourself.")
        dest = unpacked_dir(archive)
        if os.path.lexists(dest):
            raise TaskError("exists", "It is unpacked already.")
        tmp = dest + f".part-{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        flags = 0x08000000 if os.name == "nt" else 0          # no console window
        p = subprocess.run([exe, "x", "-y", "-bd", "-snl-", f"-o{tmp}", archive], capture_output=True, timeout=600,
                           creationflags=flags)
        real = os.path.realpath(tmp)
        bad = p.returncode != 0
        for r, ds, fs in os.walk(tmp):                         # nothing may point outside the folder
            for n in ds + fs:
                q = os.path.join(r, n)
                if os.path.islink(q) or not os.path.realpath(q).startswith(real + os.sep):
                    bad = True
        if bad:
            shutil.rmtree(tmp, ignore_errors=True)
            raise TaskError("io", "The file could not be unpacked.")
        os.rename(tmp, dest)
        return {"path": dest}
    return run
