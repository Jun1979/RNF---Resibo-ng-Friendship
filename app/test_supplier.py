"""Supplier-server mode: the booth sends its AI calls to the booth seller's server, with a fake server standing in."""
import base64
import http.server
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import receipt as R  # noqa: E402
import supplier  # noqa: E402
import vision as V  # noqa: E402
from settings import Settings  # noqa: E402

CODE = "RNF-ABCD-EFGH-JKMN-PQRS-TUVW"
WALLET = {"booth": "Testing", "active": True, "balance_php": 100.0, "empty": False, "low": False, "blocked": False,
          "pictures_blocked": False, "pictures_left": 50, "loads": [{"at": "2026-12-16 10:00", "php": 100.0}],
          "rates": {"roast_php": 0.9, "picture_php": 9.0, "estimate": False}}
CONFIG = {"wallet": WALLET, "providers_ready": {"gemini": True, "openai": False, "anthropic": True, "deepseek": True},
          "choices": {"image_provider": "gemini", "image_model": "gemini-3.1-flash-image",
                      "vision_provider": "deepseek", "vision_model": "deepseek-flash"}}
CHAT = {"choices": [{"message": {"content": json.dumps({"items": [
    "T-shirt na pang-main character", "Pose na may sariling theme song", "Background na pang-postcard"]})},
    "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class Fake:
    """A tiny stand-in for server/ (config + ai). `mode` picks what /ai answers."""

    def __init__(self):
        self.calls, self.mode, self.wallet = [], "ok", dict(WALLET)
        fake = self

        class H_(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj, extra=None):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                fake.calls.append(("GET", self.path, self.headers.get("Authorization"), None))
                if self.headers.get("Authorization") != "Bearer " + CODE:
                    return self._send(401, {"error": {"code": "bad_code", "message": "no"}}, {"X-RNF-Server-Error": "1"})
                self._send(200, {**CONFIG, "wallet": fake.wallet})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                fake.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
                if fake.mode == "empty":
                    w = dict(fake.wallet, balance_php=0, empty=True, blocked=True, pictures_blocked=True)
                    return self._send(402, {"error": {"code": "load_used_up", "message": "The AI load is used up"}},
                                      {"X-RNF-Server-Error": "1", "X-RNF-Wallet": json.dumps(w)})
                w = dict(fake.wallet, balance_php=99.5)
                self._send(200, CHAT, {"X-RNF-Wallet": json.dumps(w), "X-RNF-Charged": "0.5"})

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H_)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture()
def env(tmp_path):
    fake = Fake()
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True,
                rng=__import__("random").Random(1))
    b.supplier.base_override = fake.url
    st.update({"supplier_on": True, "supplier_url": "https://booth.example.com"})
    b.supplier_token.set(CODE)
    yield b, st, fake
    b.close()
    fake.close()
    supplier.ACTIVE = None


def test_passthrough_when_off(tmp_path):
    supplier.ACTIVE = None
    assert supplier.urlopen.__name__ == "urlopen"
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True)
    try:
        assert not b.supplier.active()
        assert not b.aifun_key.has_key("gemini") and b.aifun_key.get("gemini") == ""
        assert b.ai_load_ok() and b.wallet_public()["on"] is False
    finally:
        b.close()
        supplier.ACTIVE = None


def test_settings_validation():
    assert supplier.check_url("https://booth.bynai.xyz/") == "https://booth.bynai.xyz"
    for bad in ("http://x.com", "https://x.com/path", "https://x y.com", "ftp://a"):
        with pytest.raises(ValueError):
            supplier.check_url(bad)


