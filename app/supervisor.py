"""Keeps a program running: starts it, restarts it when it exits or stops answering.

Used by the Windows test copy (run_windows.bat and the auto-start script). The Linux booth uses
systemd for this job (deploy/systemd/rnf-kiosk.service), so this file is not needed there.

    python supervisor.py --data DATA_DIR --health-port 8765 -- python run_windows.py

  * child exits with code 0          -> the owner closed it on purpose: the supervisor stops too
  * child exits with code 75         -> the owner asked for a restart in Admin: start again at once
  * child exits any other way        -> start again after 1, 2, 4 ... 30 s (a crash loop waits 60 s)
  * child stops answering /api/health -> kill it and start again
  * Ctrl+C / terminate               -> stop the child, then stop

The child gets RNF_SUPERVISED=1 (so it knows a restart is possible) and, after the first restart,
RNF_RESTARTED=1 (so the Windows launcher does not open a second browser window).
UNVERIFIED on real Windows.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import watchdog as wd  # noqa: E402


class Supervisor:
    def __init__(self, cmd, data_dir, *, health_port=None, grace=90.0, interval=5.0, max_fail=5,
                 healthy_after=60.0, loop_window=300.0, loop_max=6, loop_delay=60.0, backoff_base=1.0,
                 journal=None, probe=None, popen=subprocess.Popen, env=None):
        self.cmd = list(cmd)
        self.health_port = health_port
        self.grace, self.interval, self.max_fail = grace, interval, max_fail
        self.healthy_after = healthy_after            # a run longer than this counts as "it worked"
        self.loop_window, self.loop_max, self.loop_delay = loop_window, loop_max, loop_delay
        self.backoff_base = backoff_base
        self.journal = journal or wd.Journal(data_dir)
        self.probe = probe or (lambda: wd.http_probe(health_port, 3.0))
        self.popen = popen
        self.base_env = dict(os.environ if env is None else env)
        self.stopping = False                  # a plain flag: a signal handler must not touch locks (Event.set can deadlock there)
        self.restarts = 0
        self.child = None

    # -- helpers ------------------------------------------------------------------
    def stop(self, *_):
        self.stopping = True

    def _wait(self, seconds: float) -> None:
        """Sleep, but wake up within 0.2 s when told to stop."""
        end = time.monotonic() + seconds
        while not self.stopping:
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.2, left))

    def _start(self):
        env = dict(self.base_env)
        env["RNF_SUPERVISED"] = "1"
        env["RNF_RESTARTED"] = "1" if self.restarts else "0"
        flags = 0x08000000 if (sys.platform == "win32" and sys.stdout is None) else 0     # no console flash under pythonw
        kw = {"creationflags": flags} if flags else {}
        self.child = self.popen(self.cmd, env=env, **kw)
        return self.child

    def _kill(self, child) -> None:
        try:
            child.terminate()
            try:
                child.wait(8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(5)
        except (OSError, subprocess.SubprocessError):
            pass

    def _watch(self, child, t0: float):
        """Wait until the child exits, stops answering, or we are told to stop."""
        fails = 0
        while True:
            if self.stopping:
                self._kill(child)
                return "stop", None
            code = child.poll()
            if code is not None:
                return "exit", code
            self._wait(self.interval)
            if self.health_port and time.monotonic() - t0 > self.grace and child.poll() is None:
                if self.probe():
                    fails = 0
                else:
                    fails += 1
                    if fails >= self.max_fail:
                        self._kill(child)
                        return "hung", None

    # -- main loop ----------------------------------------------------------------
    def run(self) -> int:
        self.journal.add("supervisor_start", " ".join(Path(c).name if i == 0 else c for i, c in enumerate(self.cmd))[:120])
        in_row = 0
        starts: list[float] = []
        while not self.stopping:
            t0 = time.monotonic()
            try:
                child = self._start()
            except OSError as e:
                self.journal.add("cannot_start", str(e))
                in_row += 1
                self._wait(wd.backoff_delay(in_row, self.backoff_base))
                continue
            how, code = self._watch(child, t0)
            ran = time.monotonic() - t0
            if how == "stop":
                self.journal.add("supervisor_stop", "stopped by the owner")
                return 0
            if how == "exit" and code == 0:
                self.journal.add("closed", "the booth was closed on purpose; supervisor stops")
                return 0
            self.restarts += 1
            if how == "exit" and code == wd.EXIT_ASKED:
                self.journal.add("restart_asked", "restarting because the owner asked for it")
                in_row = 0
                continue
            if ran >= self.healthy_after:
                in_row = 0
            in_row += 1
            starts = [t for t in starts if t0 - t < self.loop_window] + [t0]
            delay = wd.backoff_delay(in_row, self.backoff_base)
            if how == "hung":
                self.journal.add("hung", "the booth stopped answering; killed it and restarting")
            else:
                self.journal.add("crash" if code != wd.EXIT_HUNG else "hung",
                                 f"the booth exited with code {code} after {int(ran)} s; restarting in {int(delay)} s")
            if len(starts) >= self.loop_max:
                delay = self.loop_delay
                self.journal.add("crash_loop", f"{len(starts)} restarts within {int(self.loop_window)} s; waiting {int(delay)} s")
            self._wait(delay)
        return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("usage: supervisor.py [--data DIR] [--health-port N] -- command ...", file=sys.stderr)
        return 2
    i = argv.index("--")
    ap = argparse.ArgumentParser(description="RNF supervisor")
    ap.add_argument("--data", type=Path, default=Path(__file__).resolve().parent.parent / "data")
    ap.add_argument("--health-port", type=int, default=None)
    ap.add_argument("--grace", type=float, default=90.0)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--max-fail", type=int, default=5)
    a = ap.parse_args(argv[:i])
    cmd = argv[i + 1:]
    if not cmd:
        print("no command given after --", file=sys.stderr)
        return 2
    sup = Supervisor(cmd, a.data, health_port=a.health_port, grace=a.grace, interval=a.interval, max_fail=a.max_fail)
    for sig in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            try:
                signal.signal(getattr(signal, sig), sup.stop)
            except (ValueError, OSError):
                pass
    return sup.run()


if __name__ == "__main__":
    raise SystemExit(main())
