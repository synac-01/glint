@echo off
rem Glint InvoiceDesk: puts the admin login back to admin / admin123.
cd /d "%~dp0.."
venv\Scripts\python.exe -c "from app import auth; auth.reset_admin()" && (
  echo.
  echo The InvoiceDesk login is now:  admin  /  admin123
) || echo Could not reset the login. Run this as administrator.
echo.
pause
