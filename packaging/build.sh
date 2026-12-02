#!/bin/bash
# Builds the release into OUT (default .tmp/release) from the committed source (git archive HEAD).
# Everything runs in containers (podman): the compiler without network; downloads are checked against
# packaging/DOWNLOADS.sha256 and RUNTIME.sha256. Needs podman and git; nothing is installed on this computer.
set -euo pipefail
top=$(git -C "$(dirname "$0")" rev-parse --show-toplevel); V=$(cat "$top/packaging/VERSION")
W=${WORK:-$top/.tmp/appbuild}; OUT=${OUT:-$top/.tmp/release}
[ -z "$(git -C "$top" status --porcelain)" ] || { echo "commit first: the release is built from HEAD" >&2; exit 1; }
mkdir -p "$W/out" "$W/dl" "$OUT"; rm -rf "$W/in" "$W/AppDir" "$W/out"/*; mkdir -p "$W/in"
git -C "$top" archive --format=tar --prefix="ps3mca-suite-$V/" HEAD | gzip -n9 > "$OUT/ps3mca-suite-$V-source.tar.gz"
tar xzf "$OUT/ps3mca-suite-$V-source.tar.gz" -C "$W/in" --strip-components=1
cp "$top/packaging/DOWNLOADS.sha256" "$top/packaging/RUNTIME.sha256" "$W/in/" 2>/dev/null || true

echo "== static programs"
podman build -q -t ps3mca-static -f "$W/in/packaging/Containerfile.static" "$W/in/packaging" >/dev/null
podman run --rm --network none -v "$W:/w:z" ps3mca-static sh -ec '
  mkdir -p /tmp/b; cd /tmp/b; F="-O2 -Wall -Wextra -std=gnu11 -pthread -D_FILE_OFFSET_BITS=64 $(pkg-config --cflags fuse3 libusb-1.0)"
  for f in /w/in/src/*.c; do gcc $F -c $f -o $(basename $f .c).o; done
  gcc -static -s $(ls *.o | grep -vE "^(main|ps2fs_ops|ps1_fuse)\.o$") -o /w/out/ps3mca-cli -lusb-1.0 -lpthread
  gcc -static -s $(ls *.o | grep -vE "^tool\.o$") -o /w/out/ps3mca-fuse -lfuse3 -lusb-1.0 -lpthread -ldl'

echo "== Python, Qt and libraries"
podman run --rm -v "$W:/w:z" docker.io/library/debian:12-slim bash /w/in/packaging/fetch-app.sh

echo "== the application"
D=$W/AppDir; mkdir -p "$D/usr/bin"
install -m755 "$W/out/ps3mca-cli" "$W/out/ps3mca-fuse" "$D/usr/bin/"
mkdir -p "$D/app"; cp -r "$W/in/gui/ps3mca" "$D/app/"
find "$D/app" -name __pycache__ -prune -exec rm -rf {} +
install -m755 "$W/in/packaging/AppRun" "$D/AppRun"
cp "$W/in/LICENSE" "$W/in/packaging/THIRD_PARTY.md" "$W/in/packaging/70-ps3mca.rules" "$W/in/packaging/ps3mca-suite.desktop" \
   "$W/in/packaging/ps3mca-suite.png" "$D/"; echo "$V" > "$D/VERSION"; ln -sfn ps3mca-suite.png "$D/.DirIcon"
N=PS3MCA-Suite-$V-x86_64.AppImage
podman run --rm -v "$W:/w:z" docker.io/library/debian:12-slim bash /w/in/packaging/pack.sh "$N"

echo "== files"
T=ps3mca-suite-tools-$V-linux-x86_64; rm -rf "$W/$T"; mkdir "$W/$T"
cp "$W/out/ps3mca-cli" "$W/out/ps3mca-fuse" "$W/in/LICENSE" "$W/in/packaging/THIRD_PARTY.md" "$W/in/packaging/70-ps3mca.rules" "$W/$T/"
tar --sort=name --mtime=@1764547200 --owner=0 --group=0 --numeric-owner -C "$W" -cf - "$T" | gzip -n9 > "$OUT/$T.tar.gz"
cp "$W/out/$N" "$OUT/"; cp "$W/out/DOWNLOADS.sha256" "$W/out/RUNTIME.sha256" "$W/"
cd "$OUT"; sha256sum "$N" "$T.tar.gz" "ps3mca-suite-$V-source.tar.gz" > SHA256SUMS; cat SHA256SUMS; ls -l
