"""What the settings editor knows about each file. Sources: docs/PS2_SETTINGS.md."""

import re
from dataclasses import dataclass, field as dfield

from .netcnf import PHY
from .ps2conf import Field


@dataclass
class Spec:
    path: str
    nav: str
    title: str
    icon: str
    about: str
    sep: str = "="
    fields: list = dfield(default_factory=list)
    hidden: tuple = ()            # known keys not shown as controls (and not listed under "other")
    per_card: tuple = ()          # never copied into profiles
    warnings: list = dfield(default_factory=list)   # [(kind, text, title)]
    save_notes: list = dfield(default_factory=list)
    can_create: bool = False
    create_note: str = ""
    missing_note: str = ""
    new_file: bytes = b""
    hidden_prefix: tuple = ()     # like hidden, by name prefix
    codec: str = "kv"             # kv | ipconfig | netcnf (a whole folder: the files arrive as a dict)
    variants: object = None       # fn(conf) -> (variant id or None, description)
    dynamic: object = None        # fn(conf) -> extra fields that depend on the file (numbered items)
    check: object = None          # fn(new bytes, old bytes) -> problems that block saving

    def parse(self, data):
        from .ps2conf import ConfFile, IpconfigFile
        if self.codec == "netcnf":
            from .netcnf import NetConfig
            return NetConfig.from_card(data)[0]
        return IpconfigFile(data) if self.codec == "ipconfig" else ConfFile(data, self.sep)

    @property
    def folder(self):
        return self.path.split("/")[0]

    def is_hidden(self, key):
        return key in self.hidden or any(key.startswith(p) for p in self.hidden_prefix)

    def variant(self, conf):
        return self.variants(conf) if self.variants and conf is not None else (None, "")

    def fields_for(self, variant, conf=None):
        extra = self.dynamic(conf) if self.dynamic and conf is not None else []
        return [f for f in self.fields + extra if not f.only or variant in f.only]

    def problems(self, new, old):
        if not self.check:
            return []
        before = set(self.check(old)) if old else set()
        return [p for p in self.check(new) if p not in before or "hang" in p]

    def groups(self, variant=None, conf=None):
        seen = []
        for f in self.fields_for(variant, conf):
            if f.group not in seen:
                seen.append(f.group)
        return seen

    def fields_in(self, group, variant=None, conf=None):
        return [f for f in self.fields_for(variant, conf) if f.group == group]

    def template(self):
        return self.new_file


SPECS = []


# --- uLaunchELF / wLaunchELF: SYS-CONF/LAUNCHELF.CNF (docs/PS2_SETTINGS.md, from wLaunchELF config.c) ------

_LK_HELP = ("A program or built-in function. mc:/ tries both cards (mc?: is not understood here), also "
            "mass:/, hdd0:/… and MISC/FileBrowser, MISC/PS2Disc, MISC/OSDSYS, MISC/Configure.")


