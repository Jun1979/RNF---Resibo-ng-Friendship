"""Smart roast with OpenAI after OpenAI shut down gpt-5-mini (Dec 11, 2026).

All tests use a local fake service; nothing goes to the internet and no real key is used."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image

import kiosk as K
import vision as V

KEY = "sk-test-" + "b" * 30


class FakeOpenAI:
    """Answers GET /v1/models with a model list and POST /v1/chat/completions with 404 for unknown models."""

    def __init__(self, models=("gpt-6.1-terra", "gpt-6.2-sol", "gpt-image-2.6-flare", "gpt-5-mini",
                               "text-embedding-3-small", "whisper-1", "gpt-realtime-mini", "o4-mini")):
        self.models = list(models)
        self.posts, self.gets = [], []
        self.list_status = 200
        outer = self

        class H_(BaseHTTPRequestHandler):
            def _send(self, status, body):
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                outer.gets.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if outer.list_status != 200:
                    return self._send(outer.list_status, {"error": {"message": "nope"}})
                self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in outer.models]})

            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                body = json.loads(self.rfile.read(n))
                outer.posts.append(body)
                if body.get("model") not in outer.models or V.openai_shut_down(body.get("model", "")):
                    return self._send(404, {"error": {"message": f"The model `{body.get('model')}` does not exist "
                                                                 "or you do not have access to it.",
                                                      "type": "invalid_request_error", "code": "model_not_found"}})
                self._send(200, {"choices": [{"message": {"content": json.dumps(
                    {"items": ["Ilaw na parang pang-teleserye", "Pose na may sariling theme song"]})},
                    "finish_reason": "stop"}], "usage": {"prompt_tokens": 300, "completion_tokens": 40}})

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H_)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def oa():
    f = FakeOpenAI()
    yield f
    f.close()


def photo():
    return Image.new("RGB", (800, 600), (90, 120, 160))


def test_default_is_the_replacement_not_the_shut_down_model():
    assert V.PROVIDER_MODEL["openai"] == "gpt-6.1-terra"
    assert V.effective_model("openai", "") == "gpt-6.1-terra"


@pytest.mark.parametrize("name", ["gpt-5-mini", "gpt-5", "GPT-5-mini", "gpt-5-mini-2025-08-07", "gpt-5-nano", "o3",
                                  " gpt-5-mini "])
def test_shut_down_names_are_never_sent(name):
    assert V.openai_shut_down(name)
    assert V.effective_model("openai", name) == "gpt-6.1-terra"


@pytest.mark.parametrize("name", ["gpt-5.4-mini", "gpt-5.5", "gpt-6.2-sol", "o3-pro", "o4-mini", "gpt-5-minimal"])
def test_other_names_are_kept(name):
    assert not V.openai_shut_down(name)
    assert V.effective_model("openai", name) == name


def test_shut_down_check_is_openai_only():
    assert V.effective_model("deepseek", "gpt-5-mini") == "gpt-5-mini"


def test_saved_gpt5_mini_now_uses_the_default(oa):
    r = V.analyze(photo(), people=2, provider="openai", key=KEY, model="gpt-5-mini", timeout=5, base_url=oa.url)
    assert len(r.lines) == 2 and r.error == "" and r.model == "gpt-6.1-terra"
    assert [p["model"] for p in oa.posts] == ["gpt-6.1-terra"] and not oa.gets


def test_list_keeps_only_chat_models_default_first(oa):
    found = V.list_openai_chat_models(KEY, timeout=5, base_url=oa.url)
    assert found[0] == "gpt-6.1-terra"
    assert set(found) == {"gpt-6.1-terra", "gpt-6.2-sol", "o4-mini"}
    assert oa.gets[0]["path"] == "/v1/models" and oa.gets[0]["auth"] == "Bearer " + KEY
    assert not oa.posts                                       # free check: nothing is sent to the chat endpoint


def test_list_errors_are_plain_and_never_show_the_key(oa):
    oa.list_status = 401
    with pytest.raises(V.VisionError) as e:
        V.list_openai_chat_models(KEY, timeout=5, base_url=oa.url)
    assert "refused" in str(e.value) and KEY not in str(e.value)
    with pytest.raises(V.VisionError):
        V.list_openai_chat_models("", timeout=5, base_url=oa.url)


def test_unknown_typed_model_falls_back_to_the_default_once(oa):
    r = V.analyze(photo(), people=2, provider="openai", key=KEY, model="gpt-9-made-up", timeout=5, base_url=oa.url)
    assert len(r.lines) == 2 and r.model == "gpt-6.1-terra"
    assert "gpt-9-made-up" in r.note and "gpt-6.1-terra" in r.note
    assert [p["model"] for p in oa.posts] == ["gpt-9-made-up", "gpt-6.1-terra"] and len(oa.gets) == 1


def test_default_missing_names_what_the_key_can_use():
    f = FakeOpenAI(models=("gpt-6.2-sol", "o4-mini"))
    try:
        r = V.analyze(photo(), people=2, provider="openai", key=KEY, model="", timeout=5, base_url=f.url)
    finally:
        f.close()
    assert not r.lines and "404" in r.error and "gpt-6.1-terra" in r.error
    assert "This key can use: gpt-6.2-sol, o4-mini" in r.error and KEY not in r.error
    assert [p["model"] for p in f.posts] == ["gpt-6.1-terra"]   # no guessing: one try only


def test_404_with_a_failing_list_keeps_the_first_reason(oa):
    oa.list_status = 500
    r = V.analyze(photo(), people=2, provider="openai", key=KEY, model="gpt-9-made-up", timeout=5, base_url=oa.url)
    assert not r.lines and "404" in r.error and "Check which models my key can use" in r.error


def test_deepseek_404_does_not_ask_for_a_model_list(oa):
    r = V.analyze(photo(), people=2, provider="deepseek", key=KEY, model="nope", timeout=5, base_url=oa.url)
    assert not r.lines and not oa.gets


def test_meter_moves_an_untouched_old_price_but_keeps_an_edited_one(tmp_path):
    p = tmp_path / "m.json"
    p.write_text(json.dumps({"prices": {"openai": [0.25, 2.0], "deepseek": [0.44, 1.32]}}))
    assert V.Meter(p).d["prices"]["deepseek"] == [0.30, 1.20]
    assert V.Meter(p).d["prices"]["openai"] == [1.0, 5.0]
    p.write_text(json.dumps({"prices": {"openai": [0.30, 2.5]}}))
    assert V.Meter(p).d["prices"]["openai"] == [0.30, 2.5]


# ------------------------------------------------------------------ admin
@pytest.fixture()
def app(tmp_path, oa):
    a = K.App(tmp_path)
    a.booth.vision_base_url = oa.url
    yield a, oa
    a.close()


def test_admin_model_check_and_sample_test(app):
    a, oa = app
    a.settings.update({"vision_provider": "openai", "vision_model": "gpt-5-mini"})
    with pytest.raises(ValueError):
        a.admin_vision_models({})                           # no key yet
    a.booth.vision_key.set(KEY, "openai")
    r = a.admin_vision_models({})
    assert r["models"][0] == "gpt-6.1-terra" and r["using"] == "gpt-6.1-terra" and r["default"] == "gpt-6.1-terra"
    assert KEY not in json.dumps(r)
    t = a.admin_vision_test({})
    assert len(t["lines"]) == 2 and t["model"] == "gpt-6.1-terra" and t["note"] == "" and t["error"] == ""
    assert a.booth.vision_error == ""
    st = a.admin_state()
    assert ["openai", "GPT (OpenAI)", "gpt-6.1-terra"] in [list(x) for x in st["vision"]["providers"]]


def test_admin_model_check_is_openai_only(app):
    a, oa = app
    a.booth.vision_key.set(KEY, "anthropic")
    with pytest.raises(ValueError):
        a.admin_vision_models({"provider": "anthropic"})
    assert not oa.gets


def test_admin_test_shows_the_note_when_it_falls_back(app):
    a, oa = app
    a.booth.vision_key.set(KEY, "openai")
    a.settings.update({"vision_provider": "openai", "vision_model": "gpt-9-made-up"})
    t = a.admin_vision_test({})
    assert len(t["lines"]) == 2 and "gpt-9-made-up" in t["note"]
    assert "gpt-9-made-up" in a.booth.vision_error           # shown under "Last problem" so the owner fixes the box


def test_models_endpoint_is_admin_only():
    assert K.ADMIN_POST["vision/models"] == "admin_vision_models"
