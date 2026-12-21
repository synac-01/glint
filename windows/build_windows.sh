#!/bin/bash
# Builds windows/dist/Glint_InvoiceDesk_Setup_<ver>.exe on Linux. Needs: mingw-w64, nsis, pip (for Windows wheels).
set -euo pipefail
cd "$(dirname "$0")"
VER=1.6.5
STAGE=$(mktemp -d)
x86_64-w64-mingw32-windres launcher.rc -O coff -o launcher.res
x86_64-w64-mingw32-gcc -O2 -s -municode -mwindows -static launcher.c launcher.res -o "Glint InvoiceDesk.exe" -lws2_32 -lshell32
if [ ! -d wheels ]; then
  pip wheel -q --no-deps -w wheels proxy_tools          # pure Python, published as source only
  for v in 3.11 3.12 3.13; do
    pip download -q --only-binary=:all: --find-links wheels --platform win_amd64 --python-version $v \
      --implementation cp -r requirements-windows.txt -d wheels
  done
fi
# Ship the app, never Glint's own data, settings or local build leftovers
(cd .. && tar --exclude=__pycache__ --exclude=.pytest_cache --exclude=./data --exclude=./config.ini --exclude=./venv \
   --exclude=tools/mock_tally_vouchers --exclude=./windows/dist --exclude='./windows/*.res' -cf - .) | tar -xf - -C "$STAGE"
cp "Glint InvoiceDesk.exe" "$STAGE/"
# The installer replaces the manual .bat route
rm -f "$STAGE"/{setup,start_server,install_autostart}.bat "$STAGE/windows/Glint InvoiceDesk.exe"
# Uninstall list = exactly what was installed (keeps data\ and config.ini)
(cd "$STAGE" && find . -mindepth 1 -maxdepth 1 | sed 's#^\./##' | while read -r f; do
   if [ -d "$f" ]; then echo "  RMDir /r \"\$INSTDIR\\$f\""; else echo "  Delete \"\$INSTDIR\\$f\""; fi
 done; echo '  RMDir /r "$INSTDIR\venv"') > uninstall_files.nsh
mkdir -p dist
makensis -V2 -DSTAGE="$STAGE" -DOUTFILE="dist/Glint_InvoiceDesk_Setup_$VER.exe" installer.nsi
rm -rf "$STAGE" launcher.res uninstall_files.nsh
ls -la dist
