@echo off
cd /d "%~dp0"
title Invoice Automation Server - keep this window open
if not exist venv\Scripts\python.exe (echo Run setup.bat first. & pause & exit /b 1)
:loop
venv\Scripts\python run.py
echo.
echo Server stopped. Restarting in 10 seconds (close this window to stop for good)...
timeout /t 10 >nul
goto loop
