"""Windows Firewall helper (Windows test copy): rule check, one elevation prompt, decline memory. Run with fakes here."""
import json
from pathlib import Path

import winfirewall as W


class FakeWindows:
    """Stands in for powershell.exe: keeps the allowed ports and the block rules like Windows Firewall would."""

    def __init__(self, tmp, ports=(), blocked=0, answer="yes", read_fails=False, fix_fails=""):
        self.tmp = Path(tmp)
        self.ports, self.blocked = list(ports), blocked
        self.answer, self.read_fails, self.fix_fails = answer, read_fails, fix_fails
        self.checks = self.prompts = 0
        self.last_request = None

    def __call__(self, cmd, timeout):
        assert cmd[0] == "powershell.exe" and "-NoProfile" in cmd
        if "-Check" in cmd:
            self.checks += 1
            req = json.loads(Path(cmd[cmd.index("-Request") + 1]).read_text(encoding="utf-8"))
            self.last_request = req
            if self.read_fails:
                return 1, "Get-NetFirewallRule : Access is denied.\n"
            return 0, json.dumps({"ok": True, "port": req["port"], "rule_ports": [str(p) for p in self.ports],
                                  "blocked": self.blocked, "unblocked": 0, "firewall_on": ["Domain", "Private", "Public"], "error": ""}) + "\n"
        # elevation: -Command with Start-Process -Verb RunAs
        assert cmd[-2] == "-Command" and "-Verb RunAs" in cmd[-1]
        self.prompts += 1
        if self.answer == "no":
            return W.CANCELLED, ""
        req_path = cmd[-1].split('-Request "')[1].split('"')[0]
        req = json.loads(Path(req_path).read_text(encoding="utf-8"))
        self.last_request = req
        if self.fix_fails:
            res = {"ok": False, "error": self.fix_fails}
        else:
            remove = " -Remove" in cmd[-1]
            self.ports = [] if remove else [req["port"]]
            res = {"ok": True, "port": req["port"], "unblocked": 0 if remove else self.blocked, "error": ""}
            if not remove:
                self.blocked = 0
        Path(req["result"]).write_text("\ufeff" + json.dumps(res), encoding="utf-8")    # PowerShell 5 writes a BOM
        return 0, ""


def fw(tmp_path, fake, **kw):
    return W.Firewall(tmp_path, platform="win32", run=fake, progs_fn=lambda: [r"C:\Py\python.exe", r"C:\Py\pythonw.exe"], **kw)


def test_already_open_needs_no_prompt(tmp_path):
    f = FakeWindows(tmp_path, ports=[8080])
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert f.prompts == 0 and "can reach" in msg
    st = w.status(8080)
    assert st["applies"] and st["open"] is True and st["blocked"] == 0 and not st["busy"]


def test_missing_rule_asks_once_and_fixes(tmp_path):
    f = FakeWindows(tmp_path)
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert f.prompts == 1 and msg.startswith("Allowed")
    assert w.status(8080)["open"] is True
    assert f.last_request["port"] == 8080 and f.last_request["programs"] == [r"C:\Py\python.exe", r"C:\Py\pythonw.exe"]
    assert w.ensure(8080) and f.prompts == 1                      # second start: already open, no prompt


def test_block_rule_counts_as_closed_and_gets_turned_off(tmp_path):
    f = FakeWindows(tmp_path, ports=[8080], blocked=2)            # allow rule there, but Windows' block rules win
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert f.prompts == 1 and "turned off 2 Windows block rules" in msg
    assert w.status(8080)["open"] is True and w.status(8080)["blocked"] == 0


def test_decline_keeps_booth_going_and_is_not_asked_again_automatically(tmp_path):
    f = FakeWindows(tmp_path, answer="no")
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert f.prompts == 1 and "No was pressed" in msg
    st = w.status(8080)
    assert st["open"] is False and st["declined"]
    w2 = fw(tmp_path, f)                                           # next start (state from the file)
    assert "said No before" in w2.ensure(8080) and f.prompts == 1
    f.answer = "yes"
    assert w2.ensure(8080, auto=False).startswith("Allowed") and f.prompts == 2   # the button always asks
    assert not w2.status(8080)["declined"]


