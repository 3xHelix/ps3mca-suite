# Releases

`packaging/build.sh` builds all three from the committed source (it refuses uncommitted changes) into `.tmp/release`:

| File | Contents |
|---|---|
| PS2MC-Studio-VERSION-x86_64.AppImage | the window plus `tool` and `mount`, with Python 3.12, Qt 6.11 and NumPy inside; needs glibc 2.34 or newer (2021: Ubuntu 22.04, Debian 12, Fedora 35, RHEL 9) |
| ps2mc-tools-VERSION-linux-x86_64.tar.gz | `ps2mc-tool` and `ps2mc-fuse`, fully static (musl): any x86-64 Linux |
| ps2mc-VERSION-source.tar.gz | `git archive` of the commit |
| SHA256SUMS | of the three |

Only podman is needed. Everything runs in containers: the programs are compiled in Alpine without network (libusb 1.0.27
without udev, libfuse3 static); Python (python-build-standalone) and the wheels from PyPI are checked against
`DOWNLOADS.sha256`, the AppImage runtime against `RUNTIME.sha256`. Updating a pin: delete the line's file in
`.tmp/appbuild/dl`, build, and copy the new `.tmp/appbuild/DOWNLOADS.sha256` here after checking it.

The AppImage uses the computer's graphics and system libraries (libGL, libEGL, fontconfig, X11/xcb, dbus, glib, Kerberos
libgssapi_krb5), like other AppImages; every desktop installation has them. Checked on Ubuntu 22.04, Debian 12, Fedora 41 and
Arch; Ubuntu 20.04 is too old (glibc/libstdc++). Wayland desktops run
it through XWayland. Mounting needs `fusermount3` (package fuse3). Starting it needs FUSE 2 *or*
`APPIMAGE_EXTRACT_AND_RUN=1`. AppRun copies the two programs to `~/.cache/ps2mc-studio`, because the image is unmounted when
the window closes and a mounted card must not lose its driver. It exports nothing but PS2MC_TOOL and PS2MC_FUSE, so programs
the window starts do not see the bundled Python.

LICENSE (GPL v3, as required by the ps3mca-tool code) and THIRD_PARTY.md are inside. MagicGate keys and FreeMcBoot files
are never included.

## Windows

The helper can be ported (mingw; the process, locking and signal code is POSIX) and libusb works there with the WinUSB
driver, which the user has to assign to the adaptor with Zadig. Mounting cannot: FUSE does not exist there. The window's
process and path handling also needs work. It must be tested on a real Windows PC with the adaptor before it may write.
