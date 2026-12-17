"""License key on the booth: Admin > System > License, and the booth type that follows a valid key."""
import dataclasses
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bynai_license as bl  # noqa: E402
import kiosk as K  # noqa: E402
import licensing  # noqa: E402
import settings as S  # noqa: E402
from test_license_fake import FakeServer  # noqa: E402
from test_admin import PIN, call, jcall  # noqa: E402


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    srv = FakeServer(bl, licensing.CFG)
    cfg = dataclasses.replace(licensing.CFG, public_key_pem=srv.pem)
    srv.cfg = cfg
    monkeypatch.setattr(licensing, "CFG", cfg)
    monkeypatch.setattr(bl, "_post", srv.post)
    box = {"machine": "c" * 64}
    monkeypatch.setattr(bl, "machine_id", lambda app: box["machine"])
    monkeypatch.setattr(S, "LOCK", tmp_path / "no-edition.lock")
    licensing.forget_cache()
    srv.box = box
    yield srv
    licensing.forget_cache()


@pytest.fixture()
def booth(tmp_path, fake):
    app = K.App(tmp_path / "data", pin_iterations=1000, start_copy=False)
    srv = K.create_server(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.token = app.auth.set_pin(PIN) or app.auth.login(PIN)
    yield srv, app
    srv.shutdown()
    srv.server_close()
    app.close()


def lic(srv):
    code, st = jcall(srv, "GET", "/api/admin/state")
    assert code == 200
    return st


def activate(srv, key):
    return jcall(srv, "POST", "/api/admin/license/activate", {"key": key})


def test_no_license_keeps_the_saved_type(booth):
    srv, app = booth
    st = lic(srv)
    assert st["license"]["licensed"] is False and st["license"]["has_file"] is False
    assert st["edition_locked"] is None and st["edition_locked_by"] is None
    app.settings.update({"edition": "event"})
    assert app.settings.get()["edition"] == "event"


def test_license_sets_the_booth_type(booth, fake):
    srv, app = booth
    app.settings.update({"edition": "both"})
    k = fake.add("friendship", 365, client="Demo Party Booth")
    code, st = activate(srv, "rnf-" + k.lower())
    assert code == 200, st
    assert st["license"]["licensed"] and st["license"]["client_name"] == "Demo Party Booth"
    assert st["edition_locked"] == "friendship" and st["edition_locked_by"] == "license"
    assert st["settings"]["edition"] == "friendship"
    assert app.kiosk_state()["edition"] == "friendship"        # the customer screen follows the license
    assert k not in json.dumps(st)                          # only the masked key reaches the page
    app.settings.update({"edition": "event"})               # a saved change cannot unlock what the license fixed
    assert app.settings.get()["edition"] == "friendship" and app.kiosk_state()["edition"] == "friendship"


def test_license_beats_the_installer_lock(booth, fake, tmp_path, monkeypatch):
    srv, app = booth
    lock = tmp_path / "edition.lock"
    lock.write_text("event")
    monkeypatch.setattr(S, "LOCK", lock)
    assert lic(srv)["edition_locked_by"] == "installer"
    activate(srv, fake.add("both", 0))
    st = lic(srv)
    assert (st["edition_locked"], st["edition_locked_by"]) == ("both", "license")


def test_wrong_keys(booth, fake):
    srv, _ = booth
    code, j = activate(srv, "hello")
    assert code == 400 and "does not look like" in j["error"]
    code, j = activate(srv, "RNF-" + "0" * 24)
    assert code == 400 and "Invalid license key" in j["error"]
    code, j = activate(srv, fake.add("both", active=False))
    assert code == 400 and "turned off" in j["error"]
    code, j = jcall(srv, "POST", "/api/admin/license/activate", {"key": 12345})
    assert code == 400


def test_other_booth_and_edited_file(booth, fake):
    srv, app = booth
    k = fake.add("event", 365)
    assert activate(srv, k)[0] == 200
    fake.box["machine"] = "d" * 64
    licensing.forget_cache()
    st = lic(srv)
    assert not st["license"]["licensed"] and "another computer" in st["license"]["message"]
    assert st["edition_locked"] is None
    code, j = activate(srv, k)
    assert code == 400 and "another computer" in j["error"]
    fake.box["machine"] = "c" * 64
    p = Path(licensing.path(app.data_dir))
    d = json.loads(p.read_text()); d["tier"] = "both"; p.write_text(json.dumps(d))
    licensing.forget_cache()
    st = lic(srv)
    assert not st["license"]["licensed"] and "not genuine" in st["license"]["message"]


def test_expiry_refresh_and_remove(booth, fake):
    srv, app = booth
    activate(srv, fake.add("event", 30))
    p = licensing.path(app.data_dir)
    assert not bl.status(licensing.CFG, p, now=time.time() + 31 * 86400, touch=False)["licensed"]
    code, st = jcall(srv, "POST", "/api/admin/license/refresh", {})
    assert code == 200 and st["license"]["licensed"]
    fake.offline = True
    code, j = jcall(srv, "POST", "/api/admin/license/refresh", {})
    assert code == 400 and "internet" in j["error"]
    assert lic(srv)["license"]["licensed"]                 # saved copy keeps working offline
    code, st = jcall(srv, "POST", "/api/admin/license/remove", {})
    assert code == 200 and not st["license"]["licensed"] and not st["license"]["has_file"]
    assert st["edition_locked"] is None


def test_license_routes_need_the_admin_pin(booth):
    srv, _ = booth
    for path in ("/api/admin/license/activate", "/api/admin/license/refresh", "/api/admin/license/remove"):
        code, _h, _p = call(srv, "POST", path, {"key": "x"}, headers={"X-RNF-Token": "wrong"})
        assert code == 401, path


def test_status_is_cached(booth, fake, monkeypatch):
    srv, app = booth
    activate(srv, fake.add("both", 0))
    calls = []
    real = bl.status
    monkeypatch.setattr(bl, "status", lambda *a, **kw: calls.append(1) or real(*a, **kw))
    for _ in range(50):
        app.settings.get()
    assert len(calls) <= 1                                   # the signature is not re-checked on every kiosk poll
