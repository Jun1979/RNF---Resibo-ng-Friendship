"""Real AI cost: token counts read from each answer, priced at the list rates, kept per day and per call.
Only a local fake server is used, never the real services."""
import datetime as dt
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import aispend as S  # noqa: E402
from test_aifun import GEM, KEY, bench, fake, mock_on, photo, png_b64, to_review  # noqa: E402,F401


def gem_reply(prompt=1290, image_in=1290, thoughts=300, out_image=747, text_out=0, picture=True):
    parts = [{"inlineData": {"mimeType": "image/png", "data": png_b64()}}] if picture else [{"text": "I can't make that."}]
    cand = out_image + text_out
    details = [{"modality": "IMAGE", "tokenCount": out_image}] + ([{"modality": "TEXT", "tokenCount": text_out}] if text_out else [])
    return {"candidates": [{"content": {"parts": parts}}],
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": cand, "thoughtsTokenCount": thoughts,
                              "promptTokensDetails": [{"modality": "TEXT", "tokenCount": prompt - image_in},
                                                      {"modality": "IMAGE", "tokenCount": image_in}],
                              "candidatesTokensDetails": details}}


def test_list_rates_give_googles_per_picture_prices():
    """The rates must reproduce Google's own per-picture numbers for the picture part alone."""
    one = lambda model, n: S.cost_usd(model, {"out_image": n})
    assert one("gemini-3.1-flash-image", 747) == pytest.approx(0.045, abs=0.0005)     # 0.5K
    assert one("gemini-3.1-flash-image", 1120) == pytest.approx(0.067, abs=0.0005)    # 1K
    assert one("gemini-2.5-flash-image", 1290) == pytest.approx(0.039, abs=0.0005)
    assert one("gemini-3-pro-image", 1120) == pytest.approx(0.134, abs=0.0005)
    assert S.rates_for("gemini-3.1-flash-image-preview") == S.RATES["gemini-3.1-flash-image"]
    assert S.rates_for("gemini-3.1-flash-lite-image") == S.RATES["gemini-3.1-flash-lite-image"]   # not the longer flash one
    assert S.rates_for("some-new-model") is None and S.cost_usd("some-new-model", {"out_image": 5}) is None


