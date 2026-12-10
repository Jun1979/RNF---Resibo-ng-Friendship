"""Watchdog: self-check, restart when stuck, release a stuck "printing" screen, supervisor, systemd notify."""
import datetime as dt
import os
import socket
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import booth as B  # noqa: E402
import camera  # noqa: E402
import humor as H  # noqa: E402
import kiosk as K  # noqa: E402
import supervisor as S  # noqa: E402
import watchdog as wd  # noqa: E402
from settings import Settings  # noqa: E402
from test_kiosk import close, make_ctx  # noqa: E402


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Blocker:
    """A printer that never answers until released."""
    kind = "sim"

    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()
        self.jobs = []

    def send(self, data):
        self.started.set()
        self.release.wait(20)
        self.jobs.append(data)


def notify_socket():
    d = tempfile.mkdtemp(prefix="rnfwd")
    path = os.path.join(d, "n.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(path)
    srv.settimeout(0.5)
    return srv, path


def drain(srv):
    out = []
    while True:
        try:
            out.append(srv.recv(100).decode())
        except OSError:
            return out


# ---------------------------------------------------------------- small helpers
@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets here")
def test_sd_notify_reaches_systemd_socket(monkeypatch):
    srv, path = notify_socket()
    assert wd.sd_notify("READY=1", path) is True
    assert srv.recv(100) == b"READY=1"
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    assert wd.sd_notify("WATCHDOG=1") is True
    assert srv.recv(100) == b"WATCHDOG=1"
    srv.close()


def test_sd_notify_is_silent_without_systemd(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert wd.sd_notify("READY=1") is False
    assert wd.sd_notify("READY=1", "/nonexistent/socket") is False          # never raises


def test_backoff_grows_and_stops_at_cap():
    assert [wd.backoff_delay(n) for n in (1, 2, 3, 4, 5, 6, 7, 20)] == [1, 2, 4, 8, 16, 30, 30, 30]
    assert wd.backoff_delay(0) == 1 and wd.backoff_delay(3, base=0.5) == 2.0


def test_journal_newest_first_cleans_text_and_rotates(tmp_path, monkeypatch):
    j = wd.Journal(tmp_path)
    j.add("start", "booth started")
    j.add("hung", "line one\nline two\twith tab")
    ev = j.recent()
    assert [e["kind"] for e in ev] == ["hung", "start"]
    assert ev[0]["text"] == "line one line two with tab"                  # one line per event, no tabs inside
    monkeypatch.setattr(wd, "LOG_MAX", 300)
    for i in range(30):
        j.add("crash", f"event {i}")
    assert (tmp_path / "watchdog.log.old").exists()
    assert (tmp_path / "watchdog.log").stat().st_size < 600                 # log stays small
    assert j.recent(1)[0]["text"] == "event 29"


def test_journal_survives_unwritable_folder(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    wd.Journal(blocker / "sub").add("start", "x")                           # folder cannot be made: no exception
    assert wd.Journal(blocker / "sub").recent() == []


def test_journal_counts_events_since_midnight(tmp_path):
    now = dt.datetime(2026, 12, 10, 15, 0, 0)
    j = wd.Journal(tmp_path, clock=lambda: now)
    j.add("start")
    j.add("hung")
    wd.Journal(tmp_path, clock=lambda: now - dt.timedelta(days=1)).add("hung")
    midnight = now.replace(hour=0)
    assert j.count_since(("hung",), midnight) == 1 and j.count_since(("start", "hung"), midnight) == 2


# ---------------------------------------------------------------- monitor (self-check)
@pytest.fixture()
def app(tmp_path):
    a = K.App(tmp_path, start_copy=False, pin_iterations=1000)
    yield a
    a.close()


def monitor(app, **kw):
    exits = []
    kw.setdefault("probe", lambda: True)
    kw.setdefault("is_supervised", lambda: True)
    kw.setdefault("exit_fn", exits.append)
    kw.setdefault("display_restart", lambda: True)
    m = wd.Monitor(app, 0, **kw)
    return m, exits


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets here")
def test_monitor_pings_systemd_only_while_the_booth_answers(app, monkeypatch):
    srv, path = notify_socket()
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    answer = {"ok": True}
    m, exits = monitor(app, probe=lambda: answer["ok"], max_fail=3)
    m.step()
    assert drain(srv) == ["WATCHDOG=1"]
    answer["ok"] = False
    m.step()
    m.step()
    assert drain(srv) == [] and exits == []                                 # 2 silent checks: no ping, not yet restarted
    m.step()
    assert exits == [wd.EXIT_HUNG]
    assert any(e["kind"] == "hung" for e in m.journal.recent())
    srv.close()


def test_monitor_restart_needs_three_misses_in_a_row_so_one_slow_answer_is_forgiven(app):
    answers = iter([False, False, True, False, False, True])
    m, exits = monitor(app, probe=lambda: next(answers), max_fail=3)
    for _ in range(6):
        m.step()
    assert exits == [] and m.fails == 0


def test_monitor_does_not_exit_without_a_supervisor(app):
    m, exits = monitor(app, probe=lambda: False, max_fail=2, is_supervised=lambda: False)
    for _ in range(6):
        m.step()
    assert exits == []                                                      # nothing would start the booth again
    hung = [e for e in m.journal.recent() if e["kind"] == "hung"]
    assert len(hung) == 1 and "not run by a supervisor" in hung[0]["text"]  # logged once, not every 5 seconds


def test_monitor_logs_recovery(app):
    answers = iter([False, False, True])
    m, exits = monitor(app, probe=lambda: next(answers), max_fail=2, is_supervised=lambda: False)
    for _ in range(3):
        m.step()
    assert [e["kind"] for e in m.journal.recent()][:2] == ["recovered", "hung"]


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets here")
def test_watchdog_off_in_admin_does_nothing_but_keeps_systemd_happy(app, monkeypatch):
    srv, path = notify_socket()
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    app.settings.update({"watchdog_enabled": False})
    m, exits = monitor(app, probe=lambda: False, max_fail=1)
    for _ in range(3):
        m.step()
    assert exits == [] and drain(srv) == ["WATCHDOG=1"] * 3
    srv.close()


def test_monitor_thread_survives_an_error_in_a_check(app):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("bad")
    m, _ = monitor(app, probe=boom, interval=0.02)
    m.start()
    time.sleep(0.3)
    m.stop()
    m.join(2)
    assert len(calls) >= 3 and any(e["kind"] == "watchdog_error" for e in m.journal.recent())


# ---------------------------------------------------------------- stuck printer
@pytest.fixture()
def pbooth(tmp_path):
    clk = Clock()
    b = B.Booth(tmp_path, Settings(tmp_path), H.CustomStore(tmp_path / "humor_custom.json"),
                clock=clk, sync_print=False, rng=__import__("random").Random(1))
    blocker = b.printer = Blocker()
    yield b, clk
    blocker.release.set()
    b.close()


def start_print(b):
    b.start()
    b.set_people(2)
    b.capture()
    b.print()
    assert b.printer.started.wait(5)
    assert b.state == "printing"


def test_stuck_printing_screen_is_released_and_late_job_is_ignored(pbooth):
    b, clk = pbooth
    start_print(b)
    clk.t += 100
    assert b.unstick_printing(180) is False and b.state == "printing"        # a slow printer gets its time
    clk.t += 100
    assert b.unstick_printing(180) is True
    st = b.public_state()
    assert st["state"] == "review" and "Printer problem" in st["error"] and b.photo is not None
    b.printer.release.set()                                                 # the old job finally finishes
    time.sleep(0.4)
    assert b.state == "review" and not b.last_print_ok and b.error           # ... and must not flip the screen to "done"
    assert b.unstick_printing(0) is False                                   # nothing left to release


def test_customer_can_print_again_after_release(pbooth):
    b, clk = pbooth
    start_print(b)
    clk.t += 500
    assert b.unstick_printing(180)
    b.printer = B.printer_mod.SimPrinter()                                   # owner fixed the printer
    b.sync_print = True
    b.print()
    assert b.state == "done" and b.last_print_ok and len(b.printer.jobs) == 1


def test_coin_credit_comes_back_when_printing_is_released(pbooth):
    b, clk = pbooth
    start_print(b)
    b.paid = 5
    before = b.coin.state()["credit"]
    clk.t += 500
    assert b.unstick_printing(180)
    assert b.paid == 0 and b.coin.state()["credit"] == before + 5


def test_late_print_job_cannot_touch_the_next_customer(pbooth):
    b, clk = pbooth
    start_print(b)
    b.end()                                                                  # screen reset while the printer was still busy
    b.start()
    assert b.state == "people"
    b.printer.release.set()
    time.sleep(0.4)
    assert b.state == "people" and b.printed is None and b.sim_png is None   # no "done" and no old photo in the new session


def test_monitor_releases_stuck_printing(app, pbooth):
    b, clk = pbooth
    app.booth.close()
    app.booth = b
    start_print(b)
    m, _ = monitor(app, print_stuck=180)
    clk.t += 400
    m.step()
    assert b.state == "review" and any(e["kind"] == "print_unstuck" for e in m.journal.recent())


# ---------------------------------------------------------------- touch screen silent
def test_screen_restart_only_when_the_booth_page_went_silent(app):
    now = {"t": 5000.0}
    calls = []
    m, _ = monitor(app, clock=lambda: now["t"], display_restart=lambda: calls.append(1) or True, screen_silent=120)
    m.check_screen()                                                         # no screen seen yet (still booting)
    app.ui_seen = ("kiosk", 5000.0)
    now["t"] = 5100
    m.check_screen()
    assert calls == []                                                       # 100 s: still fine
    now["t"] = 5200
    m.check_screen()
    assert calls == [1] and m.journal.recent(1)[0]["kind"] == "screen_restart"
    m.check_screen()
    assert calls == [1]                                                      # just restarted: given time to come back


def test_admin_page_open_is_not_a_frozen_screen(app):
    calls = []
    m, _ = monitor(app, clock=lambda: 9999.0, display_restart=lambda: calls.append(1) or True)
    app.ui_seen = ("admin", 0.0)                                             # owner left the admin page open for hours
    m.check_screen()
    assert calls == []


def test_screen_restart_limits_and_needs_supervisor(app):
    now = {"t": 0.0}
    calls = []
    m, _ = monitor(app, clock=lambda: now["t"], display_restart=lambda: calls.append(1) or True,
                   screen_silent=10, screen_cooldown=60, screen_max_per_hour=2)
    for _ in range(6):                                                       # screen never comes back
        now["t"] += 100
        app.ui_seen = ("kiosk", now["t"] - 50)
        m.check_screen()
    assert len(calls) == 2                                                   # not more than 2 per hour, never a restart loop
    m2, _ = monitor(app, clock=lambda: 9999.0, display_restart=lambda: calls.append(1) or True, is_supervised=lambda: False)
    app.ui_seen = ("kiosk", 0.0)
    m2.check_screen()
    assert len(calls) == 2


def test_failed_screen_restart_is_logged(app):
    m, _ = monitor(app, clock=lambda: 500.0, display_restart=lambda: False, screen_silent=10)
    app.ui_seen = ("kiosk", 0.0)
    m.check_screen()
    assert m.journal.recent(1)[0]["kind"] == "screen_restart_failed"


# ---------------------------------------------------------------- web server side
def test_health_route_does_not_count_as_screen_activity(tmp_path):
    c = make_ctx(tmp_path)
    try:
        code, body = c.j("GET", "/api/health")
        assert code == 200 and body["ok"] is True and body["up"] >= 0
        assert c.app.ui_seen is None                                         # the watchdog's own check must not look like a screen
        c.j("GET", "/api/kiosk/state")
        assert c.app.ui_seen[0] == "kiosk"
        c.call("GET", "/admin")
        assert c.app.ui_seen[0] == "admin"
        c.j("GET", "/api/kiosk/state")
        c.login()
        c.j("GET", "/api/admin/state")
        assert c.app.ui_seen[0] == "admin"
        assert c.call("GET", "/api/health", host="evil.example:80")[0] == 403    # same host rule as everything else
    finally:
        close(c)


def test_health_fails_when_the_booth_lock_is_stuck(app):
    held, release = threading.Event(), threading.Event()

    def hold():
        with app.booth.lock:
            held.set()
            release.wait(10)
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(2)
    assert app.health(timeout=0.2)["ok"] is False
    release.set()
    t.join(2)
    assert app.health(timeout=0.2)["ok"] is True


def test_http_probe_sees_a_stuck_booth_as_not_alive(tmp_path):
    c = make_ctx(tmp_path)
    held, release = threading.Event(), threading.Event()

    def hold():
        with c.app.booth.lock:
            held.set()
            release.wait(10)
    try:
        assert wd.http_probe(c.port, 2.0) is True
        t = threading.Thread(target=hold, daemon=True)
        t.start()
        assert held.wait(2)
        assert wd.http_probe(c.port, 4.0) is False                           # server answers 503 after its 2 s lock wait
        release.set()
        t.join(2)
        assert wd.http_probe(c.port, 2.0) is True
        assert wd.http_probe(1, 0.5) is False                                # nothing listening
    finally:
        release.set()
        close(c)


def test_admin_state_shows_watchdog_and_setting_validates(tmp_path):
    c = make_ctx(tmp_path)
    try:
        c.login()
        c.app.journal.add("start", "booth started")
        code, st = c.j("GET", "/api/admin/state")
        w = st["watchdog"]
        assert code == 200 and w["supervised"] is False and w["starts_today"] == 1 and w["events"][0]["kind"] == "start"
        assert st["settings"]["watchdog_enabled"] is True
        assert c.j("POST", "/api/admin/settings", {"watchdog_enabled": False})[1]["settings"]["watchdog_enabled"] is False
        assert c.j("POST", "/api/admin/settings", {"watchdog_enabled": "no"})[0] == 400
    finally:
        close(c)


def test_restart_button_rules(tmp_path, monkeypatch):
    c = make_ctx(tmp_path)
    exits = []
    c.app.exit_fn = exits.append
    try:
        c.login()
        monkeypatch.delenv("RNF_SUPERVISED", raising=False)
        code, body = c.j("POST", "/api/admin/restart", {})
        assert code == 400 and "cannot restart itself" in body["error"]
        monkeypatch.setenv("RNF_SUPERVISED", "1")
        c.app.booth.start()                                                  # a customer is mid-session
        code, body = c.j("POST", "/api/admin/restart", {})
        assert code == 400 and "customer" in body["error"] and exits == []
        c.app.booth.end()
        assert c.call("POST", "/api/admin/restart", {}, token=False)[0] == 401   # needs the admin login
        code, body = c.j("POST", "/api/admin/restart", {})
        assert code == 200 and "Restarting" in body["message"]
        for _ in range(40):
            if exits:
                break
            time.sleep(0.1)
        assert exits == [wd.EXIT_ASKED]
        assert any(e["kind"] == "restart_asked" for e in c.app.journal.recent())
    finally:
        close(c)


# ---------------------------------------------------------------- frozen camera
def test_frozen_webcam_is_reported_instead_of_serving_an_old_picture():
    np = pytest.importorskip("numpy")
    cam = camera.OpenCVCamera("dev:/none")
    cam.latest = np.zeros((20, 20, 3), dtype="uint8") + 90
    cam.stamp = time.monotonic()
    pytest.importorskip("cv2")
    assert cam.frame().size == (20, 20)
    cam.stamp = time.monotonic() - camera.STALE_SECONDS - 1
    with pytest.raises(camera.CameraError, match="stopped sending"):
        cam.frame()


def test_preview_reopens_a_frozen_camera():
    opened = []

    class Frozen:
        def __init__(self):
            opened.append(self)
            self.frozen = len(opened) == 1

        def frame(self):
            if self.frozen:
                raise camera.CameraError("camera stopped sending pictures")
            return camera.Image.new("RGB", (8, 8))

        def stop(self):
            pass
    p = camera.Preview("index:0", opener=lambda src: Frozen(), idle_close=999)
    with pytest.raises(camera.CameraError):
        p.frame()
    assert p.frame().size == (8, 8) and len(opened) == 2                     # second request opened a fresh camera


# ---------------------------------------------------------------- supervisor (real child processes)
def child_script(tmp_path, body):
    f = tmp_path / "child.py"
    f.write_text(textwrap.dedent(body))
    return [sys.executable, str(f)]


def supervise(tmp_path, body, **kw):
    kw.setdefault("interval", 0.1)
    kw.setdefault("backoff_base", 0.05)
    return S.Supervisor(child_script(tmp_path, body), tmp_path, **kw)


def kinds(tmp_path):
    return [e["kind"] for e in wd.Journal(tmp_path).recent(50)]


def test_supervisor_restarts_a_crashed_child_and_stops_when_it_is_closed_on_purpose(tmp_path):
    marker = tmp_path / "runs"
    sup = supervise(tmp_path, f"""
        import os, sys, pathlib
        m = pathlib.Path({str(marker)!r})
        n = int(m.read_text()) + 1 if m.exists() else 1
        m.write_text(str(n))
        (m.parent / f"env{{n}}").write_text(os.environ["RNF_SUPERVISED"] + os.environ["RNF_RESTARTED"])
        sys.exit(3 if n < 3 else 0)
    """)
    assert sup.run() == 0
    assert marker.read_text() == "3"
    assert (tmp_path / "env1").read_text() == "10" and (tmp_path / "env2").read_text() == "11"   # restarted flag only after a restart
    k = kinds(tmp_path)
    assert k.count("crash") == 2 and k[0] == "closed"           # newest first


def test_supervisor_restarts_at_once_when_the_owner_asked_for_it(tmp_path):
    marker = tmp_path / "runs"
    sup = supervise(tmp_path, f"""
        import sys, pathlib
        m = pathlib.Path({str(marker)!r})
        n = int(m.read_text()) + 1 if m.exists() else 1
        m.write_text(str(n))
        sys.exit(75 if n == 1 else 0)
    """, backoff_base=30)                                                     # a crash would wait 30 s; an asked restart must not
    t0 = time.monotonic()
    assert sup.run() == 0
    assert time.monotonic() - t0 < 10 and marker.read_text() == "2" and "restart_asked" in kinds(tmp_path)


def test_supervisor_kills_a_child_that_stops_answering(tmp_path):
    flag = tmp_path / "frozen"
    marker = tmp_path / "runs"
    sup = supervise(tmp_path, f"""
        import sys, time, pathlib
        m = pathlib.Path({str(marker)!r})
        n = int(m.read_text()) + 1 if m.exists() else 1
        m.write_text(str(n))
        if n >= 2:
            sys.exit(0)
        time.sleep(0.3)
        pathlib.Path({str(flag)!r}).write_text("x")      # from now on the booth "does not answer"
        time.sleep(120)
    """, health_port=1, grace=0, max_fail=3, probe=lambda: not flag.exists())
    t0 = time.monotonic()
    assert sup.run() == 0
    assert time.monotonic() - t0 < 30 and marker.read_text() == "2"
    assert "hung" in kinds(tmp_path)


def test_supervisor_waits_for_the_grace_period_before_judging(tmp_path):
    seen = []
    sup = supervise(tmp_path, """
        import time
        time.sleep(0.8)
    """, health_port=1, grace=60, max_fail=1, probe=lambda: seen.append(1) or False)
    assert sup.run() == 0
    assert seen == [] and "hung" not in kinds(tmp_path)                       # still starting up: never asked, never killed


def test_supervisor_stops_its_child_when_told_to_stop(tmp_path):
    sup = supervise(tmp_path, """
        import time
        time.sleep(120)
    """)
    result = []
    t = threading.Thread(target=lambda: result.append(sup.run()), daemon=True)
    t.start()
    time.sleep(0.6)
    child = sup.child
    assert child.poll() is None
    sup.stop()
    t.join(15)
    assert result == [0] and child.poll() is not None and "supervisor_stop" in kinds(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="posix signals")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT"])
def test_real_signal_stops_the_supervisor_and_its_child(tmp_path, sig):
    """A signal handler that touches a lock can hang the supervisor (found in a simulation): use a real process."""
    import signal
    import subprocess
    pidfile = tmp_path / "child.pid"
    child = tmp_path / "c.py"
    child.write_text(f"import os, time, pathlib\npathlib.Path({str(pidfile)!r}).write_text(str(os.getpid()))\ntime.sleep(120)\n")
    sup = subprocess.Popen([sys.executable, str(Path(S.__file__)), "--data", str(tmp_path), "--interval", "5", "--",
                            sys.executable, str(child)])
    try:
        for _ in range(100):
            if pidfile.exists():
                break
            time.sleep(0.1)
        time.sleep(0.3)                                                      # supervisor is now inside its wait
        t0 = time.monotonic()
        sup.send_signal(getattr(signal, sig))
        assert sup.wait(timeout=15) == 0 and time.monotonic() - t0 < 12
        with pytest.raises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)                              # the booth was stopped too
    finally:
        if sup.poll() is None:
            sup.kill()


def test_supervisor_waits_longer_when_the_booth_crashes_again_and_again(tmp_path):
    sup = supervise(tmp_path, """
        import sys
        sys.exit(1)
    """, loop_max=3, loop_delay=0.4, backoff_base=0.01)
    result = []
    t = threading.Thread(target=lambda: result.append(sup.run()), daemon=True)
    t.start()
    time.sleep(2.0)
    sup.stop()
    t.join(15)
    k = kinds(tmp_path)
    assert "crash_loop" in k and k.count("crash") >= 3
    assert k.count("crash") < 20                                              # it slowed down instead of spinning


def test_supervisor_survives_a_program_that_cannot_start(tmp_path):
    sup = S.Supervisor(["/no/such/program"], tmp_path, interval=0.1, backoff_base=0.05)
    result = []
    t = threading.Thread(target=lambda: result.append(sup.run()), daemon=True)
    t.start()
    time.sleep(0.5)
    sup.stop()
    t.join(5)
    assert result == [0] and "cannot_start" in kinds(tmp_path)


def test_supervisor_command_line_needs_a_command(capsys):
    assert S.main([]) == 2 and S.main(["--"]) == 2


# ---------------------------------------------------------------- files that ship
def test_windows_autostart_goes_through_the_supervisor(tmp_path):
    import winstartup
    text = winstartup._script_text(tmp_path)
    assert "supervisor.py" in text and "run_windows.py" in text and "--health-port 8765" in text
    assert text.index("supervisor.py") < text.index("run_windows.py")


def test_windows_bat_starts_the_supervisor_and_stops_an_old_one():
    bat = (Path(__file__).resolve().parent.parent / "run_windows.bat").read_text()
    assert "app\\supervisor.py --data data --health-port 8765 -- " in bat and "app\\run_windows.py" in bat
    assert bat.index("*supervisor.py*") < bat.index("app\\supervisor.py --data")      # old supervisor stopped first


def test_systemd_unit_uses_the_watchdog():
    unit = (Path(__file__).resolve().parent.parent / "deploy" / "systemd" / "rnf-kiosk.service").read_text()
    for line in ("Type=notify", "WatchdogSec=30", "Restart=always", "Environment=RNF_SUPERVISED=1", "StartLimitIntervalSec=0"):
        assert line in unit
    # the booth pings every 5 s, so 30 s leaves room for a slow check but still catches a freeze
    assert wd.Monitor.__init__.__kwdefaults__["interval"] * wd.Monitor.__init__.__kwdefaults__["max_fail"] < 30