def test_config_makes_keys_wallet_and_choices_follow_the_server(env):
    b, st, fake = env
    assert b.supplier.active()
    b.supplier.fetch_config()
    assert b.aifun_key.has_key("gemini") and not b.aifun_key.has_key("openai")
    assert b.vision_key.has_key("deepseek") and b.vision_key.get("deepseek") == supplier.PLACEHOLDER_KEY
    s = st.get()
    assert (s["aifun_provider"], s["vision_provider"], s["vision_model"], s["online_pay"]) == \
        ("gemini", "deepseek", "deepseek-flash", "own_key")
    pub = b.wallet_public()
    assert pub["on"] and pub["balance_php"] == 100.0 and pub["pictures_left"] == 50 and pub["server"]
    assert pub["rates"] == {"roast_php": 0.9, "picture_php": 9.0, "estimate": False}
    assert b.ai_load_ok()
    assert fake.calls[0][:3] == ("GET", "/api/v1/config", "Bearer " + CODE)


def test_roast_call_is_wrapped_and_charged_by_the_server_only(env):
    b, st, fake = env
    b.supplier.fetch_config()
    with supplier.part("roast"):
        res = V.analyze(R.demo_photo(), people=2, provider="deepseek", key=b.vision_key.get("deepseek"),
                        model="deepseek-flash", timeout=10)
    assert res.lines and not res.error
    kind, path, auth, env_ = fake.calls[-1]
    assert (kind, path, auth) == ("POST", "/api/v1/ai", "Bearer " + CODE)
    assert env_["provider"] == "deepseek" and env_["method"] == "POST" and env_["path"] == "/chat/completions"
    assert env_["part"] == "roast" and env_["content_type"] == "application/json"
    sent = base64.b64decode(env_["body_b64"]).decode()
    assert "deepseek-flash" in sent
    assert supplier.PLACEHOLDER_KEY not in json.dumps(env_)             # no key travels, only the booth code
    assert b.wallet_public()["balance_php"] == 99.5                    # the X-RNF-Wallet answer is shown
    assert b.ai_wallet.snapshot()["used_php"] == 0                     # the local load is not charged twice


def test_used_up_load_pauses_the_ai(env):
    b, st, fake = env
    b.supplier.fetch_config()
    fake.mode = "empty"
    res = V.analyze(R.demo_photo(), people=2, provider="deepseek", key=b.vision_key.get("deepseek"),
                    model="deepseek-flash", timeout=10)
    assert not res.lines and "402" in res.error
    assert b.wallet_public()["blocked"] and not b.ai_load_ok() and not b.ai_load_ok(False)
    st.update({"smart_roast": True, "aifun_enabled": True})
    assert not b._vision_ready(st.get()) and not b.aifun_ready(st.get())


def test_bad_code_message_and_forget(env):
    b, st, fake = env
    b.supplier_token.set("RNF-WRONG-WRONG-WRONG-WRONG-XXXX")
    with pytest.raises(supplier.SupplierError, match="booth code"):
        b.supplier.fetch_config()
    b.supplier_token.set("")
    assert not b.supplier.active() and not b.vision_key.has_key("deepseek")


def test_unknown_host_and_query_pass_or_refuse(env):
    b, st, fake = env
    import urllib.error
    import urllib.request
    req = urllib.request.Request("https://api.deepseek.com/chat/completions?x=1", data=b"{}", method="POST")
    with pytest.raises(urllib.error.URLError):
        supplier.urlopen(req, timeout=2)
    assert supplier.part("nonsense") is not None


def test_aifun_generate_tags_part_from_what(env):
    b, st, fake = env
    b.supplier.fetch_config()
    res = A.generate(R.demo_photo(), "make it fun", provider="gemini", key=b.aifun_key.get("gemini"),
                     model="gemini-3.1-flash-image", timeout=5, what="look")
    kind, path, auth, env_ = fake.calls[-1]
    assert env_["provider"] == "gemini" and env_["part"] == "look"
    assert env_["path"].endswith(":generateContent") and supplier.PLACEHOLDER_KEY not in json.dumps(env_)
    assert res.error                      # the fake answers with a chat reply, not a picture: the booth just reports it
