"""Watchdog for the booth: notices when it is stuck and gets it going again.

Three layers (the first two live here, the third is supervisor.py / systemd):

  1. Monitor (a thread inside the booth program). Every few seconds it asks the booth's own web
     server "are you alive?" (/api/health). While the answer is yes it also pings systemd's watchdog.
     After several silent checks in a row it logs the reason and exits, so the supervisor starts a
     fresh copy. It also:
       * un-sticks a receipt that has said "printing" for too long (printer never answered),
       * restarts the touch screen's browser if the booth page stopped contacting the booth
         (Linux booth only, through one fixed helper; the owner's Admin page does not count as silent).
  2. systemd (Linux): rnf-kiosk.service uses Type=notify + WatchdogSec, so even a booth that is
     frozen so hard that this thread cannot run is killed and restarted.
  3. supervisor.py (Windows test copy, or any machine without systemd): starts the booth, restarts it
     when it exits or stops answering.

Nothing here reads or stores customer data. The log (data/watchdog.log) holds times and reasons only.
UNVERIFIED on the real mini PC and on real Windows: see docs/BENCH_TEST.md.
"""
from __future__ import annotations

import datetime as dt
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

EXIT_HUNG = 70          # the booth stopped answering; a supervisor starts it again
EXIT_ASKED = 75         # the owner pressed "Restart the booth software" in Admin
DISPLAY_CMD = ["sudo", "-n", "/usr/local/sbin/rnf-display-restart"]
LOG_NAME = "watchdog.log"
LOG_MAX = 100_000       # bytes; the older half is kept in watchdog.log.old


def supervised() -> bool:
    """True when something (systemd or supervisor.py) will start the booth again after it exits."""
    return os.environ.get("RNF_SUPERVISED") == "1"


def sd_notify(msg: str, path: str | None = None) -> bool:
    """Tell systemd something (READY=1, WATCHDOG=1). Does nothing outside systemd. Never raises."""
    path = path if path is not None else os.environ.get("NOTIFY_SOCKET", "")
    if not path or not hasattr(socket, "AF_UNIX"):
        return False
    if path.startswith("@"):
        path = "\0" + path[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.settimeout(1.0)
            s.sendto(msg.encode(), path)
        return True
    except OSError:
        return False


def backoff_delay(restarts_in_a_row: int, base: float = 1.0, cap: float = 30.0) -> float:
    """1, 2, 4, 8 ... seconds, never more than cap."""
    return min(cap, base * (2 ** max(0, restarts_in_a_row - 1)))


class Journal:
    """Plain text log of watchdog events: `2026-12-10 14:20:11<TAB>kind<TAB>text`. Several programs may append."""

    def __init__(self, data_dir, clock=dt.datetime.now):
        self.path = Path(data_dir) / LOG_NAME
        self.clock = clock
        self.lock = threading.Lock()

    def add(self, kind: str, text: str = "") -> None:
        line = f"{self.clock().strftime('%Y-%m-%d %H:%M:%S')}\t{kind}\t{' '.join(str(text).split())[:200]}\n"
        try:
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > LOG_MAX:
                    os.replace(self.path, self.path.with_name(LOG_NAME + ".old"))
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
        except OSError:
            pass                                            # a full or read-only disk must not stop the booth

    def recent(self, n: int = 12) -> list[dict]:
        try:
            with open(self.path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 30_000))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []
        out = []
        for ln in lines[-n:]:
            parts = ln.split("\t", 2)
            if len(parts) == 3:
                out.append({"at": parts[0], "kind": parts[1], "text": parts[2]})
        return list(reversed(out))                          # newest first

    def count_since(self, kinds: tuple, since: dt.datetime) -> int:
        n = 0
        for e in self.recent(400):
            if e["kind"] in kinds:
                try:
                    if dt.datetime.strptime(e["at"], "%Y-%m-%d %H:%M:%S") >= since:
                        n += 1
                except ValueError:
                    pass
        return n


