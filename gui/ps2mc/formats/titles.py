"""What a folder on a memory card is, judged by its name."""
import re

_REGIONS = {
    "NTSC-U": "SLUS SCUS PUPX TCUS".split(),
    "PAL": "SLES SCES SLED SCED PEPX TCES".split(),
    "NTSC-J": "SLPS SLPM SCPS SCPM PBPX PAPX PCPX SIPS SRPM SCZS TCPS".split(),
    "NTSC-J (Asia)": "SLAJ SCAJ".split(),
    "NTSC-K": "SLKA SCKA".split(),
    "NTSC-C": "SCCS SLCS".split(),
}
_BY_PREFIX = {p: r for r, ps in _REGIONS.items() for p in ps}
# "B", publisher region (A America, E Europe, I Japan, C China, K Korea, ...), code.
_CODE = re.compile(r"B[A-Z]([A-Z]{4})[-_P]?([0-9]{5})", re.ASCII)
_SYSTEM = re.compile(r"B[A-Z](EXEC|DATA)-(SYSTEM|DVDPLAYER)", re.ASCII)
_APPS = {"APPS", "BOOT", "OPL", "FMCB", "FHDB", "SYS-CONF", "OPNPS2LD", "ULE", "LAUNCHELF",
         "APP_ULE", "ESR", "POPSTARTER", "POPS"}


def product_code(folder):
    """"BASLUS-21376xyz" -> "SLUS-21376"; None if the name carries no known code."""
    m = _CODE.match(folder) if isinstance(folder, str) else None
    return f"{m[1]}-{m[2]}" if m and m[1] in _BY_PREFIX else None


def region(code):
    """"SLUS-21376" -> "NTSC-U", "PAL", "NTSC-J"...; "" if unknown."""
    return _BY_PREFIX.get(code[:4], "") if isinstance(code, str) else ""


def kind(folder, has_icon):
    """"save", "system", "app" or "folder"."""
    if not isinstance(folder, str):
        return "folder"
    if _SYSTEM.match(folder):
        return "system"
    if product_code(folder):
        return "save"
    if folder.upper() in _APPS or folder.upper().startswith("APP_"):
        return "app"
    # Homebrew gives itself an icon but has no product code.
    return "app" if has_icon else "folder"
