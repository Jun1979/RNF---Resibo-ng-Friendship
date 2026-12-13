"""Windows test copy: let phones on the same Wi-Fi reach the share port through Windows Firewall.

Phones open http://<this PC>:<copy_port>/c/<token> (digital copy) or /v/<token> (Video Guestbook). When Windows
Firewall has no rule that allows it, the phone gets a blank page that never loads. A "block" rule also wins over
every allow rule, and Windows makes one for python.exe when its first "allow access?" question is closed, or
answered for the other network type (Private or Public). So the fix (app/win_firewall.ps1) does two things:
  * one inbound allow rule for TCP <copy_port> on every network type (group "RNF Booth"; replaced when the port changes)
  * turns off (does not delete) the inbound block rules for the Python this booth runs on

Reading the rules needs no admin rights; changing them does, so Windows shows one Yes/No (UAC) prompt.
The booth keeps running when the owner says No, and does not ask again by itself for the same port
(the button in the hidden maintenance screen always asks).

When it runs: Install_RNF.bat (once), the Windows launcher at start, a change of the share port or turning the
digital copy or Video Guestbook on, and the "Allow phones through Windows Firewall" button.
    python winfirewall.py --data DATA_DIR            (install: check, ask Windows, fix)
    python winfirewall.py --data DATA_DIR --remove   (removes the booth's rule)
UNVERIFIED on real Windows. The Linux booth does not use this file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "win_firewall.ps1"
STATE_FILE = "firewall.json"
REQUEST_FILE = "firewall-request.json"
RESULT_FILE = "firewall-result.json"
CANCELLED = 1223                   # ERROR_CANCELLED: the owner pressed No on the Windows prompt
NO_WINDOW = 0x08000000             # CREATE_NO_WINDOW: no console flash when the booth runs under pythonw
SHARE_KEYS = ("copy_port", "copy_enabled", "video_enabled")


def psq(s: str) -> str:
    """A PowerShell single-quoted string."""
    return "'" + str(s).replace("'", "''") + "'"


def process_image() -> str:
    """The program file this process really runs (a venv python.exe on Windows starts the base Python)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = wintypes.HANDLE
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if k.QueryFullProcessImageNameW(k.GetCurrentProcess(), 0, buf, ctypes.byref(size)):
                return buf.value
        except Exception:                                   # noqa: BLE001
            pass
    return sys.executable


def programs(images=None, exists=os.path.isfile) -> list[str]:
    """python.exe and pythonw.exe next to every Python this booth may run on (the venv and the base install),
    because the booth runs under python.exe from the batch file and under pythonw.exe when Windows starts it."""
    if images is None:
        images = [process_image(), getattr(sys, "_base_executable", "") or "", sys.executable or ""]
    out, seen = [], set()
    for img in images:
        if not img:
            continue
        folder = os.path.dirname(os.path.abspath(img))
        for name in ("python.exe", "pythonw.exe"):
            p = os.path.join(folder, name)
            if p.lower() not in seen and exists(p):
                seen.add(p.lower())
                out.append(p)
    return out


def _run(cmd: list[str], timeout: float) -> tuple[int, str]:
    kw = {"creationflags": NO_WINDOW} if sys.platform == "win32" else {}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", **kw)
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def check_cmd(request: Path) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
            "-Request", str(request), "-Check"]


def elevate_cmd(request: Path, remove: bool = False) -> list[str]:
    """Starts win_firewall.ps1 as administrator: Windows shows its Yes/No prompt. Exit code 1223 = the owner said No."""
    inner = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{SCRIPT}" -Request "{request}"' + (" -Remove" if remove else "")
    ps = ("try { $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
          f"-ArgumentList {psq(inner)}; if ($p.ExitCode -ne $null) {{ exit $p.ExitCode }}; exit 0 }} "
          "catch { $e = $_.Exception; while ($e) { if ($e.NativeErrorCode -eq 1223 -or $e.HResult -eq -2147023673) { exit 1223 }; "
          "$e = $e.InnerException }; exit 3 }")
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps]


def _last_json(text: str) -> dict | None:
    for line in reversed((text or "").splitlines()):
        line = line.strip().lstrip("﻿")
        if line.startswith("{"):
            try:
                v = json.loads(line)
            except ValueError:
                continue
            if isinstance(v, dict):
                return v
    return None


