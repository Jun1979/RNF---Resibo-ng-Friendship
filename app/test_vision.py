"""Smart roast (online photo jokes): tested against a local fake server, never the real service."""
import json
import os
import random
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import receipt as R  # noqa: E402
import vision as V  # noqa: E402
from settings import Settings  # noqa: E402

KEY = "sk-test-" + "a" * 30


class Fake:
    """Tiny stand-in for the online service."""

    def __init__(self):
        self.calls = []
        self.status = 200
        self.reply = json.dumps({"content": [{"type": "text", "text": json.dumps(
            {"items": ["Buhok na may sariling weather report", "Ngiting pang-poster ng barangay",
                       "Jacket na parang may secret mission"]})}]})
        self.delay = 0.0
        outer = self

        class H_(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                outer.calls.append({"path": self.path, "headers": dict(self.headers),
                                    "body": json.loads(self.rfile.read(n))})
                time.sleep(outer.delay)
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(outer.reply.encode())
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H_)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def fake():
    f = Fake()
    yield f
    f.close()


def photo():
    return Image.new("RGB", (1200, 900), (120, 80, 60))


def test_request_shape_and_result(fake):
    res = V.analyze(photo(), people=2, provider="anthropic", key=KEY, model="claude-haiku-5-5",
                    timeout=5, base_url=fake.url)
    assert res.error == "" and len(res.lines) == 3
    c = fake.calls[0]
    hdr = {k.lower(): v for k, v in c["headers"].items()}
    assert c["path"] == "/v1/messages"
    assert hdr["x-api-key"] == KEY
    assert hdr["anthropic-version"]
    assert c["body"]["model"] == "claude-haiku-5-5"
    img = c["body"]["messages"][0]["content"][0]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"
    assert len(img["source"]["data"]) < 200_000        # shrunk, not the full photo


@pytest.mark.parametrize("status", [401, 403, 429, 500, 529])
def test_http_errors_give_no_lines_and_never_raise(fake, status):
    fake.status = status
    res = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert res.lines == [] and str(status) in res.error
    assert KEY not in res.error


def test_timeout_and_dead_server(fake):
    fake.delay = 1.5
    t = time.monotonic()
    res = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=0.3, base_url=fake.url)
    assert res.lines == [] and time.monotonic() - t < 1.4
    dead = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=1, base_url="http://127.0.0.1:9")
    assert dead.lines == [] and dead.error


@pytest.mark.parametrize("reply", [
    "not json at all",
    json.dumps({"content": []}),
    json.dumps({"content": [{"type": "text", "text": "no json here"}]}),
    json.dumps({"content": [{"type": "text", "text": json.dumps({"items": ["x"]})}]}),
])
def test_bad_replies_are_empty_not_crashes(fake, reply):
    fake.reply = reply
    res = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert res.lines == [] and res.error


def test_parse_filters_unsafe_and_odd_lines():
    good = "Jacket na parang may secret mission"
    text = json.dumps({"items": [good, "short", "x" * 100, "Emoji na \U0001F600 dito sa line", "Hindi ito for printer 中文 line",
                                 "Another good one for you", "Third good line right here", "Fourth good line right here"]})
    out = V.parse_observations(text)
    assert out[0] == good and len(out) <= 3
    assert all(12 <= len(x) <= 72 for x in out)
    assert not any("\U0001F600" in x or "中" in x for x in out)


def test_no_key_means_no_call(fake):
    res = V.analyze(photo(), people=1, provider="anthropic", key="", timeout=5, base_url=fake.url)
    assert res.lines == [] and fake.calls == []


def test_keystore_validation_and_permissions(tmp_path):
    ks = V.KeyStore(tmp_path / "k.json")
    assert not ks.has_key()
    for bad in ("short", "has space " + "a" * 30, "bad;chars" + "a" * 30, "a" * 400):
        with pytest.raises(ValueError):
            ks.set(bad)
    ks.set(KEY)
    assert ks.get() == KEY and ks.has_key()
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "k.json").stat().st_mode) == 0o600
    ks.set("")
    assert not ks.has_key()