def test_usage_is_read_from_each_answer_shape():
    u = S.usage_of(gem_reply(prompt=1500, image_in=1290, thoughts=310, out_image=747, text_out=12), "gemini")
    assert u == {"in_text": 210, "in_image": 1290, "out_text": 322, "out_image": 747}
    # no modality details: the answer of a picture model is the picture
    assert S.usage_of({"usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 747}}, "gemini") == \
        {"in_text": 100, "in_image": 0, "out_text": 0, "out_image": 747}
    assert S.usage_of({"usage": {"total_input_tokens": 90, "total_output_tokens": 747, "total_thought_tokens": 40}}, "gemini") == \
        {"in_text": 90, "in_image": 0, "out_text": 40, "out_image": 747}
    o = {"usage": {"input_tokens": 400, "output_tokens": 1056, "input_tokens_details": {"text_tokens": 60, "image_tokens": 340}}}
    assert S.usage_of(o, "openai") == {"in_text": 60, "in_image": 340, "out_text": 0, "out_image": 1056}
    for bad in ({}, {"usageMetadata": "x"}, {"usageMetadata": {"promptTokenCount": "lots"}}, None, [1]):
        assert S.usage_of(bad, "gemini") is None
    assert S.usage_of({"usageMetadata": {"promptTokenCount": -5, "candidatesTokenCount": 10**12}}, "gemini") is None


def test_thinking_and_photo_tokens_are_counted(fake, tmp_path):
    """The real price of one 0.5K picture is more than Google's per-picture number: photo in, words in, thinking."""
    ledger = S.Spend(tmp_path / "ai_spend.json")
    A.LEDGER = ledger
    try:
        fake.reply[GEM] = gem_reply(prompt=1500, image_in=1290, thoughts=300, out_image=747)
        res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url, size="512")
        assert res.image is not None, res.error
        want = (1500 * 0.50 + 300 * 3.00 + 747 * 60.0) / 1e6
        assert res.cost["usd"] == pytest.approx(want) and want > 0.045
        assert res.cost["model"] == "gemini-3.1-flash-image" and res.cost["picture"] is True
        assert S.words(res.cost, 60) == f"P{want * 60:.2f} (1,500 in, 300 thinking/text, 747 picture tokens)"
        sm = ledger.summary(60)
        assert sm["today"]["pictures"] == 1 and sm["today"]["php"] == round(want * 60, 2)
        assert sm["month_by_kind"]["aifun"]["calls"] == 1 and sm["recent"][0]["out_image"] == 747
        # kept on disk, numbers only, and read back by a new booth
        raw = (tmp_path / "ai_spend.json").read_text()
        assert KEY not in raw and "base64" not in raw and len(raw) < 5000
        assert S.Spend(tmp_path / "ai_spend.json").summary(60)["today"]["calls"] == 1
    finally:
        A.LEDGER = None


def test_refused_calls_cost_nothing_but_a_no_picture_answer_is_billed(fake, tmp_path):
    ledger = S.Spend(tmp_path / "s.json")
    A.LEDGER = ledger
    try:
        fake.status[GEM] = 429
        res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
        assert res.image is None and res.cost is None and ledger.summary(60)["today"]["calls"] == 0
        fake.status[GEM] = 200
        fake.reply[GEM] = gem_reply(out_image=0, text_out=20, thoughts=200, picture=False)
        res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
        assert res.image is None and res.cost["usd"] > 0 and res.cost["picture"] is False
        t = ledger.summary(60)["today"]
        assert t["calls"] == 1 and t["pictures"] == 0 and t["php_each"] is None
        # the offline test picture is free and not listed
        res = A.generate(photo(), "P", provider="mock", key="")
        assert res.image is not None and res.cost is None and ledger.summary(60)["today"]["calls"] == 1
    finally:
        A.LEDGER = None


def test_unknown_model_keeps_tokens_but_no_pesos(fake, tmp_path):
    ledger = S.Spend(tmp_path / "s.json")
    A.LEDGER = ledger
    try:
        fake.reply["/v1/models/gemini-9-image:generateContent"] = gem_reply()
        res = A.generate(photo(), "P", provider="gemini", key=KEY, model="gemini-9-image", timeout=5, base_url=fake.url)
        assert res.image is not None and res.cost["usd"] is None
        assert S.words(res.cost, 60).startswith("price unknown")
        t = ledger.summary(60)["today"]
        assert t["unpriced"] == 1 and t["php"] == 0 and t["out_image"] == 747
    finally:
        A.LEDGER = None


def test_days_months_and_history_limits(tmp_path):
    led = S.Spend(tmp_path / "s.json")
    u = {"in_text": 100, "in_image": 1000, "out_text": 200, "out_image": 747}
    day1, day2, other = dt.datetime(2026, 12, 1, 9), dt.datetime(2026, 12, 14, 9), dt.datetime(2026, 11, 30, 23)
    led.add(what="aifun", provider="gemini", model="gemini-3.1-flash-image", usage=u, picture=True, now=day1)
    led.add(what="look", provider="gemini", model="gemini-3.1-flash-image", usage=u, picture=True, now=day2)
    led.add(what="test", provider="gemini", model="gemini-3.1-flash-image", usage=u, picture=False, now=day2)
    led.add(what="aifun", provider="gemini", model="gemini-3.1-flash-image", usage=u, picture=True, now=other)
    sm = led.summary(64.0, today=dt.date(2026, 12, 14))
    each = S.cost_usd("gemini-3.1-flash-image", u)
    assert sm["today"]["calls"] == 2 and sm["today"]["pictures"] == 1
    assert sm["month"]["calls"] == 3 and sm["month"]["php"] == round(3 * each * 64, 2)
    assert sm["month"]["php_each"] == round(3 * each * 64 / 2, 2)               # a no-picture call still costs
    assert set(sm["month_by_kind"]) == {"aifun", "look", "test"} and sm["month_name"] == "December 2026"
    for i in range(S.KEEP_RECENT + 5):
        led.add(what="aifun", provider="gemini", model="x", usage=u, picture=True, now=dt.datetime(2025, 1, 1) + dt.timedelta(days=i))
    assert len(led.d["recent"]) == S.KEEP_RECENT
    for i in range(S.KEEP_DAYS + 10):
        led.add(what="weird", provider="gemini", model="x", usage=u, picture=True, now=dt.datetime(2022, 1, 1) + dt.timedelta(days=i))
    assert len(led.d["days"]) <= S.KEEP_DAYS and led.d["recent"][0]["what"] == "aifun"     # unknown part named as AI Photo Fun
    led.clear()
    assert led.summary(64)["month"]["calls"] == 0 and json.loads((tmp_path / "s.json").read_text()) == {"days": {}, "recent": []}


def test_broken_file_starts_empty(tmp_path):
    (tmp_path / "s.json").write_text("{not json")
    assert S.Spend(tmp_path / "s.json").summary(60)["today"]["calls"] == 0
    (tmp_path / "s.json").write_text(json.dumps({"days": [], "recent": 3}))
    assert S.Spend(tmp_path / "s.json").summary(60)["month"]["calls"] == 0


def test_booth_turn_logs_its_real_cost(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_provider": "gemini", "aifun_usd_php": 64.0})
    b.aifun_key.set(KEY, "gemini")
    st.update({"aifun_enabled": True})
    b.aifun_base_url = fake.url
    fake.reply[GEM] = gem_reply()
    to_review(b)
    assert b.state == "review"
    assert b.aifun_log[0]["cost"].startswith("P") and "747 picture tokens" in b.aifun_log[0]["cost"]
    sm = b.ai_spend.summary(64.0)
    assert sm["today"]["pictures"] == 1 and sm["month_by_kind"]["aifun"]["pictures"] == 1
    assert (d / "ai_spend.json").exists()


def super_login(c, pin="246813"):
    """Make the supplier PIN (needs the admin login first) and keep its token as a header."""
    code, r = c.j("POST", "/api/admin/super/setpin", {"new": pin})
    assert code == 200
    return {"X-RNF-Super": r["token"]}


def test_admin_shows_and_clears_the_cost(tmp_path, fake):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        c.app.booth.aifun_base_url = fake.url
        c.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "gemini"})
        c.j("POST", "/api/admin/settings", {"aifun_provider": "gemini", "aifun_usd_php": 1.0})
        assert c.app.settings.get()["aifun_usd_php"] == 64.065          # the client's admin cannot change the rate
        fake.reply[GEM] = gem_reply()
        code, r = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 200 and "cost" not in r
        st = c.j("GET", "/api/admin/state")[1]
        assert "spend" not in st["aifun"] and "cost" not in st["aifun"]["log"][0] and "meter" not in st["vision"]
        assert c.j("POST", "/api/admin/super/cost", {})[0] == 403                  # admin login alone is not enough
        assert c.j("POST", "/api/admin/aifun/spend_clear", {})[0] == 404          # the old place is gone
        sup = super_login(c)
        code, sc = c.j("POST", "/api/admin/super/prices", {"usd_php": 50.0}, headers=sup)
        assert code == 200 and c.app.settings.get()["aifun_usd_php"] == 50.0
        sp = sc["spend"]
        assert sp["today"]["calls"] == 1 and sp["month_by_kind"]["test"]["pictures"] == 1 and sp["usd_php"] == 50.0
        assert sp["recent"][0]["php"] == round(sp["recent"][0]["usd"] * 50, 2)
        assert c.j("POST", "/api/admin/super/spend_clear", {}, token=False, headers=sup)[0] == 401   # admin login too
        code, sc = c.j("POST", "/api/admin/super/spend_clear", {}, headers=sup)
        assert code == 200 and sc["spend"]["month"]["calls"] == 0
    finally:
        close(c)


