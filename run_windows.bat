@echo off
setlocal
cd /d "%~dp0"
title Resibo ng Friendship - Windows test copy

rem ---- find a Python that really runs (the "py" launcher can point to a deleted install) ----
set "PY="
python -c "import sys,venv" >nul 2>nul && set "PY=python"
if not defined PY ( py -3 -c "import sys,venv" >nul 2>nul && set "PY=py -3" )
if not defined PY (
  echo Walang gumaganang Python na nakita. Install Python 3 from python.org ^(tick "Add python.exe to PATH"^), tapos double-click ulit.
  echo ^(Kung nag-install ka na, baka sira ang "py" launcher: sa cmd, i-type  where python  para makita kung alin ang gumagana.^)
  pause
  exit /b 1
)
echo Using: %PY%
%PY% --version

rem ---- a half-made environment from a failed first run is removed ----
if exist ".venv-win" if not exist ".venv-win\Scripts\python.exe" rmdir /s /q ".venv-win"

rem ---- first run: private environment + packages ------------------------------
if not exist ".venv-win\Scripts\python.exe" (
  echo First run: setting up. This needs internet once and takes a few minutes...
  %PY% -m venv .venv-win
  if errorlevel 1 ( echo Could not create the environment. Ipadala ang screenshot ng window na ito. & pause & exit /b 1 )
  ".venv-win\Scripts\python.exe" -m pip install --upgrade pip
  ".venv-win\Scripts\python.exe" -m pip install pillow numpy
  if errorlevel 1 (
    echo Could not install the required packages ^(pillow, numpy^). Ipadala ang screenshot ng window na ito.
    rmdir /s /q ".venv-win"
    pause
    exit /b 1
  )
  ".venv-win\Scripts\python.exe" -m pip install opencv-python-headless
  if errorlevel 1 (
    echo.
    echo NOTE: the webcam package could not be installed. The booth still runs with the
    echo       built-in test-pattern camera, so you can test everything except the real webcam.
    echo.
  )
)

rem  run_windows.bat setup  (used by Install_RNF.bat): only prepare the environment, do not start the booth
if /i "%~1"=="setup" (
  echo Setup finished.
  exit /b 0
)

rem ---- stop an old supervisor and old booth that are still running (they would keep the old program in memory) ----
powershell -NoProfile -Command "Get-Process -Name rnf-supervisor -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue" 2>nul
powershell -NoProfile -Command "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*supervisor.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>nul
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -like 'python*') { Write-Host ('Stopping the old booth (PID ' + $_.OwningProcess + ')...'); Stop-Process -Id $_.OwningProcess -Force } }" 2>nul
rem  Optional: run_windows.bat event   (or friendship / both) sets the booth type before starting
rem  The supervisor starts the booth and starts it again if it crashes or stops answering (log: data\watchdog.log)
rem  If bin\rnf-supervisor.exe exists (see build_supervisor_windows.bat) the small Rust supervisor is used, otherwise the Python one.
if exist "bin\rnf-supervisor.exe" (
  "bin\rnf-supervisor.exe" --data data --health-port 8765 -- ".venv-win\Scripts\python.exe" app\run_windows.py %1
) else (
  ".venv-win\Scripts\python.exe" app\supervisor.py --data data --health-port 8765 -- ".venv-win\Scripts\python.exe" app\run_windows.py %1
)
echo.
echo Booth closed. Kung may error sa itaas, i-screenshot.
pause
