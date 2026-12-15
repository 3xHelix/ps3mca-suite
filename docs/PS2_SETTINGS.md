# PS2 Settings: what the editor knows, and why

Tools → PS2 Settings edits the settings files of Open PS2 Loader, FreeMcBoot and uLaunchELF on a PS2 card (in the
adaptor, an image, or a MemCard PRO2 card file). This summarises the research behind it (2026-12): OPL and
wLaunchELF from their source code, FreeMcBoot 1.966 from its binaries (its source was never published).

## How files are changed

- Only settings that were changed in the form are checked and written. Everything else stays byte for byte:
  unknown keys, order, comments, spacing, line endings, odd values such as uLaunchELF's `JpgView_Timer = -1`.
- `ps3mca-cli put` writes the new file under a temporary name in the same folder, compares it, and renames it over
  the old one, keeping its attributes. It only replaces a file that still holds exactly what was read
  (`--expect-sha`). New files get mode 0x8497, as the PS2 leaves files it wrote.
- Nothing creates folders. `OPL` and `SYS-CONF` (with their icons) are made by OPL and the FreeMcBoot installer.
- Passwords are never shown in the review, logged, or stored in profiles.

## Open PS2 Loader: `OPL/conf_opl.cfg`, `conf_network.cfg`, `conf_game.cfg`

- Format: `key=value`, CRLF, no spaces around `=` (they would become part of the key or value). Keys ≤ 31 bytes,
  values ≤ 255; `exit_path`, prefixes, share, user and password ≤ 31; NetBIOS name ≤ 16. `#` lines are comments.
- OPL rewrites the whole file when you change a setting on the console, keeping keys it does not know.
- `smb_pass` is stored as plain text by every OPL version.
- **Builds differ.** The editor recognises the build from the keys in the file:

  | Build | Recognised by | `vmode` | `default_device` | `disable_debug=1` | USB start key |
  |---|---|---|---|---|---|
  | BDM test build `1.1.0-Beta-…-bdm3` | `bdm_mode` | 14 modes, own order | 0 USB, 1 ETH, 2 HDD, 3 Apps | debug colours off | `bdm_mode` |
  | 1.0.x | `usb_mode` + `check_usb_frag` | 12 modes | 0–3 as above | off | `usb_mode` |
  | 1.1 | `enable_ilink` / `enable_mx4sio` | 12 modes | 0–3 | **on** | `usb_mode` |
  | 1.2 beta / current | `bdm_cache` and others | 14 modes, newer order | 0 BDM, 5 ETH, 6 HDD, 7 Apps | on | `usb_mode` |

  When the build is not recognised, those four settings are kept as plain values.
- Risky values the editor never writes: enum values outside OPL's lists (the settings dialog can crash), colours
  other than `#RRGGBB`, a space in `exit_path`.

## FreeMcBoot 1.966: `SYS-CONF/FREEMCB.CNF`

- The first setting must be `CNF_version`, or the file is ignored. A line that is not `name = value` silently ends
  reading for the rest of the file.
- **FreeMcBoot 1.966 hangs at power-on** if a byte above 127 starts a line or appears in a comment (for example an
  accented letter or a UTF-8 BOM). Every new file is checked with a copy of 1.966's reader before saving; edited
  values may only contain plain ASCII.
- Buttons: `LK_<Button>_E1…E3`, tried in order; values `OSDSYS`, `FASTBOOT`, `POWEROFF`, `OSDMENU`, or a path
  starting `mc?:/`, `mc0:/`, `mc1:/`, `mass:/`. A missing file only moves on to the next choice, then to the menu.
  No `hdd0:` and no `$…` words (those belong to other projects).
- Menu items `name_/path1-3_OSDSYS_ITEM_n`, n 1–100 (FMCB accepts 200, its configurator 100); shown only with a name
  and a path that exists; `OSDMENU` does not work here.
- Colours exactly `0xRR,0xGG,0xBB,0xAA` (alpha 0x80 opaque, 0x00 invisible). `OSDSYS_num_displayed_items` odd
  1–15. Cursor and title strings contain BEL formatting codes and are left untouched.
- Recovery: START+R1 at power-on with `RESCUE.ELF` on a USB drive, or a working `FREEMCB.CNF` on the USB drive,
  which is read before the card's.

## uLaunchELF / wLaunchELF: `SYS-CONF/LAUNCHELF.CNF`

- `CNF_version` first (non-zero), `name = value`, CRLF. A malformed line ends reading silently.
- Key names are case-sensitive: `LK_auto_E1` here, `LK_Auto_E1` in FreeMcBoot. `mc:/` tries both cards; `mc?:`
  is not understood.
- An empty `LK_Select_E1` disables the Select button, so the editor refuses it.
- uLaunchELF's CONFIG menu rewrites the whole file and drops keys it does not know.
- A `LAUNCHELF.CNF` in the folder uLaunchELF starts from (usually `BOOT`) is used instead of `SYS-CONF`'s.

## `SYS-CONF/IPCONFIG.DAT`

- One line, `IP NETMASK GATEWAY`, single spaces, at most 47 bytes. Read by uLaunchELF (FTP, PS2Net), ps2link and
  SMS; OPL only when it has no `conf_network.cfg`. Without it uLaunchELF uses 192.168.0.10.

## The PS2's own network settings: `BWNETCNF` ("Your Network Configuration")

Made by Sony's network startup disc and read by online games through Sony's `netcnf` module (reconstructed in
ps2sdk, `iop/network/netcnf`). The editor shows the first configuration of the folder.

- `BWNETCNF/BWNETCNF`, the index, plain: `type,1,file,name` per line; type 0 a combination, 1 a connection,
  2 an adaptor. `net000.cnf`, plain: `interface "name" "ifc000.dat" "dev000.dat"`.
- `ifcNNN.dat` (connection) and `devNNN.dat` (adaptor) are scrambled: each little-endian 16-bit word inverted and
  rotated, by amounts from 1 to 8 (every third 1 to 4) in a cycle of 24, all derived from the console's i.LINK ID.
  Whether a file is unscrambled is decided by the game reading it, not by the file, so plain files are no way
  around this: only the PS2 that wrote them reads them.
- Every file starts with `# <Sony Computer Entertainment Inc.>` and a blank line, which gives the first 19
  amounts; the other 5 are the only ones that make the whole text read as netcnf keywords. The app learns them from
  a card, keeps them on this computer (`netcnf/consoles.json` in its data folder, with the folder's two icons), and
  can then edit that PS2's settings on any card, or create them on a card that has none. The console ID itself is
  never rebuilt, shown or logged.
- Lines as netcnf writes them: `type nic`, `dhcp` or `-dhcp`, `address "…"`, `netmask "…"`,
  `nameserver add …` (in order: DNS 1, DNS 2), `route add -net 0.0.0.0 gw … netmask 0.0.0.0` (the gateway),
  `phy_config auto|tx_fd|tx|10_fd|10|tx_fd_pause|10_fd_pause` (in the adaptor file), `auth_name`/`auth_key` for
  PPPoE. Lines the editor does not know are kept as they are. Switching to an automatic address removes the
  address, netmask and gateway lines.
- A new folder is what the PS2 writes for the Network Adaptor with an automatic address: the index, `net000.cnf`,
  `ifc000.dat`, `dev000.dat`, `SYS_NET.ICO` and `icon.sys`; the folder copy-protected (mode 0x842F), files 0x8497.
  netcnf replaces the two icons with its own when their sizes are not 33,688 and 964 bytes.
