"""Build the three sellable Windows packages, one per booth type, so they never get mixed up:

    python tools/make_package.py --edition all            (friendship | event | both | all)

Each package is a folder (and a .zip) in dist/ holding only what that unit needs, a file edition.lock that
fixes the booth type (the owner cannot switch it from the screen), Install_RNF.bat (prepares Python, allows the
share port in Windows Firewall with one Yes/No prompt, and puts a Desktop shortcut), run_windows.bat, README.txt
and the third-party notices. The Friendship package does not
contain the background-changer model. Never contains data/, photos, PINs, tests or review drafts.
Optional: installer/rnf.iss turns a package folder into a Setup .exe with Inno Setup (build_windows.bat does it
when Inno Setup 6 is installed).
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TITLES = {"friendship": "Friendship Receipt Booth", "event": "Event Photo Booth", "both": "Photo Booth (Friendship and Event)"}
NAMES = {"friendship": "Friendship", "event": "Event", "both": "Both"}

INSTALL_BAT = r"""@echo off
setlocal
cd /d "%~dp0"
set "ED=friendship"
if exist edition.lock set /p ED=<edition.lock
if /i "%ED%"=="friendship" set "NAME=RNF Friendship Receipt Booth"
if /i "%ED%"=="event" set "NAME=RNF Event Photo Booth"
if /i "%ED%"=="both" set "NAME=RNF Photo Booth"
title Install %NAME%
echo ============================================================
echo  Installing: %NAME%
echo  Folder: %cd%
echo  (Keep this folder where it is. Do not run it from Downloads or Temp.)
echo ============================================================
echo.
call run_windows.bat setup
if errorlevel 1 (
  echo.
  echo Install did not finish. Ipadala ang screenshot ng window na ito.
  pause
  exit /b 1
)
rem ---- Windows Firewall: phones on the same Wi-Fi must reach the digital copy (one Windows Yes/No prompt) ----
echo.
echo Windows Firewall: letting phones on the same Wi-Fi open the digital copy...
echo Windows will ask "Do you want to allow this app to make changes to your device?" Press Yes.
".venv-win\Scripts\python.exe" app\winfirewall.py --data data
if /i "%~1"=="noshortcut" goto :done
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\%NAME%.lnk'); $s.TargetPath='%~dp0run_windows.bat'; $s.WorkingDirectory='%~dp0'; $s.Description='%NAME%'; $s.Save()"
:done
echo.
echo Done. Open "%NAME%" on the Desktop (or double-click run_windows.bat).
echo First time: tap the small Admin button and set your PIN.
if /i not "%~1"=="noshortcut" pause
exit /b 0
"""

README = """{title}
{line}

Install (one time, needs internet):
 1. Extract this zip to a folder that stays, for example C:\\{folder}  (not Downloads, not Temp).
 2. Double-click Install_RNF.bat. It sets up Python packages and puts "{name}" on the Desktop.
    Python 3 must be installed first (python.org, tick "Add python.exe to PATH").
    Windows asks once "Do you want to allow this app to make changes to your device?": press Yes, so phones
    on the same Wi-Fi can open the digital copy (this opens the share port in Windows Firewall).
 3. Open the Desktop icon. First time: tap the small Admin button and set your own PIN.

This copy is fixed as: {title}.
{extra}
Printer, camera, digital copy and the rest: Admin screen (the small Admin button on the first screen).
Third-party notices: THIRD_PARTY.md. Version: {version}
"""

EXTRAS = {
    "friendship": "Customers take one photo and get a joke receipt with it.",
    "event": "Customers pick a layout and take several photos for a strip. They can dress up with stickers and change the background.",
    "both": "The first screen lets the customer choose Friendship Receipt or Photo Strip.",
}


def version() -> str:
    try:
        h = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:                                         # noqa: BLE001
        h = ""
    return dt.date.today().isoformat() + (f" ({h})" if h else "")


def wanted(rel: Path, edition: str) -> bool:
    parts = rel.parts
    if "__pycache__" in parts or rel.suffix in (".pyc", ".tmp"):
        return False
    if parts[0] == "app":
        if rel.name.startswith("test_") or rel.name == ".gitkeep":
            return False
        if parts[1:2] == ("models",) and edition == "friendship" and rel.name.startswith("selfie_seg"):
            return False                                      # the background changer is an Event feature (the face
                                                              # finder for Masterpiece Me is in every edition)
    if parts[0] == "content" and "review" in parts:
        return False
    if parts[0] == "content" and rel.name == "README.md":
        return False
    return True


def build(edition: str, out: Path, ver: str | None = None) -> Path:
    if edition not in TITLES:
        raise ValueError("edition: friendship, event or both")
    ver = ver or version()
    folder = f"RNF-{NAMES[edition]}"
    dest = out / folder
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    for top in ("app", "ui", "content"):
        for f in sorted((ROOT / top).rglob("*")):
            if f.is_file() and wanted(f.relative_to(ROOT), edition):
                t = dest / f.relative_to(ROOT)
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, t)
    for name in ("run_windows.bat", "LICENSE", "THIRD_PARTY.md"):
        shutil.copy2(ROOT / name, dest / name)
    (dest / "edition.lock").write_text(edition + "\n", encoding="utf-8")
    (dest / "Install_RNF.bat").write_text(INSTALL_BAT.replace("\n", "\r\n"), encoding="utf-8", newline="")
    (dest / "VERSION.txt").write_text(ver + "\n", encoding="utf-8")
    title = TITLES[edition]
    (dest / "README.txt").write_text(README.format(title=title, line="=" * len(title), folder=folder, name="RNF " + title,
                                                   extra=EXTRAS[edition], version=ver).replace("\n", "\r\n"), encoding="utf-8", newline="")
    zpath = out / f"{folder}-{ver.split()[0]}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dest.rglob("*")):
            if f.is_file():
                z.write(f, Path(folder) / f.relative_to(dest))
    return zpath


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--edition", default="all", choices=["friendship", "event", "both", "all"])
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    for ed in (["friendship", "event", "both"] if a.edition == "all" else [a.edition]):
        z = build(ed, a.out)
        print(f"{ed:10s} -> {z}  ({z.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
