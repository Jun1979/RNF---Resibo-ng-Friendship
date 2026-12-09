"""Event background changer + accessory stickers (hat, curly hair, band-aid, mustache ...)."""
import base64
import io
import os
import random
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import accessories as A  # noqa: E402
import backdrops as BD  # noqa: E402
import booth as B  # noqa: E402
import camera as C  # noqa: E402
import companions as CO  # noqa: E402
import humor as H  # noqa: E402
import segment as SG  # noqa: E402
from settings import Settings  # noqa: E402
import test_kiosk as TK  # noqa: E402

needs_seg = pytest.mark.skipif(not SG.Segmenter().available(), reason="OpenCV or the model file is missing")


@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    yield b, st, tmp_path
    b.close()


def photo_with_person(size=(320, 240)):
    img = Image.new("RGB", size, (30, 160, 60))                    # a green wall ...
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    w, h = size
    d.ellipse([w * .38, h * .12, w * .62, h * .42], fill=(236, 190, 150))      # ... a head
    d.rounded_rectangle([w * .25, h * .42, w * .75, h * 1.1], radius=40, fill=(200, 60, 40))   # ... and shoulders
    return img


def to_event(b, st, tpl="strip2"):
    st.update({"edition": "event", "printer": {**st.get()["printer"], "kind": "sim"}})
    b.start()
    b.set_template(tpl)


# ---------------- accessories ----------------
def test_every_accessory_draws_tight_and_is_in_the_tray():
    assert len(A.BUILTIN) >= 9
    for n in A.BUILTIN:
        art = A.draw(n)
        assert art.mode == "RGBA" and art.getbbox() is not None and n in A.DEFAULT_H
        assert art.width < 800 and art.height < 800
    assert {"Party Hat", "Curly Hair", "Band-Aid", "Mustache"} <= set(A.BUILTIN)
    ids = [i for i, _ in CO.enabled_items(None, True, [], True)]
    assert "a:Mustache" in ids and "b:Ghost Buddy" in ids
    assert not [i for i in CO.enabled_items(None, True, [], False) if i[0].startswith("a:")]
    assert [i for i, _ in CO.enabled_items(None, True, ["Mustache"], True)].count("a:Mustache") == 0
    assert CO.art_for("a:Crown", None).getbbox() and CO.default_h("a:Band-Aid") < CO.default_h("a:Party Hat")
    with pytest.raises(LookupError):
        CO.art_for("a:Nope", None)


def test_own_sticker_cannot_reuse_an_accessory_name(tmp_path):
    st = CO.Store(tmp_path / "c")
    buf = io.BytesIO(); Image.new("RGBA", (40, 60), (255, 0, 0, 255)).save(buf, "PNG")
    with pytest.raises(ValueError):
        st.add("Mustache", buf.getvalue())


def test_friendship_receipt_gets_accessories_but_they_are_not_company(env):
    b, st, d = env
    st.update({"printer": {**st.get()["printer"], "kind": "sim"}})
    b.start(); b.set_people(kind="solo")
    hat = {"id": "a:Party Hat", "cx": .5, "cy": .2, "h": .3}
    pup = {"id": "b:Street Pup", "cx": .8, "cy": .7, "h": .3}
    b.capture([hat, pup])
    assert b.companion == "Street Pup"                              # the hat is not "with you" on the receipt
    b.end(); st.update({"accessories_enabled": False}); b.start(); b.set_people(kind="solo")
    b.capture([hat])
    assert b.companion is None                                      # accessories switched off: ignored


# ---------------- backdrops ----------------
def test_builtin_backdrops_render_at_any_size_and_owner_store(tmp_path):
    for n in BD.BUILTIN:
        img = BD.render("g:" + n, (320, 240))
        assert img.mode == "RGB" and img.size == (320, 240)
    assert [i for i, _ in BD.items(None)][:2] == ["none", "blur"]
    assert "g:White" not in [i for i, _ in BD.items(None, ["White"])]
    assert [i for i, _ in BD.items(None, ["My own background"])][0] == "none"       # never hide "keep mine"
    st = BD.Store(tmp_path / "bg")
    buf = io.BytesIO(); Image.new("RGB", (900, 500), (10, 200, 90)).save(buf, "PNG")
    st.add("Our Wall", buf.getvalue())
    assert st.names() == ["Our Wall"] and "o:Our Wall" in [i for i, _ in BD.items(st)]
    assert BD.render("o:Our Wall", (200, 200), st).size == (200, 200)
    for bad in ("../x", "", "White"):
        with pytest.raises(ValueError):
            st.add(bad, buf.getvalue())
    with pytest.raises(ValueError):
        st.add("Fake", b"not a picture")
    st.remove("Our Wall"); assert st.names() == []
    with pytest.raises(LookupError):
        BD.render("g:Nope", (10, 10))
    assert BD.thumb("blur").size == (160, 120) and BD.thumb("g:Sunset").size == (160, 120)


