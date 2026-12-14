"""AI Photo Fun (third booth type): picks -> prompt, the service adapters (against a local fake server,
never the real services), the booth flow with the offline test picture, and the admin endpoints."""
import base64
import io
import json
import os
import random
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import printer as P  # noqa: E402
from settings import Settings  # noqa: E402

KEY = "test-key-" + "b" * 30


def png_b64(color=(30, 160, 90), size=(640, 640)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class Fake:
    """Tiny stand-in for an image service. Records each call; replies with what the test sets."""

    def __init__(self):
        self.calls = []
        self.status = {}             # path -> status code (default 200)
        self.reply = {}              # path -> dict to send back as JSON
        self.delay = 0.0
        outer = self

        class H_(BaseHTTPRequestHandler):
            def do_GET(self):
                self.do_POST()

            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                raw = self.rfile.read(n)
                outer.calls.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "raw": raw})
                time.sleep(outer.delay)
                path = self.path.split("?")[0]
                code = outer.status.get(path, 200)
                body = outer.reply.get(path, {"error": {"message": "no such thing"}})
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(json.dumps(body).encode())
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
    """A stand-in camera photo: not one flat colour (a flat picture is refused as a blank camera)."""
    im = Image.new("RGB", (1280, 960), (150, 110, 90))
    d = ImageDraw.Draw(im)
    d.ellipse([440, 180, 840, 700], fill=(236, 190, 150))
    d.rectangle([0, 760, 1280, 960], fill=(40, 60, 120))
    return im


GEM = "/v1/models/gemini-3.1-flash-image:generateContent"
GEM_OLD = "/v1beta/models/gemini-3.1-flash-image:generateContent"


# ------------------------------------------------------------------ lists and prompt
def test_builtin_lists_parse_and_have_the_asked_words():
    opts = A.options({})
    labels = {k: [o["label"] for o in v] for k, v in opts.items()}
    for w in ("Fantasy kingdom", "Outer space", "Real world city"):
        assert w in labels["scene"]
    for w in ("King", "Queen", "Astronaut", "Macho"):
        assert w in labels["character"]
    for w in ("Sword", "Fire ball", "Hammer"):
        assert w in labels["prop"]
    assert all(2 <= len(v) <= A.MAX_OPTIONS for v in opts.values())


def test_owner_list_parsing_and_refusals():
    got = A.parse_options("Moon = a quiet moon base\nCandy land\n\n", "scene")
    assert got[0] == {"label": "Moon", "desc": "a quiet moon base"} and got[1]["label"] == "Candy land"
    with pytest.raises(ValueError):
        A.parse_options("Only one", "scene")                         # needs 2 to 40
    with pytest.raises(ValueError):
        A.parse_options("\n".join(f"Place {i}" for i in range(41)), "scene")
    for bad in ("Sexy = a sexy outfit", "Gun = holding a real gun", "Slim = make everyone slimmer",
                "Priest = a church priest robe", "Mickey Mouse = the famous mouse", "Beer = a glass of beer"):
        with pytest.raises(ValueError):
            A.parse_options(bad + "\nGood = a nice garden", "x")
    with pytest.raises(ValueError):
        A.parse_options("A" * 30 + "\nGood", "x")                    # label too long


def test_broken_owner_list_falls_back_to_builtin():
    opts = A.options({"aifun_scenes": "just one"})
    assert opts["scene"] == A.parse_options(A.DEFAULT_SCENES)


def test_prompt_is_made_only_from_the_picks_and_fixed_rules():
    o = A.options({})
    p = A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2])
    assert o["scene"][1]["desc"] in p and o["character"][2]["desc"] in p and o["prop"][2]["desc"] in p
    assert A.FIXED_RULES in p
    for w in ("skin tone", "age", "recognizable"):
        assert w in A.FIXED_RULES
    # the prompt never describes the people themselves
    body = p.split(A.FIXED_RULES)[0].lower()
    for w in ("fat", "thin", "old", "young", "beautiful", "ugly", "race"):
        assert f" {w} " not in body


def test_style_check():
    assert A.check_style("  Comic book look,   bright colors ") == "Comic book look, bright colors"
    for bad in ("make them sexy", "x" * 401, "use <script>"):
        with pytest.raises(ValueError):
            A.check_style(bad)


def test_settings_validate_ai_fields(tmp_path):
    st = Settings(tmp_path)
    s = st.get()
    assert s["aifun_enabled"] is False and s["aifun_offline"] == "hide" and s["aifun_consent"] is True
    for bad in ({"aifun_provider": "meta"}, {"aifun_timeout": 5}, {"aifun_offline": "maybe"},
                {"aifun_scenes": "only one"}, {"aifun_characters": "Sexy = x\nOk = y"}, {"aifun_style": "nude"},
                {"aifun_consent_text": "x" * 1300}, {"aifun_quality": "ultra"}, {"aifun_gemini_size": "2K"},
                {"aifun_usd_php": 0}, {"aifun_usd_php": "64"}, {"aifun_usd_php": True}):
        with pytest.raises(ValueError):
            st.update(bad)
    st.update({"aifun_scenes": "Moon = a moon base\nBeach = a white beach", "aifun_timeout": 90})
    assert st.get()["aifun_timeout"] == 90


# ------------------------------------------------------------------ reading replies
def test_find_image_in_the_reply_shapes():
    b = png_b64()
    assert A.find_image_b64({"data": [{"b64_json": b}]}) == b
    assert A.find_image_b64({"candidates": [{"content": {"parts": [{"text": "hi"}, {"inlineData": {"mimeType": "image/png", "data": b}}]}}]}) == b
    assert A.find_image_b64({"candidates": [{"content": {"parts": [{"inline_data": {"mime_type": "image/png", "data": b}}]}}]}) == b
    assert A.find_image_b64({"outputs": [{"type": "text", "text": "x"}, {"type": "image", "data": b}]}) == b
    assert A.find_image_b64({"candidates": [{"content": {"parts": [{"text": "no picture"}]}}]}) is None


# ------------------------------------------------------------------ adapters (fake server)
def test_gemini_request_shape_and_picture(fake):
    b = png_b64()
    fake.reply[GEM] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b}}]}}]}
    res = A.generate(photo(), "PROMPT", provider="gemini", key=KEY, model="", timeout=5, base_url=fake.url)
    assert res.error == "" and res.image is not None and res.image.size == (640, 640)
    c = fake.calls[0]
    assert c["path"] == GEM and c["headers"]["x-goog-api-key"] == KEY
    assert KEY not in c["path"]                                       # key in a header, never in the address
    body = json.loads(c["raw"])
    parts = body["contents"][0]["parts"]
    assert len(parts) == 2 and parts[1]["text"] == "PROMPT"           # the photo first, then the words
    assert parts[0]["inline_data"]["mime_type"] == "image/jpeg"
    img = Image.open(io.BytesIO(base64.b64decode(parts[0]["inline_data"]["data"])))
    assert img.size == (1024, 768) and img.format == "JPEG"           # the whole photo, shrunk before it leaves the booth
    assert body["generationConfig"] == {"responseFormat": {"image": {"aspectRatio": "1:1", "imageSize": "1K"}}}