def _ule_fields():
    f = [Field("LK_auto_E1", "Start automatically", "path", "Launch keys", "Runs when no button is pressed in time. "
               "Empty: none. " + _LK_HELP, maxlen=1024),
         Field("LK_auto_Timer", "Seconds before starting automatically", "int", "Launch keys", lo=0, hi=999, default="10")]
    for b in ("Circle", "Cross", "Square", "Triangle", "L1", "R1", "L2", "R2", "L3", "R3", "Start"):
        f.append(Field(f"LK_{b}_E1", b, "path", "Launch keys", maxlen=1024))
    f.append(Field("LK_Select_E1", "Select", "path", "Launch keys", "Must not be empty: an empty value disables the "
                   "Select button (normally MISC/Configure).", maxlen=1024, required=True))
    f += [Field("Menu_Title", "Menu title", "text", "Menu", maxlen=40),
          Field("Menu_Show_Titles", "Show titles instead of paths in the menu", "bool", "Menu"),
          Field("Menu_Hide_Paths", "Show only file names", "bool", "Menu"),
          Field("Menu_Pages", "Settings pages (LAUNCHELF1.CNF…)", "int", "Menu", lo=1, hi=9),
          Field("GUI_Swap_Keys", "Swap ○ and ✕", "bool", "Menu"),
          Field("TV_mode", "Video mode", "choice", "Screen", choices=[("0", "Automatic"), ("1", "NTSC"), ("2", "PAL"),
                ("3", "VGA 640×480 (wLaunchELF only)"), ("4", "480p (wLaunchELF only)")]),
          Field("Screen_Offset_X", "Horizontal offset", "int", "Screen", lo=-100, hi=100),
          Field("Screen_Offset_Y", "Vertical offset", "int", "Screen", lo=-100, hi=100),
          Field("Menu_Frame", "Frame around the menu", "bool", "Screen"),
          Field("Popup_Opaque", "Opaque pop-up menus", "bool", "Screen"),
          Field("Show_Menu", "Show the menu over a skin", "bool", "Screen"),
          Field("SKIN_FILE", "Background picture (JPG)", "path", "Skin", maxlen=1024),
          Field("GUI_SKIN_FILE", "Main menu picture (JPG)", "path", "Skin", maxlen=1024),
          Field("SKIN_Brightness", "Picture brightness", "int", "Skin", lo=0, hi=100)]
    for i, n in enumerate(("Background", "Frame", "Selection", "Text", "Graphics 1", "Graphics 2", "Graphics 3",
                           "Graphics 4"), 1):
        f.append(Field(f"GUI_Col_{i}_ABGR", f"Colour: {n}", "abgr", "Skin", "8 hex digits: alpha, blue, green, red."))
    f += [Field("NET_HOSTwrite", "Allow writing to host: (ps2client)", "bool", "Other"),
          Field("USBKBD_USED", "Load the USB keyboard driver", "bool", "Other"),
          Field("Init_Delay", "Extra start-up delay (seconds)", "int", "Other", lo=0, hi=60),
          Field("FB_NoIcons", "File browser without icons", "bool", "Other"),
          Field("PSU_HugeNames", "PSU export: long names", "bool", "Other"),
          Field("PSU_DateNames", "PSU export: dates in names", "bool", "Other"),
          Field("PSU_NoOverwrite", "PSU export: never replace", "bool", "Other")]
    return f


from .ps2conf import cnf_problems  # noqa: E402

SPECS.append(Spec(
    "SYS-CONF/LAUNCHELF.CNF", "uLaunchELF", "uLaunchELF", "folder",
    "The file browser and launcher (uLaunchELF / wLaunchELF) that FreeMcBoot usually starts. Its own CONFIG "
    "menu rewrites this whole file, keeping only the settings it knows.",
    sep=" = ", fields=_ule_fields(), hidden=("CNF_version", "CNF_Path", "JpgView_Timer", "JpgView_Trans"),
    hidden_prefix=("Misc", "PathPad"), check=lambda b: cnf_problems(b),
    warnings=[("info", "A LAUNCHELF.CNF in the folder the program starts from (usually BOOT) is used instead of this one.",
               "Which file is used")],
    missing_note="uLaunchELF creates it the first time you save in its CONFIG menu."))


# --- IPCONFIG.DAT ----------------------------------------------------------------------------------

SPECS.append(Spec(
    "SYS-CONF/IPCONFIG.DAT", "Network address", "Network address (IPCONFIG.DAT)", "transfer",
    "The PS2's fixed network address for uLaunchELF (FTP, PS2Net), ps2link and SMS. OPL uses it only when it has "
    "no network settings of its own. Without this file uLaunchELF uses 192.168.0.10.",
    codec="ipconfig",
    fields=[Field("ip", "PS2 address", "ip", "Address"), Field("netmask", "Netmask", "ip", "Address"),
            Field("gateway", "Gateway", "ip", "Address")],
    per_card=("ip",), can_create=True,
    create_note="Without it, uLaunchELF uses 192.168.0.10 / 255.255.255.0 / 192.168.0.1.",
    missing_note="It belongs in SYS-CONF, which FreeMcBoot creates.",
    new_file=b"192.168.0.10 255.255.255.0 192.168.0.1"))