@needs_seg
def test_segmenter_cuts_out_a_person_shape():
    sg = SG.Segmenter()
    img = photo_with_person()
    a = sg.alpha(img)
    assert a.mode == "L" and a.size == img.size
    import numpy as np
    arr = np.asarray(a)
    assert arr.min() < 30 and arr.max() > 225                       # both background and person exist
    assert arr[:, :8].mean() < 60                                   # the wall at the edge is background


def test_composite_math():
    ph = Image.new("RGB", (40, 30), (200, 0, 0))
    bg = Image.new("RGB", (40, 30), (0, 0, 200))
    assert SG.composite(ph, Image.new("L", (40, 30), 255), bg).getpixel((5, 5)) == (200, 0, 0)
    assert SG.composite(ph, Image.new("L", (40, 30), 0), bg).getpixel((5, 5)) == (0, 0, 200)
    mid = SG.composite(ph, Image.new("L", (40, 30), 128), bg).getpixel((5, 5))
    assert 90 < mid[0] < 110 and 90 < mid[2] < 110


def test_segmenter_unavailable_without_model(tmp_path):
    sg = SG.Segmenter(tmp_path / "missing.onnx")
    assert sg.available() is False


# ---------------- booth flow ----------------
@needs_seg
def test_event_background_applies_to_every_frame_and_can_change_later(env):
    b, st, d = env
    b.preview.cam = type("Cam", (), {"frame": lambda self: photo_with_person(), "stop": lambda self: None, "kind": "fake"})()
    to_event(b, st)
    s = b.public_state()
    assert s["bg_on"] is True and s["bg"] == "none" and s["stickers_on"] is True and s["sticker_max"] == 0
    b.capture(); plain0 = b.frame_image(0)
    b.set_background("g:Sunshine")                                  # photo 1 is already taken: it is redone
    assert b.public_state()["bg"] == "g:Sunshine"
    redone = b.frame_image(0)
    assert redone.tobytes() != plain0.tobytes() and redone.getpixel((4, 4))[0] > 200 and redone.getpixel((4, 4))[2] < 140   # yellow wall
    b.capture()                                                     # photo 2 gets the same background
    assert b.public_state()["state"] == "review" and b.frame_image(1).getpixel((4, 4))[0] > 200
    b.set_background("g:Midnight")
    assert b.frame_image(0).getpixel((4, 4))[2] > b.frame_image(0).getpixel((4, 4))[0]        # dark blue now
    b.set_background("none")
    assert b.frame_image(0).getpixel((4, 4))[1] > 120               # the green wall is back
    with pytest.raises(B.BoothError):
        b.set_background("g:Nope")
    b.set_background("blur"); assert b.frame_image(0).size == (320, 240)
    b.retake(0)
    assert b.frames_raw[0] is None and b.frames_alpha[0] is None


@needs_seg
def test_event_stickers_land_on_the_frame_and_stay_after_a_background_change(env):
    b, st, d = env
    b.preview.cam = type("Cam", (), {"frame": lambda self: photo_with_person(), "stop": lambda self: None, "kind": "fake"})()
    to_event(b, st, "single")
    b.capture([{"id": "a:Party Hat", "cx": .5, "cy": .25, "h": .3}, {"id": "a:Nope", "cx": .5, "cy": .5, "h": .3}, {"id": "b:Ghost Buddy", "cx": 2, "cy": .5, "h": .3}])
    with_hat = b.frame_image(0)
    assert with_hat.tobytes() != b.frames_raw[0].tobytes() and len(b.frames_stk[0]) == 1      # bad ones skipped
    b.set_background("g:Mint")
    assert b.frame_image(0).tobytes() != with_hat.tobytes() and len(b.frames_stk[0]) == 1


