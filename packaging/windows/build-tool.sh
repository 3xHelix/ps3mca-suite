#!/bin/bash
# ps3mca-cli.exe for Windows x64, built in a container (packaging/windows/Containerfile). Output: OUT (default .tmp/win).
set -euo pipefail
top=$(git -C "$(dirname "$0")" rev-parse --show-toplevel); OUT=${OUT:-$top/.tmp/win}; mkdir -p "$OUT"
podman build -q -t ps3mca-win -f "$top/packaging/windows/Containerfile" "$top/packaging/windows" >/dev/null
podman run --rm --network none -v "$top/src:/src:ro,z" -v "$OUT:/out:z" ps3mca-win sh -ec '
  F="-O2 -std=gnu11 -Wall -Wextra -D_FILE_OFFSET_BITS=64 -D__USE_MINGW_ANSI_STDIO=1 -include /src/compat_win.h"
  F="$F -I/opt/w64/include -I/opt/w64/include/libusb-1.0"
  cd /tmp; for f in /src/*.c; do case $(basename $f) in main.c|ps2fs_ops.c|ps1_fuse.c) continue;; esac
    x86_64-w64-mingw32-gcc $F -c $f -o $(basename $f .c).o; done
  x86_64-w64-mingw32-gcc -static -s *.o -o /out/ps3mca-cli.exe -L/opt/w64/lib -lusb-1.0 -lpthread'
ls -l "$OUT/ps3mca-cli.exe"
