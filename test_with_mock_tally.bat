@echo off
cd /d "%~dp0"
title Mock TallyPrime (port 9001) - for testing only
echo Starts a FAKE Tally on port 9001 so you can try the full flow without touching real books.
echo In config.ini set [tally] port = 9001 and company = Glint Cosmetics Pvt Ltd,
echo and [company] gstin = 27AACCG1285E1ZT, then use the files in sample_data.
echo Set them back to your real values (port 9000) when done.
echo.
venv\Scripts\python tools\mock_tally.py 9001
pause
