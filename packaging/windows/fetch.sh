#!/bin/bash
# Runs in a Linux container with network: Windows Python and wheels into /w/dl, checked against WIN_DOWNLOADS.sha256.
set -euo pipefail
cd /w/dl
PY=cpython-3.12.9+20250317-x86_64-pc-windows-msvc-install_only_stripped.tar.gz
[ -s pywin.tgz ] || curl -sSfL -o pywin.tgz "https://github.com/astral-sh/python-build-standalone/releases/download/20250317/$PY"
rm -rf winwheels
python3 -m pip -q --disable-pip-version-check download --only-binary :all: --no-deps --platform win_amd64 \
  --python-version 3.12 --implementation cp -d winwheels \
  PySide6_Essentials==6.11.2 PySide6_Addons==6.11.2 shiboken6==6.11.2 numpy==2.2.3 pillow==11.1.0
sha256sum pywin.tgz winwheels/*.whl > /w/out/WIN_DOWNLOADS.sha256
if [ -s /w/in/WIN_DOWNLOADS.sha256 ]; then diff /w/in/WIN_DOWNLOADS.sha256 /w/out/WIN_DOWNLOADS.sha256; fi
cut -c1-12,65- /w/out/WIN_DOWNLOADS.sha256
