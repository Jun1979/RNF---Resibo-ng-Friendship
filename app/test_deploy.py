"""Checks for deploy/ files. These do NOT prove it works on the real mini PC (see docs/BENCH_TEST.md)."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
sys.path.insert(0, str(ROOT / "app"))


def load_helper():
    path = str(DEPLOY / "rnf-hotspot-apply")
    loader = importlib.machinery.SourceFileLoader("rnf_hotspot_apply", path)
    spec = importlib.util.spec_from_loader("rnf_hotspot_apply", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def hp():
    return load_helper()


def test_install_script_syntax():
    r = subprocess.run(["bash", "-n", str(DEPLOY / "install.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_helper_compiles():
    r = subprocess.run([sys.executable, "-m", "py_compile", str(DEPLOY / "rnf-hotspot-apply")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(shutil.which("visudo") is None, reason="visudo not installed here")
def test_sudoers_syntax():
    r = subprocess.run(["visudo", "-cf", str(DEPLOY / "rnf-sudoers")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze not installed here")
def test_units_verify():
    for u in ("rnf-kiosk", "rnf-hotspot", "rnf-hostapd"):
        r = subprocess.run(["systemd-analyze", "verify", str(DEPLOY / "systemd" / f"{u}.service")],
                           capture_output=True, text=True)
        # missing binaries on this sandbox are fine; syntax problems are not
        bad = [l for l in (r.stdout + r.stderr).splitlines()
               if "Unknown" in l or "Invalid" in l or "syntax" in l.lower()]
        assert not bad, bad


def test_paths_agree_between_files():
    import kiosk
    install = (DEPLOY / "install.sh").read_text()
    assert kiosk.HOTSPOT_CMD == ["sudo", "-n", "/usr/local/sbin/rnf-hotspot-apply"]
    assert "/usr/local/sbin/rnf-hotspot-apply" in install
    assert "/usr/local/sbin/rnf-hotspot-apply" in (DEPLOY / "rnf-sudoers").read_text()
    kiosk_unit = (DEPLOY / "systemd" / "rnf-kiosk.service").read_text()
    assert "/opt/rnf/app/kiosk.py" in kiosk_unit and (ROOT / "app" / "kiosk.py").exists()
    assert "--data /var/lib/rnf" in kiosk_unit
    assert "http://127.0.0.1:8765/" in (DEPLOY / "systemd" / "rnf-display.service").read_text()
    assert "rnf-hostapd.service" in (DEPLOY / "rnf-hotspot-apply").read_text()
    assert (DEPLOY / "systemd" / "rnf-hostapd.service").exists()
    # sudoers allows no arguments at all
    assert (DEPLOY / "rnf-sudoers").read_text().split("NOPASSWD:")[1].split("\n")[0].strip().endswith('""')
    # every sudo line allows only a fixed helper with no arguments, and the screen-restart helper is wired everywhere
    import watchdog
    assert watchdog.DISPLAY_CMD == ["sudo", "-n", "/usr/local/sbin/rnf-display-restart"]
    sudo_lines = [l for l in (DEPLOY / "rnf-sudoers").read_text().splitlines() if "NOPASSWD" in l]
    assert len(sudo_lines) == 2 and all(l.strip().endswith('""') for l in sudo_lines)
    assert "/usr/local/sbin/rnf-display-restart" in install and "/usr/local/sbin/rnf-display-restart" in (DEPLOY / "rnf-sudoers").read_text()
    helper = DEPLOY / "rnf-display-restart"
    assert os.access(helper, os.X_OK) and "systemctl restart rnf-display.service" in helper.read_text()
    assert "$" not in helper.read_text().replace("#", "")                  # no variables or arguments can reach the root command
    # installer must not ship tests or customer data
    assert "test_*.py" in install and "data" not in install.split("cp -r")[1].split("\n")[0]


GOOD = {"hotspot_ssid": "RNF Booth", "hotspot_password": "secret123", "hotspot_ip": "10.42.0.1",
        "copy_enabled": True}


def test_config_generation(hp):
    v = hp.validate(GOOD)
    h = hp.hostapd_conf("wlan1", v)
    assert "interface=wlan1" in h and f"ssid2={b'RNF Booth'.hex()}" in h
    assert "wpa_passphrase=secret123" in h and "ap_isolate=1" in h and "wpa=2" in h
    assert not any(l.startswith("ssid=") for l in h.splitlines())   # SSID only ever written as hex
    d = hp.dnsmasq_conf("wlan1", v)
    assert "dhcp-range=10.42.0.20,10.42.0.60,255.255.255.0,15m" in d and "dhcp-option=3,10.42.0.1" in d
    assert "address=" not in d                              # no DNS hijack
    v2 = hp.validate({**GOOD, "hotspot_password": ""})
    h2 = hp.hostapd_conf("wlan1", v2)
    assert "wpa" not in h2                                  # empty password = open network
    assert hp.validate({**GOOD, "copy_enabled": "yes"})["enabled"] is False
    assert hp.validate({k: v for k, v in GOOD.items() if k != "copy_enabled"})["enabled"] is False
    assert hp.validate({**GOOD, "copy_enabled": False, "video_enabled": True})["enabled"] is True   # Video Guestbook needs the Wi-Fi too


@pytest.mark.parametrize("patch", [
    {"hotspot_ssid": "evil\nwpa=0"}, {"hotspot_ssid": ""}, {"hotspot_ssid": "x" * 33},
    {"hotspot_ssid": 5}, {"hotspot_password": "short"}, {"hotspot_password": "pass\nword123"},
    {"hotspot_password": "pässwörd123"}, {"hotspot_password": " spaced pass "},
    {"hotspot_password": "x" * 64}, {"hotspot_password": 12345678},
    {"hotspot_ip": "8.8.8.8"}, {"hotspot_ip": "127.0.0.1"}, {"hotspot_ip": "169.254.1.1"},
    {"hotspot_ip": "10.0.0.1; reboot"}, {"hotspot_ip": "not-an-ip"},
])
def test_helper_rejects_hostile_values(hp, patch):
    with pytest.raises(hp.Bad):
        hp.validate({**GOOD, **patch})


def test_settings_and_helper_agree_on_passwords(hp, tmp_path):
    """Anything the admin screen accepts must be accepted by the root helper (no silent failures)."""
    from settings import Settings
    s = Settings(tmp_path)
    for pw in ["secret123", "a b c d e f g", "P@ss#w0rd!", "x" * 63, ""]:
        s.update({"hotspot_password": pw})
        hp.validate({**GOOD, "hotspot_password": s.get()["hotspot_password"]})
    for pw in ["short", "pässwörd123", "x" * 64]:
        with pytest.raises(ValueError):
            s.update({"hotspot_password": pw})


def run_dry(tmp_path, settings, env_text="WIFI_IFACE=wlan1\n"):
    sj = tmp_path / "settings.json"
    sj.write_text(json.dumps(settings))
    envf = tmp_path / "hotspot.env"
    envf.write_text(env_text)
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(DEPLOY / "rnf-hotspot-apply")], capture_output=True, text=True,
                       env={**os.environ, "RNF_SETTINGS": str(sj), "RNF_ENV": str(envf), "RNF_OUT": str(out)})
    return r, out


def test_dry_run_writes_private_configs(tmp_path):
    r, out = run_dry(tmp_path, GOOD)
    assert r.returncode == 0, r.stderr
    f = out / "rnf-hostapd.conf"
    assert f.exists() and (out / "rnf-hotspot.conf").exists()
    assert oct(f.stat().st_mode & 0o777) == "0o600"          # passphrase not world-readable


def test_dry_run_off_when_copy_disabled(tmp_path):
    r, out = run_dry(tmp_path, {**GOOD, "copy_enabled": False})
    assert r.returncode == 0 and "off" in r.stdout and not out.exists()


def test_dry_run_errors(tmp_path):
    r, _ = run_dry(tmp_path, {**GOOD, "hotspot_ssid": "a\nb"})
    assert r.returncode == 2 and "Wi-Fi name" in r.stderr
    r, _ = run_dry(tmp_path, GOOD, env_text="WIFI_IFACE=\n")
    assert r.returncode == 2 and "WIFI_IFACE" in r.stderr
    r, _ = run_dry(tmp_path, GOOD, env_text="WIFI_IFACE=wlan0; reboot\n")
    assert r.returncode == 2
