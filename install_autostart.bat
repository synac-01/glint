@echo off
cd /d "%~dp0"
echo Making the Invoice Automation server start automatically when this user logs in to Windows...
schtasks /create /tn "Invoice Automation Server" /tr "\"%~dp0start_server.bat\"" /sc onlogon /rl highest /f
if errorlevel 1 (
  echo Failed. Right-click install_autostart.bat and choose "Run as administrator".
) else (
  echo Done. It will start by itself after every login.
  echo To remove:  schtasks /delete /tn "Invoice Automation Server" /f
)
pause
