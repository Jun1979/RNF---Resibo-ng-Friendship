"""Event background changer + the owner's stickers (dress-up ones like a hat, and companions)."""
import base64
import io
import os
import random
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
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


def own_png(color=(255, 0, 0, 255), size=(40, 60)):
    buf = io.BytesIO(); Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


# ---------------- the owner's stickers (no built-in drawings) ----------------
def test_only_the_owners_stickers_are_offered_and_old_ids_are_ignored(tmp_path):
    assert CO.BUILTIN == {} and CO.enabled_items(None, True, [], True) == []
    st = CO.Store(tmp_path / "c")
    assert CO.enabled_items(st, True, [], True) == []                         # nothing yet: no Sticker button
    st.add("Party Hat", own_png()); st.add("Pal", own_png((0, 0, 255, 255)))
    assert [i for i, _ in CO.enabled_items(st, False, ["Pal"], False)] == ["o:Party Hat"]
    assert CO.art_for("o:Pal", st).size[1] > 0
    for old in ("a:Mustache", "b:Ghost Buddy", "o:Nope"):
        with pytest.raises(LookupError):
            CO.art_for(old, st)


def test_friendship_receipt_dress_up_stickers_are_not_company(env):
    b, st, d = env
    b.companions.add("Party Hat", own_png()); b.companions.add("Pup", own_png((0, 0, 255, 255)))
    st.update({"printer": {**st.get()["printer"], "kind": "sim"}, "sticker_dress": ["Party Hat"]})
    b.start(); b.set_people(kind="solo")
    hat = {"id": "o:Party Hat", "cx": .5, "cy": .2, "h": .3}
    pup = {"id": "o:Pup", "cx": .8, "cy": .7, "h": .3}
    old = {"id": "b:Street Pup", "cx": .3, "cy": .7, "h": .3}
    b.capture([hat, pup, old])
    assert b.companion == "Pup"                                     # the hat is not "with you"; an old built-in id is skipped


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
    b.companions.add("Party Hat", own_png())
    to_event(b, st, "single")
    b.capture([{"id": "o:Party Hat", "cx": .5, "cy": .25, "h": .3}, {"id": "a:Nope", "cx": .5, "cy": .5, "h": .3}, {"id": "b:Ghost Buddy", "cx": 2, "cy": .5, "h": .3}])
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
    assert code == 200 and j["enabled"] is False and j["items"] == []                    # nothing of the owner's yet
    assert ctx.call("GET", "/api/kiosk/sticker/a%3AMustache.png")[0] == 404
    ctx.app.booth.companions.add("Hat", own_png()); ctx.app.booth.companions.add("Pal", own_png())
    ctx.app.settings.update({"sticker_dress": ["Hat"]})
    code, j = ctx.j("GET", "/api/kiosk/stickers")
    assert j["enabled"] is True and any(i["acc"] and i["id"] == "o:Hat" and i["h"] < 0.3 for i in j["items"]) and any(not i["acc"] for i in j["items"])
    code, _, png = ctx.call("GET", "/api/kiosk/sticker/o%3AHat.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    code, j = ctx.j("GET", "/api/kiosk/backgrounds")
    assert code == 200 and j["current"] == "none" and "g:Sunset" in [i["id"] for i in j["items"]] and j["groups"] == ["Plain"]
    code, _, png = ctx.call("GET", "/api/kiosk/background/g%3ASunset.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    assert ctx.call("GET", "/api/kiosk/background/g%3ANope.png")[0] == 404
    assert ctx.j("POST", "/api/kiosk/background", {"id": "blur"})[0] in (400, 409, 422)       # not in a session yet
    ctx.login()
    code, a = ctx.j("GET", "/api/admin/state")
    assert a["companions"]["builtin"] == [] and "Sunset" in a["backgrounds"]["builtin"] and "available" in a["backgrounds"]
    raw = io.BytesIO(); Image.new("RGB", (300, 200), (200, 20, 20)).save(raw, "PNG")
    code, a = ctx.j("POST", "/api/admin/background/add", {"name": "Red Wall", "data_b64": base64.b64encode(raw.getvalue()).decode()})
    assert code == 200 and a["backgrounds"]["own"] == ["Red Wall"]
    code, _, png = ctx.call("GET", "/api/admin/background/o%3ARed%20Wall.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    code, a = ctx.j("POST", "/api/admin/background/remove", {"name": "Red Wall"})
    assert a["backgrounds"]["own"] == []


# ---------------- magazine "studio" look: plain cover colour behind the person, head in front of the name ----------------
def cover_with_name(name_rgb, accent=(30, 50, 140)):
    """A 300x400 cover overlay: a masthead band in name_rgb, a small accent box, a see-through middle."""
    from PIL import ImageDraw
    im = Image.new("RGBA", (300, 400), (255, 255, 255, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 300, 70], fill=name_rgb + (255,))
    d.rectangle([4, 300, 60, 340], fill=accent + (255,))
    d.rectangle([240, 350, 290, 390], fill=(255, 255, 255, 255))
    buf = io.BytesIO(); im.save(buf, "PNG")
    return buf.getvalue()


def test_studio_colour_keeps_the_magazine_name_readable():
    import photoframes as PF
    light_name = Image.open(io.BytesIO(cover_with_name((250, 250, 250))))
    dark_name = Image.open(io.BytesIO(cover_with_name((15, 15, 15), accent=(230, 190, 40))))
    c1, c2 = PF.studio_colour(light_name), PF.studio_colour(dark_name)
    assert c1 in PF.STUDIO_COLOURS and c2 in PF.STUDIO_COLOURS
    assert PF._lum(c1) < 0.3                                        # white name: a deep backdrop
    assert PF._lum(c2) > 0.6 and c2 == (232, 186, 36)               # black name, yellow accent: the yellow backdrop
    assert PF.studio_colour(light_name) == c1                       # the same cover always gets the same colour


def test_magazine_studio_look_with_the_green_screen(env):
    b, st, d = env
    b.preview.cam = type("Cam", (), {"frame": lambda self: photo_with_person(), "stop": lambda self: None, "kind": "fake"})()
    b.covers.add("Night", cover_with_name((250, 250, 250)))
    b.covers.add("Sunny", cover_with_name((15, 15, 15), accent=(230, 190, 40)))
    st.update({"event_cut": "green", "event_bg_default": "none"})
    to_event(b, st, "magazine")
    b.set_photo_frame("m:Night")
    live = b.live_frame(photo_with_person())                        # the live picture shows the studio colour too
    assert live.getpixel((4, 120))[1] < 90 and live.getpixel((160, 60))[0] > 200
    b.capture()
    img = b.frame_image(0).convert("RGB")
    assert img.size == (180, 240)
    wall = img.getpixel((6, 150))
    assert PF_lum(wall) < 0.3 and wall[1] < 90                      # the green wall became the cover's deep colour
    head = img.getpixel((90, 36))                                   # inside the masthead band, on the head
    assert head[0] > 200 and head[2] < 190 and head != (250, 250, 250)   # the head stands in front of the name
    assert img.getpixel((175, 10)) == (250, 250, 250)               # the name itself is still there beside the head
    b.set_photo_frame("m:Sunny")                                    # a new cover brings its own colour
    assert b.frame_image(0).convert("RGB").getpixel((6, 150))[0] > 200
    st.update({"event_cover_studio": False})                        # the owner switched the look off
    b.set_photo_frame("m:Night")
    off = b.frame_image(0).convert("RGB")
    assert off.getpixel((6, 150))[1] > 120                          # the green wall is back
    assert off.getpixel((90, 36)) == (250, 250, 250)                # and the name covers the head again
    st.update({"event_cover_studio": True})
    b.set_background("g:Sunshine")                                  # the customer's background wins over the studio colour
    assert b.frame_image(0).convert("RGB").getpixel((90, 36)) == (250, 250, 250)
    b.set_background("none")
    b.print()
    assert b.public_state()["state"] == "done" and b.last_print_ok


def test_magazine_studio_look_skipped_without_a_cut_out(env):
    b, st, d = env
    b.preview.cam = type("Cam", (), {"frame": lambda self: photo_with_person(), "stop": lambda self: None, "kind": "fake"})()
    b.covers.add("Night", cover_with_name((250, 250, 250)))
    b.segmenter.available = lambda: False
    st.update({"event_cut": "ai"})
    to_event(b, st, "magazine")
    assert b.cover_studio() is None
    b.capture()
    img = b.frame_image(0).convert("RGB")
    assert img.getpixel((6, 150))[1] > 120 and img.getpixel((90, 36)) == (250, 250, 250)   # photo as it was


def PF_lum(c):
    return (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) / 255.0