def test_gemini_size_per_model(fake):
    b = png_b64()
    for mid in ("gemini-2.5-flash-image", "gemini-3.1-flash-image", "gemini-3-pro-image"):
        fake.reply[f"/v1/models/{mid}:generateContent"] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b}}]}}]}
    seen = {}
    for mid, size in (("gemini-2.5-flash-image", "512"), ("gemini-3.1-flash-image", "512"), ("gemini-3.1-flash-image", "1K"),
                      ("gemini-3-pro-image", "512")):
        res = A.generate(photo(), "P", provider="gemini", key=KEY, model=mid, timeout=5, base_url=fake.url, size=size)
        assert res.image is not None, res.error
        seen[(mid, size)] = json.loads(fake.calls[-1]["raw"])["generationConfig"]["responseFormat"]["image"]
    assert seen[("gemini-2.5-flash-image", "512")] == {"aspectRatio": "1:1"}                  # 2.5 takes no size
    assert seen[("gemini-3.1-flash-image", "512")] == {"aspectRatio": "1:1", "imageSize": "512"}
    assert seen[("gemini-3.1-flash-image", "1K")]["imageSize"] == "1K"
    assert seen[("gemini-3-pro-image", "512")]["imageSize"] == "1K"                           # Pro has no 0.5K


def test_gemini_falls_back_to_older_shapes(fake):
    b = png_b64()
    fake.status[GEM] = 400                       # today's shape not understood
    fake.reply[GEM_OLD] = {"candidates": [{"content": {"parts": [{"inline_data": {"mime_type": "image/png", "data": b}}]}}]}
    res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url, size="512")
    assert res.image is not None, res.error
    assert [c["path"] for c in fake.calls] == [GEM, GEM_OLD]
    old = json.loads(fake.calls[1]["raw"])["generationConfig"]
    assert old == {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "1:1", "imageSize": "512"}}
    fake.calls.clear()
    fake.status[GEM_OLD] = 404
    fake.reply["/v1beta/interactions"] = {"outputs": [{"type": "image", "mime_type": "image/png", "data": b}]}
    res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is not None, res.error
    assert [c["path"] for c in fake.calls] == [GEM, GEM_OLD, "/v1beta/interactions"]
    body = json.loads(fake.calls[2]["raw"])
    assert body["model"] == "gemini-3.1-flash-image" and any(x.get("type") == "image" for x in body["input"])


def test_gemini_no_quota_says_turn_on_billing_and_stops(fake):
    fake.status[GEM] = 429
    fake.reply[GEM] = {"error": {"code": 429, "message": "You exceeded your current quota", "status": "RESOURCE_EXHAUSTED"}}
    res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is None and res.error == A.QUOTA_MSG and "billing" in res.error
    assert len(fake.calls) == 1                  # no second try that would also be refused


def test_peso_prices():
    assert A.gemini_price_php("gemini-2.5-flash-image", "1K", 64.065) == 2.50
    assert A.gemini_price_php("gemini-3.1-flash-image", "1K", 64.065) == 4.29
    assert A.gemini_price_php("gemini-3.1-flash-image", "512", 64.065) == 2.88
    assert A.gemini_price_php("gemini-3-pro-image", "512", 64.065) == 8.58      # Pro has only 1K
    assert A.gemini_price_php("something-else", "1K", 64.065) is None


def test_gemini_errors_are_plain(fake):
    fake.status[GEM] = 403
    res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is None and "403" in res.error and KEY not in res.error
    fake.status[GEM] = 200
    fake.reply[GEM] = {"promptFeedback": {"blockReason": "SAFETY"}}
    res = A.generate(photo(), "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is None and res.error


def test_openai_request_shape_and_picture(fake):
    fake.reply["/v1/images/edits"] = {"data": [{"b64_json": png_b64(size=(1024, 1024))}]}
    res = A.generate(photo(), "PROMPT", provider="openai", key=KEY, model="", timeout=5, base_url=fake.url, quality="low")
    assert res.error == "" and res.image is not None
    c = fake.calls[0]
    assert c["path"] == "/v1/images/edits" and c["headers"]["authorization"] == "Bearer " + KEY
    assert c["headers"]["content-type"].startswith("multipart/form-data")
    raw = c["raw"]
    for field, val in (("model", b"gpt-image-2.5-sunburst"), ("prompt", b"PROMPT"), ("size", b"1024x1024"), ("quality", b"low")):
        assert b'name="' + field.encode() + b'"' in raw and val in raw
    assert b'name="image"' in raw and b"\xff\xd8" in raw


def test_bad_or_slow_replies_never_raise(fake):
    fake.reply["/v1/images/edits"] = {"data": [{"b64_json": base64.b64encode(b"not a picture").decode()}]}
    res = A.generate(photo(), "P", provider="openai", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is None and "picture" in res.error
    fake.delay = 2.5
    res = A.generate(photo(), "P", provider="openai", key=KEY, timeout=1, base_url=fake.url)
    assert res.image is None and res.error
    assert A.generate(photo(), "P", provider="gemini", key="", timeout=1).error == "no API key saved"
    assert A.generate(photo(), "P", provider="meta", key=KEY, timeout=1).error


def test_mock_needs_no_internet():
    res = A.generate(photo(), "P", provider="mock", key="", labels=("Astronaut", "Outer space", "Hammer"))
    assert res.error == "" and res.image is not None and res.image.size == (768, 768)


def test_key_file_is_private_and_separate(tmp_path):
    ks = A.KeyStore(tmp_path / "aifun_key.json")
    assert not ks.has_key("gemini")
    ks.set(KEY, "gemini")
    assert ks.get("gemini") == KEY and not ks.has_key("openai")
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tmp_path / "aifun_key.json").st_mode) == 0o600
    with pytest.raises(ValueError):
        ks.set("short", "openai")
    with pytest.raises(ValueError):
        ks.set("bad key with spaces " * 3, "openai")
    ks.clear("gemini")
    assert not ks.has_key("gemini")


# ------------------------------------------------------------------ booth flow
@pytest.fixture()
def bench(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"),
                clock=time.time, sync_print=True, rng=random.Random(5))
    yield b, st, tmp_path
    b.close()


def mock_on(st, **kw):
    st.update({"aifun_enabled": True, "aifun_provider": "mock", "aifun_pick": "parts", **kw})   # the one-by-one picks


def to_review(b, picks=(1, 2, 2)):
    b.settings.update({"aifun_pick": "parts"})       # these tests pick a scene, a character and a prop
    b.start()
    b.set_mode("aifun")
    for i in picks:
        b.ai_choose(i)
    if b.state == "ai_consent":
        b.ai_agree()
    assert b.state == "shoot"
    b.capture()
    assert b.state == "ai_wait"
    b.run_ai_now()


