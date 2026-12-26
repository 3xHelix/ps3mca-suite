# PS3MCA Suite

Manage PlayStation 2 and PlayStation 1 memory cards on Linux and Windows 11, through Sony's **PS3 Memory Card Adaptor**
(the USB reader sold for the PS3, model CECHZM1).

![PS3MCA Suite reading a MemCard Pro2 with FreeMcBoot](docs/img/overview.png)

It is made of three programs:

| Program | What it is |
|---|---|
| **PS3MCA Suite** (the app) | A desktop app: browse saves with their 3D icons, back up, restore, copy and format cards |
| **ps3mca-cli** | The command line helper that does all the reading and writing (the app uses it too) |
| **ps3mca-fuse** | Mounts a card, or a card image, as an ordinary folder |

> **Status: beta.** It is well tested against images and simulated hardware, but has only been used on a handful of real
> cards. Back up a card before you change it. The app does this for you before every risky step.

## What it can do

- **Back up and restore** whole cards, check them, and compare a card with a backup
- **Copy, move, import and export saves** (`.psu` for PS2, `.mcs` for PS1), including between two cards side by side;
  import also reads Action Replay Max (`.max`), CodeBreaker (`.cbs`), X-Port/SharkPort (`.xps`, `.sps`) and PS3
  exports (`.psv`), and **Export for PS3** writes a signed `.psv` a PS3 imports
- **Format** cards, and recover badly damaged ones as a last resort
- **Install FreeMcBoot** from the PC. The card signs its own boot files, as the official installer does
- **PS1 cards**: everything above except FreeMcBoot, plus recovering deleted saves
- **Card images**: PCSX2 `.ps2`, OPL `.vmc`, MemCard PRO2 `.mc2`, and PS1 `.mcr` / `.mcd` (`.gme`, `.mem`, `.vgs`, `.psx` can be read)
- **MemCard PRO2**: manage its virtual cards over the network, and work on the card files of its SD card
- **microSD adapters** (MC2SIO, MX4SIO) in the Sony adaptor: shown like a card, with its files in the main window.
  Copy files off and on, edit small text files (OPL and FreeMcBoot settings, cheats), make folders and delete.
  Every file is backed up before it is replaced or deleted. The adaptor passes an SD card along one byte at a time
  (about 4 KB/s), so this suits settings and small files; copy games with a USB card reader
- **PS2 settings editor** for OPL (display, devices, network share), FreeMcBoot (buttons, menu) and uLaunchELF,
  checked against what each program accepts
- **Speed test** to see how fast the adaptor reads and writes

## Screenshots

All taken from a real card: a MemCard Pro2 with FreeMcBoot 1.966, in the adaptor.

| Card details | PS2 Settings: FreeMcBoot | PS2 Settings: OPL |
|---|---|---|
| [![Card details](docs/img/details.png)](docs/img/details.png) | [![FreeMcBoot settings](docs/img/ps2-settings-fmcb.png)](docs/img/ps2-settings-fmcb.png) | [![OPL settings](docs/img/ps2-settings-opl.png)](docs/img/ps2-settings-opl.png) |

## Supported cards

| Card | Works |
|---|---|
| Official Sony PS2 cards (8 MB) | Everything |
| Official Sony PS1 cards | Everything except FreeMcBoot |
| 8BitMods MemCard PRO2 in the adaptor | Read, back up, careful writing (a full backup before each change) |
| Third-party PS2 cards (a 128 MB one was tried) | Everything except FreeMcBoot. Larger cards are slower to write |
| Card images | Everything |

## Getting started

### Windows 11 (x64)

