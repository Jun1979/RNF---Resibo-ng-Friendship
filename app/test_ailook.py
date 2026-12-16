"""Online looks for the photo strip: the big Online / Offline choice, paying with the client's own key or with
credits from the booth seller's credit server, and the automatic offline look when the AI cannot be used.

Only the mock AI service and local fake servers are used: no real paid call is made."""
import base64
import io
import json
import os
import random
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "relay"))
import ailook as L  # noqa: E402
import aifun as A  # noqa: E402
import booth as B  # noqa: E402
import event as E  # noqa: E402
import humor as H  # noqa: E402
import receipt as R  # noqa: E402
from settings import Settings  # noqa: E402

TOKEN = "booth-code-" + "x" * 30


# ------------------------------------------------------------------ fake credit server
class FakeRelay:
    """Answers like the credit server. mode: ok / nocredit / badcode / broken."""

    def __init__(self, credits=10, mode="ok"):
        self.credits, self.mode, self.calls, self.bodies = credits, mode, 0, []
        relay = self

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _ok(self):
                return self.headers.get("Authorization") == "Bearer " + TOKEN and relay.mode != "badcode"

            def do_GET(self):
                if not self._ok():
                    return self._send(401, {"error": "unknown booth code"})
                return self._send(200, {"credits": relay.credits, "booth": "Test booth"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                relay.calls += 1
                relay.bodies.append(body)
                if not self._ok():
                    return self._send(401, {"error": "unknown booth code"})
                if relay.mode == "nocredit" or relay.credits <= 0:
                    return self._send(402, {"error": "no credits left"})
                if relay.mode == "broken":
                    return self._send(502, {"error": "the AI could not make the picture", "credits": relay.credits})
                relay.credits -= 1
                pic = A.call_mock(base64.b64decode(body["image_b64"]), body["prompt"], ("Relay", body["kind"], ""))   # square, like an old server
                return self._send(200, {"image_b64": base64.b64encode(pic).decode(), "credits": relay.credits})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture(autouse=True)
def _allow_strips_online(monkeypatch, request):
    """The machinery tests below use multi-photo strips; the single-photo-only rule has its own tests at the end."""
    if "single_only" not in request.keywords:
        monkeypatch.setattr("onlinelook.ONLINE_MAX_FRAMES", 8)


@pytest.fixture()
def relay():
    r = FakeRelay()
    yield r
    r.close()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture()
def bench(tmp_path):
    st = Settings(tmp_path)
    st.update({"edition": "event", "printer": {**st.get()["printer"], "kind": "sim"}})
    clock = Clock()
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), clock=clock, sync_print=True,
                rng=random.Random(3))
    b.clock_obj = clock
    yield b, st, tmp_path
    b.close()


def online_mock(st, **kw):
    st.update({"picture_mode": "online", "online_pay": "own_key", "aifun_provider": "mock", **kw})


def online_credits(b, st, relay, **kw):
    b.relay_url_test = relay.url
    b.look_token.set(TOKEN)
    st.update({"picture_mode": "online", "online_pay": "credits", **kw})


def shoot_all(b, tid="strip3"):
    b.start()
    b.set_template(tid)
    for _ in range(len(b.frames)):
        b.capture()


# ------------------------------------------------------------------ catalogue and prompts
def test_one_look_per_former_template_idea():
    import artmaker
    want = [it for it in artmaker.CATALOG if it[0] in ("background", "frame", "cover")]
    assert len(L.LOOKS) == len(want) == 50
    assert len({lk["id"] for lk in L.LOOKS}) == len(L.LOOKS)
    assert {lk["kind"] for lk in L.LOOKS} == {"background", "frame", "cover"}
    assert sum(lk["kind"] == "cover" for lk in L.LOOKS) == 12
    assert "Event themes" in L.GROUPS and "Magazine covers" in L.GROUPS


def test_items_follow_the_layout_and_the_owner_switches():
    s = Settings.__new__(Settings)       # only need the defaults dict
    import settings as S
    d = dict(S.DEFAULTS)
    covers = L.items(d, True)
    assert covers and all(lk["kind"] == "cover" for lk in covers)
    others = L.items(d, False)
    assert others and all(lk["kind"] in ("background", "frame") for lk in others)
    d["look_off"] = [others[0]["name"]]
    assert others[0] not in L.items(d, False)
    d["look_default"] = covers[2]["name"]
    assert L.start_look(d, True, random.Random(1)) == covers[2]["id"]
    assert L.start_look(d, False) == L.items(d, False)[0]["id"]
    assert s is not None


