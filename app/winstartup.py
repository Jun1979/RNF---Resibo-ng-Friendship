"""Windows test copy: start the booth when Windows starts (Startup-folder script).

Only the Windows test copy uses this. The Linux booth starts through systemd (deploy/).
UNVERIFIED on real Windows.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

NAME = "RNF Booth.vbs"


def startup_dir() -> Path:
    base = os.environ.get("APPDATA")
    if not base:
        raise ValueError("cannot find the Windows Startup folder")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _script_text(root: Path) -> str:
    py = root / ".venv-win" / "Scripts" / "pythonw.exe"
    sup = root / "app" / "supervisor.py"
    run = root / "app" / "run_windows.py"
    q = lambda p: '"""' + str(p) + '"""'          # a VBScript string holding a quoted path
    # supervisor.py starts run_windows.py and starts it again if it dies or stops answering
    return ('Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.CurrentDirectory = "{root}"\r\n'
            f'sh.Run {q(py)} & " " & {q(sup)} & " --data " & {q(root / "data")} & " --health-port 8765 -- " & {q(py)} & " " & {q(run)}, 0, False\r\n')


def apply(enabled: bool, root: Path | None = None) -> str:
    """Create or remove the Startup script. Returns a short message."""
    root = root or Path(__file__).resolve().parent.parent
    f = startup_dir() / NAME
    if enabled:
        py = root / ".venv-win" / "Scripts" / "pythonw.exe"
        if sys.platform == "win32" and not py.exists():
            raise ValueError("run_windows.bat must finish its first setup before auto-start can be turned on")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(_script_text(root).encode("mbcs" if sys.platform == "win32" else "utf-8", "replace"))
        return "The booth will start when Windows starts"
    try:
        f.unlink()
    except FileNotFoundError:
        pass
    return "Auto-start is off"
