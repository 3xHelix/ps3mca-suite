#!/bin/bash
# Runs inside a Debian 12 container: /w/AppDir -> /w/out/NAME.AppImage, from a squashfs and the AppImage runtime.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update >/dev/null; apt-get -qq install -y squashfs-tools curl ca-certificates file >/dev/null
cd /w/dl; [ -s runtime ] || curl -sSfL -o runtime https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
sha256sum runtime > /w/out/RUNTIME.sha256; cat /w/out/RUNTIME.sha256; file -b runtime | cut -c1-80
if [ -s /w/in/RUNTIME.sha256 ]; then diff /w/in/RUNTIME.sha256 /w/out/RUNTIME.sha256; fi
rm -f /w/fs.sq; mksquashfs /w/AppDir /w/fs.sq -root-owned -noappend -comp zstd -Xcompression-level 19 -b 1M -mkfs-time 1764547200 -all-time 1764547200 -no-progress -quiet
cat runtime /w/fs.sq > "/w/out/$1"; chmod 755 "/w/out/$1"; rm -f /w/fs.sq; ls -l "/w/out/$1"