def test_prompts_keep_the_people_and_text_only_on_covers():
    import settings as S
    d = dict(S.DEFAULTS)
    bg = L.BY_NAME[next(lk["name"] for lk in L.LOOKS if lk["kind"] == "background")]
    cover = next(lk for lk in L.LOOKS if lk["kind"] == "cover")
    frame = next(lk for lk in L.LOOKS if lk["kind"] == "frame")
    p = L.build_prompt(bg, d, None, 0.75)
    assert bg["desc"] in p and "same faces" in p and "No text" in p and "portrait" in p and "Relight" in p
    p = L.build_prompt(frame, d, 1, 1.4)
    assert "around the edges" in p and "landscape" in p and "the person" in p and "No text" in p
    p = L.build_prompt(cover, d, None, 0.8)
    assert "magazine cover" in p and "spelled exactly" in p and "No text" not in p
    d["look_prompts"] = {bg["name"]: "a sunny beach in Boracay with white sand"}
    assert "Boracay" in L.build_prompt(bg, d)
    assert len(L.build_prompt(bg, d)) <= L.MAX_PROMPT


def test_picker_thumbnails_are_drawn():
    for lk in (L.LOOKS[0], L.LOOKS[-1]):
        im = Image.open(io.BytesIO(L.thumb_png(lk)))
        assert im.size == (240, 180)


# ------------------------------------------------------------------ settings
def test_settings_validate(tmp_path):
    st = Settings(tmp_path)
    s = st.get()
    assert (s["picture_mode"], s["online_pay"], s["relay_url"], s["look_daily_limit"]) == ("offline", "own_key", "", 300)
    name = L.LOOKS[0]["name"]
    st.update({"picture_mode": "online", "online_pay": "credits", "relay_url": "https://credits.example.com/",
               "look_prompts": {name: "  a quiet   garden with pink flowers  ", L.LOOKS[1]["name"]: L.LOOKS[1]["desc"]},
               "look_off": [L.LOOKS[2]["name"], L.LOOKS[2]["name"]], "look_default": L.LOOKS[3]["name"], "look_daily_limit": 50})
    s = st.get()
    assert s["relay_url"] == "https://credits.example.com"
    assert s["look_prompts"] == {name: "a quiet garden with pink flowers"}     # the unchanged built-in text is not kept
    assert s["look_off"] == [L.LOOKS[2]["name"]]
    for bad in ({"picture_mode": "maybe"}, {"online_pay": "cash"}, {"relay_url": "http://plain.example.com"},
                {"relay_url": "https://a b.com"}, {"relay_url": 5},
                {"look_prompts": {"No such look": "a long enough description"}},
                {"look_prompts": {name: "short"}}, {"look_prompts": {name: "a picture with blood everywhere"}},
                {"look_prompts": {name: "a nice <script> garden here"}}, {"look_prompts": []},
                {"look_off": ["No such look"]}, {"look_off": "x"}, {"look_default": "nope"},
                {"look_daily_limit": -1}):
        with pytest.raises(ValueError):
            st.update(bad)


def test_booth_code_file_is_private_and_not_a_setting(tmp_path):
    ts = L.TokenStore(tmp_path / "credit_token.json")
    assert not ts.has()
    with pytest.raises(ValueError):
        ts.set("short")
    with pytest.raises(ValueError):
        ts.set("has spaces in it and is long enough")
    ts.set(TOKEN)
    assert ts.get() == TOKEN and ts.ends_with() and TOKEN not in ts.ends_with()
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "credit_token.json").st_mode) == 0o600
    assert TOKEN not in (tmp_path / "settings.json").read_text() if (tmp_path / "settings.json").exists() else True
    ts.set("")
    assert not ts.has()


