"""Supplier server link (the booth side of bynai.xyz): the AI calls go through the server with no key on the
booth, the server's errors become plain words, the load and choices come from the server, and nothing changes
while the link is off. Uses a fake opener only: never the internet, never a real key."""
import base64
import email.message
import io
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import booth as B  # noqa: E402
import supplier  # noqa: E402
import vision as V  # noqa: E402
import humor as H  # noqa: E402
from settings import Settings  # noqa: E402

CODE = "RNF-TEST-" + "7" * 12
URL = "https://booth.example.test"


def png_b64(size=(512, 512)):
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 160, 90)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def photo():
    im = Image.new("RGB", (1280, 960), (150, 110, 90))
    d = ImageDraw.Draw(im)
    d.ellipse([440, 180, 840, 700], fill=(236, 190, 150))
    return im


class Resp(io.BytesIO):
    def __init__(self, data: bytes, headers: dict | None = None, status=200):
        super().__init__(data)
        self.status = status
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def getcode(self):
        return self.status


def http_error(url, code, body: dict, headers: dict):
    h = email.message.Message()
    for k, v in headers.items():
        h[k] = v
    return urllib.error.HTTPError(url, code, "x", h, io.BytesIO(json.dumps(body).encode()))


WALLET = {"booth": "Test booth", "active": True, "balance_php": 250.0, "empty": False, "low": False,
          "blocked": False, "pictures_blocked": False, "pictures_left": 40, "loads": [{"at": "2026-12-15", "php": 300}]}
CONFIG = {"wallet": WALLET, "choices": {"image_provider": "gemini", "image_model": "gemini-3.1-flash-image",
                                        "vision_provider": "anthropic", "vision_model": "claude-haiku-4-5"},
          "providers_ready": {"gemini": True, "openai": False, "anthropic": True, "deepseek": False}}


class FakeServer:
    """Stands in for the supplier server: answers /api/v1/config and /api/v1/ai like the real one."""

    def __init__(self):
        self.calls = []
        self.ai_reply = None          # (bytes, status) the 'AI service' answers
        self.ai_error = None          # (http code, error code, message) the server itself refuses with
        self.config = json.loads(json.dumps(CONFIG))

    def __call__(self, req, timeout=None):
        body = json.loads(req.data) if req.data else None
        self.calls.append({"url": req.full_url, "method": req.get_method(), "body": body,
                           "auth": req.get_header("Authorization")})
        path = urllib.request.urlparse(req.full_url).path
        if path == "/api/v1/config":
            if self.ai_error and self.ai_error[0] == 401:
                raise http_error(req.full_url, 401, {"error": {"code": "bad_code", "message": "Booth code not known"}},
                                 {"X-RNF-Server-Error": "1"})
            return Resp(json.dumps(self.config).encode())
        if path == "/api/v1/ai":
            if self.ai_error:
                code, ecode, msg = self.ai_error
                raise http_error(req.full_url, code, {"error": {"code": ecode, "message": msg}},
                                 {"X-RNF-Server-Error": "1"})
            data, status = self.ai_reply
            w = dict(self.config["wallet"], balance_php=self.config["wallet"]["balance_php"] - 3.5)
            hdr = {"X-RNF-Wallet": json.dumps(w), "X-RNF-Charged": "3.50", "Content-Type": "application/json"}
            if status != 200:
                raise http_error(req.full_url, status, json.loads(data), hdr)
            return Resp(data, hdr)
        raise AssertionError("unexpected address " + path)


@pytest.fixture()
def server():
    f = FakeServer()
    link = supplier.Link(URL, CODE, opener=f)
    supplier.ACTIVE = link
    yield f, link
    supplier.ACTIVE = None


def gemini_ok():
    return json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png",
                                                                               "data": png_b64()}}]}}],
                       "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 1290}}).encode(), 200


