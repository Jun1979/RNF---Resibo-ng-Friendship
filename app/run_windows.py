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


def browser_args(exe: str, url: str, profile: Path, fullscreen: bool) -> list[str]:
    common = [f"--user-data-dir={profile}", "--no-first-run", "--noerrdialogs", "--disable-infobars",
              "--disable-pinch", "--overscroll-history-navigation=0",
              "--autoplay-policy=no-user-gesture-required",
              "--use-fake-ui-for-media-stream"]           # Video Guestbook: camera + microphone on the local page, no pop-up
    if not fullscreen:
        return [exe, f"--app={url}", "--window-size=1024,640"] + common
    if "msedge" in exe.lower():
        return [exe, "--kiosk", url, "--edge-kiosk-type=fullscreen"] + common
    return [exe, "--kiosk", f"--app={url}"] + common            # leave with Alt+F4


def _open_window(url: str, profile: Path, fullscreen: bool = False):
    exe = _browser()
    if exe:
        try:
            subprocess.Popen(browser_args(exe, url, profile, fullscreen))
            return
        except OSError:
            pass
    webbrowser.open(url)


def apply_edition(data: Path, argv: list[str]) -> str | None:
    """Optional first argument: friendship, event or both. Sets which booth type this copy offers
    (the same choice is in Admin, so the argument is only a shortcut for building a unit for one buyer)."""
    from settings import locked_edition
    if locked_edition():                       # an installed single-type package: the lock decides, not the argument
        return None
    if len(argv) > 1 and argv[1] in ("friendship", "event", "both"):
        from settings import Settings
        Settings(data).update({"edition": argv[1]})
        return argv[1]
    return None


def main() -> int:
    data = kiosk.ROOT / "data"
    ed = apply_edition(data, sys.argv)
    if ed:
        print("Booth type set to:", ed)
    app = kiosk.App(data, key_backup_dir=kiosk.keyvault.default_dir())   # saved keys survive a reinstall or a new folder
    try:
        srv = kiosk.create_server(app, PORT)
    except OSError:
        print(f"Port {PORT} is busy. Is the booth already running? Close it and try again.")
        if sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to close...")
        return 1
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print("Resibo ng Friendship - Windows test copy")
    print("Booth :", url)
    print("Admin : tap the small 'Admin' button on the first screen (first time: you set a PIN)")
    print("Close this window to stop the booth.")
    fullscreen = bool(app.settings.get().get("win_fullscreen"))
    kiosk.start_watchdog(app, srv.server_address[1])
    if os.environ.get("RNF_RESTARTED") != "1":      # Windows Firewall: open the share port for phones (one Yes/No prompt when missing)
        app.firewall.on_start(app.settings.get())
    if os.environ.get("RNF_RESTARTED") != "1":      # after a watchdog restart the window is still open and reconnects by itself
        threading.Thread(target=lambda: (time.sleep(1.0), _open_window(url, data / "browser-profile", fullscreen)),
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