# ------------------------------------------------------------------ credit server client
def test_relay_client_balance_picture_and_plain_errors(relay):
    assert L.relay_balance(relay.url, TOKEN) == {"credits": 10, "booth": "Test booth"}
    data, left = L.relay_picture(A.prep_jpeg(R.demo_photo()), "a prompt that is long enough", "cover", 0.8,
                                 relay.url, TOKEN, 10)
    assert left == 9 and A.load_picture(data).width > 100
    assert relay.bodies[-1]["kind"] == "cover" and relay.bodies[-1]["aspect"] == 0.8
    with pytest.raises(L.LookError, match="401"):
        L.relay_balance(relay.url, "wrong-code-" + "y" * 30)
    relay.mode = "nocredit"
    with pytest.raises(L.LookError, match="no credits"):
        L.relay_picture(b"x", "p" * 30, "background", 1.0, relay.url, TOKEN, 10)
    with pytest.raises(L.LookError, match="set the credit server"):
        L.relay_balance("", TOKEN)
    res = L.make(R.demo_photo(), "p" * 30, kind="background", aspect=1.0, pay="credits", timeout=5,
                 relay_url="http://127.0.0.1:1", token=TOKEN)
    assert res.image is None and "reached" in res.error and TOKEN not in res.error


# ------------------------------------------------------------------ booth turns
def test_offline_is_the_default_and_nothing_changes(bench):
    b, st, d = bench
    b.start()
    b.set_template("strip3")
    s = b.public_state()
    assert b.online is False and s["online_look"]["on"] is False
    for _ in range(3):
        b.capture()
    assert b.state == "review" and b.look_limit.today() == 0


