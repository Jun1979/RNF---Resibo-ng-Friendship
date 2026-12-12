"""Kiosk server: customer flow, admin auth, settings, logo, camera stream, copy runner."""
import base64
import http.client
import io
import json
import sys
import threading
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kiosk as K  # noqa: E402
import printer as P  # noqa: E402

PIN = "482915"


class Ctx:
    def __init__(self, app, srv):
        self.app, self.srv, self.token = app, srv, None
        self.port = srv.server_address[1]

    def call(self, method, path, body=None, raw=None, headers=None, token=True, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["X-RNF"] = "1"
        if token and self.token:
            h["X-RNF-Token"] = self.token
        h.update(headers or {})
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        return r.status, dict(r.getheaders()), out

    def j(self, method, path, body=None, **kw):
        code, _, out = self.call(method, path, body, **kw)
        return code, json.loads(out)

    def login(self):
        self.app.auth.set_pin(PIN)
        self.token = self.app.auth.login(PIN)


def make_ctx(tmp_path, **kw):
    kw.setdefault("start_copy", False)
    app = K.App(tmp_path, pin_iterations=1000, **kw)
    srv = K.create_server(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return Ctx(app, srv)


def close(c):
    c.srv.shutdown()
    c.srv.server_close()
    c.app.close()


@pytest.fixture()
def ctx(tmp_path):
    c = make_ctx(tmp_path, sync_print=True)
    yield c
    close(c)


def png(b):
    return Image.open(io.BytesIO(b))


# ---------------------------------------------------------------- customer flow
def test_full_customer_flow(ctx):
    j = ctx.j
    code, st = j("GET", "/api/kiosk/state")
    assert code == 200 and st["state"] == "idle" and st["can_start"]
    assert j("POST", "/api/kiosk/start", {})[1]["state"] == "people"
    assert j("POST", "/api/kiosk/people", {"n": 3})[1]["state"] == "shoot"
    assert j("POST", "/api/kiosk/capture", {})[1]["state"] == "review"
    code, hdr, body = ctx.call("GET", "/api/kiosk/photo.jpg")
    assert code == 200 and hdr["Content-Type"] == "image/jpeg" and body[:2] == b"\xff\xd8"
    assert j("POST", "/api/kiosk/print", {})[1]["state"] == "done"
    img, cut = P.decode(ctx.app.booth.printer.jobs[-1])
    assert img.width == 576 and cut
    assert j("POST", "/api/kiosk/end", {})[1]["state"] == "idle"
    assert ctx.call("GET", "/api/kiosk/photo.jpg")[0] == 404


def test_customer_errors_are_400_with_message(ctx):
    code, res = ctx.j("POST", "/api/kiosk/capture", {})
    assert code == 400 and res["error"]
    assert ctx.j("POST", "/api/kiosk/nope", {})[0] == 404
    ctx.j("POST", "/api/kiosk/start", {})
    assert ctx.j("POST", "/api/kiosk/people", {"n": "9"})[0] == 400
    assert ctx.j("POST", "/api/kiosk/people", {"n": 99})[0] == 400


def test_customer_cannot_reach_admin(ctx):
    for p in ("/api/admin/state", "/api/admin/humor/state", "/api/admin/camera.jpg",
              "/api/admin/logo.png", "/api/admin/humor/export"):
        assert ctx.j("GET", p)[0] == 401
    for p in ("settings", "logo", "printer/test", "coin/simulate", "hotspot/apply",
              "counters", "humor/add"):
        assert ctx.j("POST", f"/api/admin/{p}", {})[0] == 401, p
    assert ctx.j("POST", "/api/admin/setpin", {"new": "123456"})[0] == 200   # first run only
    assert ctx.j("POST", "/api/admin/setpin", {"new": "654321"}, token=False)[0] == 401


# ---------------------------------------------------------------- safety
def test_binds_loopback_host_and_header_rules(ctx):
    assert ctx.srv.server_address[0] == "127.0.0.1"
    for p in ("/", "/admin", "/api/kiosk/state", "/camera.mjpg"):
        assert ctx.j("GET", p, host="evil.example.com")[0] == 403
    assert ctx.call("POST", "/api/kiosk/start", raw=b"{}",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 403
    assert ctx.app.booth.state == "idle"
    h = {"X-RNF": "1"}
    assert ctx.call("POST", "/api/kiosk/start", raw=b"{bad", headers=h)[0] == 400
    assert ctx.call("POST", "/api/kiosk/start", raw=b"[]", headers=h)[0] == 400
    try:    # server refuses early; the client may see 413 or a closed connection
        assert ctx.call("POST", "/api/kiosk/start", raw=b"x" * 1_000_001, headers=h)[0] == 413
    except (BrokenPipeError, ConnectionResetError):
        pass
    for p in ("/../../etc/passwd", "/ui/kiosk.html", "/assets/../app/kiosk.py", "/assets/x.woff2", "/app/kiosk.py", "/data/settings.json",
              "/api/kiosk/qr.png?which=../../x"):
        assert ctx.call("GET", p)[0] == 404, p


def test_pages_have_security_headers(ctx):
    for p in ("/", "/admin"):
        code, hdr, body = ctx.call("GET", p)
        assert code == 200 and "frame-ancestors 'none'" in hdr["Content-Security-Policy"]
        assert hdr["X-Content-Type-Options"] == "nosniff"


# ---------------------------------------------------------------- admin auth
def test_pin_flow_and_lockout(ctx):
    code, st = ctx.j("GET", "/api/admin/status")
    assert st == {"has_pin": False, "logged_in": False, "restart_needed": False}
    assert ctx.j("POST", "/api/admin/login", {"pin": "123456"})[0] == 401
    assert ctx.j("POST", "/api/admin/setpin", {"new": "12"})[0] == 400
    code, res = ctx.j("POST", "/api/admin/setpin", {"new": PIN})
    assert code == 200
    ctx.token = res["token"]
    assert ctx.j("GET", "/api/admin/status")[1] == {"has_pin": True, "logged_in": True, "restart_needed": False}
    assert ctx.j("POST", "/api/admin/setpin", {"new": "573920", "old": "000000"})[0] == 400
    code, res = ctx.j("POST", "/api/admin/setpin", {"new": "573920", "old": PIN})
    assert code == 200
    assert ctx.j("GET", "/api/admin/state")[0] == 401         # old session ended
    ctx.token = None
    for _ in range(5):
        assert ctx.j("POST", "/api/admin/login", {"pin": "111112"})[0] == 401
    code, res = ctx.j("POST", "/api/admin/login", {"pin": "573920"})
    assert code == 401 and "wait" in res["error"]
    for p in ctx.app.data_dir.iterdir():                      # PIN never stored in clear
        assert b"573920" not in p.read_bytes()


def test_logout(ctx):
    ctx.login()
    assert ctx.j("GET", "/api/admin/state")[0] == 200
    ctx.j("POST", "/api/admin/logout", {})
    assert ctx.j("GET", "/api/admin/state")[0] == 401


# ---------------------------------------------------------------- admin settings
def test_settings_apply_and_reject(ctx):
    ctx.login()
    code, st = ctx.j("POST", "/api/admin/settings",
                     {"business_name": "Mang Store", "paper_width": 384, "countdown": 5,
                      "copy_enabled": True})
    assert code == 200 and st["settings"]["paper_width"] == 384
    assert ctx.j("GET", "/api/kiosk/state")[1]["business"] == "Mang Store"
    for bad in ({"countdown": 99}, {"printer": {"kind": "device", "device": "/etc/passwd"}},
                {"junk": 1}, {"promo_url": "javascript:x"}):
        code, res = ctx.j("POST", "/api/admin/settings", bad)
        assert code == 400 and res["error"]
    assert ctx.app.settings.get()["countdown"] == 5
    st = ctx.j("GET", "/api/admin/state")[1]
    assert st["devices"]["cameras"][0]["source"] == "fake" and "themes" in st


def test_prints_follow_paper_width_setting(ctx):
    ctx.login()
    ctx.j("POST", "/api/admin/settings", {"paper_width": 384})
    for p, b in (("start", {}), ("people", {"n": 2}), ("capture", {}), ("print", {})):
        ctx.j("POST", f"/api/kiosk/{p}", b)
    assert P.decode(ctx.app.booth.printer.jobs[-1])[0].width == 384


def test_logo_upload_and_clear(ctx):
    ctx.login()
    buf = io.BytesIO()
    Image.new("RGB", (500, 200), "navy").save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    code, st = ctx.j("POST", "/api/admin/logo", {"data_b64": b64})
    assert code == 200 and st["has_logo"]
    code, hdr, body = ctx.call("GET", "/api/admin/logo.png")
    assert code == 200 and png(body).width <= 360
    for bad in ("!!!notbase64", base64.b64encode(b"hello").decode(), ""):
        assert ctx.j("POST", "/api/admin/logo", {"data_b64": bad})[0] == 400
    try:    # server refuses early; the client may see 413 or a closed connection
        code = ctx.call("POST", "/api/admin/logo", raw=b'{"data_b64":"' + b"A" * 3_400_000 + b'"}',
                        headers={"X-RNF": "1"})[0]
        assert code == 413
    except (BrokenPipeError, ConnectionResetError):
        pass
    assert ctx.app.settings.get_logo() is not None          # old logo still there
    assert ctx.j("POST", "/api/admin/logo/clear", {})[1]["has_logo"] is False
    assert ctx.call("GET", "/api/admin/logo.png")[0] == 404


def test_branding_shows_in_preview(ctx):
    ctx.login()
    ctx.j("POST", "/api/admin/settings",
          {"promo_url": "https://example.com/p", "promo_text": "Scan me"})
    with_promo = png(ctx.call("GET", "/api/admin/humor/preview.png?seed=2")[2]).height
    ctx.j("POST", "/api/admin/settings", {"promo_url": "", "promo_text": ""})
    without = png(ctx.call("GET", "/api/admin/humor/preview.png?seed=2")[2]).height
    assert with_promo > without + 100


def test_printer_test_and_sample_receipt(ctx):
    ctx.login()
    assert ctx.j("POST", "/api/admin/printer/test", {})[1] == {"ok": True}
    assert ctx.j("POST", "/api/admin/printer/receipt", {})[1] == {"ok": True}
    assert len(ctx.app.booth.printer.jobs) == 2
    ctx.app.booth.printer = P.DevicePrinter(str(ctx.app.data_dir / "gone"))
    code, res = ctx.j("POST", "/api/admin/printer/test", {})
    assert code == 400 and "cannot open" in res["error"]


def test_camera_snapshot_and_stream(ctx):
    ctx.login()
    code, hdr, body = ctx.call("GET", "/api/admin/camera.jpg")
    assert code == 200 and body[:2] == b"\xff\xd8"
    c = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=10)
    c.request("GET", "/camera.mjpg", headers={"Host": f"127.0.0.1:{ctx.port}"})
    r = c.getresponse()
    assert r.status == 200 and "multipart/x-mixed-replace" in r.getheader("Content-Type")
    data = r.read(20000)
    c.close()
    assert b"--rnfframe" in data and b"\xff\xd8" in data


def test_coin_simulation_and_gate(ctx):
    ctx.login()
    ctx.j("POST", "/api/admin/settings", {"require_coin": True, "price_pesos": 10})
    assert ctx.j("GET", "/api/kiosk/state")[1]["can_start"] is False
    code, res = ctx.j("POST", "/api/kiosk/start", {})
    assert code == 400 and "Insert" in res["error"]
    assert ctx.j("POST", "/api/admin/coin/simulate", {"pesos": 7})[0] == 400
    assert ctx.j("POST", "/api/admin/coin/simulate", {"pesos": True})[0] == 400
    ctx.j("POST", "/api/admin/coin/simulate", {"pesos": 10})
    assert ctx.j("POST", "/api/kiosk/start", {})[1]["state"] == "people"
    ctx.j("POST", "/api/kiosk/end", {})
    assert ctx.j("GET", "/api/admin/state")[1]["coin"]["credit"] == 10
    assert ctx.j("POST", "/api/admin/coin/refund", {})[1]["coin"]["credit"] == 0


def test_counter_reset_validation(ctx):
    ctx.login()
    assert ctx.j("POST", "/api/admin/counters", {"next_number": 500})[1]["counters"]["next_number"] == 500
    for bad in (0, 10000, "5", True, None):
        assert ctx.j("POST", "/api/admin/counters", {"next_number": bad})[0] == 400


def test_hotspot_apply_uses_injected_helper(tmp_path):
    calls = []
    c = make_ctx(tmp_path, hotspot_apply=lambda: calls.append(1) or "Hotspot updated")
    c.login()
    assert c.j("POST", "/api/admin/hotspot/apply", {})[1] == {"message": "Hotspot updated"}
    assert calls == [1]
    close(c)


def test_hotspot_helper_missing_is_clear_error(monkeypatch):
    monkeypatch.setattr(K, "HOTSPOT_CMD", ["/definitely/not/here"])
    with pytest.raises(ValueError, match="not installed"):
        K.run_hotspot_apply()


# ---------------------------------------------------------------- copy flow end to end
def test_copy_flow_with_real_share_server(tmp_path):
    c = make_ctx(tmp_path, sync_print=True)
    app = c.app
    c.login()
    c.j("POST", "/api/admin/settings", {"copy_enabled": True, "hotspot_password": "secret123",
                                        "copy_port": 18080})
    runner = K.CopyRunner(app.settings, app.copy_store, bind_host="127.0.0.1")
    runner.step()
    assert runner.srv is not None and runner.bound_port == 18080
    try:
        assert c.call("GET", "/api/kiosk/qr.png?which=url")[0] == 404    # nothing before opt-in
        for p, b in (("start", {}), ("people", {"n": 2}), ("capture", {}), ("print", {})):
            c.j("POST", f"/api/kiosk/{p}", b)
        assert c.j("GET", "/api/kiosk/state")[1]["copy_enabled"] is True
        st = c.j("POST", "/api/kiosk/copy", {})[1]
        assert st["copy_ready"] and st["copy_url"]
        for which in ("url", "wifi"):
            code, hdr, body = c.call("GET", f"/api/kiosk/qr.png?which={which}")
            assert code == 200 and png(body).width > 100
        assert c.call("GET", "/api/kiosk/qr.png?which=other")[0] == 404
        token = app.booth.token
        conn = http.client.HTTPConnection("127.0.0.1", 18080, timeout=5)
        conn.request("GET", f"/c/{token}.jpg")
        r = conn.getresponse()
        assert r.status == 200 and r.read()[:2] == b"\xff\xd8"
        conn.close()
        c.j("POST", "/api/kiosk/end", {})
        conn = http.client.HTTPConnection("127.0.0.1", 18080, timeout=5)
        conn.request("GET", f"/c/{token}.jpg")
        assert conn.getresponse().status == 404
        conn.close()
        app.settings.update({"copy_enabled": False})
        runner.step()
        assert runner.srv is None
    finally:
        runner._close()
        close(c)


def test_copy_runner_reports_bind_error_and_retries(tmp_path):
    app = K.App(tmp_path, pin_iterations=1000, start_copy=False)
    app.settings.update({"copy_enabled": True, "hotspot_ip": "10.77.77.77"})
    r = K.CopyRunner(app.settings, app.copy_store)
    r.step()
    assert r.srv is None and "cannot start" in r.error and r.key is None
    app.close()


def test_bundled_font_is_served_offline(ctx):
    code, hdr, body = ctx.call("GET", "/assets/DMSans-var.woff2")
    assert code == 200 and hdr["Content-Type"] == "font/woff2" and body[:4] == b"wOF2"
    for p in ("/", "/admin"):
        assert b"/assets/DMSans-var.woff2" in ctx.call("GET", p)[2]
        page = ctx.call("GET", p)[2]
        for bad in (b'src="http', b'href="http', b"url(http", b"@import"):     # nothing is loaded from the internet
            assert bad not in page, (p, bad)


def test_admin_status_tells_when_files_changed_after_start(tmp_path, monkeypatch):
    """A pulled update while the old booth keeps running must show 'restart needed' instead of confusing errors."""
    import kiosk as K
    app = K.App(tmp_path, start_copy=False)
    try:
        assert app.admin_status(None)["restart_needed"] is False
        monkeypatch.setattr(K, "code_stamp", lambda: (("humor.py", 1, 1),))
        assert app.admin_status(None)["restart_needed"] is True
    finally:
        app.close()


def test_magazine_covers_admin_and_kiosk(ctx):
    """Covers: added / removed by the owner, a cover thumbnail on the layout, the cover picker and its live overlay."""
    import base64
    import io
    from urllib.parse import quote
    from PIL import Image
    from test_event import cover_png
    ctx.login()
    code, a = ctx.j("POST", "/api/admin/cover/add", {"name": "Luxe", "data_b64": base64.b64encode(cover_png()).decode()})
    assert code == 200 and a["covers"]["own"] == ["Luxe"]
    solid = io.BytesIO()
    Image.new("RGBA", (300, 400), (10, 10, 10, 255)).save(solid, "PNG")
    code, err = ctx.j("POST", "/api/admin/cover/add", {"name": "Solid", "data_b64": base64.b64encode(solid.getvalue()).decode()})
    assert code == 400 and "see-through" in err["error"]
    ctx.j("POST", "/api/admin/cover/add", {"name": "Sikat", "data_b64": base64.b64encode(cover_png()).decode()})
    code, _, png = ctx.call("GET", "/api/admin/pframe/" + quote("m:Luxe") + ".png")
    assert code == 200 and Image.open(io.BytesIO(png)).size == (180, 240)
    ctx.app.settings.update({"edition": "event"})
    ctx.j("POST", "/api/kiosk/start", {})
    code, _, thumb = ctx.call("GET", "/api/kiosk/template/magazine.png")
    assert code == 200 and thumb[:4] == b"\x89PNG"
    assert ctx.call("GET", "/api/kiosk/pframe/" + quote("m:Luxe") + ".png")[0] == 404    # not on a cover layout yet
    assert ctx.j("POST", "/api/kiosk/template", {"id": "magazine"})[0] == 200
    code, fl = ctx.j("GET", "/api/kiosk/frames")
    assert fl["magazine"] is True and fl["enabled"] is True and fl["groups"] == ["Magazine covers"]
    assert [i["id"] for i in fl["items"]] == ["m:Luxe", "m:Sikat"]
    st = ctx.j("GET", "/api/kiosk/state")[1]
    code, _, live = ctx.call("GET", "/api/kiosk/pframe_live/" + quote(st["pf"]) + ".png?a=0.75")
    assert code == 200 and Image.open(io.BytesIO(live)).size == (540, 720)
    assert ctx.call("GET", "/api/kiosk/pframe/" + quote("m:Sikat") + ".png")[0] == 200
    assert ctx.j("POST", "/api/admin/cover/remove", {"name": "Sikat"})[1]["covers"]["own"] == ["Luxe"]