def test_new_port_is_asked_even_after_a_decline_and_replaces_the_rule(tmp_path):
    f = FakeWindows(tmp_path, answer="no")
    w = fw(tmp_path, f)
    w.ensure(8080)
    f.answer = "yes"
    assert w.ensure(9090).startswith("Allowed") and f.prompts == 2
    assert f.ports == [9090]                                       # the old port's rule is gone
    assert w.status(9090)["open"] is True and w.status(8080)["open"] is None


def test_unreadable_rules_after_a_fix_do_not_prompt_every_start(tmp_path):
    f = FakeWindows(tmp_path)
    w = fw(tmp_path, f)
    w.ensure(8080)
    f.read_fails = True
    msg = w.ensure(8080)
    assert f.prompts == 1 and "were set before" in msg
    assert w.status(8080)["open"] is None


def test_unreadable_rules_first_time_still_asks(tmp_path):
    f = FakeWindows(tmp_path, read_fails=True)
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert f.prompts == 1 and msg.startswith("Allowed")
    assert w.status(8080)["open"] is True                          # the change reported success


def test_fix_error_is_reported_not_raised(tmp_path):
    f = FakeWindows(tmp_path, fix_fails="Access is denied.")
    w = fw(tmp_path, f)
    msg = w.ensure(8080)
    assert msg == "Not changed: Access is denied." and w.status(8080)["open"] is False


def test_missing_powershell(tmp_path):
    w = fw(tmp_path, lambda cmd, timeout: (127, ""))
    assert "PowerShell was not found" in w.ensure(8080)


def test_not_windows_does_nothing(tmp_path):
    calls = []
    w = W.Firewall(tmp_path, platform="linux", run=lambda *a: calls.append(a) or (0, ""))
    assert not w.applies() and "only on the Windows booth" in w.ensure(8080)
    w.on_start({"copy_enabled": True, "video_enabled": False, "copy_port": 8080})
    w.on_settings({"copy_port": 8081}, {"copy_enabled": True, "video_enabled": False, "copy_port": 8081})
    assert calls == [] and w.status(8080)["applies"] is False


def test_start_and_settings_hooks(tmp_path, monkeypatch):
    w = fw(tmp_path, FakeWindows(tmp_path))
    seen = []
    monkeypatch.setattr(w, "ensure_async", lambda port, auto=True: seen.append(("fix", port)))
    monkeypatch.setattr(w, "check_async", lambda port: seen.append(("check", port)))
    w.on_start({"copy_enabled": False, "video_enabled": False, "copy_port": 8080})
    w.on_start({"copy_enabled": False, "video_enabled": True, "copy_port": 8080})
    w.on_settings({"business_name": "x"}, {"copy_enabled": True, "video_enabled": False, "copy_port": 8080})
    w.on_settings({"copy_port": 8090}, {"copy_enabled": False, "video_enabled": False, "copy_port": 8090})
    w.on_settings({"copy_port": 8090}, {"copy_enabled": True, "video_enabled": False, "copy_port": 8090})
    assert seen == [("check", 8080), ("fix", 8080), ("fix", 8090)]


def test_only_one_prompt_at_a_time(tmp_path):
    f = FakeWindows(tmp_path)
    w = fw(tmp_path, f)
    w.lock.acquire()
    try:
        assert "Already asking" in w.ensure(8080) and f.prompts == 0
    finally:
        w.lock.release()


def test_elevation_command_quotes_paths(tmp_path):
    req = Path(r"C:\Users\O'Neil\RNF booth\data\firewall-request.json")
    cmd = W.elevate_cmd(req)
    ps = cmd[-1]
    assert cmd[:5] == ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"]
    assert "-Verb RunAs" in ps and "exit 1223" in ps
    assert "O''Neil" in ps and "O'Neil" not in ps.replace("O''Neil", "")   # a single quote is doubled inside '...'
    assert '-Request "' + str(req).replace("'", "''") + '"' in ps
    assert " -Remove" in W.elevate_cmd(req, remove=True)[-1]
    c = W.check_cmd(req)
    assert c[-1] == "-Check" and c[c.index("-Request") + 1] == str(req) and str(W.SCRIPT) in c