def test_online_own_key_turn_makes_one_ai_picture_per_photo(bench):
    b, st, d = bench
    online_mock(st, event_bg_default="none")
    b.start()
    b.set_template("strip3")
    s = b.public_state()
    assert s["online_look"]["on"] and s["online_look"]["look"].startswith("l:")
    assert s["bg_on"] is False and s["pf_on"] is False and s["stickers_on"] is False
    assert b.bg == "none" and b.pframe == "none"
    raws = []
    for _ in range(3):
        b.capture()
        raws.append(b.frames_raw[len(raws)])
    assert b.state == "look_wait" and b.public_state()["online_look"]["timeout"] == st.get()["aifun_timeout"]
    b.run_looks_now()
    assert b.state == "review" and all(f is not None for f in b.frames_ai)
    assert all(b.frames_full[i] is b.frames_ai[i] for i in range(3))
    assert b.look_limit.today() == 3 and b.look_tries == 1 and not b.look_fallback
    b.print()
    assert b.state == "done"
    assert not any(p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") for p in d.rglob("*")), "no picture on disk"


def test_online_credits_turn_uses_the_credit_server(bench, relay):
    b, st, d = bench
    online_credits(b, st, relay)
    shoot_all(b, "strip2")
    assert b.state == "look_wait"
    b.run_looks_now()
    assert b.state == "review" and relay.calls == 2 and b.look_credits == 8
    assert all(f is not None for f in b.frames_ai)
    assert all("same faces" in body["prompt"] for body in relay.bodies)
    st_json = json.dumps(b.public_state())
    assert TOKEN not in st_json


def test_ai_failure_gives_the_offline_look_and_one_more_try(bench, relay):
    b, st, d = bench
    online_credits(b, st, relay, retakes=1)
    relay.mode = "broken"
    shoot_all(b, "strip2")
    b.run_looks_now()
    s = b.public_state()
    assert b.state == "review" and b.look_fallback and s["online_look"]["fallback"]
    assert s["online_look"]["error"] == "The AI picture did not work this time, so the booth's own look is used."
    assert s["online_look"]["tries_left"] == 1 and all(f is not None for f in b.frames)
    assert b.look_owner_error and TOKEN not in b.look_owner_error
    relay.mode = "ok"
    b.look_retry()
    assert b.state == "look_wait"
    b.run_looks_now()
    assert b.state == "review" and not b.look_fallback and all(f is not None for f in b.frames_ai)
    with pytest.raises(B.BoothError, match="No more AI tries"):
        b.set_look(b.look_items()[1]["id"])


def test_no_internet_means_an_ordinary_offline_turn(bench):
    b, st, d = bench
    b.aifun_key.set("AIza" + "k" * 35, "gemini")
    st.update({"picture_mode": "online", "online_pay": "own_key", "aifun_provider": "gemini"})
    b.net_probe = lambda host: False
    assert not b.look_usable()
    assert "cannot be reached" in b.look_why_offline()
    b.start()
    b.set_template("strip2")
    assert b.online is False
    b.capture()
    b.capture()
    assert b.state == "review" and b.look_limit.today() == 0
    assert not any("Photo strip:" in p for p in b.privacy_paragraphs())


def test_missing_key_or_code_keeps_the_booth_offline(bench):
    b, st, d = bench
    st.update({"picture_mode": "online", "online_pay": "own_key", "aifun_provider": "openai"})
    assert not b.look_pay_ready() and "API key" in b.look_why_offline()
    st.update({"online_pay": "credits"})
    assert not b.look_pay_ready() and "booth's code" in b.look_why_offline()


def test_daily_limit_falls_back_before_anything_is_asked(bench, relay):
    b, st, d = bench
    online_credits(b, st, relay, look_daily_limit=2)
    shoot_all(b, "strip3")                     # 3 pictures needed, only 2 left today
    assert b.state == "review" and b.look_fallback and relay.calls == 0
    st.update({"look_daily_limit": 0})
    assert b.look_limit_ok()


def test_retake_remakes_only_that_ai_picture(bench):
    b, st, d = bench
    online_mock(st, retakes=2)
    shoot_all(b, "strip3")
    b.run_looks_now()
    keep0, keep2 = b.frames_ai[0], b.frames_ai[2]
    b.retake(1)
    assert b.state == "shoot" and b.frames_ai[1] is None
    b.capture()
    assert b.state == "look_wait"
    b.run_looks_now()
    assert b.state == "review" and b.frames_ai[0] is keep0 and b.frames_ai[2] is keep2 and b.frames_ai[1] is not None
    assert b.look_limit.today() == 4 and b.look_tries == 1


def test_changing_the_look_on_review_remakes_the_strip(bench):
    b, st, d = bench
    online_mock(st, retakes=1)
    b.start()
    b.set_template("strip2")
    second = b.look_items()[1]["id"]
    b.set_look(second)                         # on the photo screen: just remembered
    assert b.look_id == second and b.state == "shoot"
    with pytest.raises(B.BoothError):
        b.set_look("l:No such look")
    b.capture()
    b.capture()
    b.run_looks_now()
    b.set_look(b.look_items()[2]["id"])
    assert b.state == "look_wait" and b.look_tries == 2
    b.run_looks_now()
    assert b.state == "review"
    with pytest.raises(B.BoothError):
        b.set_background("blur")               # the AI makes the whole picture: no background picker
    with pytest.raises(B.BoothError):
        b.set_photo_frame("none")


def test_slow_ai_gives_up_with_the_offline_look_and_ignores_the_late_answer(bench):
    b, st, d = bench
    online_mock(st)
    shoot_all(b, "strip2")
    assert b.state == "look_wait"
    b.clock_obj.t += st.get()["aifun_timeout"] + 5
    b.tick()
    assert b.state == "look_wait"              # not yet: the credit server gets a little longer
    b.clock_obj.t += 60
    b.tick()
    assert b.state == "review" and b.look_fallback
    b.run_looks_now()                          # the late answer
    assert b.look_fallback and all(f is None for f in b.frames_ai)


def test_magazine_layout_is_offered_online_without_any_cover(bench):
    b, st, d = bench
    b.start()
    assert E.MAGAZINE not in [t["id"] for t in b.public_state()["templates"]]
    b.end()
    online_mock(st)
    b.start()
    assert E.MAGAZINE in [t["id"] for t in b.public_state()["templates"]]
    b.set_template(E.MAGAZINE)
    assert L.BY_ID[b.look_id]["kind"] == "cover"
    assert all(lk["kind"] == "cover" for lk in b.look_items())
    b.capture()
    b.run_looks_now()
    assert b.state == "review" and b.frames_ai[0] is not None


def test_black_camera_photo_is_not_sent(bench, monkeypatch):
    b, st, d = bench
    online_mock(st)
    b.start()
    b.set_template("single")
    monkeypatch.setattr(b.preview, "frame", lambda: Image.new("RGB", (640, 480), (2, 2, 2)))
    st.update({"camera_auto_fix": False})
    b.capture()
    assert b.state == "shoot" and b.frames[0] is None and "did not catch you" in b.error
    assert b.look_limit.today() == 0


def test_privacy_notice_says_where_photos_go(bench, relay):
    b, st, d = bench
    online_mock(st)
    lines = b.privacy_paragraphs()
    assert any(p.startswith("Photo strip: your photos are sent over the internet to Test picture") for p in lines)
    assert not any(p == "Your photo stays on this booth. It is not sent over the internet." for p in lines)
    online_credits(b, st, relay)
    assert any("online picture service" in p for p in b.privacy_paragraphs())


def test_walk_away_during_wait_refunds_and_wipes(bench):
    b, st, d = bench
    online_mock(st)
    shoot_all(b, "strip2")
    assert b.state == "look_wait" and "look_wait" in B.ACTIVE_STATES
    b.end()
    assert b.state == "idle" and b.frames == [] and b.frames_ai == []
    b.run_looks_now()                          # a late answer for a turn that is over
    assert b.state == "idle" and b.frames_ai == []


def test_friendship_and_ai_photo_fun_are_untouched_by_online(bench):
    b, st, d = bench
    online_mock(st, edition="friendship")
    b.start()
    assert b.state == "people"
    b.set_people(2)
    b.capture()
    assert b.state == "review" and b.look_limit.today() == 0


# ------------------------------------------------------------------ kiosk and admin
def test_kiosk_and_admin_endpoints(tmp_path, relay):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path, sync_print=True)
    try:
        app = c.app
        app.settings.update({"edition": "event", "picture_mode": "online", "aifun_provider": "mock"})
        assert c.j("POST", "/api/kiosk/start", {})[1]["state"] == "template"
        st = c.j("POST", "/api/kiosk/template", {"id": "strip2"})[1]
        assert st["online_look"]["on"]
        code, lst = c.j("GET", "/api/kiosk/looks")
        assert code == 200 and lst["enabled"] and lst["items"] and lst["current"] == st["online_look"]["look"]
        code, hdr, body = c.call("GET", "/api/kiosk/look/" + lst["items"][1]["id"].replace(" ", "%20") + ".png")
        assert code == 200 and body[:4] == b"\x89PNG"
        assert c.call("GET", "/api/kiosk/look/l:Nope.png")[0] == 404
        assert c.j("POST", "/api/kiosk/look", {"id": lst["items"][1]["id"]})[1]["online_look"]["look"] == lst["items"][1]["id"]
        c.j("POST", "/api/kiosk/capture", {})
        assert c.j("POST", "/api/kiosk/capture", {})[1]["state"] == "look_wait"
        app.booth.run_looks_now()
        assert c.j("GET", "/api/kiosk/state")[1]["state"] == "review"
        assert c.j("POST", "/api/kiosk/look_retry", {})[0] == 400        # only after a failure
        # admin
        c.login()
        code, state = c.j("GET", "/api/admin/state")
        assert code == 200 and state["online"]["usable"] and len(state["online"]["looks"]) == 50
        app.booth.relay_url_test = relay.url
        assert c.j("POST", "/api/admin/credit/token", {"token": "bad"})[0] == 400
        code, state = c.j("POST", "/api/admin/credit/token", {"token": TOKEN})
        assert code == 200 and state["online"]["has_token"] and TOKEN not in json.dumps(state)
        code, bal = c.j("POST", "/api/admin/credit/balance", {})
        assert code == 200 and bal["credits"] == 10
        code, out = c.j("POST", "/api/admin/look/test", {"id": L.LOOKS[0]["id"]})
        assert code == 200 and out["png_b64"] and not out["error"]
        assert c.j("POST", "/api/admin/look/test", {"id": "nope"})[0] == 400
        app.settings.update({"online_pay": "credits"})
        code, out = c.j("POST", "/api/admin/look/test", {"id": L.LOOKS[-1]["id"]})
        assert code == 200 and out["credits"] == 9
        assert c.call("GET", "/api/admin/look/" + L.LOOKS[0]["id"].replace(" ", "%20") + ".png")[0] == 200
        code, _, page = c.call("GET", "/admin")
        assert TOKEN.encode() not in page
    finally:
        TK.close(c)


