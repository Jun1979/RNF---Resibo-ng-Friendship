import io
import json
import os
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
from settings import Auth, Settings, DEFAULTS, validate_patch  # noqa: E402


def png(size=(800, 400), mode="RGB", color="black"):
    b = io.BytesIO()
    Image.new(mode, size, color).save(b, "PNG")
    return b.getvalue()


def test_defaults_roundtrip(tmp_path):
    s = Settings(tmp_path)
    assert s.get() == DEFAULTS
    s.update({"business_name": "  Tindahan   ni Mang  ", "countdown": 5})
    s2 = Settings(tmp_path)
    assert s2.get()["business_name"] == "Tindahan ni Mang"
    assert s2.get()["countdown"] == 5


@pytest.mark.parametrize("patch", [
    {"nope": 1}, {"countdown": -1}, {"countdown": 11}, {"countdown": True}, {"countdown": "x"},
    {"paper_width": 500}, {"layout": "big"}, {"promo_url": "javascript:alert(1)"},
    {"business_name": "x" * 33}, {"business_name": "a\x00b"},
    {"hotspot_password": "short"}, {"hotspot_ip": "10.0.0.300"},
    {"hotspot_ip": "10.0.0.01"}, {"copy_ttl_minutes": 2}, {"copy_ttl_minutes": 31},
    {"printer": {"kind": "device", "device": "/etc/passwd"}},
    {"printer": {"kind": "device", "device": "/dev/usb/lp0/../../sda"}},
    {"printer": {"kind": "tcp", "host": "bad host;rm"}},
    {"camera": {"source": "/etc/passwd"}}, {"camera": {"source": "dev:/dev/video0;x"}},
    {"coin": {"enabled": True, "device": ""}},
    {"coin": {"enabled": False, "baud": 1234}},
    {"mirror": "yes"}, {"theme": "zzz"}, "notadict",
])
def test_rejects_bad(patch, tmp_path):
    with pytest.raises(ValueError):
        validate_patch(patch, themes=("a",))
    if isinstance(patch, dict):
        s = Settings(tmp_path)
        before = s.get()
        with pytest.raises(ValueError):
            s.update(patch)
        assert s.get() == before
        assert not s.path.exists()


def test_accepts_good():
    out = validate_patch({
        "printer": {"kind": "device", "device": "/dev/usb/lp0"},
        "camera": {"source": "dev:/dev/video2"},
        "coin": {"enabled": True, "device": "/dev/ttyUSB0", "baud": 115200},
        "promo_url": "https://example.com/x", "theme": "a"}, themes=("a",))
    assert out["printer"]["device"] == "/dev/usb/lp0"
    assert out["coin"]["baud"] == 115200


def test_corrupt_file_keeps_valid_parts(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"countdown": 7, "layout": "weird", "bogus": 1}))
    s = Settings(tmp_path)
    assert s.get()["countdown"] == 7 and s.get()["layout"] == "short"
    (tmp_path / "settings.json").write_text("{not json")
    s = Settings(tmp_path)
    assert s.get() == DEFAULTS
    assert (tmp_path / "settings.corrupt").exists()


def test_settings_file_private(tmp_path):
    s = Settings(tmp_path)
    s.update({"countdown": 4})
    assert oct(os.stat(s.path).st_mode & 0o777) == "0o600"


def test_logo(tmp_path):
    s = Settings(tmp_path)
    assert s.get_logo() is None
    s.set_logo(png((1200, 600)))
    lg = s.get_logo()
    assert lg.width <= 360 and lg.height <= 140 and lg.mode == "L"
    # transparent png goes on white, not black
    s.set_logo(png((50, 50), "RGBA", (0, 0, 0, 0)))
    assert s.get_logo().getpixel((5, 5)) == 255
    with pytest.raises(ValueError):
        s.set_logo(b"not an image")
    with pytest.raises(ValueError):
        s.set_logo(b"x" * 2_000_001)
    s.clear_logo()
    assert s.get_logo() is None
    s.clear_logo()


def test_pin_rules(tmp_path):
    a = Auth(tmp_path, iterations=1000)
    for bad in ["123", "1234567890123", "abcdef", "111111", 123456, ""]:
        with pytest.raises(ValueError):
            a.set_pin(bad)
    assert not a.has_pin()
    with pytest.raises(ValueError, match="no PIN"):
        a.login("123456")


def test_pin_login_and_storage(tmp_path):
    a = Auth(tmp_path, iterations=1000)
    a.set_pin("482915")
    raw = (tmp_path / "auth.json").read_text()
    assert "482915" not in raw
    tok = a.login("482915")
    assert a.check(tok) and not a.check("bad") and not a.check(None)
    a.logout(tok)
    assert not a.check(tok)
    # survives restart
    b = Auth(tmp_path, iterations=1000)
    assert b.has_pin() and b.check(b.login("482915"))


def test_lockout_and_recovery(tmp_path):
    now = [0.0]
    a = Auth(tmp_path, iterations=1000, clock=lambda: now[0])
    a.set_pin("482915")
    for _ in range(5):
        with pytest.raises(ValueError, match="wrong PIN"):
            a.login("000001")
    with pytest.raises(ValueError, match="wait"):
        a.login("482915")          # even the right PIN is refused while locked
    now[0] = 61
    assert a.check(a.login("482915"))


def test_token_expiry_and_pin_change(tmp_path):
    now = [0.0]
    a = Auth(tmp_path, iterations=1000, clock=lambda: now[0])
    a.set_pin("482915")
    t = a.login("482915")
    now[0] = 29 * 60
    assert a.check(t)              # sliding expiry
    now[0] = 29 * 60 + 31 * 60
    assert not a.check(t)
    t = a.login("482915")
    a.set_pin("573920")
    assert not a.check(t)
    with pytest.raises(ValueError):
        a.login("482915")
    assert a.check(a.login("573920"))


def test_rotate_setting(tmp_path):
    s = Settings(tmp_path)
    assert s.get()["rotate"] == 0
    for ok in (0, 90, 180, 270):
        s.update({"rotate": ok})
        assert s.get()["rotate"] == ok
    for bad in (45, -90, 360, "90", True, None, 90.5):
        with pytest.raises(ValueError):
            s.update({"rotate": bad})
    assert s.get()["rotate"] == 270