# --- Open PS2 Loader: OPL/conf_opl.cfg, OPL/conf_network.cfg (docs/PS2_SETTINGS.md, from OPL's source) ---------
# Four settings are numbered differently between OPL builds, so they are only offered once the build is known
# from the keys in the file; otherwise they stay as they are, under "Other settings".

OPL_BDM3, OPL_100, OPL_110, OPL_NEW = "bdm3", "1.0", "1.1", "master"
_ALL_OPL = (OPL_BDM3, OPL_100, OPL_110, OPL_NEW)


def opl_variant(conf):
    k = set(conf.keys())
    if "bdm_mode" in k:
        return OPL_BDM3, "OPL BDM test build (1.1.0-Beta …-bdm3): it uses bdm_mode and its own video mode list."
    if k & {"bdm_cache", "hdd_cache", "smb_cache", "enable_bdm_hdd", "enable_bgm"}:
        return OPL_NEW, "OPL 1.2 beta or newer."
    if k & {"enable_ilink", "enable_mx4sio"}:
        return OPL_110, "OPL 1.1."
    if "usb_mode" in k and "check_usb_frag" in k:
        return OPL_100, "OPL 1.0."
    return None, ("The OPL version could not be recognised from this file, so the video mode, default list, "
                  "debug colours and USB start mode are kept as they are.")


_START = [("0", "Off"), ("1", "Manual"), ("2", "Automatic")]
_VM_OLD = ["Auto", "PAL 640×512i 50 Hz", "NTSC 640×448i 60 Hz", "EDTV 640×448p 60 Hz", "EDTV 640×512p 50 Hz",
           "VGA 640×480p 60 Hz", "PAL 704×576i (HIRES)", "NTSC 704×480i (HIRES)", "EDTV 704×480p (HIRES)",
           "EDTV 704×576p (HIRES)", "HDTV 1280×720p 16-bit (HIRES)", "HDTV 1920×1080i 16-bit (HIRES)"]
_VM_BDM3 = ["Auto", "PAL 640×512i 50 Hz", "PAL 640×256p 50 Hz", "NTSC 640×448i 60 Hz", "NTSC 640×224p 60 Hz",
            "EDTV 640×448p 60 Hz", "EDTV 640×512p 50 Hz", "VGA 640×480p 60 Hz", "PAL 704×576i 50 Hz (HIRES)",
            "NTSC 704×480i 60 Hz (HIRES)", "EDTV 704×480p 60 Hz (HIRES)", "EDTV 704×576p 50 Hz (HIRES)",
            "HDTV 1280×720p 60 Hz 16-bit (HIRES)", "HDTV 1920×1080i 60 Hz 16-bit (HIRES)"]
_VM_NEW = _VM_OLD + ["PAL 640×256p", "NTSC 640×224p"]


def _enum(names):
    return [(str(i), n) for i, n in enumerate(names)]


