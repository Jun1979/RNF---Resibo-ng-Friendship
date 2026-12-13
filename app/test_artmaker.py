"""Art maker (hidden Admin screen): idea list and checks, the green-screen clean-up of frames and stickers, the
batch / review / Keep flow with the offline test service, the Gemini and OpenAI word-only calls against a local
fake server (never the real services), and the admin endpoints (key never shown, cost confirm required)."""
import base64
import io
import json
import os
import sys

import numpy as np
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import artmaker as M  # noqa: E402
import backdrops as BD  # noqa: E402
import companions as C  # noqa: E402
import photoframes as PF  # noqa: E402
import test_kiosk as TK  # noqa: E402
from settings import Settings  # noqa: E402
from test_aifun import KEY, Fake  # noqa: E402


@pytest.fixture()
def fake():
    f = Fake()
    yield f
    f.close()


@pytest.fixture()
def ctx(tmp_path):
    c = TK.make_ctx(tmp_path, sync_print=True)
    yield c
    TK.close(c)


def stores(tmp_path):
    return {"background": BD.Store(tmp_path / "backgrounds"), "frame": PF.Store(tmp_path / "photoframes"),
            "cover": PF.Store(tmp_path / "covers"), "sticker": C.Store(tmp_path / "companions")}


def maker(tmp_path, **s_extra):
    st = Settings(tmp_path)
    if s_extra:
        st.update(s_extra)
    keys = {"openai": KEY, "gemini": KEY}
    return M.Maker(stores(tmp_path), st.get, lambda p: keys.get(p, ""), sync=True), st


def b64png(img) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------- the idea list
def test_idea_list_covers_every_kind_with_safe_store_names():
    names = {k: [c[2] for c in M.CATALOG if c[0] == k] for k in M.KINDS}
    assert len(names["background"]) >= 20 and len(names["frame"]) >= 12 and len(names["sticker"]) >= 12 and len(names["companion"]) >= 10
    groups = {c[1] for c in M.CATALOG if c[0] == "background"}
    assert groups == {"Studio", "Scenery", "Filipino places", "Party"}
    frames = " ".join(names["frame"]).lower()
    for event in ("birthday", "wedding", "debut", "christmas", "graduation", "fiesta"):
        assert event in frames
    for kind, group, name, desc, key in M.CATALOG:
        assert BD.NAME_RE.match(name) and PF.NAME_RE.match(name) and C.NAME_RE.match(name)
        assert M.check_prompt(desc) == desc                         # every built-in description passes its own check
        assert (key in ("green", "blue")) == (kind != "background")
    assert len({(c[0], c[2]) for c in M.CATALOG}) == len(M.CATALOG)
    assert 40 <= sum(M.STARTER.values()) <= 50
    assert all(M.STARTER[k] <= len(names[k]) for k in M.KINDS)


def test_descriptions_are_checked_and_only_edits_are_kept():
    with pytest.raises(ValueError, match="not allowed"):
        M.check_prompt("a bloody knife on a table")
    with pytest.raises(ValueError, match="not allowed"):
        M.check_prompt("Pikachu waving at the camera")
    with pytest.raises(ValueError, match="plain letters"):
        M.check_prompt("balloons {ignore the rules}")
    with pytest.raises(ValueError, match="10 to 400"):
        M.check_prompt("hat")
    default = next(c[3] for c in M.CATALOG if c[2] == "Party Hat")
    kept = M.check_prompts({"sticker:Party Hat": "  a  blue   party hat  ", "background:Beach Sunset":
                            next(c[3] for c in M.CATALOG if c[2] == "Beach Sunset")})
    assert kept == {"sticker:Party Hat": "a blue party hat"}       # the unchanged one is not stored
    with pytest.raises(ValueError, match="unknown idea"):
        M.check_prompts({"sticker:Nope": "a fine description"})
    cat = M.catalog(kept)
    hat = next(i for i in cat if i["name"] == "Party Hat")
    assert hat["prompt"] == "a blue party hat" and hat["default"] == default and hat["edited"]


def test_settings_keep_prompts_and_rate(tmp_path):
    st = Settings(tmp_path)
    st.update({"art_prompts": {"frame:Fiesta": "paper flowers and banderitas in the corners"}, "art_php_each": 2.5})
    s = Settings(tmp_path).get()                                    # read back from disk
    assert s["art_prompts"] == {"frame:Fiesta": "paper flowers and banderitas in the corners"} and s["art_php_each"] == 2.5
    for bad in ({"art_php_each": 900}, {"art_php_each": True}, {"art_prompts": {"frame:Fiesta": "a gun"}}, {"art_prompts": []}):
        with pytest.raises(ValueError):
            st.update(bad)


