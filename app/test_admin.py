"""Humor admin through the PIN-protected kiosk server (ported from the old standalone admin)."""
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
import humor as H  # noqa: E402


PIN = "482915"


@pytest.fixture()
def server(tmp_path):
    app = K.App(tmp_path, pin_iterations=1000, start_copy=False)
    srv = K.create_server(app, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    srv.token = app.auth.set_pin(PIN) or app.auth.login(PIN)
    yield srv, tmp_path
    srv.shutdown()
    srv.server_close()
    app.close()


def call(srv, method, path, body=None, headers=None, host=None, raw=None):
    port = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{port}"}
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        h.update({"Content-Type": "application/json", "X-RNF": "1"})
    if path.startswith("/api/admin/") and getattr(srv, "token", None):
        h["X-RNF-Token"] = srv.token
    h.update(headers or {})
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    payload = r.read()
    c.close()
    return r.status, dict(r.getheaders()), payload


def jcall(srv, method, path, body=None, **kw):
    code, hdr, payload = call(srv, method, path, body, **kw)
    return code, json.loads(payload)


# ---- safety --------------------------------------------------------------
def test_binds_to_loopback_only(server):
    srv, _ = server
    assert srv.server_address[0] == "127.0.0.1"


def test_foreign_host_header_is_rejected(server):
    srv, _ = server
    for path in ("/", "/admin", "/api/admin/humor/state", "/api/admin/humor/preview.png"):
        code, _ = jcall(srv, "GET", path, host="evil.example.com")
        assert code == 403
    code, _ = jcall(srv, "POST", "/api/admin/humor/add", {"kind": "stores", "text": "x"},
                    host="evil.example.com")
    assert code == 403


def test_post_without_custom_header_is_rejected(server):
    srv, tmp = server
    code, _, _ = call(srv, "POST", "/api/admin/humor/add",
                      raw=b'{"kind":"stores","text":"Sneaky"}',
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert code == 403
    assert not (tmp / "humor_custom.json").exists()


def test_bad_json_oversize_and_unknown_routes(server):
    srv, _ = server
    hdr = {"X-RNF": "1", "Content-Type": "application/json"}
    assert call(srv, "POST", "/api/admin/humor/add", raw=b"{nope", headers=hdr)[0] == 400
    assert call(srv, "POST", "/api/admin/humor/add", raw=b"[1,2]", headers=hdr)[0] == 400
    try:    # server refuses early; the client may see 413 or a closed connection
        assert call(srv, "POST", "/api/admin/humor/add", raw=b"x" * 1_000_001, headers=hdr)[0] == 413
    except (BrokenPipeError, ConnectionResetError):
        pass
    assert call(srv, "POST", "/api/admin/humor/nope", raw=b"{}", headers=hdr)[0] == 404
    assert call(srv, "GET", "/api/admin/humor/nope")[0] == 404
    assert call(srv, "GET", "/../../etc/passwd")[0] == 404
    assert call(srv, "GET", "/ui/admin.html")[0] == 404


def test_page_is_served_with_security_headers(server):
    srv, _ = server
    code, hdr, body = call(srv, "GET", "/admin")
    assert code == 200 and b"Humor" in body
    assert "default-src 'self'" in hdr["Content-Security-Policy"]
    assert hdr["X-Content-Type-Options"] == "nosniff"


# ---- editing -------------------------------------------------------------
def test_state_shape(server):
    srv, _ = server
    code, st = jcall(srv, "GET", "/api/admin/humor/state")
    assert code == 200 and st["pool_error"] is None
    assert set(st["kinds"]) == set(H.KINDS)
    assert st["counts"]["items"] >= 100 and st["variety"] > 10**12
    first = st["kinds"]["items"]["builtin"][0]
    assert {"text", "tags", "price", "disabled"} <= set(first)


def test_add_delete_disable_settings_roundtrip_and_persist(server):
    srv, tmp = server
    code, st = jcall(srv, "POST", "/api/admin/humor/add", {
        "kind": "hulas", "text": "Sa {araw} may kuwento kayo", "tags": ["weekday"]})
    assert code == 200
    assert st["kinds"]["hulas"]["custom"][0]["text"] == "Sa {araw} may kuwento kayo"
    jcall(srv, "POST", "/api/admin/humor/add", {"kind": "items", "text": "Tawa ni Tropa",
                                    "price": "5"})
    first_store = st["kinds"]["stores"]["builtin"][0]["text"]
    _, st = jcall(srv, "POST", "/api/admin/humor/disable", {"kind": "stores",
                                                "text": first_store, "disabled": True})
    assert st["kinds"]["stores"]["builtin"][0]["disabled"] is True
    _, st = jcall(srv, "POST", "/api/admin/humor/settings", {"custom_boost": 7})
    assert st["settings"]["custom_boost"] == 7
    _, st = jcall(srv, "POST", "/api/admin/humor/delete", {"kind": "items", "index": 0})
    assert st["kinds"]["items"]["custom"] == []
    saved = json.loads((tmp / "humor_custom.json").read_text())
    assert saved["custom"]["hulas"][0]["tags"] == ["weekday"]
    assert first_store in saved["disabled"]["stores"]


@pytest.mark.parametrize("body", [
    {"kind": "stores", "text": ""},
    {"kind": "stores", "text": "x" * 41},
    {"kind": "stores", "text": "Store {araw}"},
    {"kind": "hulas", "text": "ok", "tags": ["solo", "duo"]},
    {"kind": "hulas", "text": "ok", "tags": ["nope"]},
    {"kind": "hulas", "text": "bad {zzz}"},
    {"kind": "items", "text": "Kape", "price": "abc"},
    {"kind": "items", "text": "a|b"},
    {"kind": "nope", "text": "x"},
    {"text": "no kind"},
])
def test_invalid_adds_are_rejected_with_message(server, body):
    srv, tmp = server
    code, res = jcall(srv, "POST", "/api/admin/humor/add", body)
    assert code == 400 and res["error"]
    assert not (tmp / "humor_custom.json").exists()


def test_duplicate_and_bad_index(server):
    srv, _ = server
    jcall(srv, "POST", "/api/admin/humor/add", {"kind": "closings", "text": "Salamat po"})
    code, res = jcall(srv, "POST", "/api/admin/humor/add", {"kind": "closings", "text": "salamat PO"})
    assert code == 400 and "already" in res["error"]
    assert jcall(srv, "POST", "/api/admin/humor/delete", {"kind": "closings", "index": 9})[0] == 400
    assert jcall(srv, "POST", "/api/admin/humor/delete", {"kind": "closings", "index": "x"})[0] == 400


def test_export_import(server):
    srv, _ = server
    jcall(srv, "POST", "/api/admin/humor/add", {"kind": "stores", "text": "Backup Store"})
    code, hdr, body = call(srv, "GET", "/api/admin/humor/export")
    assert code == 200 and "attachment" in hdr["Content-Disposition"]
    dump = json.loads(body)
    jcall(srv, "POST", "/api/admin/humor/delete", {"kind": "stores", "index": 0})
    code, st = jcall(srv, "POST", "/api/admin/humor/import", {"data": dump})
    assert code == 200 and st["import"] == {"added": 1, "skipped": 0}
    assert st["kinds"]["stores"]["custom"][0]["text"] == "Backup Store"
    assert jcall(srv, "POST", "/api/admin/humor/import", {"data": "junk"})[0] == 400
    # a hostile backup cannot smuggle invalid lines in
    evil = {"custom": {"stores": [{"text": "x" * 500}, {"text": "{evil}"},
                                  {"text": "Fine Store"}]}}
    code, st = jcall(srv, "POST", "/api/admin/humor/import", {"data": evil})
    assert code == 200 and st["import"]["added"] == 1       # only "Fine Store"
    texts = [e["text"] for e in st["kinds"]["stores"]["custom"]]
    assert "Fine Store" in texts and "{evil}" not in texts
    assert all(len(t) <= 40 for t in texts)


# ---- preview -------------------------------------------------------------
def png(payload):
    return Image.open(io.BytesIO(payload))


def test_preview_png_variants(server):
    srv, _ = server
    code, hdr, body = call(srv, "GET", "/api/admin/humor/preview.png?layout=short&people=3&seed=4")
    assert code == 200 and hdr["Content-Type"] == "image/png"
    img = png(body)
    assert img.width == 576 and img.mode == "1"
    full = png(call(srv, "GET", "/api/admin/humor/preview.png?layout=full&seed=4")[2])
    assert full.height > img.height
    narrow = png(call(srv, "GET", "/api/admin/humor/preview.png?width=384&seed=4")[2])
    assert narrow.width == 384
    a = call(srv, "GET", "/api/admin/humor/preview.png?seed=9")[2]
    assert a == call(srv, "GET", "/api/admin/humor/preview.png?seed=9")[2]   # same seed, same image


@pytest.mark.parametrize("q", ["layout=huge", "width=100", "people=abc",
                               "people=500", "seed=zz", "theme=nope"])
def test_preview_rejects_bad_params(server, q):
    srv, _ = server
    code, hdr, body = call(srv, "GET", f"/api/admin/humor/preview.png?{q}")
    assert code == 400 and json.loads(body)["error"]


def test_preview_shows_buyers_own_lines(server):
    srv, _ = server
    jcall(srv, "POST", "/api/admin/humor/settings", {"include_builtin": False})
    for kind, text in (("stores", "Tindahan Ko"), ("items", "Isang Item"),
                       ("closings", "Salamat Ko")):
        jcall(srv, "POST", "/api/admin/humor/add", {"kind": kind, "text": text})
    code, hdr, body = call(srv, "GET", "/api/admin/humor/preview.png?seed=1")
    assert code == 200 and png(body).width == 576


def test_custom_only_without_lines_gives_clear_409_and_state_warns(server):
    srv, _ = server
    _, st = jcall(srv, "POST", "/api/admin/humor/settings", {"include_builtin": False})
    assert "turn on built-in" in st["pool_error"] and st["counts"] is None
    code, hdr, body = call(srv, "GET", "/api/admin/humor/preview.png")
    assert code == 409 and "turn on built-in" in json.loads(body)["error"]