# ---------------------------------------------------------------- checks on what is typed
def test_address_and_code_checks():
    assert supplier.check_url("https://booth.bynai.xyz/") == "https://booth.bynai.xyz"
    for bad in ("http://booth.bynai.xyz", "ftp://x", "https://a b", "javascript:alert(1)", ""):
        with pytest.raises(ValueError):
            supplier.check_url(bad)
    assert supplier.check_url("http://127.0.0.1:8801") == "http://127.0.0.1:8801"       # local test server only
    assert supplier.check_code(" rnf-test-7777777777 ") == "RNF-TEST-7777777777"
    for bad in ("short", "a" * 80, "<script>alert</script>"):
        with pytest.raises(ValueError):
            supplier.check_code(bad)
    assert supplier.ends_with(CODE) == CODE[-4:]


def test_store_keeps_code_and_switch(tmp_path):
    st = supplier.Store(tmp_path / "supplier_link.json")
    assert st.get() == {"url": supplier.DEFAULT_URL, "code": "", "on": False}
    with pytest.raises(ValueError):
        st.save(on=True)                                 # no code yet
    st.save(code=CODE, on=True)
    assert st.get()["on"] and st.get()["code"] == CODE
    st.save(code="", on=False)                           # a blank code keeps the old one
    assert st.get()["code"] == CODE and not st.get()["on"]
    assert oct(os.stat(tmp_path / "supplier_link.json").st_mode & 0o777) == "0o600"


# ---------------------------------------------------------------- the relay itself
def test_off_means_direct_and_untouched():
    supplier.ACTIVE = None
    seen = []
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=None: seen.append(req.full_url) or Resp(b"{}")
    try:
        supplier.urlopen(urllib.request.Request("https://api.openai.com/v1/models"), timeout=3)
    finally:
        urllib.request.urlopen = orig
    assert seen == ["https://api.openai.com/v1/models"]


def test_gemini_picture_goes_through_server_without_key(server):
    f, link = server
    f.ai_reply = gemini_ok()
    link.refresh()
    res = A.generate(photo(), "PROMPT", provider="gemini", key=supplier.KeyView.STAND_IN, model="", timeout=5)
    assert res.error == "" and res.image is not None and res.image.size == (512, 512)
    call = [c for c in f.calls if c["url"].endswith("/api/v1/ai")][0]
    assert call["auth"] == "Bearer " + CODE and call["method"] == "POST"
    w = call["body"]
    assert w["provider"] == "gemini" and w["method"] == "POST" and w["part"] == "aifun"
    assert w["path"].endswith(":generateContent") and "?" not in w["path"]
    sent = base64.b64decode(w["body_b64"])
    assert b"PROMPT" in sent
    assert "key" not in json.dumps({k: v for k, v in w.items() if k != "body_b64"}).lower().replace("provider", "")
    assert supplier.KeyView.STAND_IN.encode() not in sent       # the stand-in key is never in the body
    assert link.wallet()["balance_php"] == pytest.approx(246.5)  # the load the server sent back
    assert link.last_charged == 3.5


def test_server_refusals_become_plain_words(server):
    f, link = server
    f.ai_error = (402, "load_used_up", "The AI load for this booth is used up.")
    res = A.generate(photo(), "PROMPT", provider="gemini", key="x", model="", timeout=5)
    assert res.image is None and "supplier server" in res.error and "used up" in res.error
    f.ai_error = (503, "no_key", "The supplier has no key for this service yet.")
    with pytest.raises(V.VisionError) as e:
        V.list_openai_chat_models("x", timeout=3)
    assert "no key" in str(e.value)


