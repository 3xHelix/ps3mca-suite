#!/bin/bash
# Runs inside a Debian 12 container, with network: builds /w/AppDir from official releases.
# What was downloaded is listed, with checksums, in /w/out/DOWNLOADS.sha256.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update >/dev/null
apt-get -qq install -y curl ca-certificates unzip squashfs-tools file libxcb-cursor0 libxkbcommon-x11-0 libxkbcommon0 libxcb-icccm4 \
  libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-util1 libxcb-xinerama0 libxcb-shape0 libxcb-randr0 libxcb-sync1 libxcb-xkb1 >/dev/null
D=/w/AppDir; rm -rf $D; mkdir -p $D/usr /w/dl; cd /w/dl
PY=cpython-3.12.9+20250317-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz
[ -s python.tgz ] || curl -sSfL -o python.tgz "https://github.com/astral-sh/python-build-standalone/releases/download/20250317/$PY"
tar xzf python.tgz -C $D/usr; P=$D/usr/python/bin/python3
Q=6.11.2
rm -rf wheels          # only what this build asks for
$P -m pip -q --disable-pip-version-check download --only-binary :all: --no-deps -d wheels \
  PySide6_Essentials==$Q PySide6_Addons==$Q shiboken6==$Q numpy==2.2.3 pillow==11.1.0
sha256sum python.tgz wheels/*.whl > /w/out/DOWNLOADS.sha256
if [ -s /w/in/DOWNLOADS.sha256 ]; then diff /w/in/DOWNLOADS.sha256 /w/out/DOWNLOADS.sha256 || { echo "downloads differ from the pinned ones" >&2; exit 1; }; fi
$P -m pip -q --disable-pip-version-check install --root-user-action=ignore --no-index --no-deps --find-links wheels PySide6_Essentials shiboken6 numpy pillow
S=$D/usr/python/lib/python3.12/site-packages/PySide6
unzip -qo wheels/[Pp]y[Ss]ide6_[Aa]ddons-$Q-*.whl PySide6/QtWebSockets.abi3.so PySide6/Qt/lib/libQt6WebSockets.so.6 -d /tmp/x
cp /tmp/x/PySide6/QtWebSockets.abi3.so $S/; cp /tmp/x/PySide6/Qt/lib/libQt6WebSockets.so.6 $S/Qt/lib/
for l in libxcb-cursor libxkbcommon-x11 libxkbcommon libxcb-icccm libxcb-image libxcb-keysyms libxcb-render-util libxcb-util libxcb-xkb; do
  cp -L /usr/lib/x86_64-linux-gnu/$l.so.? $S/Qt/lib/; done   # found through Qt's RUNPATH
mkdir -p $D/licenses; for p in libxcb-cursor0 libxkbcommon0 libxcb1; do cp /usr/share/doc/$p/copyright $D/licenses/$p.txt; done
# Parts of Qt and Python that this program does not use
cd $S; rm -rf Qt/qml Qt/translations Qt/libexec examples scripts typesystems glue include ./*.pyi assistant designer linguist lupdate lrelease \
  balsam* qmllint qmlformat qmlls qsb svgtoqml
for m in Quick QuickControls2 QuickWidgets QuickTest Qml Designer Help Sql Test UiTools PrintSupport Svg SvgWidgets OpenGL OpenGLWidgets Concurrent Xml ExampleIcons; do rm -f Qt$m.abi3.so; done
cd Qt/lib; ls | grep -E "Quick|Qml|Designer|Help|Sql|Qt6Test|UiTools|PrintSupport|Labs|ShaderTools" | xargs -r rm -f
cd ../plugins; rm -rf sqldrivers qmltooling qmllint qmlls designer assetimporters scenegraph printsupport
cd $D/usr/python; rm -rf share include lib/python3.12/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3} lib/tcl* lib/tk* lib/itcl* lib/thread* lib/libtcl* lib/libtk* \
  lib/python3.12/lib-dynload/_tkinter* lib/python3.12/site-packages/{pip,setuptools}* bin/{pip,idle,pydoc,2to3}*
find . -name __pycache__ -prune -exec rm -rf {} +
