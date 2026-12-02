#!/bin/bash
# PS3MCA-Suite-VERSION-setup.exe from the folder build-zip.sh made, with Zadig (pinned) included. Uses NSIS in a container.
set -euo pipefail
top=$(git -C "$(dirname "$0")" rev-parse --show-toplevel); V=$(cat "$top/packaging/VERSION")
W=${WORK:-$top/.tmp/winbuild}; OUT=${OUT:-$top/.tmp/release}; N=PS3MCA-Suite-$V-windows-x64
[ -d "$W/pkg/$N" ] || { echo "run build-zip.sh first" >&2; exit 1; }
cd "$W/dl"; [ -s zadig-2.9.exe ] || curl -sSfL -o zadig-2.9.exe https://github.com/pbatard/libwdi/releases/download/v1.5.1/zadig-2.9.exe
sha256sum -c "$top/packaging/windows/ZADIG.sha256"
cp "$top/packaging/windows/installer.nsi" "$W/"
mkdir -p "$OUT"
podman run --rm -v "$W:/w:z" -v "$OUT:/out:z" docker.io/library/debian:12-slim bash -ec "
  apt-get -qq update >/dev/null; DEBIAN_FRONTEND=noninteractive apt-get -qq install -y nsis >/dev/null
  cd /w && makensis -V2 -DVERSION=$V -DSRC=/w/pkg/$N -DZADIG=/w/dl/zadig-2.9.exe -DICON=/w/app.ico \
    -DOUT=/out/PS3MCA-Suite-$V-setup.exe installer.nsi"
ls -l "$OUT/PS3MCA-Suite-$V-setup.exe"