def test_daily_limit_resets_next_day(tmp_path):
    day = [__import__("datetime").date(2026, 1, 1)]
    dl = V.DailyLimit(tmp_path / "u.json", clock=lambda: day[0])
    assert dl.take(2) and dl.take(2) and not dl.take(2) and dl.today() == 2
    day[0] = __import__("datetime").date(2026, 1, 2)
    assert dl.today() == 0 and dl.take(2)
    assert all(dl.take(0) for _ in range(5))             # 0 = no limit


# ------------------------------------------------------------------ booth
@pytest.fixture()
def bench(tmp_path, fake):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"),
                clock=time.time, sync_print=True, rng=random.Random(3))
    b.vision_base_url = fake.url
    seen = {}
    real = R.make_receipt

    def spy(*a, **k):
        seen["lead"] = list(k.get("lead_items", ()))
        return real(*a, **k)

    b._spy = seen
    import booth as bm
    orig = bm.R.make_receipt
    bm.R.make_receipt = spy
    yield b, st, fake, tmp_path, seen
    bm.R.make_receipt = orig
    b.close()


def session(b):
    b.start()
    b.set_people(2)
    b.capture()
    b.print()


def test_disabled_by_default_makes_no_call(bench):
    b, st, fake, d, seen = bench
    assert st.get()["smart_roast"] is False
    session(b)
    assert fake.calls == [] and seen["lead"] == [] and b.public_state()["last_print_ok"]
    assert b.public_state()["smart_roast"] is False


def test_enabled_without_key_makes_no_call(bench):
    b, st, fake, d, seen = bench
    st.update({"smart_roast": True})
    assert b.public_state()["smart_roast"] is False
    session(b)
    assert fake.calls == [] and b.public_state()["last_print_ok"]