def test_customer_cannot_reach_credit_admin(tmp_path):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path)
    try:
        for p in ("credit/token", "credit/balance", "look/test"):
            assert c.j("POST", f"/api/admin/{p}", {}, token=False)[0] == 401
    finally:
        TK.close(c)


# ------------------------------------------------------------------ reference credit server
def test_reference_credit_server(tmp_path, monkeypatch):
    import rnf_credit_relay as RL
    data = tmp_path / "credits.json"
    code = RL.add_booth("Booth 1", 2, data)
    assert code not in data.read_text() and RL._hash(code) in data.read_text()
    with pytest.raises(ValueError):
        RL.add_booth("Booth 1", 1, data)
    with pytest.raises(ValueError):
        RL.add_booth("bad/name", 1, data)
    assert RL.find_booth(code, data)[0] == "Booth 1" and RL.find_booth("nope", data) == (None, None)

    class Hd(RL.Handler):
        data_path = data
        env = {"RNF_PROVIDER": "mock"}
    srv = HTTPServer(("127.0.0.1", 0), Hd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        monkeypatch.setattr(RL, "PER_MINUTE", 100)
        assert L.relay_balance(url, code)["credits"] == 2
        with pytest.raises(L.LookError, match="401"):
            L.relay_balance(url, "x" * 40)
        photo = A.prep_jpeg(R.demo_photo())
        prompt = L.build_prompt(L.LOOKS[0], {"look_prompts": {}}, None, 1.0)
        data_, left = L.relay_picture(photo, prompt, "background", 1.0, url, code, 10)
        assert left == 1 and A.load_picture(data_)
        Hd.env = {"RNF_PROVIDER": "gemini"}                       # no key on the server: fails, credit given back
        with pytest.raises(L.LookError, match="502"):
            L.relay_picture(photo, prompt, "background", 1.0, url, code, 10)
        assert RL.load(data)["booths"]["Booth 1"]["credits"] == 1
        with pytest.raises(L.LookError):
            L.relay_picture(photo, "a picture with blood everywhere please", "background", 1.0, url, code, 10)
        Hd.env = {"RNF_PROVIDER": "mock"}
        L.relay_picture(photo, prompt, "background", 1.0, url, code, 10)
        with pytest.raises(L.LookError, match="no credits"):
            L.relay_picture(photo, prompt, "background", 1.0, url, code, 10)
        assert RL.add_credits("Booth 1", 5, data) == 5
        assert not any(p.suffix.lower() in (".png", ".jpg", ".jpeg") for p in tmp_path.rglob("*"))
    finally:
        srv.shutdown()
        srv.server_close()


def test_credit_server_rate_limit():
    import rnf_credit_relay as RL
    name = "rate-test"
    RL._recent.pop(name, None)
    assert all(RL.rate_ok(name, 10.0) for _ in range(RL.PER_MINUTE))
    assert not RL.rate_ok(name, 10.0)
    assert RL.rate_ok(name, 80.0)


# ------------------------------------------------------------------ picture shape (the whole cover must fit)
def test_ai_is_asked_for_the_frame_shape():
    assert A.gemini_ratio(1.0) == "1:1" and A.gemini_ratio(0.75) == "3:4" and A.gemini_ratio(0.66) == "2:3"
    assert A.gemini_ratio(1.5) == "3:2" and A.gemini_ratio(0.56) == "9:16" and A.gemini_ratio("x") == "1:1"
    assert A.openai_size(0.7) == "1024x1536" and A.openai_size(1.0) == "1024x1024" and A.openai_size(1.5) == "1536x1024"
    p = L.build_prompt(next(lk for lk in L.LOOKS if lk["kind"] == "cover"), {"look_prompts": {}}, None, 0.75)
    assert "3:4" in p and "first to its last letter" in p and "nothing cut off" in p
    assert "professional camera" in p and "same people" in p


def test_gemini_request_carries_the_shape(monkeypatch):
    seen = []

    def fake_http(req, timeout, hints):
        seen.append(json.loads(req.data))
        return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png",
                "data": base64.b64encode(A.call_mock(A.prep_jpeg(R.demo_photo()), "p", ratio="3:4")).decode()}}]}}]}
    monkeypatch.setattr(A, "_http", fake_http)
    res = A.generate(R.demo_photo(), "P" * 30, provider="gemini", key="k", model="gemini-3.1-flash-image",
                     base_url="http://127.0.0.1:1", aspect=0.75)
    assert res.image is not None
    assert seen[0]["generationConfig"]["responseFormat"]["image"]["aspectRatio"] == "3:4"
    A.generate(R.demo_photo(), "P" * 30, provider="gemini", key="k", model="gemini-3.1-flash-image",
               base_url="http://127.0.0.1:1")
    assert seen[1]["generationConfig"]["responseFormat"]["image"]["aspectRatio"] == "1:1"   # AI Photo Fun stays square


