"""AI expense balance (aiwallet.py): prepaid load taken by every paid AI answer, and the supplier PIN that guards it."""
import datetime as dt
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import aispend as S  # noqa: E402
import aiwallet as W  # noqa: E402
from test_aifun import GEM, KEY, bench, fake, mock_on, photo, png_b64, to_review  # noqa: E402,F401
from test_aispend import gem_reply, super_login  # noqa: E402

NOW = dt.datetime(2026, 12, 14, 18, 30)


def wallet(tmp_path):
    return W.Wallet(tmp_path / "w.json", clock=lambda: NOW)


def pic(usd, what="aifun", picture=True):
    return {"what": what, "usd": usd, "picture": picture}


def test_off_until_the_first_load_and_nothing_is_blocked(tmp_path):
    w = wallet(tmp_path)
    assert w.charge(pic(0.05), 60) is None and not w.blocked()
    assert w.public()["on"] is False and w.snapshot()["markup"] == 1.0


def test_load_adds_and_each_paid_answer_takes_its_real_cost(tmp_path):
    w = wallet(tmp_path)
    w.load(100)
    w.load("50")
    assert w.snapshot()["balance_php"] == 150 and w.snapshot()["loaded_php"] == 150 and w.snapshot()["since"] == "2026-12-14"
    assert w.charge(pic(0.04), 64.065) == pytest.approx(0.04 * 64.065, abs=1e-4)
    assert w.charge(pic(0.002, "roast", False), 64.065) == pytest.approx(0.002 * 64.065, abs=1e-4)
    assert w.charge(pic(1.0, "art"), 64.065) is None                       # the supplier's own Art maker pictures
    for bad in (pic(None), pic(True), pic(-1), "x", {"what": "aifun"}):
        assert w.charge(bad, 64.065) is None
    assert w.charge(pic(0.01), 0) is None and w.charge(pic(0.01), "x") is None
    sn = w.snapshot()
    assert sn["charges"] == 2 and sn["pictures"] == 1                       # a roast check is not a picture
    assert sn["balance_php"] == round(150 - 0.042 * 64.065, 2)
    assert sn["php_each"] == round(0.04 * 64.065, 2)
    assert sn["pictures_left"] == int((150 - 0.042 * 64.065) / (0.04 * 64.065))


def test_price_multiplier_and_stop_when_empty(tmp_path):
    w = wallet(tmp_path)
    w.load(10)
    w.set_options(markup=1.5)
    assert w.charge(pic(0.1), 50) == pytest.approx(7.5)
    assert not w.blocked() and w.public()["low"] is False
    w.charge(pic(0.03), 50)                                                  # 2.25 more: 0.25 left of 10 -> low
    assert w.public()["low"] is True and not w.blocked()
    w.charge(pic(0.1), 50)                                                   # a picture already asked for still finishes
    assert w.snapshot()["balance_php"] < 0 and w.blocked() and w.public()["empty"]
    w.set_options(stop_when_empty=False)
    assert not w.blocked() and w.public()["blocked"] is False
    w.set_options(stop_when_empty=True)
    w.load(20)
    assert not w.blocked()
    w.set_options(on=False)
    assert w.charge(pic(1), 50) is None and not w.blocked()


def test_bad_amounts_are_refused(tmp_path):
    w = wallet(tmp_path)
    for bad in (0, -5, "abc", True, float("nan"), 2_000_000, None):
        with pytest.raises(ValueError):
            w.load(bad)
    for bad in (-1, "x", True):
        with pytest.raises(ValueError):
            w.set_balance(bad)
    for bad in (0, 0.01, 101, "x", True):
        with pytest.raises(ValueError):
            w.set_options(markup=bad)
    with pytest.raises(ValueError):
        w.set_options(stop_when_empty="yes")
    assert w.snapshot()["on"] is False and not (tmp_path / "w.json").exists()


def test_set_balance_history_saved_and_client_view_is_short(tmp_path):
    w = wallet(tmp_path)
    w.load(300)
    w.set_options(markup=2)
    w.set_balance(120.5)
    w2 = wallet(tmp_path)                                                    # a restart keeps everything
    sn = w2.snapshot()
    assert sn["balance_php"] == 120.5 and sn["markup"] == 2 and [x.get("set") for x in sn["loads"]] == [120.5, None]
    pub = w2.public()
    assert "markup" not in pub and "used_php" not in pub and "php_each" not in pub
    assert all("after" not in x for x in pub["loads"]) and pub["loads"][0]["set"] == 120.5