def test_background_not_in_friendship_or_when_off(env):
    b, st, d = env
    st.update({"edition": "friendship"})
    b.start()
    assert b.public_state().get("bg_on") is None
    with pytest.raises(B.BoothError):
        b.set_background("blur")
    b.end()
    to_event(b, st, "single")
    st.update({"event_bg": False})
    assert b.public_state()["bg_on"] is False
    with pytest.raises(B.BoothError):
        b.set_background("blur")


def test_event_pictures_and_raw_frames_are_wiped(env):
    b, st, d = env
    to_event(b, st, "single")
    b.capture()
    assert b.frames_raw[0] is not None
    b.end()
    assert b.frames == [] and b.frames_raw == [] and b.frames_alpha == [] and b.bg == "none"
    assert not list(d.rglob("*.jpg")) and not list(d.rglob("*.png"))


def test_live_preview_transform_only_in_event_shoot(env):
    b, st, d = env
    img = photo_with_person()
    assert b.live_frame(img) is img                                 # idle: untouched
    to_event(b, st, "single")
    assert b.live_frame(img) is img                                 # no background chosen
    if SG.Segmenter().available():
        b.set_background("g:Sunshine")
        out = b.live_frame(img)
        assert out is not img and out.size == img.size and out.getpixel((3, 3))[2] < 140
    cam = C.FakeCamera((64, 48))
    pre = C.Preview("fake", lambda src: cam)
    chunk = next(pre.mjpeg(transform=lambda im: im.resize((32, 24))))
    assert chunk.startswith(b"--rnfframe")
    pre.close()


def test_settings_validation(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["event_bg"] is True and st.get()["accessories_enabled"] is True and st.get()["event_bg_off"] == []
    st.update({"event_bg_off": ["White", "White", "Ocean"], "event_bg": False, "accessories_enabled": False})
    assert st.get()["event_bg_off"] == ["Ocean", "White"] and st.get()["event_bg"] is False
    with pytest.raises(ValueError):
        st.update({"event_bg_off": "White"})
    with pytest.raises(ValueError):
        st.update({"event_bg": "yes"})


# ---------------- HTTP ----------------
@pytest.fixture()
def ctx(tmp_path):
    c = TK.make_ctx(tmp_path)
    yield c
    TK.close(c)


def test_http_endpoints(ctx):
    ctx.app.settings.update({"edition": "event"})
    code, j = ctx.j("GET", "/api/kiosk/stickers")
    assert code == 200 and any(i["acc"] and i["id"] == "a:Mustache" and i["h"] < 0.2 for i in j["items"]) and any(not i["acc"] for i in j["items"])
    code, _, png = ctx.call("GET", "/api/kiosk/sticker/" + "a:Mustache".replace(":", "%3A") + ".png")
    assert code == 200 and png[:4] == b"\x89PNG"
    code, j = ctx.j("GET", "/api/kiosk/backgrounds")
    assert code == 200 and j["current"] == "none" and "g:Sunburst" in [i["id"] for i in j["items"]]
    code, _, png = ctx.call("GET", "/api/kiosk/background/g%3ASunburst.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    assert ctx.call("GET", "/api/kiosk/background/g%3ANope.png")[0] == 404
    assert ctx.j("POST", "/api/kiosk/background", {"id": "blur"})[0] in (400, 409, 422)       # not in a session yet
    ctx.login()
    code, a = ctx.j("GET", "/api/admin/state")
    assert "Party Hat" in a["companions"]["accessories"] and "Sunset" in a["backgrounds"]["builtin"] and "available" in a["backgrounds"]
    raw = io.BytesIO(); Image.new("RGB", (300, 200), (200, 20, 20)).save(raw, "PNG")
    code, a = ctx.j("POST", "/api/admin/background/add", {"name": "Red Wall", "data_b64": base64.b64encode(raw.getvalue()).decode()})
    assert code == 200 and a["backgrounds"]["own"] == ["Red Wall"]
    code, _, png = ctx.call("GET", "/api/admin/background/o%3ARed%20Wall.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    code, a = ctx.j("POST", "/api/admin/background/remove", {"name": "Red Wall"})
    assert a["backgrounds"]["own"] == []
