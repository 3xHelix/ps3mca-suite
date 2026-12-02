PS3MCA Suite for Windows 11 (x64)
=================================

Start: double-click "PS3MCA Suite.exe". Nothing is installed; delete the folder to remove it.

Once, for the PS3 Memory Card Adaptor (USB 054C:02EA):
  1. Download Zadig from https://zadig.akeo.ie and run it.
  2. Options > List All Devices, choose the adaptor (USB ID 054C 02EA).
  3. Choose WinUSB and press "Install Driver". Unplug the adaptor and plug it in again.

MagicGate keys (needed for official Sony PS2 cards; none are included):
  %APPDATA%\ps3mca\ps3mca.ini   (or %USERPROFILE%\ps3mca.ini)

Command line: bin\ps3mca-cli.exe (run it without arguments for the list of commands).
Not available on Windows yet: mounting a card as a drive letter.

Settings and backups: %APPDATA%\ps3mca-suite and Documents\PS2 Backups.
Licence: GNU GPL version 3 (LICENSE). Third-party parts: THIRD_PARTY.md.