def test_off_by_default_nothing_changes(bench):
    b, st, d = bench
    assert b.modes() == ["friendship"]
    b.start()
    assert b.state == "people"
    with pytest.raises(B.BoothError):
        b.set_mode("aifun")


def test_three_choices_on_the_first_screen(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    assert b.modes() == ["friendship", "event", "aifun"]
    ps = b.public_state()
    assert ps["modes"] == ["friendship", "event", "aifun"] and ps["aifun_online"] is True
    b.start()
    assert b.state == "mode"
    st.update({"edition": "friendship"})
    b.end()
    assert b.modes() == ["friendship", "aifun"]
    b.start()
    assert b.state == "mode"
    b.set_mode("friendship")
    assert b.state == "people"


def test_whole_ai_flow_with_print(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    b.start()
    b.set_mode("aifun")
    ps = b.public_state()
    assert ps["state"] == "ai_scene" and ps["stickers_on"] is False and ps["smart_roast"] is False
    assert "Outer space" in ps["ai"]["options"]["scene"]
    b.ai_choose(1)
    b.ai_back()
    assert b.state == "ai_scene"
    b.ai_choose(1)
    b.ai_choose(2)
    b.ai_choose(2)
    assert b.state == "ai_consent"
    assert any("test" in p.lower() for p in b.public_state()["ai"]["consent"])
    b.ai_agree()
    b.capture()
    assert b.state == "ai_wait" and b.ai_source is not None
    b.run_ai_now()
    ps = b.public_state()
    assert ps["state"] == "review" and ps["ai"]["pick"] == {"scene": "Outer space", "character": "Astronaut", "prop": "Moon rock"}
    assert b.photo.size == (768, 768)
    assert b._ai_tagline() == "Astronaut with Moon rock, Outer space"
    n = len(b.printer.jobs)
    b.print()
    assert b.state == "done" and len(b.printer.jobs) == n + 1
    img, cut = P.decode(b.printer.jobs[-1])
    assert img.width == 576 and cut
    assert b.ai_source is None                         # camera photo dropped once printed
    assert b.aifun_log[0]["ok"] and b.counters.snapshot().get("aifun_ok") == 1
    b.end()
    assert b.state == "idle" and b.photo is None and b.ai_pick == {}


def test_bad_picks_and_out_of_order_calls(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    with pytest.raises(B.BoothError):
        b.ai_choose(0)
    b.start()
    b.set_mode("aifun")
    for bad in (-1, 99, "1", True, None, 1.0):
        with pytest.raises(B.BoothError):
            b.ai_choose(bad)
    with pytest.raises(B.BoothError):
        b.ai_agree()
    with pytest.raises(B.BoothError):
        b.ai_retry()
    with pytest.raises(B.BoothError):
        b.ai_plain_photo()
    with pytest.raises(B.BoothError):
        b.print()


def test_no_consent_screen_when_owner_turns_it_off(bench):
    b, st, d = bench
    mock_on(st, edition="both", aifun_consent=False)
    b.start(); b.set_mode("aifun")
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0)
    assert b.state == "shoot"


def test_owner_consent_text(bench):
    b, st, d = bench
    mock_on(st, edition="both", aifun_consent_text="Line one\nLine two")
    assert b.ai_consent_paragraphs() == ["Line one", "Line two"]


def test_failure_then_retry_then_plain_photo(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_provider": "openai", "retakes": 1})
    b.aifun_key.set(KEY, "openai")
    st.update({"aifun_enabled": True})
    b.aifun_base_url = fake.url
    fake.status["/v1/images/edits"] = 500
    to_review(b)
    ps = b.public_state()
    assert ps["state"] == "ai_fail" and ps["ai"]["error"] and ps["ai"]["tries_left"] == 1
    assert "500" in b.aifun_error and b.aifun_log[0]["ok"] is False
    fake.status["/v1/images/edits"] = 200
    fake.reply["/v1/images/edits"] = {"data": [{"b64_json": png_b64(size=(1024, 1024))}]}
    b.ai_retry()
    b.run_ai_now()
    assert b.state == "review" and b.photo.size == (1024, 1024)
    with pytest.raises(B.BoothError):
        b.ai_retry()                                   # no tries left
    assert b.public_state()["ai"]["tries_left"] == 0
    assert len(fake.calls) == 2
    # a fresh turn that fails: print the customer's own photo instead
    b.end()
    fake.status["/v1/images/edits"] = 500
    to_review(b)
    assert b.state == "ai_fail"
    b.ai_plain_photo()
    assert b.state == "review" and b.public_state()["ai"]["plain"] is True
    assert b._ai_tagline() == "AI Photo Fun"
    b.print()
    assert b.state == "done"


def test_new_photo_counts_as_a_try(bench):
    b, st, d = bench
    mock_on(st, edition="both", retakes=1)
    to_review(b)
    b.retake()
    assert b.state == "shoot" and b.photo is None and b.ai_source is None
    b.capture()
    b.run_ai_now()
    assert b.state == "review"
    with pytest.raises(B.BoothError):
        b.retake()


def test_slow_ai_times_out_and_late_answer_is_ignored(bench):
    b, st, d = bench
    mock_on(st, edition="both", aifun_timeout=15)
    b.start(); b.set_mode("aifun")
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0); b.ai_agree()
    b.capture()
    assert b.state == "ai_wait"
    b.ai_started -= 30                                 # 30 s later
    b.tick()
    assert b.state == "ai_fail" and "longer than 15 seconds" in b.ai_error
    b.run_ai_now()                                     # the late answer arrives while the customer is still there
    assert b.state == "review" and b.photo is not None  # it is billed anyway, so it is shown
    assert "came late" in b.aifun_log[0]["error"]


def test_wait_screen_is_not_idle_wiped_but_other_ai_screens_are(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    st.update({"idle_seconds": 30})
    b.start(); b.set_mode("aifun")
    b.last_touch -= 100
    b.tick()
    assert b.state == "idle"


def test_end_during_wait_drops_the_answer(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    b.start(); b.set_mode("aifun")
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0); b.ai_agree()
    b.capture()
    b.end()
    b.run_ai_now()
    assert b.state == "idle" and b.photo is None and b.ai_source is None


def test_qr_instead_of_print(bench):
    b, st, d = bench
    mock_on(st, edition="both", copy_enabled=True)
    to_review(b)
    n = len(b.printer.jobs)
    token = b.make_copy()
    assert b.state == "done" and token and b.copy.exists(token) and len(b.printer.jobs) == n
    assert b.ai_source is None
    b.end()
    assert not b.copy.exists(token)


def test_daily_limit(bench):
    b, st, d = bench
    mock_on(st, edition="both", aifun_daily_limit=1)
    to_review(b)
    b.end()
    assert b.modes() == ["friendship", "event"]                  # used up: the choice hides for today
    st.update({"aifun_offline": "message"})
    b.start()
    with pytest.raises(B.BoothError, match="not available"):
        b.set_mode("aifun")
    b.end()
    st.update({"aifun_daily_limit": 6})
    b.start(); b.set_mode("aifun")
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0); b.ai_agree()
    b.aifun_limit.take = lambda limit: False                     # used up by someone else meanwhile
    b.capture()
    assert b.state == "ai_fail" and "today" in b.ai_error


def test_offline_hides_or_greys_the_choice(bench):
    b, st, d = bench
    st.update({"edition": "both", "aifun_provider": "gemini"})
    b.aifun_key.set(KEY, "gemini")
    st.update({"aifun_enabled": True})
    b.net_probe = lambda host: False
    b.aifun_online()
    for _ in range(50):
        if not b._ai_net["busy"]:
            break
        time.sleep(0.05)
    assert b.modes() == ["friendship", "event"]                  # hide (default)
    st.update({"aifun_offline": "message"})
    assert b.modes() == ["friendship", "event", "aifun"] and b.public_state()["aifun_online"] is False
    b.start()
    with pytest.raises(B.BoothError, match="not available"):
        b.set_mode("aifun")
    b.set_mode("event")                                          # the other two still work
    assert b.state == "template"


def test_coin_credit_back_if_ai_turn_is_abandoned(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    b.start(); b.set_mode("aifun")
    b.paid = 20
    given = []
    b.coin.give_back = lambda v: given.append(v)
    b.end()
    assert given == [20]


def test_no_picture_files_written(bench):
    b, st, d = bench
    mock_on(st, edition="both", copy_enabled=True)
    before = {p for p in d.rglob("*")}
    to_review(b)
    b.print()
    after = {p for p in d.rglob("*")} - before
    assert not [p for p in after if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp")]


def test_privacy_notice_mentions_ai_only_when_on(bench):
    b, st, d = bench
    assert not any("AI Photo Fun" in p for p in b.privacy_paragraphs())
    mock_on(st, edition="both")
    assert any("AI Photo Fun" in p for p in b.privacy_paragraphs())


# ------------------------------------------------------------------ server and admin
def test_server_flow_and_admin(tmp_path):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        code, res = c.j("POST", "/api/admin/settings", {"aifun_enabled": True, "aifun_provider": "gemini"})
        assert code == 400 and "key" in res["error"]
        code, res = c.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "gemini"})
        assert code == 200 and res["aifun"]["has_keys"]["gemini"] is True
        assert KEY not in json.dumps(res)
        code, res = c.j("POST", "/api/admin/settings", {"aifun_enabled": True, "aifun_provider": "mock", "edition": "both", "aifun_pick": "parts"})
        assert code == 200 and KEY not in json.dumps(res)
        leaks = [p.name for p in tmp_path.rglob("*") if p.is_file() and p.name != "aifun_key.json" and KEY.encode() in p.read_bytes()]
        assert leaks == []                                 # the key lives only in its own file
        code, res = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 200 and res["png_b64"] and res["error"] == ""
        assert c.j("POST", "/api/kiosk/ai_pick", {"i": 0}, token=False)[0] == 400       # not now
        st = c.j("POST", "/api/kiosk/start", {}, token=False)[1]
        assert st["modes"] == ["friendship", "event", "aifun"]
        st = c.j("POST", "/api/kiosk/mode", {"mode": "aifun"}, token=False)[1]
        assert st["state"] == "ai_scene"
        for i in (0, 3, 1):
            st = c.j("POST", "/api/kiosk/ai_pick", {"i": i}, token=False)[1]
        assert st["state"] == "ai_consent" and st["ai"]["consent"]
        assert c.j("POST", "/api/kiosk/ai_agree", {}, token=False)[1]["state"] == "shoot"
        assert c.j("POST", "/api/kiosk/capture", {}, token=False)[1]["state"] == "ai_wait"
        c.app.booth.run_ai_now()
        st = c.j("GET", "/api/kiosk/state", token=False)[1]
        assert st["state"] == "review" and st["ai"]["pick"]["character"] == "Knight"
        code, hdr, body = c.call("GET", "/api/kiosk/full.jpg", token=False)
        assert code == 200 and body[:2] == b"\xff\xd8"
        assert c.j("POST", "/api/kiosk/print", {}, token=False)[1]["state"] == "done"
        c.j("POST", "/api/kiosk/end", {}, token=False)
        code, res = c.j("GET", "/api/admin/state")
        assert res["aifun"]["log"] and res["aifun"]["calls_today"] == 2
        code, res = c.j("POST", "/api/admin/aifun/key", {"key": "", "provider": "gemini"})
        assert res["aifun"]["has_keys"]["gemini"] is False
        assert c.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "meta"})[0] == 400
        assert c.j("POST", "/api/admin/aifun/test", {}, token=False)[0] in (401, 403)     # admin only
    finally:
        close(c)


