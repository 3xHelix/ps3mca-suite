; PS3MCA Suite for Windows: a per-user installer (no administrator rights), built with NSIS.
; makensis -DVERSION=0.9.0 -DSRC=<package folder> -DZADIG=<zadig.exe> -DICON=<app.ico> -DOUT=<setup.exe> installer.nsi
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"

!define NAME "PS3MCA Suite"
!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\PS3MCA Suite"

Name "${NAME} ${VERSION}"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\PS3MCA Suite"
InstallDirRegKey HKCU "${UNINST}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${NAME} ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "FileDescription" "${NAME} installer"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "GNU GPL version 3"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "${NAME} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "PlayStation 2 and PS1 memory cards through Sony's PS3 Memory Card Adaptor.$\r$\n$\r$\n\
It is installed for you only; no administrator rights are needed.$\r$\n$\r$\n\
One more thing is needed once: Windows has no driver for the adaptor. The last page offers to set it up with \
Zadig (included), which assigns Microsoft's WinUSB driver to the adaptor."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${SRC}\LICENSE"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TEXT "${NAME} is installed.$\r$\n$\r$\nTo use the PS3 Memory Card Adaptor, set up its USB driver once \
(Windows asks for permission). It can also be done later from the Start menu: Set up adaptor driver (Zadig)."
!define MUI_FINISHPAGE_SHOWREADME ""
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Set up the adaptor's USB driver now (Zadig)"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION RunZadig
!define MUI_FINISHPAGE_RUN "$INSTDIR\PS3MCA Suite.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Start ${NAME}"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function RunZadig
  MessageBox MB_OK|MB_ICONINFORMATION "Zadig opens next (Windows asks for permission). In Zadig:$\r$\n$\r$\n\
1.  Plug in the PS3 Memory Card Adaptor.$\r$\n\
2.  Options  >  List All Devices.$\r$\n\
3.  Choose the device with USB ID  054C  02EA.$\r$\n\
4.  On the right choose  WinUSB,  then press  Install Driver  (or Replace Driver).$\r$\n\
5.  Unplug the adaptor and plug it in again.$\r$\n$\r$\n\
Only that one device is changed."
  ExecShell "open" "$INSTDIR\tools\zadig.exe"
FunctionEnd

Section "Install"
  SetOutPath "$INSTDIR"
  ; a previous version's files are replaced as a whole (settings and backups live elsewhere)
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\bin"
  File /r "${SRC}\*.*"
  SetOutPath "$INSTDIR\tools"
  File "/oname=zadig.exe" "${ZADIG}"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateDirectory "$SMPROGRAMS\${NAME}"
  CreateShortcut "$SMPROGRAMS\${NAME}\${NAME}.lnk" "$INSTDIR\PS3MCA Suite.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}\Set up adaptor driver (Zadig).lnk" "$INSTDIR\tools\zadig.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}\Uninstall ${NAME}.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\PS3MCA Suite.exe"

  WriteRegStr HKCU "${UNINST}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST}" "Publisher" "PS3MCA Suite project"
  WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\PS3MCA Suite.exe"
  WriteRegStr HKCU "${UNINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINST}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegStr HKCU "${UNINST}" "URLInfoAbout" "https://github.com/3xHelix/ps3mca-suite"
  WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST}" "EstimatedSize" 190000
SectionEnd

Section "Uninstall"
  ; only the program: settings (%APPDATA%\ps3mca-suite), keys and backups are the user's and stay
  Delete "$DESKTOP\${NAME}.lnk"
  RMDir /r "$SMPROGRAMS\${NAME}"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\tools"
  Delete "$INSTDIR\PS3MCA Suite.exe"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\THIRD_PARTY.md"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST}"
SectionEnd