def test_roast_checks_stay_out_of_the_per_picture_average(tmp_path):
    s = S.Spend(tmp_path / "s.json")
    now = dt.datetime(2026, 12, 14, 10)
    s.add(what="aifun", provider="gemini", model="gemini-3.1-flash-image", usage={"out_image": 1000}, picture=True, now=now)
    s.add(what="roast", provider="openai", model="gpt-6.1-terra", usage={"in_text": 1000, "out_text": 200},
          picture=False, now=now, usd=0.002)
    for bad in (True, "x", -1, 5000):                        # a bad price falls back to the list (none for text models)
        assert s.add(what="roast", provider="openai", model="gpt-6.1-terra", usage={"in_text": 5}, picture=False,
                     now=now, usd=bad)["usd"] is None
    sm = s.summary(50.0, today=now.date())
    assert sm["today"]["usd"] == pytest.approx(0.06 + 0.002)
    assert sm["today"]["php_each"] == round(0.06 * 50, 2)    # the roast check is not a picture
    assert sm["roast_today"]["calls"] == 5 and sm["roast_today"]["php_per_call"] == round(0.002 * 50 / 5, 2)
    assert sm["month_by_kind"]["roast"]["pictures"] == 0 and "roast" in sm["no_picture_kinds"]
    assert sm["recent"][0]["what"] == "roast" and sm["kinds"]["roast"] == "Smart roast"