def test_prompt_adds_fixed_words():
    f = M.full_prompt("frame", "gold stars in the corners", "blue")
    assert "gold stars in the corners" in f and "#0000FF" in f and "outer edges" in f and "No text" in f
    assert "Do not use any blue" in f
    s = M.full_prompt("sticker", "a shiny red heart", "green")
    assert "#00FF00" in s and "white outline" in s and "Family-friendly" in s
    b = M.full_prompt("background", "a calm beach at sunset", "")
    assert "No people" in b and "#00FF00" not in b
    with pytest.raises(ValueError):
        M.full_prompt("sticker", "a sexy pose", "green")


def test_prices(tmp_path):
    st = Settings(tmp_path)
    s = st.get()
    assert M.price_each({**s, "aifun_provider": "mock"}) == 0.0
    g = M.price_each({**s, "aifun_provider": "gemini", "aifun_model": "gemini-2.5-flash-image", "aifun_usd_php": 60})
    assert g == round(0.039 * 60, 2)
    o = M.price_each({**s, "aifun_provider": "openai", "aifun_model": "gpt-image-2.5-sunburst", "aifun_quality": "medium", "aifun_usd_php": 60})
    assert o == round(0.021 * 60, 2)
    assert M.price_each({**s, "aifun_provider": "openai", "aifun_model": "gpt-image-2.6-flare"}, ["gpt-image-2.6-flare"]) is None
    assert M.price_each({**s, "aifun_provider": "openai", "art_php_each": 3.25}) == 3.25


# ---------------------------------------------------------------- clean-up
def test_test_service_art_is_cleaned_like_a_browse_import():
    for kind, name, key in (("background", "Beach Sunset", ""), ("frame", "Birthday Balloons", "green"),
                            ("frame", "Christmas Parol", "blue"), ("sticker", "Party Hat", "green"), ("companion", "Tarsier", "blue")):
        raw, ext = M.finish(kind, M.load_any(M.call_mock(kind, name, key)), key)
        im = Image.open(io.BytesIO(raw))
        if kind == "background":
            assert ext == "jpg" and im.size == (1280, 960) and im.mode == "RGB"
            continue
        assert ext == "png" and im.mode == "RGBA"
        a = np.asarray(im.getchannel("A"))
        if kind == "frame":
            assert im.size == (1280, 960) and len(raw) <= PF.MAX_BYTES
            PF.check_png(raw)                                       # the same check as a Browse import
            assert a[300:660, 400:880].max() < 30                   # the middle is see-through
            assert a[:60, :].mean() > 60                            # the border is kept
            rgba = np.asarray(im.convert("RGBA"), np.int16)
            vis = rgba[a > 200]
            assert (vis[:, 1] - np.maximum(vis[:, 0], vis[:, 2]) < 40).mean() > 0.97      # no green rim left
        else:
            assert max(im.size) <= 720 and 0.2 < (a > 128).mean() < 0.95      # cropped to the art
            assert a[0, 0] == 0 and a[-1, -1] == 0