def _cover_test_picture(w, h):
    """A cover with a title bar across the whole top and a bar across the bottom, like the magazine name."""
    im = Image.new("RGB", (w, h), (20, 40, 120))
    for x in range(w):
        im.putpixel((x, 0), (255, 0, 0))
        im.putpixel((x, h - 1), (255, 0, 0))
    from PIL import ImageDraw
    ImageDraw.Draw(im).rectangle([int(w * 0.06), int(h * 0.04), int(w * 0.94), int(h * 0.16)], fill=(230, 30, 30))
    return im


def test_cover_keeps_its_whole_title_when_the_ai_sends_another_shape():
    sq = _cover_test_picture(1024, 1024)               # the old square answer that cut the title
    out = L.fit_aspect(sq, 0.75, "cover")
    assert abs(out.width / out.height - 0.75) < 0.01
    # the title (6 % to 94 % of the width) is all there: at most CROP_MAX of the width was trimmed
    assert out.width >= 1024 * (1 - L.CROP_MAX) - 1
    row = [out.getpixel((x, round(out.height / 2 - 1024 / 2 + 1024 * 0.1))) for x in range(out.width)]
    reds = [x for x, p in enumerate(row) if p[0] > 200 and p[2] < 80]
    assert reds and reds[0] > 0 and reds[-1] < out.width - 1, "title bar must not touch the edge (nothing cut)"
    wide = L.fit_aspect(_cover_test_picture(1536, 1024), 0.75, "frame")
    assert abs(wide.width / wide.height - 0.75) < 0.01
    same = _cover_test_picture(768, 1024)
    assert L.fit_aspect(same, 0.75, "cover").size == (768, 1024)
    bg = L.fit_aspect(_cover_test_picture(1024, 1024), 0.75, "background")
    assert abs(bg.width / bg.height - 0.75) < 0.01 and bg.height == 1024