def test_admin_compare_all_three(tmp_path, fake):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        c.j("POST", "/api/admin/settings", {"aifun_provider": "openai"})
        assert c.j("POST", "/api/admin/aifun/compare", {})[0] == 400                       # Gemini only
        c.j("POST", "/api/admin/settings", {"aifun_provider": "mock", "aifun_gemini_size": "512", "aifun_usd_php": 64.065})
        code, r = c.j("POST", "/api/admin/aifun/compare", {})
        assert code == 200 and r["test_mode"] and r["source"] in ("camera", "sample")
        assert [x["model"] for x in r["results"]] == [m["id"] for m in A.GEMINI_MODELS]
        assert all(x["png_b64"] and x["error"] == "" for x in r["results"])
        assert [x["size"] for x in r["results"]] == ["1K", "0.5K", "1K"]
        assert all("php" not in x and "cost" not in x for x in r["results"])       # costs are for the supplier screen only
        st = c.j("GET", "/api/admin/state")[1]
        assert st["aifun"]["calls_today"] == 3
        assert st["aifun"]["gemini_models"][1]["php"] == {"512": 2.88, "1K": 4.29}
        # real Gemini path against the fake server: one call per model, each with its own name
        c.app.booth.aifun_base_url = fake.url
        c.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "gemini"})
        c.j("POST", "/api/admin/settings", {"aifun_provider": "gemini", "aifun_daily_limit": 6})
        b = png_b64()
        for m in A.GEMINI_MODELS:
            fake.reply[f"/v1/models/{m['id']}:generateContent"] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b}}]}}]}
        fake.status["/v1/models/gemini-3-pro-image:generateContent"] = 429
        code, r = c.j("POST", "/api/admin/aifun/compare", {})
        assert code == 200
        assert sorted(x["path"] for x in fake.calls) == sorted(f"/v1/models/{m['id']}:generateContent" for m in A.GEMINI_MODELS)
        assert r["results"][0]["png_b64"] and r["results"][1]["png_b64"]
        assert "billing" in r["results"][2]["error"] and "png_b64" not in r["results"][2]
        code, r = c.j("POST", "/api/admin/aifun/compare", {})
        assert code == 400 and "limit" in r["error"]                                          # 6 used, limit 6
    finally:
        close(c)