def test_cleanup_refuses_unusable_answers():
    # no plain key colour at all (the AI drew a full scene)
    rng = np.random.default_rng(3)
    noisy = Image.fromarray(rng.integers(0, 255, (400, 400, 3)).astype(np.uint8), "RGB")
    with pytest.raises(M.ArtError, match="plain green"):
        M.finish("sticker", noisy, "green")
    # a frame painted over the middle
    im = Image.new("RGB", (800, 600), (0, 255, 0))
    ImageDraw.Draw(im).rectangle([60, 60, 740, 540], fill=(240, 80, 120))
    with pytest.raises(M.ArtError, match="covered the middle"):
        M.finish("frame", im, "green")
    # an empty answer (only the key colour)
    with pytest.raises(M.ArtError, match="almost nothing"):
        M.finish("sticker", Image.new("RGB", (400, 400), (0, 250, 0)), "green")
    # a picture that already has real transparency is used as it is
    rgba = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).ellipse([100, 100, 300, 300], fill=(30, 200, 40, 255))     # even a GREEN sticker survives
    raw, _ = M.finish("sticker", rgba, "green")
    out = Image.open(io.BytesIO(raw))
    assert np.asarray(out.getchannel("A")).max() == 255 and np.asarray(out.convert("RGB"))[out.height // 2, out.width // 2][1] > 150


# ---------------------------------------------------------------- magazine covers
def test_magazine_cover_ideas_and_prompt():
    covers = [c for c in M.CATALOG if c[0] == "cover"]
    assert len(covers) >= 10 and M.STARTER["cover"] <= len(covers) and {c[1] for c in covers} == {"Magazine covers"}
    for _, _, name, desc, key in covers:
        assert "'" in desc and key in ("green", "blue")          # each has its own made-up masthead in quotes
        assert "Magazine name '" in desc and "a big '" in desc and "script" in desc   # newsstand look: number, mixed type
    assert M.ASPECT["cover"] == "3:4" and M.OPENAI_SIZE["cover"] == "1024x1536"
    f = M.full_prompt("cover", covers[0][3], "green")
    assert covers[0][3] in f and "#00FF00" in f and "portrait 3:4" in f and "Spell every word exactly" in f
    assert "No real magazine names" in f and "No people" in f and "Family-friendly" in f
    assert "No text" not in f                                     # covers are the one kind that asks for words
    assert "one huge masthead" in f and "'SPECIAL EDITION'" in f and "mixed sizes" in f and "very big bold number" in f
    with pytest.raises(ValueError):
        M.full_prompt("cover", "a famous magazine with a real logo", "green")


def test_test_service_cover_is_a_portrait_overlay_with_a_clear_middle():
    for key in ("green", "blue"):
        raw, ext = M.finish("cover", M.load_any(M.call_mock("cover", "Luxe Fashion", key)), key)
        im = Image.open(io.BytesIO(raw))
        assert ext == "png" and im.mode == "RGBA" and im.size == M.COVER_SIZE and len(raw) <= PF.MAX_BYTES
        PF.check_png(raw)
        a = np.asarray(im.getchannel("A"))
        assert a[400:1100, 290:670].max() < 30                    # where the customer stands
        assert a[:240, :].max() > 240 and a[:240, :].mean() > 30  # the huge masthead letters are kept
    im = Image.new("RGB", (600, 800), (0, 255, 0))                # the AI filled the middle: refused
    ImageDraw.Draw(im).rectangle([60, 60, 540, 740], fill=(200, 40, 60))
    with pytest.raises(M.ArtError, match="covered the middle of the cover"):
        M.finish("cover", im, "green")


def test_kept_cover_goes_to_the_cover_store(tmp_path):
    mk, st = maker(tmp_path, aifun_provider="mock")
    out = mk.start(items("Luxe Fashion", "Christmas Issue"))
    assert out["done"] == 2 and not out["failed"]
    w = {x["name"]: x["id"] for x in out["waiting"]}
    assert mk.keep(w["Luxe Fashion"])["kept"] == "Luxe Fashion"
    assert mk.keep(w["Christmas Issue"], "Noche 2026")["kept"] == "Noche 2026"
    assert mk.stores["cover"].names() == ["Luxe Fashion", "Noche 2026"] and mk.stores["frame"].names() == []
    assert mk.stores["cover"].load("Luxe Fashion").size == M.COVER_SIZE


# ---------------------------------------------------------------- batch, review, keep
def items(*names):
    return [{"kind": c[0], "name": c[2], "prompt": c[3]} for c in M.CATALOG if c[2] in names]


def test_batch_review_keep_and_discard(tmp_path):
    mk, st = maker(tmp_path, aifun_provider="mock")
    out = mk.start(items("Beach Sunset", "Wedding Roses", "Party Hat", "Panda", "Gold Crown"))
    assert out["busy"] is False and out["done"] == 5 and len(out["waiting"]) == 5 and not out["failed"]
    assert out["spent_php"] == 0                                    # the test service is free
    nothing_saved = [p for p in tmp_path.rglob("*") if p.suffix in (".png", ".jpg")]
    assert nothing_saved == []                                      # nothing on disk before Keep
    w = {x["name"]: x["id"] for x in out["waiting"]}
    assert Image.open(io.BytesIO(mk.thumb(w["Panda"]))).size[0] <= 240
    assert mk.keep(w["Beach Sunset"])["kept"] == "Beach Sunset"
    assert mk.keep(w["Wedding Roses"], "Wedding")["kept"] == "Wedding"
    assert mk.keep(w["Party Hat"])["kept"] == "Party Hat"
    assert mk.keep(w["Panda"])["kept"] == "Panda"
    s = mk.stores
    assert s["background"].names() == ["Beach Sunset"] and s["frame"].names() == ["Wedding"]
    assert s["sticker"].names() == ["Panda", "Party Hat"]           # companions are stickers too
    mk.discard(w["Gold Crown"])
    assert mk.status()["waiting"] == []
    with pytest.raises(LookupError):
        mk.keep(w["Gold Crown"])
    with pytest.raises(LookupError):
        mk.thumb(w["Gold Crown"])
    # same idea again: a free name is picked instead of replacing the kept one
    out = mk.start(items("Panda"))
    assert mk.keep(out["waiting"][0]["id"])["kept"] == "Panda 2"
    out = mk.start(items("Panda"))
    with pytest.raises(ValueError, match="letters"):
        mk.keep(out["waiting"][0]["id"], "Bad/../name")
    assert C.enabled_items(s["sticker"])[:1] == [("o:Panda", "Panda")]


def test_batch_limits_and_checks(tmp_path):
    mk, st = maker(tmp_path, aifun_provider="mock")
    with pytest.raises(ValueError, match="at least one"):
        mk.start([])
    with pytest.raises(ValueError, match="At most 40"):
        mk.start([items("Panda")[0]] * 41)
    with pytest.raises(ValueError, match="unknown idea"):
        mk.start([{"kind": "sticker", "name": "Robot", "prompt": "a robot waving"}])
    with pytest.raises(ValueError, match="not allowed"):
        mk.start([{"kind": "companion", "name": "Panda", "prompt": "a panda holding a gun"}])
    mk.start([items("Panda")[0]] * 40)
    with pytest.raises(ValueError, match="Keep or discard"):
        mk.start([items("Panda")[0]] * 9)                           # 40 + 9 > 48 waiting
    mk.discard("all")
    assert mk.status()["waiting"] == []
    st.update({"aifun_provider": "gemini"})
    mk2 = M.Maker(stores(tmp_path), st.get, lambda p: "", sync=True)
    with pytest.raises(ValueError, match="API key"):
        mk2.start(items("Panda"))


def test_one_bad_picture_does_not_stop_the_rest(tmp_path, monkeypatch):
    mk, st = maker(tmp_path, aifun_provider="mock")
    real = M.call_mock

    def flaky(kind, name, key="green", seed=0):
        if name == "Owl":
            return real("background", name)                         # a full picture, no plain background
        return real(kind, name, key, seed)
    monkeypatch.setattr(M, "call_mock", flaky)
    out = mk.start(items("Owl", "Puppy", "Kitten"))
    assert [w["name"] for w in out["waiting"]] == ["Puppy", "Kitten"]
    assert out["failed"][0]["name"] == "Owl" and "plain green" in out["failed"][0]["error"]


# ---------------------------------------------------------------- the real services (fake server)
def green_sticker():
    im = Image.new("RGB", (512, 512), (4, 252, 6))
    ImageDraw.Draw(im).ellipse([120, 120, 392, 392], fill=(250, 200, 40), outline=(255, 255, 255), width=10)
    return im


def test_openai_words_only_call(tmp_path, fake):
    mk, st = maker(tmp_path, aifun_provider="openai", aifun_model="gpt-image-2.5-flare", art_php_each=2)
    mk.base_url_fn = lambda: fake.url
    fake.reply["/v1/images/generations"] = {"data": [{"b64_json": b64png(green_sticker())}]}
    out = mk.start(items("Star Burst", "Beach Sunset"), "high")
    assert len(out["waiting"]) == 2 and out["spent_php"] == 4.0
    calls = [c for c in fake.calls if c["path"] == "/v1/images/generations"]
    assert len(calls) == 2
    body = json.loads(calls[0]["raw"])
    assert body["model"] == "gpt-image-2.5-flare" and body["quality"] == "high" and body["n"] == 1
    assert body["size"] in ("1024x1024", "1536x1024") and "#00FF00" in json.loads(calls[0]["raw"] if body["size"] == "1024x1024" else calls[1]["raw"])["prompt"]
    assert calls[0]["headers"]["authorization"] == "Bearer " + KEY
    assert "image" not in body                                      # no photo of anyone is sent
    # a refusal that echoes the key is shown without it
    fake.status["/v1/images/generations"] = 401
    fake.reply["/v1/images/generations"] = {"error": {"message": "Incorrect API key provided: sk-abcdefgh1234567890", "code": "invalid_api_key"}}
    mk.discard("all")
    out = mk.start(items("Star Burst"))
    assert out["waiting"] == [] and "sk-abcdefgh" not in json.dumps(out) and "refused the API key" in out["failed"][0]["error"]
    assert out["spent_php"] == 4.0                                  # a refused call is not counted


def test_gemini_words_only_call(tmp_path, fake):
    mk, st = maker(tmp_path, aifun_provider="gemini", aifun_model="gemini-2.5-flash-image")
    mk.base_url_fn = lambda: fake.url
    path = "/v1/models/gemini-2.5-flash-image:generateContent"
    fake.reply[path] = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64png(green_sticker())}}]}}]}
    out = mk.start(items("Love Heart"))
    assert len(out["waiting"]) == 1 and out["spent_php"] == round(0.039 * st.get()["aifun_usd_php"], 2)
    body = json.loads(fake.calls[0]["raw"])
    parts = body["contents"][0]["parts"]
    assert len(parts) == 1 and "text" in parts[0] and "inline_data" not in json.dumps(body)       # words only
    assert body["generationConfig"]["responseFormat"]["image"]["aspectRatio"] == "1:1"
    assert fake.calls[0]["headers"]["x-goog-api-key"] == KEY
    fake.status[path] = 429
    out = mk.start(items("Love Heart"))
    assert "billing" in out["failed"][-1]["error"]


