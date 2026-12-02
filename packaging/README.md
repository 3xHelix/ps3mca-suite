# Releases

`packaging/build.sh` builds all three from the committed source (it refuses uncommitted changes) into `.tmp/release`:

| File | Contents |
|---|---|
| PS3MCA-Suite-VERSION-x86_64.AppImage | the window plus `tool` and `mount`, with Python 3.12, Qt 6.11 and NumPy inside; needs glibc 2.34 or newer (2021: Ubuntu 22.04, Debian 12, Fedora 35, RHEL 9) |
| ps3mca-suite-tools-VERSION-linux-x86_64.tar.gz | `ps3mca-cli` and `ps3mca-fuse`, fully static (musl): any x86-64 Linux |
| ps3mca-suite-VERSION-source.tar.gz | `git archive` of the commit |
| SHA256SUMS | of the three |

Only podman is needed. Everything runs in containers: the programs are compiled in Alpine without network (libusb 1.0.27
without udev, libfuse3 static); Python (python-build-standalone) and the wheels from PyPI are checked against
`DOWNLOADS.sha256`, the AppImage runtime against `RUNTIME.sha256`. Updating a pin: delete the line's file in
`.tmp/appbuild/dl`, build, and copy the new `.tmp/appbuild/DOWNLOADS.sha256` here after checking it.

The AppImage uses the computer's graphics and system libraries (libGL, libEGL, fontconfig, X11/xcb, dbus, glib, Kerberos
libgssapi_krb5), like other AppImages; every desktop installation has them. Checked on Ubuntu 22.04, Debian 12, Fedora 41 and
Arch; Ubuntu 20.04 is too old (glibc/libstdc++). Wayland desktops run
it through XWayland. Mounting needs `fusermount3` (package fuse3). Starting it needs FUSE 2 *or*
`APPIMAGE_EXTRACT_AND_RUN=1`. AppRun copies the two programs to `~/.cache/ps3mca-suite`, because the image is unmounted when
the window closes and a mounted card must not lose its driver. It exports nothing but PS3MCA_TOOL and PS3MCA_FUSE, so programs
the window starts do not see the bundled Python.

LICENSE (GPL v3, as required by the ps3mca-tool code) and THIRD_PARTY.md are inside. MagicGate keys and FreeMcBoot files
are never included.

## Windows

`packaging/windows/build-installer.sh` makes `PS3MCA-Suite-VERSION-setup.exe` (NSIS, per user, no administrator rights; Start menu, desktop shortcut, uninstaller; Zadig 2.9 included, pinned in `ZADIG.sha256`, offered on the last page to set up the adaptor's WinUSB driver). `packaging/windows/`: `build-tool.sh` makes `ps3mca-cli.exe` (MinGW-w64 in a container, libusb 1.0.27 static, no
DLLs); `fetch.sh` downloads Windows Python 3.12 and the Qt 6.11 / NumPy / Pillow wheels (pinned in
`WIN_DOWNLOADS.sha256`); `build-zip.sh` assembles `PS3MCA-Suite-VERSION-windows-x64.zip` with the launcher
`PS3MCA Suite.exe` (your icon, no console window). Nothing is installed; the adaptor needs the WinUSB driver once
(Zadig, see README-Windows.txt).

Windows-specific code: `src/compat_win.[ch]` (binary mode for every file, positional reads, locks, cancelling
through stdin because Windows has no signals, an unbuffered re-read for backup verification) and
`gui/ps3mca/plat.py` (folders under %APPDATA%, full paths, no mounting yet). `test/win_diff.py` runs the same
commands with the Linux helper and with the Windows one under Wine and requires identical results and files.

Checked: under Wine every command matches Linux byte for byte, the app's real-helper tests pass on Windows Python,
cancelling leaves no partial file; in a Windows 11 VM with the adaptor passed through, a backup of a real card was
identical to its Linux backup. Not yet: writing to a real card on Windows; mounting (WinFsp) is not done.
