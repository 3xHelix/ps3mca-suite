#!/bin/bash
# The Windows x64 folder and zip: bundled Python + Qt, the app, ps3mca-cli.exe and a launcher with the icon.
# Uses .tmp/winbuild/dl from fetch.sh; builds ps3mca-cli.exe first. Output: .tmp/release.
set -euo pipefail
top=$(git -C "$(dirname "$0")" rev-parse --show-toplevel); V=$(cat "$top/packaging/VERSION")
W=${WORK:-$top/.tmp/winbuild}; OUT=${OUT:-$top/.tmp/release}; N=PS3MCA-Suite-$V-windows-x64
P=$W/pkg/$N; rm -rf "$W/pkg"; mkdir -p "$P/bin" "$P/app" "$OUT"
OUT=$W/tool "$top/packaging/windows/build-tool.sh" >/dev/null && cp "$W/tool/ps3mca-cli.exe" "$P/bin/"
tar xzf "$W/dl/pywin.tgz" -C "$P"                        # -> python/
S=$P/python/Lib/site-packages; mkdir -p "$S"
for w in "$W"/dl/winwheels/*.whl; do
  case $(basename "$w") in pyside6_addons*) unzip -qo "$w" "PySide6/QtWebSockets.pyd" "PySide6/Qt6WebSockets.dll" -d "$S";;
                            *) unzip -qo "$w" -d "$S";; esac
done
cd "$S/PySide6"   # parts of Qt the app does not use
rm -rf qml translations examples scripts typesystems glue include resources/*.qm designer.exe linguist.exe lupdate.exe \
  lrelease.exe assistant.exe balsam*.exe qmllint.exe qmlformat.exe qmlls.exe qsb.exe svgtoqml.exe uic.exe rcc.exe 2>/dev/null || true
for m in Quick QuickControls2 QuickWidgets QuickTest Qml Designer Help Sql Test UiTools PrintSupport Svg SvgWidgets OpenGL \
         OpenGLWidgets Concurrent Xml ExampleIcons Pdf PdfWidgets Graphs; do rm -f "Qt$m.pyd"; done
ls | grep -E "^Qt6(Quick|Qml|Designer|Help|Sql|Test|UiTools|PrintSupport|Labs|ShaderTools|Pdf|Graphs)" | xargs -r rm -f
# TLS through Windows itself (Schannel): Qt's OpenSSL backend would load whatever libssl-3-x64.dll is first on PATH
# (Git for Windows ships an incompatible one).
rm -f plugins/tls/qopensslbackend.dll
rm -rf plugins/sqldrivers plugins/qmltooling plugins/qmllint plugins/qmlls plugins/designer plugins/assetimporters \
  plugins/scenegraph plugins/printsupport 2>/dev/null || true
cd "$P/python"; rm -rf include tcl Lib/tkinter Lib/idlelib Lib/turtledemo Lib/test Lib/ensurepip DLLs/_tkinter.pyd DLLs/tcl*.dll \
  DLLs/tk*.dll Lib/site-packages/pip* Scripts 2>/dev/null || true
find "$P/python" -name __pycache__ -prune -exec rm -rf {} +
cp -r "$top/gui/ps3mca" "$P/app/"; find "$P/app" -name __pycache__ -prune -exec rm -rf {} +
cp "$top/LICENSE" "$top/packaging/THIRD_PARTY.md" "$P/"
cp "$top/packaging/windows/README-Windows.txt" "$P/README.txt"
python3 -I -c "from PIL import Image; Image.open('$top/gui/ps3mca/assets/app-icon.png').save('$W/app.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
printf '1 ICON "app.ico"\n' > "$W/app.rc"; cp "$top/packaging/windows/launcher.c" "$W/"
podman run --rm --network none -v "$W:/w:z" ps3mca-win sh -ec 'cd /w && x86_64-w64-mingw32-windres app.rc -O coff -o app.res &&
  x86_64-w64-mingw32-gcc -O2 -municode -mwindows -static -s launcher.c app.res -o "pkg/'"$N"'/PS3MCA Suite.exe"'
cd "$W/pkg"; rm -f "$OUT/$N.zip"; find "$N" -exec touch -h -d @1764547200 {} +
zip -qrX9 "$OUT/$N.zip" "$N"; ls -l "$OUT/$N.zip"; du -sh "$P"