def _ports(v) -> list[int]:
    out = []
    for x in (v if isinstance(v, list) else [v]):
        try:
            out.append(int(str(x).strip()))
        except (TypeError, ValueError):
            pass                                            # "Any" or a range: not the booth's own rule
    return out


class Firewall:
    """Checks and fixes the share port rule, and remembers the last result in data/firewall.json."""

    def __init__(self, data_dir, *, platform=None, run=_run, progs_fn=programs, clock=time.time):
        self.dir = Path(data_dir)
        self.platform = platform or sys.platform
        self.run = run
        self.progs_fn = progs_fn
        self.clock = clock
        self.lock = threading.Lock()          # one prompt at a time
        self.busy = False
        self.state = self._load()

    # -- state -------------------------------------------------------------------------------
    def applies(self) -> bool:
        return self.platform == "win32"

    def _load(self) -> dict:
        try:
            v = json.loads((self.dir / STATE_FILE).read_text(encoding="utf-8"))
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **kw) -> None:
        self.state.update(kw)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / (STATE_FILE + ".tmp")
            tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            os.replace(tmp, self.dir / STATE_FILE)
        except OSError:
            pass

    def status(self, port: int) -> dict:
        """For the admin screen (no PowerShell here: the admin state is read often)."""
        st = self.state
        same = st.get("port") == port
        return {"applies": self.applies(), "port": port, "busy": self.busy,
                "open": st.get("open") if same else None,
                "blocked": int(st.get("blocked") or 0) if same else 0,
                "declined": bool(st.get("declined")) and same,
                "firewall_on": list(st.get("firewall_on") or []),
                "checked_at": st.get("checked_at", "") if same else "",
                "message": st.get("message", "")}

    def _request(self, port: int, progs: list[str]) -> Path:
        req = self.dir / REQUEST_FILE
        self.dir.mkdir(parents=True, exist_ok=True)
        req.write_text(json.dumps({"port": int(port), "programs": progs, "result": str(self.dir / RESULT_FILE)}), encoding="utf-8")
        return req

    def _stamp(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock()))

    # -- read (no admin rights) ------------------------------------------------------------
    def check(self, port: int) -> dict:
        """{'known': bool, 'open': bool, 'blocked': n, 'rule_ports': [...], 'error': str}"""
        if not self.applies():
            return {"known": False, "open": None, "blocked": 0, "rule_ports": [], "error": "not Windows"}
        progs = self.progs_fn()
        rc, text = self.run(check_cmd(self._request(port, progs)), 90)
        v = _last_json(text)
        if not v or not v.get("ok"):
            err = (v or {}).get("error") or ("PowerShell was not found" if rc == 127 else
                                             "reading the firewall took too long" if rc == 124 else
                                             "could not read the firewall rules")
            self._save(port=port, open=None, checked_at=self._stamp())
            return {"known": False, "open": None, "blocked": 0, "rule_ports": [], "error": str(err)[:200]}
        ports = _ports(v.get("rule_ports"))
        blocked = int(v.get("blocked") or 0)
        is_open = port in ports and blocked == 0
        self._save(port=port, open=is_open, blocked=blocked, firewall_on=[str(x) for x in (v.get("firewall_on") or [])][:3],
                   checked_at=self._stamp())
        return {"known": True, "open": is_open, "blocked": blocked, "rule_ports": ports, "error": ""}

    # -- change (one Windows Yes/No prompt) -------------------------------------------------
    def fix(self, port: int, remove: bool = False) -> dict:
        """{'ok': bool, 'declined': bool, 'unblocked': n, 'error': str}"""
        if not self.applies():
            return {"ok": False, "declined": False, "unblocked": 0, "error": "not Windows"}
        res = self.dir / RESULT_FILE
        try:
            res.unlink()
        except OSError:
            pass
        rc, _text = self.run(elevate_cmd(self._request(port, self.progs_fn()), remove), 300)
        v = None
        try:
            v = _last_json(res.read_text(encoding="utf-8-sig"))
        except OSError:
            pass
        if v is not None:
            return {"ok": bool(v.get("ok")), "declined": False, "unblocked": int(v.get("unblocked") or 0),
                    "error": "" if v.get("ok") else str(v.get("error") or "the firewall change failed")[:200]}
        if rc == CANCELLED:
            return {"ok": False, "declined": True, "unblocked": 0, "error": ""}
        return {"ok": False, "declined": False, "unblocked": 0,
                "error": "PowerShell was not found" if rc == 127 else
                         "Windows did not answer in time" if rc == 124 else "Windows did not make the change"}

    def ensure(self, port: int, *, auto: bool = True) -> str:
        """Check, and when the port is not open ask Windows once and fix it. Returns a short message.
        auto=True (start, settings change): no prompt when the owner already said No for this port, or when this
        port was fixed before and only the reading fails now."""
        if not self.applies():
            return "Windows Firewall is only on the Windows booth; nothing to do here"
        if not self.lock.acquire(blocking=False):
            return "Already asking Windows; answer the prompt on the screen"
        self.busy = True
        try:
            port = int(port)
            c = self.check(port)
            if c["open"]:
                msg = f"Phones can reach the share port (TCP {port})"
                self._save(declined=False, done_port=port, message=msg)
                return msg
            same = self.state.get("port") == port
            if auto and same and self.state.get("declined") and self.state.get("declined_port") == port:
                return "Windows Firewall may block phones: the owner said No before (use the button to ask again)"
            if auto and not c["known"] and self.state.get("done_port") == port:
                return "Could not read the firewall rules; they were set before, so Windows was not asked again"
            r = self.fix(port)
            if r["declined"]:
                msg = "Not changed: No was pressed on the Windows prompt. Phones may get a blank page."
                self._save(port=port, open=False if c["known"] else None, declined=True, declined_port=port, message=msg)
                return msg
            if not r["ok"]:
                msg = "Not changed: " + r["error"]
                self._save(port=port, message=msg)
                return msg
            c2 = self.check(port)
            extra = (f" and turned off {r['unblocked']} Windows block rule" + ("s" if r["unblocked"] != 1 else "") +
                     " for the booth's Python") if r["unblocked"] else ""
            if c2["known"] and not c2["open"]:
                msg = f"Rule added for TCP {port}{extra}, but the firewall still shows it blocked. Check Windows Security > Firewall."
            else:
                msg = f"Allowed: phones can reach the share port (TCP {port}){extra}"
            if not c2["known"]:
                self._save(port=port, open=True)            # the change itself reported success
            self._save(declined=False, declined_port=None, done_port=port, message=msg)
            return msg
        finally:
            self.busy = False
            self.lock.release()

    def ensure_async(self, port: int, *, auto: bool = True) -> None:
        if self.applies():
            threading.Thread(target=self.ensure, args=(port,), kwargs={"auto": auto}, daemon=True).start()

    def check_async(self, port: int) -> None:
        if self.applies():
            threading.Thread(target=self.check, args=(port,), daemon=True).start()

    def on_start(self, settings: dict) -> None:
        """Booth start on Windows: fix the share port when the digital copy or the Video Guestbook is on."""
        if not self.applies():
            return
        if share_on(settings):
            self.ensure_async(settings["copy_port"])
        else:
            self.check_async(settings["copy_port"])

    def on_settings(self, body: dict, settings: dict) -> None:
        """After Admin saved settings: a new share port (or the share turned on) is checked and fixed."""
        if self.applies() and any(k in body for k in SHARE_KEYS) and share_on(settings):
            self.ensure_async(settings["copy_port"])


def share_on(s: dict) -> bool:
    return bool(s.get("copy_enabled") or s.get("video_enabled"))


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Let phones reach the booth's share port through Windows Firewall")
    ap.add_argument("--data", type=Path, default=Path(__file__).resolve().parent.parent / "data")
    ap.add_argument("--port", type=int, default=0, help="default: the share port saved in Admin (8080 when not set)")
    ap.add_argument("--remove", action="store_true", help="remove the booth's firewall rule")
    a = ap.parse_args(argv)
    fw = Firewall(a.data)
    if not fw.applies():
        print("Windows Firewall is only on Windows; nothing to do.")
        return 0
    port = a.port
    if not port:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from settings import Settings
        port = Settings(a.data).get()["copy_port"]
    if a.remove:
        r = fw.fix(port, remove=True)
        print("Removed the booth's firewall rule." if r["ok"] else "Not removed: " + (r["error"] or "No was pressed"))
        return 0
    print(fw.ensure(port, auto=False))
    return 0                                     # never stops the install: the booth works without it, only phones cannot connect


if __name__ == "__main__":
    raise SystemExit(main())
