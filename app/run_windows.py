"""Windows test launcher: starts the booth server and opens it in a 1024x600 app window.

For testing on a Windows PC before the Linux booth is built. Double-click run_windows.bat.
The real kiosk (Linux) does not use this file.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kiosk  # noqa: E402

PORT = 8765


def _browser() -> str | None:
    cands = [shutil.which("chrome"), shutil.which("msedge")]
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands += [os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                      os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")]
    return next((c for c in cands if c and os.path.exists(c)), None)


def _open_window(url: str, profile: Path):
    exe = _browser()
    if exe:
        try:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1024,640",
                              f"--user-data-dir={profile}", "--no-first-run",
                              "--autoplay-policy=no-user-gesture-required"])
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> int:
    data = kiosk.ROOT / "data"
    app = kiosk.App(data)
    try:
        srv = kiosk.create_server(app, PORT)
    except OSError:
        print(f"Port {PORT} is busy. Is the booth already running? Close it and try again.")
        input("Press Enter to close...")
        return 1
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print("Resibo ng Friendship - Windows test copy")
    print("Booth :", url)
    print("Admin : tap the small 'Admin' button on the first screen (first time: you set a PIN)")
    print("Close this window to stop the booth.")
    threading.Thread(target=lambda: (time.sleep(1.0), _open_window(url, data / "browser-profile")),
                     daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
