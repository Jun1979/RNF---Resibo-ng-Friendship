@echo off
setlocal
cd /d "%~dp0"
title Resibo ng Friendship - Windows test copy

rem ---- find Python -------------------------------------------------------
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
  echo Python was not found. Install Python 3 from python.org ^(tick "Add python.exe to PATH"^), then double-click this file again.
  pause
  exit /b 1
)

rem ---- first run: private environment + packages ------------------------------
if not exist ".venv-win\Scripts\python.exe" (
  echo First run: setting up. This needs internet once and takes a few minutes...
  %PY% -m venv .venv-win
  if errorlevel 1 ( echo Could not create the environment. & pause & exit /b 1 )
  ".venv-win\Scripts\python.exe" -m pip install --upgrade pip
  ".venv-win\Scripts\python.exe" -m pip install pillow numpy
  if errorlevel 1 (
    echo Could not install the required packages ^(pillow, numpy^). Take a photo of this window and send it to support.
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

".venv-win\Scripts\python.exe" app\run_windows.py
if errorlevel 1 pause
