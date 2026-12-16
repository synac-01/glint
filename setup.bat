@echo off
setlocal
cd /d "%~dp0"
title Invoice Automation - Setup
echo ============================================================
echo   Purchase Invoice Automation - one-time setup
echo ============================================================
echo.

set PY=
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python is not installed.
  echo Install Python 3.11 or newer from https://www.python.org/downloads/
  echo IMPORTANT: tick "Add python.exe to PATH" on the first installer screen.
  echo Then run setup.bat again.
  pause
  exit /b 1
)

echo [1/5] Creating private Python environment...
if not exist venv %PY% -m venv venv || (echo Failed to create venv & pause & exit /b 1)

echo [2/5] Installing components (needs internet, takes 1-3 minutes)...
venv\Scripts\python -m pip install --upgrade pip -q
venv\Scripts\python -m pip install -r requirements.txt -q || (echo Install failed - check internet & pause & exit /b 1)

echo [3/5] Creating config.ini...
if not exist config.ini (
  copy config.ini.example config.ini >nul
  venv\Scripts\python -c "import secrets,re,io;p='config.ini';s=io.open(p,encoding='utf-8').read();s=s.replace('secret_key = CHANGE-ME','secret_key = '+secrets.token_hex(24));io.open(p,'w',encoding='utf-8').write(s)"
  echo     config.ini created - you MUST edit it next.
) else (echo     config.ini already exists - kept as is.)

echo [4/5] Creating folders...
if not exist data\inbox mkdir data\inbox
if not exist data\erp_import mkdir data\erp_import

echo [5/5] Allowing other PCs to connect (Windows Firewall, port 8080)...
netsh advfirewall firewall show rule name="Invoice Automation" >nul 2>nul
if %errorlevel% neq 0 (
  netsh advfirewall firewall add rule name="Invoice Automation" dir=in action=allow protocol=TCP localport=8080 >nul 2>nul
  if errorlevel 1 (echo     Could not add firewall rule. Right-click setup.bat ^> "Run as administrator" to add it.) else (echo     Firewall rule added.)
) else (echo     Firewall rule already present.)

echo.
echo ============================================================
echo  Setup finished. Next:
echo   1. Edit config.ini (opening it now in Notepad):
echo        [company] gstin, [ai] api_key, [tally] company + ledger names
echo   2. Double-click start_server.bat
echo   3. Open http://localhost:8080  (login admin / admin123)
echo ============================================================
start notepad config.ini
pause