def http_probe(port: int, timeout: float = 3.0) -> bool:
    """Ask the booth's own web server if it is alive. Uses /api/health, which the screen never calls."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/api/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:      # noqa: BLE001  (refused, timed out, 503 ...)
        return False


def run_display_restart() -> bool:
    """Restart the touch screen's browser through the one fixed root helper (Linux booth only)."""
    if sys.platform != "linux":
        return False
    try:
        return subprocess.run(DISPLAY_CMD, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class Monitor(threading.Thread):
    """Runs inside the booth program. `step()` is one check; the thread just repeats it."""

    def __init__(self, app, port: int, *, interval: float = 5.0, timeout: float = 3.0, max_fail: int = 5,
                 print_stuck: float = 180.0, screen_silent: float = 120.0, screen_cooldown: float = 300.0,
                 screen_max_per_hour: int = 3, probe=None, exit_fn=os._exit, display_restart=run_display_restart,
                 is_supervised=supervised, clock=time.monotonic, journal: Journal | None = None):
        super().__init__(daemon=True, name="rnf-watchdog")
        self.app, self.port = app, port
        self.interval, self.timeout, self.max_fail = interval, timeout, max_fail
        self.print_stuck, self.screen_silent = print_stuck, screen_silent
        self.screen_cooldown, self.screen_max_per_hour = screen_cooldown, screen_max_per_hour
        self.probe = probe or (lambda: http_probe(port, timeout))
        self.exit_fn, self.display_restart, self.is_supervised = exit_fn, display_restart, is_supervised
        self.clock = clock
        self.journal = journal or Journal(app.data_dir)
        self.stop_flag = threading.Event()
        self.fails = 0
        self.hung_logged = False
        self.screen_restarts: list[float] = []

    # -- one check ----------------------------------------------------------
    def step(self) -> None:
        if not self.app.settings.get().get("watchdog_enabled", True):
            sd_notify("WATCHDOG=1")                          # switched off in Admin: keep systemd happy, do nothing else
            return
        if self.probe():
            if self.fails >= self.max_fail:
                self.journal.add("recovered", "the booth answers again")
            self.fails = 0
            self.hung_logged = False
            sd_notify("WATCHDOG=1")
        else:
            self.fails += 1
            if self.fails >= self.max_fail and not self.hung_logged:
                self.hung_logged = True
                if self.is_supervised():
                    self.journal.add("hung", f"no answer for {self.fails} checks in a row; restarting the booth software")
                    self.exit_fn(EXIT_HUNG)
                    return
                self.journal.add("hung", "no answer, but nothing will start it again (not run by a supervisor)")
            return                                           # do not ping systemd while it is not answering
        self.check_printing()
        self.check_screen()

    def check_printing(self) -> None:
        if self.app.booth.unstick_printing(self.print_stuck):
            self.journal.add("print_unstuck", f"the printer did not answer for {int(self.print_stuck)} s; screen released")

    def check_screen(self) -> None:
        seen = getattr(self.app, "ui_seen", None)
        if not seen or seen[0] != "kiosk" or not self.is_supervised():
            return                                           # Admin page open, or no screen seen yet: nothing to judge
        now = self.clock()
        if now - seen[1] < self.screen_silent:
            return
        self.screen_restarts = [t for t in self.screen_restarts if now - t < 3600]
        if (self.screen_restarts and now - self.screen_restarts[-1] < self.screen_cooldown) \
                or len(self.screen_restarts) >= self.screen_max_per_hour:
            return
        self.screen_restarts.append(now)
        self.app.ui_seen = ("kiosk", now)                    # give the browser time to come back before judging again
        ok = self.display_restart()
        self.journal.add("screen_restart" if ok else "screen_restart_failed",
                         f"the booth page was silent for {int(self.screen_silent)} s")

    # -- thread ---------------------------------------------------------------
    def run(self) -> None:
        while not self.stop_flag.wait(self.interval):
            try:
                self.step()
            except Exception as e:      # noqa: BLE001  (the watchdog itself must never die)
                self.journal.add("watchdog_error", repr(e))

    def stop(self) -> None:
        self.stop_flag.set()

    def info(self) -> dict:
        return {"supervised": self.is_supervised(), "running": self.is_alive(), "fails": self.fails}