def test_broken_file_starts_off(tmp_path):
    (tmp_path / "w.json").write_text("{not json")
    assert wallet(tmp_path).public()["on"] is False
    (tmp_path / "w.json").write_text(json.dumps({"on": "yes", "balance_php": "lots", "markup": 1000, "loads": 5}))
    w = wallet(tmp_path)
    assert w.snapshot()["on"] is False and w.snapshot()["balance_php"] == 0 and w.snapshot()["markup"] == 1.0


def test_the_cost_ledger_feeds_the_balance_and_never_breaks_on_it(tmp_path):
    led = S.Spend(tmp_path / "s.json")
    w = wallet(tmp_path)
    w.load(100)
    led.on_add = lambda e: w.charge(e, 50)
    led.add(what="aifun", provider="gemini", model="gemini-3.1-flash-image", usage={"out_image": 1000}, picture=True)
    assert w.snapshot()["balance_php"] == round(100 - 0.06 * 50, 2)
    led.on_add = lambda e: 1 / 0
    assert led.add(what="aifun", provider="gemini", model="gemini-3.1-flash-image", usage={"out_image": 1}, picture=True)


def test_booth_takes_each_ai_picture_from_the_load_and_pauses_when_empty(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_provider": "gemini", "aifun_usd_php": 64.0})
    b.aifun_key.set(KEY, "gemini")
    st.update({"aifun_enabled": True})
    b.aifun_base_url = fake.url
    fake.reply[GEM] = gem_reply()
    b.ai_wallet.load(5)
    assert b.aifun_ready() and b.ai_load_ok()
    to_review(b)
    assert b.state == "review"
    cost = b.ai_spend.d["recent"][0]["usd"] * 64.0
    assert b.ai_wallet.snapshot()["balance_php"] == round(5 - cost, 2)
    b.end()
    b.ai_wallet.set_balance(0)
    assert not b.ai_load_ok() and not b.aifun_ready() and not b.aifun_visible()
    st.update({"smart_roast": True, "vision_provider": "openai"})
    b.vision_key.set("sk-test-" + "x" * 30, "openai")
    assert not b._vision_ready(st.get())                                     # the normal jokes print
    st.update({"picture_mode": "online", "online_pay": "own_key"})
    assert not b.look_pay_ready(st.get()) and "load is used up" in b.look_why_offline(st.get())
    mock_on(st)
    assert b.aifun_ready()                                                   # the free test service is never paused
    b.ai_wallet.set_options(stop_when_empty=False)
    st.update({"aifun_provider": "gemini"})
    assert b.aifun_ready() and b._vision_ready(st.get())


def test_supplier_pin_guards_the_load_and_the_cost(tmp_path):
    from test_kiosk import PIN, close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        assert c.j("POST", "/api/admin/super/status", {})[0] == 401         # admin login first
        c.login()
        assert c.j("POST", "/api/admin/super/status", {})[1] == {"has_pin": False, "ok": False}
        assert c.j("POST", "/api/admin/super/setpin", {"new": PIN})[0] == 400        # not the admin PIN
        assert c.j("POST", "/api/admin/super/wallet", {"load_php": 500})[0] == 403
        sup = super_login(c, "246813")
        assert c.j("POST", "/api/admin/super/status", {}, headers=sup)[1]["ok"] is True
        code, sc = c.j("POST", "/api/admin/super/wallet", {"load_php": 500, "markup": 1.25}, headers=sup)
        assert code == 200 and sc["wallet"]["balance_php"] == 500 and sc["wallet"]["markup"] == 1.25
        st = c.j("GET", "/api/admin/state")[1]
        assert st["wallet"]["balance_php"] == 500 and "markup" not in st["wallet"]
        assert c.j("POST", "/api/admin/super/wallet", {"load_php": -1}, headers=sup)[0] == 400
        # a wrong supplier PIN is refused with 403, so the admin stays logged in
        assert c.j("POST", "/api/admin/super/login", {"pin": "999999"})[0] == 403
        assert c.j("GET", "/api/admin/state")[0] == 200
        # changing the supplier PIN needs the current one
        assert c.j("POST", "/api/admin/super/setpin", {"new": "135246"})[0] == 400
        assert c.j("POST", "/api/admin/super/setpin", {"new": "135246", "old": "000000"}, headers=sup)[0] == 400
        code, r = c.j("POST", "/api/admin/super/setpin", {"new": "135246", "old": "246813"}, headers=sup)
        assert code == 200
        sup = {"X-RNF-Super": r["token"]}
        # the admin log out also ends the supplier session
        c.j("POST", "/api/admin/logout", {}, headers=sup)
        c.token = c.app.auth.login(PIN)
        assert c.j("POST", "/api/admin/super/cost", {}, headers=sup)[0] == 403
        assert c.j("POST", "/api/admin/super/nothing", {}, headers=sup)[0] == 404
    finally:
        close(c)
