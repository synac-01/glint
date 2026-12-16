; Glint InvoiceDesk installer. Built on Linux with: bash windows/build_windows.sh
Unicode true
!include "MUI2.nsh"
!define APP "Glint InvoiceDesk"
!define VERSION "1.5.1"
!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\GlintInvoiceDesk"

Name "${APP}"
OutFile "${OUTFILE}"
InstallDir "C:\GlintInvoiceDesk"
InstallDirRegKey HKLM "${UNINST}" "InstallLocation"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
BrandingText "Glint Cosmetics Pvt Ltd"
VIProductVersion "1.5.1.0"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "CompanyName" "Glint Cosmetics Pvt Ltd"
VIAddVersionKey "FileDescription" "${APP} Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Glint Cosmetics Pvt Ltd"

!define MUI_ICON "glint.ico"
!define MUI_UNICON "glint.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Install Glint InvoiceDesk ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "Glint InvoiceDesk reads purchase invoices, checks GST and matches them against POs and GRNs, then posts approved invoices to TallyPrime.$\r$\n$\r$\nInstall it on the PC that runs TallyPrime. Other office PCs then open it in their browser.$\r$\n$\r$\nSetup takes about 2 to 5 minutes. If Python is not on this PC it is installed automatically (internet needed for that step only)."
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP}.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open Glint InvoiceDesk now (login: admin / admin123)"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "Install"
  SetOutPath "$INSTDIR"
  ; config.ini and data\ are never shipped, so reinstalling or upgrading keeps Glint's settings and records
  File /r "${STAGE}\*.*"
  ; an upgrade must stop the running server first, or Windows keeps its files locked
  nsExec::Exec 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\windows\stop_server.ps1"'
  DetailPrint "Setting up components..."
  nsExec::ExecToLog '"$INSTDIR\windows\install_components.bat"'
  Pop $0
  StrCmp $0 "0" +3
    MessageBox MB_ICONSTOP "Setup could not finish (code $0). The details are listed in this window.$\r$\nFix the problem shown, then run this installer again."
    Abort
  ; Office users may change records and settings, never the program itself (the auto-start task runs it)
  nsExec::Exec 'icacls "$INSTDIR\data" /grant *S-1-5-32-545:(OI)(CI)M /T /Q'
  nsExec::Exec 'icacls "$INSTDIR\config.ini" /grant *S-1-5-32-545:M /Q'
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\${APP}.exe"
  CreateDirectory "$SMPROGRAMS\${APP}"
  CreateShortcut "$SMPROGRAMS\${APP}\${APP}.lnk" "$INSTDIR\${APP}.exe"
  CreateShortcut "$SMPROGRAMS\${APP}\Settings file (config.ini).lnk" "notepad.exe" '"$INSTDIR\config.ini"'
  CreateShortcut "$SMPROGRAMS\${APP}\Reset admin password.lnk" "$INSTDIR\windows\reset_admin.bat"
  CreateShortcut "$SMPROGRAMS\${APP}\Uninstall ${APP}.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "${UNINST}" "DisplayName" "${APP}"
  WriteRegStr HKLM "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${UNINST}" "Publisher" "Glint Cosmetics Pvt Ltd"
  WriteRegStr HKLM "${UNINST}" "DisplayIcon" "$INSTDIR\${APP}.exe"
  WriteRegStr HKLM "${UNINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKLM "${UNINST}" "NoModify" 1
  WriteRegDWORD HKLM "${UNINST}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  ; Stop the server, remove the program. Invoice records (data\) and config.ini are kept on purpose.
  nsExec::Exec 'schtasks /delete /tn "Glint InvoiceDesk Server" /f'
  nsExec::Exec 'netsh advfirewall firewall delete rule name="Glint InvoiceDesk"'
  nsExec::Exec 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\windows\stop_server.ps1"'
  Delete "$DESKTOP\${APP}.lnk"
  RMDir /r "$SMPROGRAMS\${APP}"
  !include "uninstall_files.nsh"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKLM "${UNINST}"
  MessageBox MB_ICONINFORMATION "${APP} is removed. Glint's invoice records (data folder) and config.ini were kept in $INSTDIR."
SectionEnd