def _opl_fields():
    F, G = Field, ("Display", "Lists and devices", "Games", "Sound")
    return [
        F("theme", "Theme", "text", G[0], "<OPL> for the built-in one, or a thm_<name> folder's name without thm_.",
          maxlen=60),
        F("language_text", "Language", "text", G[0], "English (internal), or <Name> of a lang_<Name>.lng file.", maxlen=60),
        F("vmode", "Video mode", "choice", G[0], choices=_enum(_VM_BDM3), only=(OPL_BDM3,)),
        F("vmode", "Video mode", "choice", G[0], choices=_enum(_VM_OLD), only=(OPL_100, OPL_110)),
        F("vmode", "Video mode", "choice", G[0], choices=_enum(_VM_NEW), only=(OPL_NEW,)),
        F("wide_screen", "Widescreen (16:9)", "bool", G[0]),
        F("xoff", "Horizontal position", "int", G[0], lo=-300, hi=300),
        F("yoff", "Vertical position", "int", G[0], lo=-300, hi=300),
        F("overscan", "Overscan", "int", G[0], "0 to 100: 100 shrinks the picture by 10 %.", lo=0, hi=100),
        F("scrolling", "Scrolling", "choice", G[0], choices=[("0", "Slow"), ("1", "Medium"), ("2", "Fast")]),
        F("bg_color", "Background colour", "color", G[0], "Only used with the built-in theme."),
        F("text_color", "Text colour", "color", G[0]),
        F("ui_text_color", "Dialog colour", "color", G[0]),
        F("sel_text_color", "Selected colour", "color", G[0]),
        F("enable_coverart", "Cover art", "bool", G[0]),
        F("enable_notifications", "Notifications", "bool", G[0]),
        F("swap_select_btn", "Confirm button", "choice", G[1], choices=[("0", "○ Circle"), ("1", "✕ Cross")]),
        F("default_device", "List shown at start", "choice", G[1], choices=[("0", "USB games"), ("1", "Network games"),
          ("2", "HDD games"), ("3", "Applications")], only=(OPL_BDM3, OPL_100, OPL_110)),
        F("default_device", "List shown at start", "choice", G[1], choices=[("0", "BDM games"), ("5", "Network games"),
          ("6", "HDD games"), ("7", "Applications")], only=(OPL_NEW,)),
        F("bdm_mode", "USB start mode", "choice", G[1], "Off hides the list; automatic starts it at once.",
          choices=_START, only=(OPL_BDM3,)),
        F("usb_mode", "USB / BDM start mode", "choice", G[1], choices=_START, only=(OPL_100, OPL_110, OPL_NEW)),
        F("hdd_mode", "HDD start mode", "choice", G[1], choices=_START),
        F("eth_mode", "Network start mode", "choice", G[1], choices=_START),
        F("app_mode", "Applications start mode", "choice", G[1], "If every start mode is Off, no list can be opened.",
          choices=_START),
        F("usb_prefix", "USB folder", "text", G[1], "Folder holding CD, DVD, CFG… on USB drives. Empty: the drive's top.",
          maxlen=31),
        F("eth_prefix", "Network folder", "text", G[1], "Folder inside the network share. Empty: the share's top.", maxlen=31),
        F("autosort", "Sort lists alphabetically", "bool", G[1]),
        F("autorefresh", "Refresh lists automatically", "bool", G[1]),
        F("hdd_game_list_cache", "Cache the HDD game list", "bool", G[1]),
        F("hdd_spindown", "HDD spin-down (minutes)", "int", G[1], "0: never.", lo=0, hi=20),
        F("enable_delete_rename", "Allow deleting and renaming", "bool", G[1]),
        F("remember_last", "Remember the last game", "bool", G[2]),
        F("autostart_last", "Start the last game after (seconds)", "int", G[2], "0: off. Needs Remember the last game.",
          lo=0, hi=9),
        F("exit_path", "After In-Game Reset, start", "text", G[2], "Empty: the PS2 browser. Otherwise an mc0:/ or mc1:/ "
          "program, e.g. mc0:/BOOT/BOOT.ELF.", maxlen=31, no_space=True),
        F("ps2logo", "Show the PS2 logo", "bool", G[2]),
        F("disable_debug", "Turn debug colours off", "bool", G[2], only=(OPL_BDM3, OPL_100)),
        F("disable_debug", "Debug colours", "bool", G[2], "Newer OPL reverses this setting's meaning.",
          only=(OPL_110, OPL_NEW)),
        F("check_usb_frag", "Refuse fragmented USB games", "bool", G[2], only=(OPL_BDM3, OPL_100)),
        F("enable_sfx", "Sound effects", "bool", G[3]),
        F("sfx_volume", "Sound effects volume", "int", G[3], lo=0, hi=100),
        F("enable_boot_snd", "Boot sound", "bool", G[3]),
        F("boot_snd_volume", "Boot sound volume", "int", G[3], lo=0, hi=100),
    ]


SPECS.insert(0, Spec(
    "OPL/conf_opl.cfg", "OPL", "Open PS2 Loader", "grid",
    "OPL's display, device and game settings. OPL rewrites this file whenever you change a setting on the console; "
    "keys it does not know are kept.",
    fields=_opl_fields(), variants=opl_variant, hidden=("parental_lock_password",),
    hidden_prefix=(),
    missing_note="OPL creates it, with its folder and icon, the first time you save its settings on the console."))