def _sent_photo(call):
    """The customer photo inside a Gemini request, or None."""
    body = json.loads(call["raw"])
    for part in body.get("contents", [{}])[0].get("parts", []):
        if "inline_data" in part:
            return Image.open(io.BytesIO(base64.b64decode(part["inline_data"]["data"]))).convert("RGB")
    return None


def test_prompt_says_edit_this_photo_and_keep_the_same_people():
    o = A.options({})
    p = A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2])
    first = p.split("\n")[0].lower()
    assert first.startswith("using the provided photo") and "edit this exact photo" in first
    assert "same people" in first and "do not add" in first
    assert "same number of people" in A.FIXED_RULES and "do not invent new people" in A.FIXED_RULES.lower()
    assert "movie poster" not in p.lower()                         # posters made the AI draw a made-up cast
    # an owner who saved the old built-in style gets the new one
    assert "movie poster" not in A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2], A.OLD_STYLES[0]).lower()
    assert "my own style" in A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2], "my own style")


def test_the_customer_photo_really_is_in_the_request(fake):
    """Fails if the photo is dropped, swapped or emptied on the way to Google."""
    b = png_b64()
    fake.reply[GEM] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b}}]}}]}
    src = photo()
    res = A.generate(src, "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
    assert res.image is not None, res.error
    got = _sent_photo(fake.calls[0])
    assert got is not None and got.size == (1024, 768)
    want = src.resize(got.size)
    diff = sum(abs(a - c) for x, y in ((got.getpixel((640, 300)), want.getpixel((640, 300))),
                                       (got.getpixel((20, 20)), want.getpixel((20, 20))),
                                       (got.getpixel((512, 740)), want.getpixel((512, 740)))) for a, c in zip(x, y))
    assert diff < 40                                                # the same picture, not a sample or a blank


def test_no_photo_no_call(fake):
    """Guard: without a real customer photo the paid service is never asked."""
    fake.reply[GEM] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": png_b64()}}]}}]}
    for bad in (None, Image.new("RGB", (32, 32), (90, 90, 90)), Image.new("RGB", (1280, 720), (0, 0, 0)),
                Image.new("RGB", (1280, 720), (128, 128, 128))):
        res = A.generate(bad, "P", provider="gemini", key=KEY, timeout=5, base_url=fake.url)
        assert res.image is None and "not asked" in res.error and "nothing was charged" in res.error
        res = A.generate(bad, "P", provider="openai", key=KEY, timeout=5, base_url=fake.url)
        assert res.image is None and "not asked" in res.error
    for empty in (b"", b"not a jpeg"):
        with pytest.raises(A.AiFunError):
            A.call_gemini(empty, "P", KEY, "gemini-3.1-flash-image", 5, fake.url)
        with pytest.raises(A.AiFunError):
            A.call_openai(empty, "P", KEY, "gpt-image-1", 5, fake.url)
    assert fake.calls == []


def test_final_picture_not_a_thinking_draft():
    draft, final = png_b64((200, 0, 0)), png_b64((0, 0, 200))
    reply = {"candidates": [{"content": {"parts": [
        {"text": "planning", "thought": True},
        {"inlineData": {"mimeType": "image/png", "data": draft}, "thought": True},
        {"text": "Here it is"},
        {"inlineData": {"mimeType": "image/png", "data": final}}]}}]}
    assert A.find_image_b64(reply) == final
    only_drafts = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": draft}, "thought": True}]}}]}
    assert A.find_image_b64(only_drafts) is None


def test_booth_sends_the_camera_photo_and_logs_it(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_enabled": True, "aifun_provider": "gemini"})
    b.aifun_key.set(KEY, "gemini")
    b.aifun_base_url = fake.url
    fake.reply[GEM] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": png_b64()}}]}}]}
    to_review(b)
    assert b.state == "review"
    assert len(fake.calls) == 1
    got = _sent_photo(fake.calls[0])
    assert got is not None and got.size == (min(1024, b.ai_source.width), round(b.ai_source.height * min(1024, b.ai_source.width) / b.ai_source.width))
    p = json.loads(fake.calls[0]["raw"])["contents"][0]["parts"][1]["text"]
    assert p.startswith("Using the provided photo")
    assert b.aifun_log[0]["photo"] == f"{b.ai_source.width}x{b.ai_source.height}"


def _cam(preview, img):
    """Make the booth's camera give one chosen picture."""
    preview.frame = lambda: img.copy()


def _noisy_black(size=(640, 480)):
    """What a webcam often sends when it is not awake: nearly black with a little sensor noise."""
    rnd = random.Random(3)
    im = Image.new("L", size)
    im.putdata([rnd.randint(0, 9) for _ in range(size[0] * size[1])])
    return im.convert("RGB")


def test_dark_reason():
    assert A.dark_reason(photo()) == ""
    assert "too dark" in A.dark_reason(_noisy_black())
    assert "too dark" in A.dark_reason(Image.new("RGB", (640, 480)))
    assert "blank" in A.dark_reason(Image.new("RGB", (640, 480), (200, 200, 200)))
    assert A.dark_reason(None) == "no photo" and A.dark_reason(Image.new("RGB", (20, 20), (120, 0, 0))) == "no photo"
    assert A.dark_reason(_noisy_black(), 0, 0) == ""                     # owner turned the check off
    assert "too dark" in A.dark_reason(photo(), 250, 0)                    # owner made it strict


def test_settings_dark_limits(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["aifun_min_brightness"] == 20 and st.get()["aifun_min_detail"] == 6
    st.update({"aifun_min_brightness": 35, "aifun_min_detail": 0})
    assert st.get()["aifun_min_brightness"] == 35 and st.get()["aifun_min_detail"] == 0
    for bad in ({"aifun_min_brightness": -1}, {"aifun_min_brightness": 121}, {"aifun_min_detail": 61}, {"aifun_min_detail": "x"}):
        with pytest.raises(ValueError):
            st.update(bad)


def test_black_camera_photo_is_not_sent_customer_snaps_again(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_enabled": True, "aifun_provider": "gemini", "aifun_pick": "parts"})
    b.aifun_key.set(KEY, "gemini")
    b.aifun_base_url = fake.url
    fake.reply[GEM] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": png_b64()}}]}}]}
    noted = []

    class J:
        def add(self, kind, text=""):
            noted.append((kind, text))
    b.journal = J()
    _cam(b.preview, _noisy_black())
    b.start()
    b.set_mode("aifun")
    for i in (0, 0, 0):
        b.ai_choose(i)
    if b.state == "ai_consent":
        b.ai_agree()
    b.capture()
    ps = b.public_state()
    assert b.state == "shoot" and ps["ai"]["dark"] == 1 and ps["ai"]["tries_left"] == 1 + st.get()["retakes"]
    assert "did not catch you" in ps["error"]
    assert fake.calls == [] and b.ai_source is None                       # nothing sent, nothing paid
    assert b.aifun_log[0]["ok"] is False and "not asked" in b.aifun_log[0]["error"] and "too dark" in b.aifun_log[0]["error"]
    assert noted and noted[0][0] == "camera_dark"
    b.capture()
    b.capture()
    assert b.state == "shoot" and "tell the owner" in b.public_state()["error"] and fake.calls == []
    # the camera wakes up: the next snap goes to the AI as usual
    _cam(b.preview, photo())
    b.capture()
    assert b.state == "ai_wait" and b.public_state()["ai"]["dark"] == 0 and b.public_state()["error"] == ""
    b.run_ai_now()
    assert b.state == "review" and len(fake.calls) == 1 and _sent_photo(fake.calls[0]) is not None


def test_admin_test_refuses_a_black_camera_photo(tmp_path):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        c.j("POST", "/api/admin/settings", {"aifun_provider": "mock"})
        _cam(c.app.booth.preview, _noisy_black())
        for path in ("/api/admin/aifun/test", "/api/admin/aifun/compare"):
            code, r = c.j("POST", path, {})
            assert code == 400 and "too dark" in json.dumps(r)
        assert c.j("GET", "/api/admin/state")[1]["aifun"]["calls_today"] == 0   # nothing counted, nothing billed
        _cam(c.app.booth.preview, photo())
        code, r = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 200 and r["png_b64"] and r["sent_b64"]
    finally:
        close(c)


OA_LIST = {"object": "list", "data": [{"id": "gpt-5.5"}, {"id": "gpt-image-2.6-sunburst"}, {"id": "gpt-image-2.6-flare"},
                                      {"id": "gpt-image-1-mini"}, {"id": "dall-e-3"}, {"id": "whisper-1"},
                                      {"id": "chatgpt-image-latest"}, {"id": "gpt-image-<script>"}]}


def test_retired_openai_models_are_never_sent():
    for old in A.OPENAI_RETIRED:
        assert A.effective_model("openai", old) == A.PROVIDER_MODEL["openai"]
    assert A.PROVIDER_MODEL["openai"] not in A.OPENAI_RETIRED
    assert A.pick_openai_model("gpt-image-1-mini", []) == A.PROVIDER_MODEL["openai"]
    usable = ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare"]
    assert A.pick_openai_model("", usable) == "gpt-image-2.6-sunburst"            # what this key can use
    assert A.pick_openai_model("gpt-image-2.5-sunburst", usable) == "gpt-image-2.6-sunburst"
    assert A.pick_openai_model("gpt-image-2.6-flare", usable) == "gpt-image-2.6-flare"
    assert A.pick_openai_model("my-own-image-model", ["my-own-image-model"]) == "my-own-image-model"


def test_openai_model_list_for_this_key(fake):
    fake.reply["/v1/models"] = OA_LIST
    got = A.list_openai_image_models(KEY, 5, fake.url)
    assert got == ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "chatgpt-image-latest"]   # retired and odd names dropped
    c = fake.calls[0]
    assert c["path"] == "/v1/models" and c["headers"]["authorization"] == "Bearer " + KEY and c["raw"] == b""
    fake.status["/v1/models"] = 401
    fake.reply["/v1/models"] = {"error": {"message": "Incorrect API key provided: sk-proj-abcdef123***wxyz.", "code": "invalid_api_key"}}
    with pytest.raises(A.AiFunError) as e:
        A.list_openai_image_models(KEY, 5, fake.url)
    assert "platform.openai.com" in str(e.value) and "sk-proj-abc" not in str(e.value)


def test_openai_refusals_in_plain_words(fake):
    cases = [
        (400, {"error": {"message": "The model 'gpt-image-1-mini' does not exist.", "type": "invalid_request_error", "code": "model_not_found"}},
         ("not available to this key", "Verify Organization", "gpt-image-2.5-sunburst")),
        (403, {"error": {"message": "Your organization must be verified to use the model `gpt-image-2.6-sunburst`."}},
         ("must be verified", "Verify Organization")),
        (429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details.", "code": "insufficient_quota"}},
         ("no credit left", "ChatGPT Plus", "Billing")),
        (401, {"error": {"message": "Incorrect API key provided: sk-proj-abcdef123***wxyz.", "code": "invalid_api_key"}},
         ("refused the API key", "sk-")),
    ]
    for code, body, words in cases:
        fake.status["/v1/images/edits"] = code
        fake.reply["/v1/images/edits"] = body
        res = A.generate(photo(), "P", provider="openai", key=KEY, model="gpt-image-2.5-sunburst", timeout=5, base_url=fake.url)
        assert res.image is None
        for w in words:
            assert w in res.error, (code, res.error)
        assert KEY not in res.error and "abcdef123" not in res.error
    # an error that is not about the account keeps the service's own words (key-like text removed)
    fake.status["/v1/images/edits"] = 500
    fake.reply["/v1/images/edits"] = {"error": {"message": "server trouble near sk-live-zzzzzzzzzzzz"}}
    res = A.generate(photo(), "P", provider="openai", key=KEY, model="gpt-image-2.5-sunburst", timeout=5, base_url=fake.url)
    assert "500" in res.error and "zzzzzzzz" not in res.error


def test_admin_openai_models_and_test_use_what_the_key_can(tmp_path, fake):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        c.app.booth.aifun_base_url = fake.url
        assert c.j("POST", "/api/admin/aifun/models", {})[0] == 400                        # no key yet
        c.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "openai"})
        c.j("POST", "/api/admin/settings", {"aifun_provider": "openai", "aifun_model": "gpt-image-1-mini"})
        fake.reply["/v1/models"] = OA_LIST
        code, st = c.j("POST", "/api/admin/aifun/models", {})
        assert code == 200 and st["aifun"]["openai_usable"] == ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "chatgpt-image-latest"]
        assert st["aifun"]["openai_using"] == "gpt-image-2.6-sunburst"                     # the shut-down name is not used
        assert KEY not in json.dumps(st)
        prices = {m["id"]: m["php"] for m in st["aifun"]["openai_models"]}
        assert prices["gpt-image-2.5-sunburst"] == {"low": 0.9, "medium": 1.35, "high": 3.91}
        assert prices["gpt-image-2.6-sunburst"] == {"low": None, "medium": None, "high": None}
        # a model this key cannot use is refused before anything is billed
        c.j("POST", "/api/admin/settings", {"aifun_model": "gpt-image-2.5-flare"})
        code, r = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 400 and "cannot use" in r["error"] and "gpt-image-2.6-sunburst" in r["error"]
        assert not any(x["path"] == "/v1/images/edits" for x in fake.calls)
        # a usable one goes through, with that model name
        c.j("POST", "/api/admin/settings", {"aifun_model": "gpt-image-2.6-flare"})
        fake.reply["/v1/images/edits"] = {"data": [{"b64_json": png_b64(size=(1024, 1024))}]}
        code, r = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 200 and r["png_b64"] and r["model"] == "gpt-image-2.6-flare"
        edit = [x for x in fake.calls if x["path"] == "/v1/images/edits"][-1]
        assert b"gpt-image-2.6-flare" in edit["raw"]
        # a key that sees no picture model gets plain steps
        fake.reply["/v1/models"] = {"data": [{"id": "gpt-5.5"}]}
        code, r = c.j("POST", "/api/admin/aifun/models", {})
        assert code == 400 and "no picture model" in r["error"]
    finally:
        close(c)