# ---------------------------------------------------------------- admin endpoints
def test_http_art_maker(ctx, fake):
    ctx.login()
    code, j = ctx.j("POST", "/api/admin/art/state", {})
    assert code == 200 and j["provider"] == "gemini" and j["has_key"] is False and len(j["ideas"]) == len(M.CATALOG)
    ctx.j("POST", "/api/admin/aifun/key", {"key": KEY, "provider": "gemini"})
    code, j = ctx.j("POST", "/api/admin/art/state", {})
    assert j["has_key"] is True and KEY not in json.dumps(j)
    assert KEY not in json.dumps(ctx.j("GET", "/api/admin/state")[1])
    ctx.j("POST", "/api/admin/settings", {"aifun_provider": "mock"})
    pick = items("Navy Glow Studio", "Fiesta", "Gold Crown")
    code, j = ctx.j("POST", "/api/admin/art/start", {"items": pick})
    assert code == 400 and "confirm" in j["error"]                 # the cost must be confirmed first
    pick[1] = {**pick[1], "prompt": "paper flowers and banderitas in the corners"}
    code, j = ctx.j("POST", "/api/admin/art/start", {"confirm": True, "items": pick})
    assert code == 200 and len(j["waiting"]) == 3
    assert ctx.app.settings.get()["art_prompts"] == {"frame:Fiesta": "paper flowers and banderitas in the corners"}
    w = {x["name"]: x["id"] for x in j["waiting"]}
    code, _, png = ctx.call("GET", f"/api/admin/art/{w['Fiesta']}.png")
    assert code == 200 and Image.open(io.BytesIO(png)).mode == "RGBA"
    assert ctx.call("GET", "/api/admin/art/nothere.png")[0] == 404
    code, j = ctx.j("POST", "/api/admin/art/keep", {"id": w["Fiesta"], "name": "Town Fiesta"})
    assert code == 200 and j["kept"] == {"kept": "Town Fiesta", "kind": "frame"}
    ctx.j("POST", "/api/admin/art/keep", {"id": w["Gold Crown"]})
    ctx.j("POST", "/api/admin/art/discard", {"id": w[pick[0]["name"]]})
    # the kept art is offered to customers like a Browse import
    ctx.app.settings.update({"edition": "event"})
    code, fr = ctx.j("GET", "/api/kiosk/frames")
    assert any(i["id"] == "o:Town Fiesta" for i in fr["items"])
    code, sk = ctx.j("GET", "/api/kiosk/stickers")
    assert sk["enabled"] and [i["id"] for i in sk["items"]] == ["o:Gold Crown"]
    code, j = ctx.j("POST", "/api/admin/art/reset", {"kind": "frame", "name": "Fiesta"})
    assert code == 200 and ctx.app.settings.get()["art_prompts"] == {}
    # the screen needs a login like the rest of Admin
    assert ctx.call("POST", "/api/admin/art/state", {}, token=False)[0] == 401
    assert ctx.call("GET", f"/api/admin/art/{w['Gold Crown']}.png", token=False)[0] == 401