_NET = "OPL/conf_network.cfg"
SPECS.insert(1, Spec(
    _NET, "OPL network", "OPL network", "transfer",
    "How OPL reaches network games: the PS2's address, and the computer share that holds the games.",
    fields=[
        Field("ps2_ip_use_dhcp", "PS2 address", "choice", "PS2", choices=[("1", "Automatic (DHCP)"), ("0", "Fixed")]),
        Field("ps2_ip_addr", "Fixed address", "ip", "PS2", "Used only with a fixed address."),
        Field("ps2_netmask", "Netmask", "ip", "PS2"),
        Field("ps2_gateway", "Gateway", "ip", "PS2"),
        Field("ps2_dns", "DNS server", "ip", "PS2"),
        Field("eth_linkmode", "Link mode", "choice", "PS2", choices=[("0", "Automatic"), ("1", "100 Mbit full duplex"),
              ("2", "100 Mbit half duplex"), ("3", "10 Mbit full duplex"), ("4", "10 Mbit half duplex")]),
        Field("smb_share_use_nbns", "Find the computer by", "choice", "Computer share",
              choices=[("0", "IP address"), ("1", "NetBIOS name")]),
        Field("smb_ip", "Computer's IP address", "ip", "Computer share"),
        Field("smb_share_nb_addr", "Computer's NetBIOS name", "text", "Computer share", maxlen=16, no_space=True),
        Field("smb_port", "Port", "int", "Computer share", "Normally 445.", lo=1, hi=1024),
        Field("smb_share", "Share", "text", "Computer share", "Empty: OPL lists the shares.", maxlen=31),
        Field("smb_user", "User", "text", "Computer share", maxlen=31),
        Field("smb_pass", "Password", "secret", "Computer share", "Empty: guest login. OPL keeps it as plain text on "
              "the card, so anyone with a copy of the card can read it.", maxlen=31),
    ],
    per_card=("ps2_ip_addr",), can_create=True,
    create_note="Without it OPL uses SYS-CONF/IPCONFIG.DAT, or its defaults.",
    missing_note="OPL creates it, with its folder, the first time you save its network settings on the console.",
    new_file=(b"ps2_ip_addr=192.168.0.10\r\nps2_netmask=255.255.255.0\r\nps2_gateway=192.168.0.1\r\n"
              b"ps2_dns=192.168.0.1\r\neth_linkmode=0\r\nps2_ip_use_dhcp=1\r\nsmb_share_use_nbns=1\r\n"
              b"smb_share_nb_addr=\r\nsmb_ip=192.168.0.2\r\nsmb_port=445\r\nsmb_share=\r\nsmb_user=\r\nsmb_pass=\r\n")))

SPECS.insert(2, Spec(
    "OPL/conf_game.cfg", "OPL game defaults", "OPL game defaults", "grid",
    "Settings OPL applies to every game unless a game has its own (GSM video, cheats, pad emulation). Shown as they "
    "are in the file.",
    missing_note="OPL creates it when you save global game settings on the console."))


# --- FreeMcBoot 1.966: SYS-CONF/FREEMCB.CNF (docs/PS2_SETTINGS.md; from the 1.966 binaries, which have no public source)

FMCB_BUTTONS = ("Auto", "Select", "L3", "R3", "Start", "Up", "Right", "Down", "Left", "L2", "R2", "L1", "R1",
                "Triangle", "Circle", "Cross", "Square")
_FMCB_PATHS = ("mc?:/", "mc0:/", "mc1:/", "mass:/")
_FMCB_LAUNCH = dict(kind="launch", ascii=True, maxlen=127, prefixes=_FMCB_PATHS)
_FMCB_HELP = ("OSDSYS (the menu), FASTBOOT (the disc), POWEROFF, OSDMENU, or a program: mc?:/ tries both cards, "
              "mass:/ is a USB drive (needs USBD.IRX and USBHDFSD.IRX in SYS-CONF).")
_ORD = {1: "", 2: ", if the first is missing", 3: ", if those are missing"}