def test_booth_uses_a_model_the_openai_key_can_use(bench, fake):
    b, st, d = bench
    st.update({"edition": "both", "aifun_enabled": True, "aifun_provider": "openai", "aifun_model": "gpt-image-1-mini"})
    b.aifun_key.set(KEY, "openai")
    b.aifun_base_url = fake.url
    b.aifun_openai_models = ["gpt-image-2.6-sunburst"]
    fake.reply["/v1/images/edits"] = {"data": [{"b64_json": png_b64(size=(1024, 1024))}]}
    to_review(b)
    assert b.state == "review"
    assert b"gpt-image-2.6-sunburst" in fake.calls[-1]["raw"] and b"gpt-image-1-mini" not in fake.calls[-1]["raw"]


def test_thirty_scenes_with_philippine_places_and_room_for_forty(tmp_path):
    scenes = A.parse_options(A.DEFAULT_SCENES, "Scenes")
    labels = [o["label"] for o in scenes]
    assert len(scenes) == 30
    assert labels[:8] == ["Fantasy kingdom", "Outer space", "Real world city", "Under the sea", "Jungle adventure",
                          "Beach sunset", "Snowy mountain", "Superhero city"]          # the first eight are kept as they were
    for place in ("Mayon Volcano", "Chocolate Hills", "Banaue Rice Terraces", "Boracay beach", "Sari-sari store", "Jeepney ride"):
        assert place in labels
    assert all(len(o["label"]) <= A.LABEL_MAX and len(o["desc"]) <= A.DESC_MAX for o in scenes)
    forty = "\n".join(f"Place {i} = a sunny place number {i}" for i in range(40))
    assert len(A.parse_options(forty, "Scenes")) == 40
    with pytest.raises(ValueError):
        A.parse_options(forty + "\nPlace 40 = one too many", "Scenes")
    st = Settings(tmp_path)
    st.update({"aifun_scenes": A.DEFAULT_SCENES + "\n" + "\n".join(f"Extra {i} = a sunny park {i}" for i in range(10))})
    assert len(A.options(st.get())["scene"]) == 40
    with pytest.raises(ValueError):
        st.update({"aifun_scenes": "x" * 8001})


