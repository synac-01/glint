@echo off
rem Run by the Glint InvoiceDesk installer. Sets up Python and the app's components in the install folder.
setlocal
cd /d "%~dp0.."

set PY=
for %%v in (3.13 3.12 3.11) do if not defined PY py -%%v -c "pass" >nul 2>&1 && set "PY=py -%%v"
if not defined PY python -c "import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY if exist "%ProgramFiles%\Python312\python.exe" set PY="%ProgramFiles%\Python312\python.exe"
if not defined PY (
  echo Installing Python 3.12 for InvoiceDesk - this takes a few minutes...
  winget install --id Python.Python.3.12 -e --scope machine --silent --accept-package-agreements --accept-source-agreements
  if exist "%ProgramFiles%\Python312\python.exe" set PY="%ProgramFiles%\Python312\python.exe"
)
if not defined PY (
  echo ERROR: Python could not be installed automatically.
  echo Install Python 3.12 from https://www.python.org/downloads/ then run the installer again.
  exit /b 2
)
echo Using Python: %PY%

set NEEDVENV=1
if exist venv\Scripts\python.exe venv\Scripts\python.exe -c "pass" >nul 2>&1 && set NEEDVENV=
if defined NEEDVENV (
  if exist venv rmdir /s /q venv
  echo Creating the app's private Python environment...
  %PY% -m venv venv || (echo ERROR: could not create the Python environment & exit /b 3)
)

echo Installing components (offline, from the installer)...
venv\Scripts\python.exe -m pip install -q --no-index --find-links windows\wheels -r windows\requirements-windows.txt || (echo ERROR: component install failed & exit /b 4)

venv\Scripts\python.exe -c "import onnxruntime" >nul 2>&1 || (
  echo Installing the Microsoft Visual C++ runtime needed by the built-in OCR...
  winget install --id Microsoft.VCRedist.2015+.x64 -e --silent --accept-package-agreements --accept-source-agreements
)
venv\Scripts\python.exe -c "import onnxruntime" >nul 2>&1 && (echo Built-in OCR ready) || echo WARNING: the built-in OCR could not start. Scans will need an AI key until the Microsoft Visual C++ runtime is installed.

if not exist config.ini (
  copy config.ini.example config.ini >nul
  venv\Scripts\python.exe -c "import secrets,io;p='config.ini';s=io.open(p,encoding='utf-8').read();io.open(p,'w',encoding='utf-8').write(s.replace('secret_key = CHANGE-ME','secret_key = '+secrets.token_hex(24)))"
  echo Created config.ini
)
if not exist data\inbox mkdir data\inbox
venv\Scripts\python.exe -c "from app import auth; auth.reset_admin()" && echo Login: admin / admin123
if not exist data\erp_import mkdir data\erp_import

rem shortcut: firewall rule assumes the default port 8080; change it by hand if [server] port is changed.
netsh advfirewall firewall delete rule name="Glint InvoiceDesk" >nul 2>&1
netsh advfirewall firewall add rule name="Glint InvoiceDesk" dir=in action=allow protocol=TCP localport=8080 >nul && echo Allowed other office PCs to connect (port 8080)

schtasks /create /tn "Glint InvoiceDesk Server" /tr "\"%CD%\Glint InvoiceDesk.exe\" --server" /sc onlogon /f >nul && echo InvoiceDesk will start automatically when Windows starts

echo Done.
exit /b 0