def _fmcb_fields():
    F, G = Field, ("Start-up", "Buttons at power-on", "Menu", "Menu items", "ESR")
    f = [F("FastBoot", "Boot a disc that is in the drive", "bool", G[0], "When no button is held at power-on."),
         F("pad_delay", "Time to press a button (milliseconds)", "int", G[0], "0: only buttons held at power-on count.",
           lo=0, hi=65535),
         F("hacked_OSDSYS", "Use the FreeMcBoot menu", "bool", G[0], "Off: Sony's own menu, without the items below."),
         F("OSDSYS_video_mode", "Menu video mode", "choice", G[0], choices=[("AUTO", "Automatic"), ("NTSC", "NTSC"),
           ("PAL", "PAL")]),
         F("OSDSYS_Skip_Logo", "Skip the PlayStation 2 logo", "bool", G[0]),
         F("OSDSYS_Skip_Disc", "Do not start a disc inserted in the menu", "bool", G[0]),
         F("OSDSYS_Inner_Browser", "Start in the Browser", "choice", G[0], choices=[("0", "Automatic"),
           ("1", "Always"), ("2", "Never")]),
         F("OSDSYS_Skip_HDD", "Skip the HDD check", "bool", G[0]),
         F("OSDSYS_Skip_MC", "Skip the memory card update check", "bool", G[0], "Its effect in 1.966 is not confirmed.")]
    for b in FMCB_BUTTONS:
        for n in (1, 2, 3):
            f.append(F(f"LK_{b}_E{n}", ("No button" if b == "Auto" else b) + _ORD[n], help=_FMCB_HELP if (b, n) == ("Auto", 1)
                       else "", group=G[1], keywords=("OSDSYS", "FASTBOOT", "POWEROFF", "OSDMENU"), **_FMCB_LAUNCH))
    f += [F("OSDSYS_scroll_menu", "Scrolling menu", "bool", G[2]),
          F("OSDSYS_num_displayed_items", "Visible items", "odd", G[2], "Odd numbers from 1 to 15.", lo=1, hi=15),
          F("OSDSYS_menu_x", "Menu centre, horizontal", "int", G[2], lo=0, hi=640),
          F("OSDSYS_menu_y", "Menu centre, vertical", "int", G[2], lo=0, hi=512),
          F("OSDSYS_enter_x", "“Enter” legend, horizontal", "int", G[2], "-1: where the PS2 puts it.", lo=-1, hi=640),
          F("OSDSYS_enter_y", "“Enter” legend, vertical", "int", G[2], lo=-1, hi=512),
          F("OSDSYS_version_x", "“Version” legend, horizontal", "int", G[2], lo=-1, hi=640),
          F("OSDSYS_version_y", "“Version” legend, vertical", "int", G[2], lo=-1, hi=512),
          F("OSDSYS_selected_color", "Selected item colour", "rgba", G[2], "Red, green, blue, alpha: 0x80 is opaque; "
            "alpha 0x00 makes the text invisible."),
          F("OSDSYS_unselected_color", "Other items colour", "rgba", G[2]),
          F("OSDSYS_cursor_max_velocity", "Cursor speed", "int", G[2], lo=0, hi=32767),
          F("OSDSYS_cursor_acceleration", "Cursor acceleration", "int", G[2], lo=0, hi=32767)]
    for n in (1, 2, 3):
        f.append(F(f"ESR_Path_E{n}", "ESR program" + _ORD[n], "path", G[4], "Used to start ESR-patched DVDs." if n == 1 else "",
                   ascii=True, maxlen=127))
    return f


def _fmcb_items(conf):
    nums = set()
    for k in conf.keys():
        m = re.fullmatch(r"(?:name|path[123])_OSDSYS_ITEM_(\d+)", k)
        if m and 1 <= int(m[1]) <= 100:
            nums.add(int(m[1]))
    free = [n for n in range(1, 101) if n not in nums][:2]
    out = []
    for n in sorted(nums) + free:
        new = n in free
        out.append(Field(f"name_OSDSYS_ITEM_{n}", f"Item {n}: name" + (" (new)" if new else ""), "text", "Menu items",
                         "Shown only with a name and a path that exists." if new else "", ascii=True, maxlen=79))
        for k in (1, 2, 3):
            out.append(Field(f"path{k}_OSDSYS_ITEM_{n}", f"Item {n}: program" + _ORD[k], group="Menu items",
                             keywords=("OSDSYS", "FASTBOOT", "POWEROFF"), **_FMCB_LAUNCH))
    return out