def test_customer_can_pick_the_last_of_thirty_scenes(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    b.start()
    b.set_mode("aifun")
    assert len(b.public_state()["ai"]["options"]["scene"]) == 30
    b.ai_choose(29)
    assert b.ai_pick["scene"]["label"] == "Safari" and b.state == "ai_char"
    b.ai_back()
    with pytest.raises(B.BoothError):
        b.ai_choose(30)


def test_thirty_characters_each_with_ten_matching_things():
    chars = A.parse_options(A.DEFAULT_CHARACTERS, "Characters")
    labels = [c["label"] for c in chars]
    assert len(chars) == 30 and labels[:10] == ["King", "Queen", "Astronaut", "Knight", "Macho", "Wizard", "Pirate",
                                                "Superhero", "Chef", "Rock star"]
    assert {"Datu", "Maria Clara", "Jeepney driver", "Mangingisda", "Diwata", "Ninja", "Mermaid"} <= set(labels)
    assert sorted(A.DEFAULT_CHARACTER_PROPS) == sorted(labels)
    for c in labels:
        things = A.props_for({}, c)
        assert len(things) == 10, c
        assert all(len(o["label"]) <= A.LABEL_MAX and len(o["desc"]) <= A.DESC_MAX for o in things)
    assert [o["label"] for o in A.props_for({}, "Pirate")][:4] == ["Cutlass", "Treasure map", "Telescope", "Parrot"]
    assert A.props_for({}, "  pirate ")[0]["label"] == "Cutlass"           # spacing and capitals do not matter
    assert A.options({}, "Chef")["prop"][4]["label"] == "Lechon"
    assert A.options({})["prop"] == A.parse_options(A.DEFAULT_PROPS)       # no character yet: the general list


def test_character_without_own_list_uses_the_general_list():
    general = [o["label"] for o in A.parse_options(A.DEFAULT_PROPS)]
    assert [o["label"] for o in A.props_for({}, "Flower vendor")] == general
    assert [o["label"] for o in A.props_for({"aifun_props": "Fan = a fan\nHat = a hat"}, "Flower vendor")] == ["Fan", "Hat"]
    # a broken general list falls back to the built-in general list
    assert [o["label"] for o in A.props_for({"aifun_props": "only one"}, "Flower vendor")] == general


def test_owner_list_per_character_wins_and_can_be_removed(tmp_path):
    st = Settings(tmp_path)
    st.update({"aifun_char_props": {"Pirate": "Parrot = a red parrot\r\n\r\n  Map   = a map", "Flower vendor": "Roses = red roses\nBasket = a basket"}})
    s = st.get()
    assert s["aifun_char_props"] == {"Pirate": "Parrot = a red parrot\nMap = a map", "Flower vendor": "Roses = red roses\nBasket = a basket"}
    assert [o["label"] for o in A.props_for(s, "Pirate")] == ["Parrot", "Map"]
    assert [o["label"] for o in A.props_for(s, "flower vendor")] == ["Roses", "Basket"]
    assert A.props_for(s, "King")[0]["label"] == "Scepter"                # other characters keep theirs
    st.update({"aifun_char_props": {"Pirate": "  "}})                    # empty = back to the built-in list
    assert st.get()["aifun_char_props"] == {}
    assert A.props_for(st.get(), "Pirate")[0]["label"] == "Cutlass"
    # a broken saved list never blocks the booth: the built-in list is used
    assert A.props_for({"aifun_char_props": {"Pirate": "only one"}}, "Pirate")[0]["label"] == "Cutlass"
    assert A.props_for({"aifun_char_props": "not a dict"}, "Pirate")[0]["label"] == "Cutlass"


def test_owner_list_per_character_refusals(tmp_path):
    st = Settings(tmp_path)
    for bad in ({"aifun_char_props": "Pirate = x"}, {"aifun_char_props": {"Pirate": "Gun = a gun\nMap = a map"}},
                {"aifun_char_props": {"Pirate": "Map = a map"}},                       # only one thing
                {"aifun_char_props": {"Pirate": "x" * 4001}},
                {"aifun_char_props": {"": "A = a\nB = b"}},
                {"aifun_char_props": {"A" * 25: "A = a\nB = b"}},
                {"aifun_char_props": {"Batman": "A = a\nB = b"}},
                {"aifun_char_props": {"Pi<rate": "A = a\nB = b"}},
                {"aifun_char_props": {"Pirate": 5}},
                {"aifun_char_props": {"Pirate": "A = a\nB = b", " pirate ": "C = c\nD = d"}},
                {"aifun_char_props": {f"C{i}": "A = a\nB = b" for i in range(41)}}):
        with pytest.raises(ValueError):
            st.update(bad)
    assert st.get()["aifun_char_props"] == {}
    ok = {f"C{i}": "A = a\nB = b" for i in range(40)}
    assert len(st.update({"aifun_char_props": ok})["aifun_char_props"]) == 40


def test_booth_shows_the_things_that_match_the_character(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    st.update({"aifun_char_props": {"Pirate": "Parrot = a red parrot\nMap = a map"}})
    b.start()
    b.set_mode("aifun")
    b.ai_choose(0)                                     # scene
    assert len(b.public_state()["ai"]["options"]["character"]) == 30
    b.ai_choose(29)                                    # Racecar driver, the last character
    ps = b.public_state()
    assert ps["state"] == "ai_prop" and ps["ai"]["options"]["prop"][:3] == ["Helmet", "Trophy", "Checkered flag"]
    assert len(ps["ai"]["options"]["prop"]) == 10
    b.ai_choose(9)                                     # the last of its 10
    assert b.ai_pick["prop"]["label"] == "Stopwatch"
    b.ai_back()                                        # back to the things
    b.ai_back()                                        # back to the characters
    assert b.state == "ai_char"
    b.ai_choose(6)                                     # Pirate: the owner's own list of 2
    assert "prop" not in b.ai_pick                     # a new character never keeps the old pick
    assert b.public_state()["ai"]["options"]["prop"] == ["Parrot", "Map"]
    with pytest.raises(B.BoothError):
        b.ai_choose(2)
    b.ai_choose(1)
    assert b.ai_pick["prop"] == {"label": "Map", "desc": "a map"}


def test_admin_gets_the_built_in_lists_per_character(tmp_path):
    import kiosk as K
    app = K.App(tmp_path, pin_iterations=1000, start_copy=False)
    try:
        dflt = app.admin_state()["aifun"]["defaults"]
        assert len(dflt["char_props"]) == 30 and dflt["char_props"]["Datu"].startswith("Kampilan")
    finally:
        app.close()


# ------------------------------------------------------------------ AI picture never just goes home
class _Journal:
    def __init__(self):
        self.rows = []

    def add(self, kind, text=""):
        self.rows.append((kind, text))


def _to_wait(b):
    b.start(); b.set_mode("aifun")
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0)
    if b.state == "ai_consent":
        b.ai_agree()
    b.capture()
    assert b.state == "ai_wait"


def test_ai_wait_default_is_two_minutes_and_old_sixty_is_raised(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["aifun_timeout"] == 120
    st.update({"aifun_timeout": 60})                   # a booth that saved the old built-in value
    assert Settings(tmp_path).get()["aifun_timeout"] == 120
    st = Settings(tmp_path)
    st.update({"aifun_timeout": 300})
    assert Settings(tmp_path).get()["aifun_timeout"] == 300
    with pytest.raises(ValueError):
        st.update({"aifun_timeout": 301})


def test_ai_failure_shows_try_again_and_is_logged(bench, monkeypatch):
    b, st, d = bench
    mock_on(st, edition="both")
    b.journal = _Journal()
    monkeypatch.setattr(A, "generate", lambda *a, **k: A.Result(None, "no internet or the service did not answer in time", 61.0))
    _to_wait(b)
    b.run_ai_now()
    assert b.state == "ai_fail" and "longer than 120 seconds" in b.ai_error
    assert b.public_state()["ai"]["tries_left"] >= 1           # Try again is offered
    assert b.aifun_error and b.journal.rows[-1][0] == "ai_fail"
    assert b.aifun_log[0]["ok"] is False


def test_unexpected_crash_in_the_ai_step_shows_the_error_screen(bench, monkeypatch):
    b, st, d = bench
    mock_on(st, edition="both")

    def boom(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(A, "generate", boom)
    _to_wait(b)
    b.run_ai_now()
    assert b.state == "ai_fail" and "RuntimeError" in b.aifun_error


def test_ai_fail_screen_waits_at_least_two_minutes_and_the_wait_screen_never_idles(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    st.update({"idle_seconds": 15})
    _to_wait(b)
    b.last_touch -= 100
    b.ai_started -= 100                                 # still inside the 120 s wait
    b.tick()
    assert b.state == "ai_wait"
    b.ai_started -= 40                                  # 140 s: the booth gives up and shows Try again
    b.journal = _Journal()
    b.tick()
    assert b.state == "ai_fail" and b.journal.rows[-1][0] == "ai_fail"
    b.last_touch -= 60
    b.tick()
    assert b.state == "ai_fail"                          # not wiped after the short idle time
    b.last_touch -= 100
    b.tick()
    assert b.state == "idle"


def test_late_picture_after_the_customer_left_is_logged_as_billed(bench):
    b, st, d = bench
    mock_on(st, edition="both")
    b.journal = _Journal()
    _to_wait(b)
    b.end()
    b.run_ai_now()
    assert b.state == "idle" and b.photo is None
    assert "after the customer left" in b.aifun_log[0]["error"] and b.journal.rows[-1][0] == "ai_late"


def test_black_photo_is_not_printed_in_the_receipt_booth(bench):
    b, st, d = bench
    b.start()
    if b.state == "mode":
        b.set_mode("friendship")
    b.set_people(kind=next(iter(H.KIND_PEOPLE)))
    assert b.state == "shoot"
    restarted = []
    b.preview.restart = lambda why: restarted.append(why)
    _cam(b.preview, _noisy_black())
    with pytest.raises(B.BoothError) as e:
        b.capture()
    assert "black" in str(e.value) and b.state == "shoot" and restarted


def test_prompts_keep_each_faces_own_expression():
    """A serious face must not get a smile added (it looks creepy); a smiling face keeps its smile."""
    import ailook
    for rules in (A.FIXED_RULES, ailook.RULES):
        low = rules.lower()
        assert "expression exactly as in the photo" in low and "serious" in low
        assert "do not add a smile" in low and "keeps the same smile" in low
    o = A.options({})
    p = A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2]).lower()
    assert "playful" not in p and "fun, colorful" not in p
    assert "fun, colorful" not in A.build_prompt(o["scene"][1], o["character"][2], o["prop"][2], A.OLD_STYLES[1]).lower()