def test_upstream_errors_pass_through_unchanged(server):
    f, link = server
    f.ai_reply = (json.dumps({"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}).encode(), 429)
    res = A.generate(photo(), "PROMPT", provider="gemini", key="x", model="", timeout=5)
    assert res.image is None and "429" in res.error


def test_parts_are_named_and_art_stays_local(server):
    f, link = server
    assert supplier.guess_part("GET", "/v1/models") == "test"
    assert supplier.guess_part("POST", "/v1/messages") == "roast"
    assert supplier.guess_part("POST", "/v1/chat/completions") == "roast"
    assert supplier.guess_part("POST", "/v1/images/edits") == "aifun"
    f.ai_reply = gemini_ok()
    with A.spending("look", "gemini", "gemini-3.1-flash-image"):
        A._http(urllib.request.Request("https://generativelanguage.googleapis.com/v1/models/m:generateContent",
                                       data=b"{}", method="POST"), 5, {})
    assert f.calls[-1]["body"]["part"] == "look"
    seen = []
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=None: seen.append(req.full_url) or Resp(gemini_ok()[0])
    try:
        with A.spending("art", "gemini", "gemini-3.1-flash-image"):
            A._http(urllib.request.Request("https://generativelanguage.googleapis.com/v1/models/m:generateContent",
                                           data=b"{}", method="POST"), 5, {})
    finally:
        urllib.request.urlopen = orig
    assert seen and seen[0].startswith("https://generativelanguage.googleapis.com/")   # Art maker: own key, direct


def test_keyview(server, tmp_path):
    f, link = server
    inner = A.KeyStore(tmp_path / "k.json")
    kv = supplier.KeyView(inner)
    assert not kv.has_key("gemini")              # no answer from the server yet
    link.refresh()
    assert kv.has_key("gemini") and not kv.has_key("openai")
    assert kv.get("gemini") == supplier.KeyView.STAND_IN
    assert kv.local_get("gemini") == ""
    supplier.ACTIVE = None
    assert not kv.has_key("gemini")


def test_load_and_blocked_code(server):
    f, link = server
    link.checked = link.clock()                  # no background check during this test
    assert not link.load_ok()                    # nothing known yet: do not spend
    link.refresh()
    assert link.load_ok() and link.load_ok(picture=True)
    f.config["wallet"]["pictures_blocked"] = True
    link.refresh()
    assert link.load_ok() and not link.load_ok(picture=True)
    f.ai_error = (401, "bad_code", "")
    with pytest.raises(supplier.SupplierError):
        link.refresh()
    assert not link.load_ok() and "not known" in link.info()["error"]


# ---------------------------------------------------------------- the booth with the link on
@pytest.fixture()
def bench(tmp_path):
    s = Settings(tmp_path)
    b = B.Booth(tmp_path, s, H.CustomStore(tmp_path / "humor_custom.json"), clock=time.time, sync_print=True,
                rng=random.Random(5))
    yield b, s
    b.close()
    supplier.ACTIVE = None


def test_booth_off_by_default(bench):
    b, s = bench
    assert supplier.ACTIVE is None
    assert b.ai_wallet_public().get("supplier_server") is None
    assert b.supplier_info()["on"] is False and b.supplier_info()["code_ends"] == ""


def test_booth_on_uses_server_load_and_choices(bench):
    b, s = bench
    f = FakeServer()
    b.supplier_store.save(url=URL, code=CODE, on=True)
    quiet = supplier.Link(URL, CODE, opener=f)
    quiet.checked = quiet.clock()                               # not answered yet, no check running
    supplier.ACTIVE = quiet
    assert not b.ai_load_ok()
    assert b.ai_wallet_public()["blocked"] and b.ai_wallet_public()["waiting"]
    link = b.apply_supplier(opener=f)                           # the fake server only, never the internet
    link.refresh()
    assert b.ai_load_ok(picture=True)
    assert s.get()["aifun_provider"] == "gemini" and s.get()["vision_provider"] == "anthropic"
    assert b.aifun_key.has_key("gemini") and b.vision_key.has_key("anthropic")
    pub = b.ai_wallet_public()
    assert pub["balance_php"] == 250.0 and pub["supplier_server"] and pub["pictures_left"] == 40
    info = b.supplier_info()
    assert info["code_ends"] == CODE[-4:] and CODE not in json.dumps(info) and info["connected"]
    before = b.ai_wallet.public()["balance_php"]
    s.update({"aifun_enabled": True})
    f.ai_reply = gemini_ok()
    res = A.generate(photo(), "PROMPT", provider="gemini", key=b.aifun_key.get("gemini"), model="", timeout=5)
    assert res.image is not None
    assert b.ai_wallet.public()["balance_php"] == before        # no second charge on this PC
    b.supplier_store.save(on=False)
    assert b.apply_supplier() is None and supplier.ACTIVE is None