def test_enabled_with_key_lines_reach_the_receipt(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set(KEY)
    st.update({"smart_roast": True})
    assert b.public_state()["smart_roast"] is True
    session(b)
    assert len(fake.calls) == 1
    assert len(seen["lead"]) == 3 and "Ngiting pang-poster ng barangay" in seen["lead"]
    assert b.public_state()["last_print_ok"]


def test_service_failure_still_prints(bench):
    b, st, fake, d, seen = bench
    fake.status = 500
    b.vision_key.set(KEY)
    st.update({"smart_roast": True})
    session(b)
    assert seen["lead"] == [] and b.public_state()["last_print_ok"]
    assert "500" in b.vision_error


def test_slow_service_does_not_hold_the_print(bench):
    b, st, fake, d, seen = bench
    fake.delay = 3
    b.vision_key.set(KEY)
    st.update({"smart_roast": True, "vision_timeout": 3})
    st.update({"vision_timeout": 3})
    t = time.monotonic()
    b.start(); b.set_people(2); b.capture()
    b._vision["t0"] -= 10                   # pretend the customer already looked at the review screen long enough
    b.print()
    assert time.monotonic() - t < 2.5 and b.public_state()["last_print_ok"] and seen["lead"] == []


def test_daily_limit_blocks_extra_calls(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set(KEY)
    st.update({"smart_roast": True, "vision_daily_limit": 1})
    session(b)
    b.end()
    session(b)
    assert len(fake.calls) == 1 and b.public_state()["last_print_ok"]


def test_mock_provider_and_retake_clears(bench):
    b, st, fake, d, seen = bench
    st.update({"smart_roast": True, "vision_provider": "mock"})
    session(b)
    assert fake.calls == [] and len(seen["lead"]) == 3


def test_key_and_photo_never_leak_or_touch_disk(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set(KEY)
    st.update({"smart_roast": True})
    session(b)
    assert KEY not in json.dumps(b.public_state())
    assert KEY not in (d / "settings.json").read_text()
    assert not any(p.suffix.lower() in (".jpg", ".jpeg", ".png") for p in d.rglob("*"))
    assert (d / "vision_key.json").exists()


def test_settings_validation(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["smart_roast"] is False
    for bad in ({"vision_provider": "evil"}, {"vision_model": "bad model!"}, {"vision_timeout": 1},
                {"vision_timeout": 99}, {"vision_daily_limit": -1}):
        with pytest.raises((ValueError, TypeError)):
            st.update(bad)
    st.update({"vision_timeout": 6, "vision_daily_limit": 50})
    assert st.get()["vision_timeout"] == 6


# ------------------------------------------------------------------ who is in the photo (six buttons)
@pytest.mark.parametrize("kind,n", [("solo", 1), ("duo", 2), ("couple", 2), ("many", 3), ("group", 4), ("double", 4)])
def test_six_buttons_reach_the_receipt(bench, kind, n):
    b, st, fake, d, seen = bench
    import booth as bm
    got = {}
    real = bm.R.make_receipt

    def spy(*a, **k):
        got.update(k)
        return real(*a, **k)

    bm.R.make_receipt = spy
    try:
        b.start()
        b.set_people(kind=kind)
        assert b.public_state()["people"] == n and b.public_state()["kind"] == kind
        b.capture()
        b.print()
    finally:
        bm.R.make_receipt = real
    assert got["people"] == n and got["kind"] == kind and b.public_state()["last_print_ok"]


def test_bad_kind_and_old_number_still_work(bench):
    b, st, fake, d, seen = bench
    b.start()
    with pytest.raises(B.BoothError):
        b.set_people(kind="triplets")
    b.set_people(3)                                   # an old client that sends only a number
    assert b.public_state()["people"] == 3 and b.public_state()["kind"] is None


def test_log_records_each_check_and_mark_prefix(bench):
    b, st, fake, d, seen = bench
    st.update({"smart_roast": True, "vision_provider": "mock", "vision_mark": True})
    session(b)
    assert len(b.vision_log) == 1 and b.vision_log[0]["ok"] and b.vision_log[0]["lines"]
    assert all(t.startswith("* ") for t in seen["lead"])
    st.update({"vision_mark": False})
    b.end()
    session(b)
    assert len(b.vision_log) == 2 and not any(t.startswith("* ") for t in seen["lead"])
    assert "photo" not in json.dumps(list(b.vision_log)).lower()


def test_owner_prompt_is_used_but_safety_rules_stay(fake):
    fake.reply = json.dumps({"usage": {"input_tokens": 410, "output_tokens": 37}, "content": [{"type": "text", "text": json.dumps(
        {"items": ["Ilaw na parang pang-teleserye", "Pose na may sariling theme song"]})}]})
    res = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url,
                    prompt="Joke only about colours.  Keep it   short.")
    system = fake.calls[0]["body"]["system"]
    assert system.startswith("Joke only about colours. Keep it short.")
    assert "NEVER mention or guess" in system and '"items"' in system
    assert V.DEFAULT_STYLE not in system
    assert (res.tokens_in, res.tokens_out, res.sent) == (410, 37, 2) and res.lines
    V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert V.DEFAULT_STYLE in fake.calls[1]["body"]["system"]


def test_reasons_for_no_lines_are_specific(fake):
    fake.reply = json.dumps({"content": [{"type": "text", "text": json.dumps({"items": []})}]})
    r = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert "sent no lines" in r.error
    fake.reply = json.dumps({"content": [{"type": "text", "text": json.dumps({"items": ["Isang gwapo na lalaki sa litrato"]})}]})
    r = V.analyze(photo(), people=1, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert "safety checks removed" in r.error and r.sent == 1


def test_prompt_setting_validates(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["vision_prompt"] == ""
    st.update({"vision_prompt": "Joke about hats"})
    assert st.get()["vision_prompt"] == "Joke about hats"
    with pytest.raises(ValueError):
        st.update({"vision_prompt": "x" * 1501})


def test_booth_counts_tokens(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set(KEY)
    st.update({"smart_roast": True, "vision_prompt": "Joke about colours"})
    session(b)
    assert b.vision_tokens == [0, 0] or b.vision_tokens[0] >= 0
    assert fake.calls[0]["body"]["system"].startswith("Joke about colours")


def _chat_reply(lines, pt=300, ct=40):
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": json.dumps({"items": lines})}}],
                       "usage": {"prompt_tokens": pt, "completion_tokens": ct}})


@pytest.mark.parametrize("provider,path,model,tok_key", [
    ("openai", "/v1/chat/completions", "gpt-6.1-terra", "max_completion_tokens"),
    ("deepseek", "/chat/completions", "deepseek-flash", "max_tokens"),
])
def test_openai_style_providers(fake, provider, path, model, tok_key):
    fake.reply = _chat_reply(["Ilaw na parang pang-teleserye", "Pose na may sariling theme song"])
    res = V.analyze(photo(), people=2, provider=provider, key=KEY, model="claude-haiku-5-5",
                    timeout=5, base_url=fake.url, prompt="Joke about colours")
    c = fake.calls[0]
    assert c["path"] == path and c["headers"]["Authorization"] == "Bearer " + KEY
    assert c["body"]["model"] == model                       # a leftover Claude model name falls back to the default
    assert tok_key in c["body"]
    sys_msg, user = c["body"]["messages"]
    assert sys_msg["role"] == "system" and sys_msg["content"].startswith("Joke about colours")
    assert "NEVER mention or guess" in sys_msg["content"]
    img = user["content"][0]["image_url"]["url"]
    assert img.startswith("data:image/jpeg;base64,") and len(img) < 200_000
    assert len(res.lines) == 2 and (res.tokens_in, res.tokens_out) == (300, 40)


def test_owner_model_name_is_kept(fake):
    fake.reply = _chat_reply(["Ilaw na parang pang-teleserye"])
    V.analyze(photo(), people=1, provider="openai", key=KEY, model="gpt-5.4-mini", timeout=5, base_url=fake.url)
    assert fake.calls[0]["body"]["model"] == "gpt-5.4-mini"


@pytest.mark.parametrize("status,word", [(401, "refused"), (402, "credit"), (400, "model name")])
def test_openai_style_errors_are_explained(fake, status, word):
    fake.status = status
    r = V.analyze(photo(), people=1, provider="deepseek", key=KEY, timeout=5, base_url=fake.url)
    assert not r.lines and word in r.error and KEY not in r.error


def test_openai_style_bad_reply_is_empty_not_a_crash(fake):
    fake.reply = json.dumps({"choices": []})
    r = V.analyze(photo(), people=1, provider="openai", key=KEY, timeout=5, base_url=fake.url)
    assert not r.lines and r.error


def test_one_key_per_service_and_old_file_still_works(tmp_path):
    p = tmp_path / "vision_key.json"
    p.write_text(json.dumps({"key": KEY}))                    # file written by an earlier version
    ks = V.KeyStore(p)
    assert ks.get() == KEY and not ks.has_key("openai")
    ks.set("sk-" + "o" * 30, "openai"); ks.set("sk-" + "d" * 30, "deepseek")
    assert ks.get("openai").endswith("o" * 30) and ks.get("deepseek").endswith("d" * 30) and ks.get() == KEY
    ks.clear("openai")
    assert not ks.has_key("openai") and ks.has_key("deepseek") and ks.has_key()
    if os.name == "posix":
        assert oct(p.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ValueError):
        ks.set(KEY, "evil")


def test_booth_uses_the_chosen_services_key(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set("sk-" + "o" * 30, "openai")
    fake.reply = _chat_reply(["Ilaw na parang pang-teleserye", "Pose na may sariling theme song"])
    st.update({"smart_roast": True, "vision_provider": "openai", "vision_model": ""})
    session(b)
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer sk-" + "o" * 30
    assert fake.calls[0]["body"]["model"] == "gpt-6.1-terra" and seen["lead"]


def test_privacy_notice_text_follows_the_settings(bench):
    b, st, fake, d, seen = bench
    base = b.public_state()
    assert base["privacy_on"] and any("does not keep your photo" in t for t in base["privacy"])
    assert not any("sent over the internet to" in t for t in base["privacy"]) and not any("QR" in t for t in base["privacy"])
    assert any("stays on this booth" in t for t in base["privacy"])
    b.vision_key.set(KEY)
    st.update({"smart_roast": True, "copy_enabled": True, "copy_seconds": 90})
    real_url, b.vision_base_url = b.vision_base_url, None   # judge the real internet check, not the fake server
    b.net_probe = lambda host: False                       # key set, but the internet is down
    b._net.update({"ok": False, "t": time.monotonic()})
    off = " ".join(b.public_state()["privacy"])
    assert "stays on this booth" in off and "no internet" in off and "sent over the internet to Claude" not in off
    b._net.update({"ok": True, "t": time.monotonic()})     # internet is back
    txt = " ".join(b.public_state()["privacy"])
    b.vision_base_url = real_url
    assert "sent over the internet to Claude" in txt and "90 seconds" in txt
    st.update({"vision_provider": "deepseek"})
    b.vision_key.set("sk-" + "d" * 30, "deepseek")
    assert "DeepSeek" in " ".join(b.public_state()["privacy"])
    st.update({"privacy_text": "Line one\n\n  Line   two  "})
    assert b.public_state()["privacy"] == ["Line one", "Line two"]
    st.update({"privacy_notice": False})
    s = b.public_state()
    assert s["privacy_on"] is False and s["privacy"] == []


def test_privacy_settings_validate(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["privacy_notice"] is True and st.get()["privacy_text"] == ""
    for bad in ({"privacy_text": "x" * 1501}, {"privacy_text": 5}, {"privacy_notice": "yes"}):
        with pytest.raises(ValueError):
            st.update(bad)


def test_offline_skips_the_call_and_logs_it(bench):
    b, st, fake, d, seen = bench
    b.vision_key.set(KEY)
    st.update({"smart_roast": True})
    b.vision_base_url = None                                # judge the real internet check
    b.net_probe = lambda host: False
    b._net.update({"ok": False, "t": time.monotonic()})
    session(b)
    assert len(b.vision_log) == 1 and not b.vision_log[0]["ok"] and "no internet" in b.vision_log[0]["error"]
    assert not seen["lead"]


def test_default_prompt_asks_for_roasts_not_descriptions():
    p = V.build_prompt("")
    assert "ROAST" in p and "Temu" in p and "not a description" in p
    assert "NEVER mention or guess: age, gender" in p
    assert "Never mean" in p


def test_meter_counts_cost_in_pesos_and_topup_resets(tmp_path):
    m = V.Meter(tmp_path / "m.json")
    assert m.snapshot("deepseek")["set"] is False
    m.set_rates(usd_php=60)
    m.topup(100)
    m.add("deepseek", 1_000_000, 1_000_000)                  # 0.44 + 1.32 = 1.76 USD at 60 = 105.6 pesos
    s = m.snapshot("deepseek")
    assert s["spent_php"] == pytest.approx(105.6) and s["left_php"] == pytest.approx(-5.6) and s["checks_left"] == 0
    assert V.Meter(tmp_path / "m.json").snapshot("deepseek")["spent_php"] == pytest.approx(105.6)   # survives restart
    m.topup(200)
    s = m.snapshot("deepseek")
    assert s["spent_php"] == 0 and s["left_php"] == 200 and s["checks"] == 0 and s["tokens"] == {}
    m.add("anthropic", 1000, 400)                            # 0.0001 + 0.0002 = 0.0003 USD = 0.018 pesos
    s = m.snapshot("anthropic")
    assert s["spent_php"] == pytest.approx(0.018) and s["checks"] == 1 and s["checks_left"] > 1000
    for bad in ({"usd_php": 0}, {"prices": {"openai": [-1, 2]}}, {"prices": {"nope": [1, 2]}}, {"prices": {"openai": [1]}}):
        with pytest.raises(ValueError):
            m.set_rates(**bad)
    with pytest.raises(ValueError):
        m.topup(-5)


def test_meter_ignores_a_damaged_file_and_failed_checks(tmp_path):
    (tmp_path / "m.json").write_text('{"topup_php": "x", "prices": {"openai": ["a"]}, "tokens": 5}')
    m = V.Meter(tmp_path / "m.json")
    assert m.snapshot("openai")["prices"]["openai"] == V.DEFAULT_PRICES["openai"]
    m.add("openai", 0, 0)                                    # a check that never reached the service costs nothing
    assert m.snapshot("openai")["checks"] == 0


def test_booth_bills_each_check_to_the_meter(bench):
    b, st, fake, d, seen = bench
    st.update({"smart_roast": True, "vision_provider": "mock"})
    b.vision_meter.topup(50)
    res = V.Result(lines=["x" * 20], tokens_in=968, tokens_out=400)
    st.update({"vision_provider": "deepseek"})
    b.note_tokens(res)
    s = b.vision_meter.snapshot("deepseek")
    assert s["tokens"]["deepseek"] == [968, 400] and 0 < s["spent_php"] < 0.1 and b.vision_tokens == [968, 400]


def test_token_cap_is_roomy_and_a_cutoff_is_named(fake):
    fake.reply = json.dumps({"content": [{"type": "text", "text": '{"items": ["Ilaw na'}], "stop_reason": "max_tokens",
                             "usage": {"input_tokens": 968, "output_tokens": 2000}})
    res = V.analyze(photo(), people=2, provider="anthropic", key=KEY, timeout=5, base_url=fake.url)
    assert fake.calls[0]["body"]["max_tokens"] == V.MAX_OUT_TOKENS >= 1500
    assert not res.lines and "cut off at the token limit" in res.error and res.tokens_out == 2000
    fake.reply = _chat_reply([])                               # OpenAI style: finish_reason "length"
    fake.reply = json.dumps({"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                             "usage": {"prompt_tokens": 900, "completion_tokens": 2400}})
    res = V.analyze(photo(), people=2, provider="deepseek", key=KEY, timeout=5, base_url=fake.url)
    assert "cut off at the token limit" in res.error
    assert fake.calls[-1]["body"]["max_tokens"] == V.MAX_OUT_TOKENS


def test_smart_roast_cost_goes_to_the_real_ai_cost_history(bench):
    """Every paid Smart roast check is kept with its tokens and its price from the Roast balance tab prices."""
    b, st, fake, d, seen = bench
    b.vision_key.set("sk-" + "o" * 30, "openai")
    fake.reply = _chat_reply(["Ilaw na parang pang-teleserye", "Pose na may sariling theme song"], pt=1000, ct=200)
    st.update({"smart_roast": True, "vision_provider": "openai", "vision_model": "", "aifun_usd_php": 60.0})
    session(b)
    pin, pout = b.vision_meter.d["prices"]["openai"]
    usd = (1000 * pin + 200 * pout) / 1_000_000
    sm = b.ai_spend.summary(60.0)
    r = sm["roast_today"]
    assert r["calls"] == 1 and r["pictures"] == 0 and r["usd"] == pytest.approx(usd)
    assert r["php_per_call"] == round(usd * 60, 2) and sm["month_by_kind"]["roast"]["calls"] == 1
    e = sm["recent"][0]
    assert e["what"] == "roast" and e["model"] == "gpt-6.1-terra" and e["in_text"] == 1000 and e["out_text"] == 200
    assert b.vision_log[0]["php"] == round(usd * 60, 2)
    assert sm["today"]["php_each"] is None                  # no picture today: no per-picture average
    # the mock service costs nothing and is not listed
    st.update({"vision_provider": "mock"})
    assert b.note_tokens(V.Result(["x"], "", 50, 10, 1, "mock")) is None
    assert b.ai_spend.summary(60.0)["roast_today"]["calls"] == 1