def _fmcb_check(b):
    p = cnf_problems(b, signed=True)
    if len(b) > 32 << 10:
        p.append("The file is larger than 32 KB.")
    return p


SPECS.insert(3, Spec(
    "SYS-CONF/FREEMCB.CNF", "FreeMcBoot", "FreeMcBoot 1.966", "chip",
    "What FreeMcBoot starts for each button held at power-on, and its menu. The whole new file is checked with a copy "
    "of FreeMcBoot 1.966's own reader before it is saved.",
    sep=" = ", fields=_fmcb_fields(), dynamic=_fmcb_items, check=_fmcb_check,
    hidden=("CNF_version", "Debug_Screen", "OSDSYS_left_cursor", "OSDSYS_right_cursor",
            "OSDSYS_menu_top_delimiter", "OSDSYS_menu_bottom_delimiter"),
    hidden_prefix=("name_OSDSYS_ITEM_", "path1_OSDSYS_ITEM_", "path2_OSDSYS_ITEM_", "path3_OSDSYS_ITEM_"),
    warnings=[("warn", "If the console ever stops at a black screen after a change: hold START+R1 at power-on with "
               "RESCUE.ELF on a USB drive, or put a working FREEMCB.CNF on the USB drive, which is read first. "
               "Keep the backup the app makes.", "If something goes wrong"),
              ("info", "FreeMcBoot's own configurator (FMCB_CFG) rewrites this file and drops items above 100 and "
               "third choices without a second one.", "FMCB_CFG")],
    save_notes=[("info", "Takes effect at the next power-on.", "FreeMcBoot")],
    missing_note="FreeMcBoot is not installed on this card, or keeps its settings elsewhere."))


# --- the PS2's own network settings: BWNETCNF ("Your Network Configuration"), see netcnf.py --------------

def _net_variant(conf):
    t = getattr(conf, "type", "")
    return ("ppp" if t == "ppp" or (conf.get("auth_name") is not None) else "eth"), ""


_IP_HELP = "Used only with a manual address."
SPECS.append(Spec(
    "BWNETCNF/BWNETCNF", "PS2 network", "Your Network Configuration", "transfer",
    "The network settings the PS2 itself keeps, made by Sony's network setup disc and used by online games. They "
    "are scrambled with the PS2's own ID, so only the PS2 that made them can read them; the app learns how from "
    "this card and keeps that on this computer, to set up the same PS2 on other cards.",
    codec="netcnf", variants=_net_variant,
    fields=[
        Field("name", "Name", "text", "Connection", "As the PS2 lists it.", maxlen=32, required=True, ascii=True),
        Field("dhcp", "Address", "choice", "Connection", choices=[("1", "Automatic (DHCP)"), ("0", "Manual")]),
        Field("address", "IP address", "ip_opt", "Connection", _IP_HELP),
        Field("netmask", "Netmask", "ip_opt", "Connection", _IP_HELP),
        Field("gateway", "Gateway", "ip_opt", "Connection", _IP_HELP + " Usually the router's address."),
        Field("dns1", "DNS 1", "ip_opt", "Connection", "Empty: the one the router gives (with an automatic "
              "address). Online-revival servers are usually reached through their own DNS server."),
        Field("dns2", "DNS 2", "ip_opt", "Connection", "Empty: none."),
        Field("auth_name", "PPPoE user name", "text", "Connection", maxlen=127, ascii=True, only=("ppp",)),
        Field("auth_key", "PPPoE password", "secret", "Connection", "Kept as plain text inside the PS2's file.",
              maxlen=127, ascii=True, only=("ppp",)),
        Field("phy_config", "Link speed", "choice", "Network Adaptor", choices=PHY),
    ],
    per_card=("address", "name"),
    missing_note="Set the network up once with the PS2 (its network startup disc), or open a card that has this "
                 "PS2's network settings here once: the app then learns how to create them for that PS2.",
    save_notes=[("info", "Only the PS2 these settings were made for can read them.", "PS2 network")]))