1. **Install.** Download `PS3MCA-Suite-<version>-setup.exe` from the
   [Releases page](https://github.com/3xHelix/ps3mca-suite/releases) and run it. It installs for your user only, with
   no administrator rights, into `%LOCALAPPDATA%\Programs\PS3MCA Suite`, and adds a Start menu entry and a desktop
   shortcut.
2. **Set up the adaptor's USB driver, once.** Windows has no driver for the PS3 Memory Card Adaptor, so it needs
   Microsoft's WinUSB driver. [Zadig](https://zadig.akeo.ie) is included and does this:
   1. Plug in the adaptor.
   2. On the installer's last page, tick **Set up the adaptor's USB driver now (Zadig)** and press Finish. Later, use
      Start menu → PS3MCA Suite → **Set up adaptor driver (Zadig)**. Windows asks for permission.
   3. In Zadig, choose **Options → List All Devices**.
   4. In the device list, choose the adaptor: USB ID **`054C 02EA`**. Check the USB ID; it may be listed under a
      generic name. **Do not pick any other device**, or that device stops working with its usual driver.
   5. To the right of the green arrow, choose **WinUSB**, then press **Install Driver** (or **Replace Driver**) and
      wait for it to finish.
   6. Unplug the adaptor and plug it in again.
3. **Start PS3MCA Suite** from the Start menu or the desktop.

Notes:
- **Portable version:** `PS3MCA-Suite-<version>-windows-x64.zip` runs from any folder without installing. Run Zadig
  yourself for the driver ([zadig.akeo.ie](https://zadig.akeo.ie)), with the same steps as above.
- **Settings** are kept in `%APPDATA%\ps3mca-suite`, **backups** in `Documents\PS2 Backups`.
- **Command line:** `ps3mca-cli.exe` is in the `bin` folder of the installation.
- **Uninstall** from Windows Settings → Apps. Your settings, keys and backups are kept.
- Mounting a card as a drive letter is not available on Windows yet.

### Linux

**AppImage (easiest):** download `PS3MCA-Suite-<version>-x86_64.AppImage` from the
[Releases page](https://github.com/3xHelix/ps3mca-suite/releases), then:

```sh
chmod +x PS3MCA-Suite-*.AppImage
./PS3MCA-Suite-*.AppImage
```

It contains everything it needs and runs on Linux from about 2022 onward: Ubuntu 22.04+, Debian 12+, Fedora, Arch.

**From source:**

Fedora:

```sh
sudo dnf install gcc make pkgconf fuse3-devel libusb1-devel python3-pyside6 python3-numpy python3-pillow
make
gui/ps3mca-suite
```

Debian / Ubuntu (Python packages from PyPI, in a virtual environment):

```sh
sudo apt install build-essential pkg-config libfuse3-dev libusb-1.0-0-dev fuse3 python3-venv
make
python3 -m venv ~/.venvs/ps3mca && ~/.venvs/ps3mca/bin/pip install PySide6 numpy pillow
~/.venvs/ps3mca/bin/python gui/ps3mca-suite
```

The app needs PySide6 6.8 or newer and finds the programs built by `make` in the project folder.

**Allow access to the adaptor, once,** so that it works without `sudo`:

```sh
sudo make install        # programs to /usr/local/bin, plus the device rule
```

Or install the rule alone: `sudo cp udev/99-ps3mca.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules`.
With the AppImage (no source folder), create the rule with:

```sh
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="054c", ATTR{idProduct}=="02ea", MODE="0660", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/70-ps3mca.rules
sudo udevadm control --reload-rules
```

Then unplug the adaptor and plug it in again.

### MagicGate keys (for official cards)

Official Sony PS2 cards answer nothing until the reader logs in with MagicGate keys. **No keys are included.** Put
yours in:

- **Linux:** `~/.config/ps3mca/ps3mca.ini` (or `~/ps3mca.ini`); keep it private with `chmod 600`
- **Windows:** `%APPDATA%\ps3mca\ps3mca.ini` (or `%USERPROFILE%\ps3mca.ini`)

The file looks like this:

```ini
[ps3mca]
mgkey = MySection

[MySection]
MC_CARDKEY_MATERIAL_1 = <16 hex digits>
MC_CARDKEY_HASHKEY_1  = <32>
MC_CARDKEY_MATERIAL_2 = <16>
MC_CARDKEY_HASHKEY_2  = <32>
MC_CHALLENGE_MATERIAL = <16>
MG_KBIT_MATERIAL      = <16>
MG_KC_MATERIAL        = <16>
MG_KBIT_MASTER_KEY    = <32>
MG_KC_MASTER_KEY      = <32>
```

PS1 cards and images need no keys.

### Try it without a card

```sh
gui/ps3mca-suite --demo                 # Linux, from source
./PS3MCA-Suite-*.AppImage --demo        # Linux, AppImage
```

On Windows: `"%LOCALAPPDATA%\Programs\PS3MCA Suite\PS3MCA Suite.exe" --demo`.

Demo mode shows made-up cards and touches no hardware and no files.

## Using the app

Plug in the adaptor, insert a card, and the app reads it. From there:

| To… | Use |
|---|---|
| Back up or restore a whole card | **Backup** / **Restore** in the toolbar |
| Copy saves between two cards | **Transfer** (top right), then drag saves across |
| Import or export a save | The **Saves** menu, or drop save files (`.psu` `.mcs` `.max` `.cbs` `.xps` `.sps` `.psv`) on the window |
| Check a card for problems | **Tools → Check Card** |
| Install FreeMcBoot | **Tools → FreeMcBoot…** |
| Work on a MemCard PRO2's SD card | **File → Open MemCard PRO2 SD Card…** |
| See how fast reading and writing is | **Tools → Speed Test…** |
| Change OPL, FreeMcBoot and uLaunchELF settings | **Tools → PS2 Settings…** (see [docs/PS2_SETTINGS.md](docs/PS2_SETTINGS.md)) |

The app asks before anything is written, names the exact card, and for risky steps (restore, format, FreeMcBoot) makes a
verified backup first. Backups go to `~/Documents/PS2 Backups` (Windows: `Documents\PS2 Backups`) unless you change it in Settings.

**Faster, with less checking** (Settings → Cards):
- *Read back everything written to a card*: on by default. Turning it off roughly halves write times, but a write the
  card did not take is only noticed later.
- Backups are verified by re-reading the saved file, which is quick. *Verify by reading the card a second time* is
  slower and more thorough, which helps most with PS1 cards.

## Command line

```sh
ps3mca-cli info hw                       # what card is in the adaptor
ps3mca-cli ls hw                         # list its saves
ps3mca-cli backup hw my-card.ps2         # whole card to a file, verified
ps3mca-cli export hw BASLUS-20001 save.psu
ps3mca-cli import my-card.ps2 save.psu   # into an image
ps3mca-cli speed hw                      # how fast the adaptor reads
ps3mca-cli sd-ls hw /OPL                 # a microSD adapter (MC2SIO/MX4SIO) in the adaptor: list a folder
ps3mca-cli sd-get hw /CFG cfg-copy       # copy a file or folder off it
ps3mca-cli sd-put hw /OPL/conf_opl.cfg conf_opl.cfg --confirm-id ID --overwrite   # ID from sd-info
```

`hw` means the card in the adaptor; anything else is an image file. Commands that write to a card need
`--confirm-id ID` (from `info`), and restore and format also need `--pre-backup FILE`. Run `ps3mca-cli` with no
arguments for the full list. Output is JSON, one line per event.

**Mount a card as a folder:**

```sh
ps3mca-fuse -o ro hw ~/ps3mca-card            # read-only
ps3mca-fuse hw ~/ps3mca-card                  # read-write
ps3mca-fuse card.ps2 ~/ps3mca-card            # an image
fusermount3 -u ~/ps3mca-card                 # always unmount before unplugging
```

## How your data is protected

- Every write to a card uses the console's own power-loss journal, so an interrupted write can be finished later.
- A block is only overwritten if the card still holds what was last read from it, so a swapped card is never written to
  by mistake.
- Hardware writes need the ID of the card you confirmed. If a different card is inserted, nothing is written.
- Pulling the card out while it is mounted stops all access until you unmount. Data not yet written is lost, so
  **never pull a mounted card**.

## Limitations

- FreeMcBoot is signed for one physical card. A copy on another card will not boot. Install it on each card instead.
- Third-party cards larger than 8 MB erase 32 pages at a time, so writing to them is slower: on a 128 MB card a 78 KB
  save takes about 9 seconds to copy, a 7.7 MB one about 3 minutes. FreeMcBoot is only installed on Sony cards.
- Names on PS2 cards: at most 31 plain ASCII characters, without `?` or `*`.
- Windows: mounting a card as a drive letter is not available yet; everything else works.

## More documentation

- [docs/CARD_KINDS.md](docs/CARD_KINDS.md): how the different kinds of cards behave, including measured speeds
- [docs/PS1_SUPPORT.md](docs/PS1_SUPPORT.md): PS1 cards in detail
- [docs/GUI_CONTRACT.md](docs/GUI_CONTRACT.md): how the app talks to `ps3mca-cli`
- [packaging/README.md](packaging/README.md): building the AppImage and release files
- [DEVLOG.md](DEVLOG.md): development notes

**Tests** run against images and a simulated adaptor, never your hardware:

```sh
test/smoke_test.sh
python3 test/tool_test.py
cd gui && QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests
```

## Credits and license

The USB protocol, cipher and MagicGate code come from **ps3mca-tool** (GPLv3), so this project is under the **GNU
GPL version 3**: see [LICENSE](LICENSE) and [packaging/THIRD_PARTY.md](packaging/THIRD_PARTY.md). Format references:
ps2mcfs and Ross Ridge's mymc documentation. INI parser by Jon Mayo (public domain).

Not affiliated with Sony, 8BitMods or the FreeMcBoot authors. PlayStation is a trademark of Sony Interactive
Entertainment.
