@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title RNF - build the three packages
set "PY="
python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY ( py -3 -c "import sys" >nul 2>nul && set "PY=py -3" )
if not defined PY (
  echo Walang Python na nakita. Install Python 3 from python.org ^(tick "Add python.exe to PATH"^).
  pause
  exit /b 1
)
echo Building: Friendship, Event and Both packages into the dist folder...
%PY% tools\make_package.py --edition all --out dist
if errorlevel 1 ( echo Build failed. Ipadala ang screenshot. & pause & exit /b 1 )

rem ---- optional: a real Setup .exe for each, when Inno Setup 6 is installed ----
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
  for %%E in (friendship event both) do (
    set "D=Friendship"
    if /i "%%E"=="event" set "D=Event"
    if /i "%%E"=="both" set "D=Both"
    call "%ISCC%" /Q /DEdition=%%E /DSrc="%cd%\dist\RNF-!D!" installer\rnf.iss
  )
) else (
  echo.
  echo Inno Setup 6 not found: only the zip packages were made ^(each has Install_RNF.bat^).
  echo Install Inno Setup 6 ^(jrsoftware.org^) and run this again to also get the Setup .exe files.
)
echo.
echo Done. Look in the dist folder.
pause
