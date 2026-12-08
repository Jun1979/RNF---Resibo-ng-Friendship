@echo off
setlocal
cd /d "%~dp0"
title RNF - Check version
echo ============================================================
echo  RNF version check. Take a screenshot of this whole window.
echo ============================================================
echo.
echo Folder you are running from:
echo   %cd%
echo.
echo Latest update installed in this folder:
git log -1 --format="  %h  %ad  %s" --date=short 2>nul || echo   (git is not available in this window)
echo.
echo Status of the files (blank list = nothing changed by hand):
git status -sb 2>nul
echo.
echo Item length limit in the program (should say 72):
findstr /C:"MAX_LEN = " app\humor.py
echo.
echo Booth message when a humor line is wrong (should say Receipt text problem):
findstr /C:"Receipt text problem" app\booth.py
echo.
echo Who is using the booth port 8765 right now (blank = nobody):
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p) { '  ' + $p.ProcessName + '  PID ' + $_.OwningProcess + '  started ' + $p.StartTime } }"
echo.
echo Newest program file dates:
dir /o-d /b app\*.py 2>nul | findstr /N "." | findstr /B "1: 2: 3:"
echo.
pause