def test_programs_lists_both_pythons_next_to_each_interpreter():
    have = {r"/py/base/python.exe", r"/py/base/pythonw.exe", r"/venv/Scripts/python.exe"}
    got = W.programs(["/py/base/python.exe", "/venv/Scripts/python.exe", "/py/base/python.exe", ""], exists=lambda p: p in have)
    assert got == ["/py/base/python.exe", "/py/base/pythonw.exe", "/venv/Scripts/python.exe"]


def test_last_json_and_ports():
    assert W._last_json("noise\n\ufeff{\"ok\": true}\n") == {"ok": True}
    assert W._last_json("{broken\n") is None
    assert W._ports(["8080", "Any", "9000-9010"]) == [8080] and W._ports("8080") == [8080]


def test_script_shipped_and_validates_its_inputs():
    s = W.SCRIPT.read_text(encoding="utf-8")
    assert "New-NetFirewallRule" in s and "-Profile Any" in s and "-Direction Inbound" in s and "-Protocol TCP" in s
    assert "Disable-NetFirewallRule" in s and "Remove-NetFirewallRule" in s
    assert "python.exe" in s and "pythonw.exe" in s and "1024" in s and "65535" in s
    assert "Delete" not in s.replace("Remove-NetFirewallRule", "")       # block rules are turned off, never deleted


def test_cli_on_linux_is_a_no_op(tmp_path, capsys):
    assert W.main(["--data", str(tmp_path)]) == 0
    assert "only on Windows" in capsys.readouterr().out


def test_admin_endpoints(tmp_path):
    import kiosk
    app = kiosk.App(tmp_path, pin_iterations=1000, start_copy=False)
    try:
        st = app.admin_state()
        assert st["firewall"]["applies"] is (kiosk.sys.platform == "win32")
        if kiosk.sys.platform != "win32":
            for fn in (app.admin_firewall_check, app.admin_firewall_fix):
                try:
                    fn({})
                    assert False, "should refuse on Linux"
                except ValueError as e:
                    assert "only on the Windows booth" in str(e)
        f = FakeWindows(tmp_path, blocked=1)
        app.firewall = fw(tmp_path, f)
        r = app.admin_firewall_check({})
        assert r["firewall"]["open"] is False and "blocks" in r["message"] and f.prompts == 0
        r = app.admin_firewall_fix({})
        assert r["firewall"]["open"] is True and f.prompts == 1 and "turned off 1 Windows block rule " in r["message"]
        assert app.admin_state()["firewall"]["open"] is True
        assert kiosk.ADMIN_POST["firewall/fix"] == "admin_firewall_fix" and kiosk.ADMIN_POST["firewall/check"] == "admin_firewall_check"
        asked = []
        app.firewall.ensure_async = lambda port, auto=True: asked.append(port)
        app.admin_settings({"copy_enabled": True, "copy_port": 8181})
        assert asked == [8181]
    finally:
        app.close()


def test_install_bat_runs_the_firewall_step(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_package", Path(__file__).resolve().parent.parent / "tools" / "make_package.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    bat = m.INSTALL_BAT
    i_setup, i_fw = bat.index("call run_windows.bat setup"), bat.index(r'".venv-win\Scripts\python.exe" app\winfirewall.py --data data')
    assert i_setup < i_fw < bat.index(":done")                    # after Python is ready, before the shortcut and for the Setup .exe too
    iss = (Path(__file__).resolve().parent.parent / "installer" / "rnf.iss").read_text(encoding="utf-8")
    assert "[UninstallRun]" in iss and "win_firewall.ps1" in iss and '-Remove"' in iss and 'Verb: "runas"' in iss
