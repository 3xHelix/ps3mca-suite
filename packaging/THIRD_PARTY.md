# Third-party software

PS3MCA Suite is free software under the GNU GPL, version 3 (LICENSE). It contains code from ps3mca-tool (GPLv3: cipher,
config, ini, mecha_emu, util).

The AppImage also contains, unmodified:
- Python 3.12 from python-build-standalone (PSF licence)
- Qt 6 and PySide6/shiboken6 (LGPL v3), as separate, replaceable libraries; source: https://download.qt.io
- NumPy (BSD), Pillow (MIT-CMU), libxcb and libxkbcommon (MIT)
- libusb and libfuse (LGPL v2.1), linked statically into ps3mca-cli and ps3mca-fuse; with this program's source and the files
  in packaging/ both can be rebuilt against other versions

No console keys, system files or FreeMcBoot files are included. Not affiliated with Sony, 8BitMods or the FreeMcBoot authors.

The Windows installer also contains Zadig 2.9 (tools\zadig.exe) by Pete Batard / Akeo Consulting, GNU GPL version 3,
unmodified, as signed by Akeo Consulting: https://github.com/pbatard/libwdi (source of that release: tag v1.5.1).