def test_online_cover_on_the_strip_shows_the_whole_ai_picture(bench, relay):
    b, st, d = bench
    online_credits(b, st, relay)                       # the fake server sends a square picture back
    b.start()
    b.set_template(E.MAGAZINE)
    b.capture()
    b.run_looks_now()
    assert b.state == "review"
    aspect = E.frame_aspect(b.template, 0)
    ai = b.frames_ai[0]
    assert abs(ai.width / ai.height - aspect) < 0.01, "the AI picture already has the frame's shape"
    assert b.frames_view[0] == (1.0, 0.5, 0.5)
    assert B.view_box(ai.width, ai.height, aspect, b.frames_view[0]) == (0, 0, ai.width, ai.height), "nothing cut"
    assert abs(relay.bodies[0]["aspect"] - aspect) < 0.001


def test_mock_service_answers_in_the_asked_shape(bench):
    b, st, d = bench
    online_mock(st)
    b.start()
    b.set_template(E.MAGAZINE)
    b.capture()
    b.run_looks_now()
    ai = b.frames_ai[0]
    assert abs(ai.width / ai.height - E.frame_aspect(b.template, 0)) < 0.01


# ------------------------------------------------------------------ webcam photo made better before use
def test_every_mode_uses_the_enhanced_photo(bench, monkeypatch):
    b, st, d = bench
    calls = []
    import enhance
    real = enhance.webcam
    monkeypatch.setattr(enhance, "webcam", lambda im, k=1.0: calls.append(round(k, 2)) or real(im, k))
    online_mock(st)
    shoot_all(b, "strip2")
    assert calls == [0.7, 0.7]
    b.end()
    calls.clear()
    st.update({"picture_mode": "offline", "photo_enhance_strength": 40})
    shoot_all(b, "strip2")
    assert calls == [0.4, 0.4]
    b.end()
    calls.clear()
    st.update({"photo_enhance": False})
    shoot_all(b, "strip2")
    assert calls == []


def test_enhance_setting_validates(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["photo_enhance"] is True and st.get()["photo_enhance_strength"] == 70
    for bad in ({"photo_enhance": "yes"}, {"photo_enhance_strength": 5}, {"photo_enhance_strength": 101}):
        with pytest.raises(ValueError):
            st.update(bad)


@pytest.mark.single_only
def test_ai_looks_are_only_for_single_photo_layouts(bench):
    b, st, d = bench
    online_mock(st)
    b.start()
    b.set_template("strip4")                                    # four photos for one payment: never online
    s = b.public_state()
    assert s["online_look"]["on"] is False and s["online_look"]["online"] is False
    assert b.online is False
    b.end()
    b.start()
    b.set_template("single")                                    # one photo: online as set
    assert b.public_state()["online_look"]["online"] is True
