"""Photo strip: green screen (chroma key), plain backgrounds, the owner's frames and the "Words Only" frame."""
import base64
import io
import os
import random
import sys
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(__file__))
import backdrops as BD  # noqa: E402
import booth as B  # noqa: E402
import chroma as CH  # noqa: E402
import humor as H  # noqa: E402
import photoframes as PF  # noqa: E402
import segment as SG  # noqa: E402
from settings import Settings  # noqa: E402
import test_kiosk as TK  # noqa: E402

CLOTH = np.array([38, 172, 72], np.float32)


def green_scene(w=640, h=480, person=True, seed=3, cloth=CLOTH):
    """A fake green-screen photo: uneven light and folds on the cloth, camera noise, a person with soft (anti-aliased)
    edges, thin hair strands, and green light bounced onto the person's edge (spill). Returns (picture, true mask)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    light = 0.72 + 0.28 * np.exp(-(((xx - w * .45) / (w * .7)) ** 2 + ((yy - h * .35) / (h * .8)) ** 2))
    bg = cloth[None, None, :] * light[..., None] * (0.93 + 0.07 * np.sin(xx / 37.0))[..., None]
    if not person:
        img, mask = bg, np.zeros((h, w), np.float32)
    else:
        S = 4
        big = Image.new("L", (w * S, h * S), 0)
        d = ImageDraw.Draw(big)
        d.ellipse([w * S * .40, h * S * .10, w * S * .60, h * S * .42], fill=255)
        d.rounded_rectangle([w * S * .25, h * S * .40, w * S * .75, h * S * 1.2], radius=60 * S, fill=255)
        for k in range(9):                                        # hair strands, 3 px wide
            x0 = w * S * (.42 + k * .02)
            d.line([x0, h * S * .12, x0 - 30 * S + k * 7 * S, h * S * .03], fill=255, width=3 * S)
        mask = np.asarray(big.resize((w, h), Image.LANCZOS), np.float32) / 255
        col = np.zeros((h, w, 3), np.float32)
        col[...] = (200, 60, 50)                                  # red shirt
        col[yy < h * .42] = (232, 188, 150)                       # skin
        col[yy < h * .2] = (35, 28, 24)                           # dark hair
        edge = np.clip(1 - np.abs(mask * 2 - 1), 0, 1)
        g = int(np.argmax(cloth))
        col[..., g] += 45 * edge                                  # the cloth's glow on the person's edge
        img = col * mask[..., None] + bg * (1 - mask[..., None])
    img = img + rng.normal(0, 4, img.shape)
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)), mask


def away_from_edge(mask, px, inside):
    m = Image.fromarray(((mask > 0.5) if inside else (mask <= 0.5)).astype(np.uint8) * 255)
    return np.asarray(m.filter(ImageFilter.MinFilter(2 * px + 1))) > 0


# ---------------------------------------------------------------- chroma key
def test_calibrate_then_key_gives_clean_edges():
    empty, _ = green_scene(person=False)
    cal = CH.calibrate(empty)
    assert cal["cloth_share"] > 0.95 and 10 <= cal["tolerance"] <= 90
    assert cal["color"][1] > cal["color"][0] + 60 and cal["color"][1] > cal["color"][2] + 60
    p = CH.Params(tuple(cal["color"]), cal["tolerance"], 30, 60)
    img, mask = green_scene()
    t = time.time()
    src, a = CH.cut(img, p)
    assert time.time() - t < 1.0                                   # fast enough for the live preview on a small PC
    A = np.asarray(a, np.float32) / 255
    cloth, person = away_from_edge(mask, 3, False), away_from_edge(mask, 3, True)
    assert (A[cloth] < 0.02).mean() > 0.999                        # the whole cloth goes, shadows and folds too
    assert (A[person] > 0.98).mean() > 0.999                       # the whole person stays (dark hair included)
    hair = (mask > 0.6) & (np.mgrid[0:480, 0:640][0] < 480 * .1)
    assert A[hair].mean() > 0.6                                    # thin hair strands are kept
    out = np.asarray(SG.composite(src, a, Image.new("RGB", img.size, (200, 40, 200))), np.float32)
    band = ~cloth & ~person
    greenness = out[..., 1] - np.maximum(out[..., 0], out[..., 2])
    assert greenness[band].max() < 20                              # no green rim on the new background
    assert np.percentile(greenness[band], 99) < 0
    face = out[int(480 * .3), 320]
    assert abs(face[0] - 232) < 20 and abs(face[1] - 188) < 25     # skin keeps its colour (despill is gentle inside)


def test_blue_screen_works_too():
    blue = np.array([40, 80, 190], np.float32)
    empty, _ = green_scene(person=False, cloth=blue)
    cal = CH.calibrate(empty)
    assert CH.channel(cal["color"]) == 2
    img, mask = green_scene(cloth=blue)
    a = np.asarray(CH.alpha(img, CH.Params(tuple(cal["color"]), cal["tolerance"], 30, 60)), np.float32) / 255
    assert (a[away_from_edge(mask, 3, False)] < 0.02).mean() > 0.999 and (a[away_from_edge(mask, 3, True)] > 0.98).mean() > 0.999


def test_calibrate_refuses_a_picture_that_is_not_the_empty_cloth():
    crowded, _ = green_scene(person=False)
    ImageDraw.Draw(crowded).rectangle([0, 0, 290, 479], fill=(200, 60, 50))      # someone fills half the view
    with pytest.raises(CH.CalibrationError, match="Step out"):
        CH.calibrate(crowded)
    with pytest.raises(CH.CalibrationError, match="green or blue"):
        CH.calibrate(Image.new("RGB", (320, 240), (200, 120, 110)))
    with pytest.raises(CH.CalibrationError):
        CH.calibrate(Image.new("RGB", (320, 240), (6, 12, 6)))                  # lights off: far too dark
    assert CH.usable([40, 170, 70]) and CH.usable([30, 60, 200])
    assert not CH.usable([128, 128, 128]) and not CH.usable([1, 2]) and not CH.usable(["a", 1, 2]) and not CH.usable([0, 300, 0])


def test_tolerance_and_spill_do_what_the_admin_says():
    img, mask = green_scene()
    cal = CH.calibrate(green_scene(person=False)[0])
    loose = np.asarray(CH.alpha(img, CH.Params(tuple(cal["color"]), 90, 30, 60)))
    tight = np.asarray(CH.alpha(img, CH.Params(tuple(cal["color"]), 5, 30, 60)))
    assert loose.mean() < tight.mean()                             # more tolerance = more of the picture removed
    p0 = CH.Params(tuple(cal["color"]), cal["tolerance"], 30, 0)
    p1 = CH.Params(tuple(cal["color"]), cal["tolerance"], 30, 100)
    assert CH.despill(img, p0).tobytes() == img.tobytes()
    g0 = np.asarray(img, np.float32)[..., 1].mean()
    assert np.asarray(CH.despill(img, p1), np.float32)[..., 1].mean() < g0
    assert CH.checker((50, 30)).size == (50, 30)


# ---------------------------------------------------------------- plain backgrounds (no drawn scenes)
def test_only_plain_backgrounds_are_built_in():
    names = list(BD.BUILTIN)
    assert set(BD.GROUPS) == {"Plain"} and 8 <= len(names) <= 16 and "White" in names
    assert not {"Beach", "Studio White", "Polka Dots", "Galaxy"} & set(names)
    for n in names:
        img = BD.render("g:" + n, (333, 251))
        assert img.mode == "RGB" and img.size == (333, 251), n
        assert len(img.resize((8, 8)).getcolors(64)) <= 8, n                   # plain: one colour, or a smooth wash
    one = BD.render("g:Sunset", (64, 48))
    ImageDraw.Draw(one).rectangle([0, 0, 63, 47], fill=(255, 0, 0))
    assert BD.render("g:Sunset", (64, 48)).getpixel((5, 5)) != (255, 0, 0)    # the cache hands out copies
    assert BD.group_of("g:White") == "Plain" and BD.group_of("o:x") == BD.OWN_GROUP and BD.group_of("none") == "Plain"


def test_names_from_files_and_case_insensitive_builtin_names(tmp_path):
    assert BD.name_from_file("C:\\Users\\x\\My_Beach-2.PNG") == "My Beach-2"
    assert BD.name_from_file("folder/../@@@.png") == ""
    assert BD.name_from_file("a" * 40 + ".jpg") == "a" * 24
    assert BD.NAME_RE.match(BD.name_from_file("  ..Wow!! party__time.webp"))
    st = BD.Store(tmp_path / "bg")
    buf = io.BytesIO(); Image.new("RGB", (300, 200), (10, 20, 200)).save(buf, "PNG")
    with pytest.raises(ValueError):
        st.add("sunset", buf.getvalue())                           # "Sunset" is built in
    st.add("Our Beach", buf.getvalue())
    assert BD.render("o:Our Beach", (40, 30), st).size == (40, 30)


# ---------------------------------------------------------------- frames: no drawn ones, only "Words Only"
def test_no_drawn_frames_only_the_owners_words():
    assert list(PF.BUILTIN) == ["Words Only"]
    assert PF.items(None) == [("none", "No frame")]                                    # no words typed: nothing to offer
    assert PF.items(None, (), "Happy 7th!") == [("none", "No frame"), ("g:Words Only", "Words Only")]
    for size in ((480, 360), (300, 480), (600, 220)):
        over = PF.render("g:Words Only", size, text="Happy 7th Birthday!")
        a = np.asarray(over.getchannel("A"))
        h, w = a.shape
        assert over.size == size and a[: int(h * .6)].max() == 0                       # the faces stay clear
        assert a[int(h * .8):].max() > 200                                              # the words are there
    empty = PF.render("g:Words Only", (200, 150))
    assert empty.getbbox() is None                                                      # no words: nothing drawn
    photo = Image.new("RGB", (320, 240), (10, 120, 220))
    assert PF.apply(photo, "none") is photo and PF.apply(photo, "g:Birthday") is photo  # an old drawn frame id: no frame
    assert PF.caption_for("Words Only", "  Happy  7th! ") == "Happy 7th!" and PF.caption_for("Birthday", "x") == ""
    assert PF.group_of("g:Words Only") == "Plain" and PF.group_of("o:x") == PF.OWN_GROUP
    assert PF.thumb("g:Words Only", text="Hi").size == (240, 180) and PF.thumb("none").size == (240, 180)


def _frame_png(size=(400, 300), hole=True, color=(255, 120, 0, 255)):
    img = Image.new("RGBA", size, color)
    if hole:
        ImageDraw.Draw(img).rectangle([40, 40, size[0] - 40, size[1] - 40], fill=(0, 0, 0, 0))
    buf = io.BytesIO(); img.save(buf, "PNG")
    return buf.getvalue()


def test_owner_frames_must_have_a_see_through_middle(tmp_path):
    st = PF.Store(tmp_path / "pf")
    st.add("Company Party", _frame_png())
    assert st.names() == ["Company Party"] and ("o:Company Party", "Company Party") in PF.items(st)
    over = PF.render("o:Company Party", (200, 120), st)
    assert over.size == (200, 120) and over.getpixel((100, 60))[3] == 0 and over.getpixel((2, 2))[3] == 255
    with pytest.raises(ValueError, match="see-through middle"):
        st.add("Solid", _frame_png(hole=False))
    with pytest.raises(ValueError, match="almost all see-through"):
        st.add("Empty", _frame_png(color=(0, 0, 0, 0)))
    with pytest.raises(ValueError, match="not a picture"):
        st.add("Junk", b"nope")
    for bad in ("../x", "", "words only", "No frame"):
        with pytest.raises(ValueError):
            st.add(bad, _frame_png())
    assert [i for i, _ in PF.items(st, ["Company Party"])] == ["none"]
    assert PF.items(st, ["No frame"])[0] == ("none", "No frame")                  # "no frame" can never be hidden
    st.remove("Company Party"); assert st.names() == []
    with pytest.raises(LookupError):
        PF.render("o:Company Party", (10, 10), st)


# ---------------------------------------------------------------- booth flow (green screen needs no OpenCV)
@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    yield b, st, tmp_path
    b.close()


def green_booth(b, st, pic, **extra):
    cal = CH.calibrate(green_scene(person=False)[0])
    b.preview.cam = type("Cam", (), {"frame": lambda self: pic, "stop": lambda self: None, "kind": "fake"})()
    st.update({"edition": "event", "printer": {**st.get()["printer"], "kind": "sim"}, "event_cut": "green",
               "chroma_color": cal["color"], "chroma_tolerance": cal["tolerance"], **extra})


def add_frames(b, *names):
    for i, n in enumerate(names):
        b.pframes.add(n, _frame_png(color=(255, 120 + 40 * i, 0, 255)))


def test_green_screen_strip_starts_with_the_owners_background_and_frame(env):
    b, st, d = env
    pic, _ = green_scene()
    add_frames(b, "Party", "Gala", "Fest")
    green_booth(b, st, pic, event_bg_default="g:White", event_frame="o:Party")
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["bg_on"] is True and s["bg"] == "g:White" and s["pf"] == "o:Party" and s["pf_on"] is True
    b.capture()
    f0 = b.frame_image(0)
    full = b.frames_full[0]
    assert min(full.getpixel((int(full.width * .12), int(full.height * .5)))) > 200   # the green cloth became white
    corner = f0.getpixel((3, 3))
    assert corner != full.getpixel((3, 3)) and corner[0] > 200 and corner[2] < 60       # the owner's frame is on the photo
    b.set_photo_frame("o:Gala")
    assert b.public_state()["pf"] == "o:Gala" and b.frame_image(0).tobytes() != f0.tobytes()
    b.set_photo_frame("none")
    assert b.frame_image(0).tobytes() == b._view(0).tobytes()
    b.set_background("g:Sunset")
    b.capture()
    assert b.public_state()["state"] == "review"
    b.reframe(1.5, 0.5, 0.5, 1)
    b.set_photo_frame("o:Fest")
    for gone in ("g:Nope", "g:Birthday", "g:Words Only"):           # old drawn ids; "Words Only" needs the owner's words
        with pytest.raises(B.BoothError):
            b.set_photo_frame(gone)
    b.print()
    assert b.public_state()["state"] == "done"


def test_words_only_frame_and_no_frame_button_without_frames(env):
    b, st, d = env
    pic, _ = green_scene()
    green_booth(b, st, pic)
    b.start(); b.set_template("strip2")
    assert b.public_state()["pf_on"] is False                         # nothing to pick but "No frame": no Frame button
    b.end()
    st.update({"event_frame_text": "Happy 7th Birthday!", "event_frame": "g:Words Only"})
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["pf"] == "g:Words Only" and s["pf_on"] is True
    b.capture()
    f0 = b.frame_image(0)
    assert f0.tobytes() != crop_full(b).tobytes()                         # the words are on the photo
    assert f0.getpixel((f0.width // 2, 5)) == crop_top(b)              # the top of the photo is untouched
    b.end()


def crop_full(b):
    return B.crop_view(b.frames_full[0], B.event_mod.frame_aspect(b.template, 0), b.frames_view[0])


def crop_top(b):
    v = B.crop_view(b.frames_full[0], B.event_mod.frame_aspect(b.template, 0), b.frames_view[0])
    return v.getpixel((v.width // 2, 5))


def test_frames_off_switches_and_sticker_sheets(env):
    b, st, d = env
    pic, _ = green_scene()
    add_frames(b, "Party", "Gala")
    green_booth(b, st, pic, event_frame="o:Gala", event_frame_pick=False, event_frame_off=["Party"])
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["pf"] == "o:Gala" and s["pf_on"] is False                # the owner fixed the frame for this event
    with pytest.raises(B.BoothError):
        b.set_photo_frame("o:Party")
    b.end()
    st.update({"event_frame_pick": True})
    b.start(); b.set_template("strip2")
    with pytest.raises(B.BoothError, match="not available"):
        b.set_photo_frame("o:Party")                                  # switched off by the owner
    b.end()
    b.start(); b.set_template("sticker6")                             # round stickers: a frame would be cut off
    s = b.public_state()
    assert s["pf"] == "none" and s["pf_on"] is False
    b.end()
    assert b.pframe == "none" and b.bg == "none"


def test_old_saved_drawn_choices_fall_back_quietly(env):
    b, st, d = env
    pic, _ = green_scene(320, 240)
    green_booth(b, st, pic, event_bg_default="g:Beach", event_frame="g:Birthday", sticker_off=["Ghost Buddy"],
                event_frame_off=["Wedding"], event_bg_off=["Galaxy"])
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["bg"] == "none" and s["pf"] == "none"
    b.capture([{"id": "b:Ghost Buddy", "cx": .5, "cy": .5, "h": .3}, {"id": "a:Mustache", "cx": .5, "cy": .5, "h": .1}])
    assert b.frames[0] is not None


def test_live_preview_and_a_missing_default_background(env):
    b, st, d = env
    pic, _ = green_scene(320, 240)
    green_booth(b, st, pic, event_bg_default="o:Gone", event_frame="o:Gone too")
    b.start(); b.set_template("single")
    assert b.public_state()["bg"] == "none" and b.public_state()["pf"] == "none"   # unknown defaults fall back quietly
    assert b.live_frame(pic) is pic
    b.set_background("g:Candy")
    live = b.live_frame(pic)
    assert live is not pic and live.size == pic.size
    px = live.getpixel((10, 120))
    assert not (px[1] > px[0] + 60 and px[1] > px[2] + 60)            # the green is gone from the live picture
    st.update({"event_cut": "ai"})
    if not SG.Segmenter().available():
        assert b.public_state()["bg_on"] is False                     # no model and no green screen: no Background button


def test_settings_for_green_screen_and_frames(tmp_path):
    st = Settings(tmp_path)
    s = st.get()
    assert s["event_cut"] == "ai" and s["event_frame"] == "none" and s["event_frame_pick"] is True and s["event_bg_default"] == "none"
    st.update({"event_cut": "green", "chroma_color": [30, 160, 60], "chroma_tolerance": 40, "chroma_softness": 0,
               "chroma_spill": 100, "event_frame": "g:Words Only", "event_frame_text": "  Happy   18th,  Debutante! ",
               "event_frame_off": ["Fiesta", "Fiesta"], "event_bg_default": "blur"})
    s = st.get()
    assert s["chroma_color"] == [30, 160, 60] and s["event_frame_text"] == "Happy 18th, Debutante!" and s["event_frame_off"] == ["Fiesta"]
    for bad in ({"event_cut": "magic"}, {"chroma_color": [128, 128, 128]}, {"chroma_color": [0, 300, 0]},
                {"chroma_color": "green"}, {"chroma_tolerance": 99}, {"chroma_spill": -1}, {"event_frame": "../x"},
                {"event_frame": "blur"}, {"event_bg_default": "g:" + "x" * 30}, {"event_frame_text": "x" * 33},
                {"event_frame_text": "a\nb"}, {"event_frame_pick": "yes"}, {"event_frame_off": "Fiesta"}):
        with pytest.raises(ValueError):
            st.update(bad)


# ---------------------------------------------------------------- HTTP
@pytest.fixture()
def ctx(tmp_path):
    c = TK.make_ctx(tmp_path, sync_print=True)
    yield c
    TK.close(c)


def test_http_frames_backgrounds_and_green_screen_admin(ctx):
    pic, _ = green_scene(320, 240)
    empty, _ = green_scene(320, 240, person=False)
    cam = {"pic": empty}
    ctx.app.booth.preview.cam = type("Cam", (), {"frame": lambda self: cam["pic"], "stop": lambda self: None, "kind": "fake"})()
    ctx.app.settings.update({"edition": "event", "event_cut": "green"})
    code, j = ctx.j("GET", "/api/kiosk/frames")
    assert code == 200 and j["enabled"] is False and [i["id"] for i in j["items"]] == ["none"]   # nothing to pick yet
    ctx.app.booth.pframes.add("Fiesta", _frame_png()); ctx.app.booth.pframes.add("Debut", _frame_png())
    ctx.app.booth.backgrounds.add("Beach Photo", _frame_png(hole=False))
    code, j = ctx.j("GET", "/api/kiosk/backgrounds")
    assert code == 200 and j["groups"] == [BD.OWN_GROUP, "Plain"] and any(i["id"] == "o:Beach Photo" and i["group"] == BD.OWN_GROUP for i in j["items"])
    code, _, png = ctx.call("GET", "/api/kiosk/background/o%3ABeach%20Photo.png")
    assert code == 200 and Image.open(io.BytesIO(png)).size == (240, 180)
    code, j = ctx.j("GET", "/api/kiosk/frames")
    assert code == 200 and j["current"] == "none" and j["items"][0]["id"] == "none" and j["groups"] == [PF.OWN_GROUP, "Plain"]
    code, _, png = ctx.call("GET", "/api/kiosk/pframe/o%3ADebut.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    assert ctx.call("GET", "/api/kiosk/pframe/g%3ABirthday.png")[0] == 404
    assert ctx.j("POST", "/api/kiosk/pframe", {"id": "o:Debut"})[0] in (400, 409, 422)          # no strip yet
    ctx.j("POST", "/api/kiosk/start", {})
    ctx.j("POST", "/api/kiosk/mode", {"mode": "event"})
    code, st = ctx.j("POST", "/api/kiosk/template", {"id": "strip3"})
    assert code == 200 and st["state"] == "shoot", st
    code, st = ctx.j("POST", "/api/kiosk/pframe", {"id": "o:Fiesta"})
    assert code == 200 and st["pf"] == "o:Fiesta"
    code, _, png = ctx.call("GET", "/api/kiosk/pframe_live/o%3AFiesta.png?a=1.3333")
    over = Image.open(io.BytesIO(png))
    assert code == 200 and over.mode == "RGBA" and abs(over.width / over.height - 1.3333) < 0.01
    assert ctx.call("GET", "/api/kiosk/pframe_live/o%3ADebut.png?a=1.33")[0] == 404              # only the frame in use
    assert ctx.call("GET", "/api/kiosk/pframe_live/o%3AFiesta.png?a=99")[0] == 404
    assert ctx.call("GET", "/api/kiosk/pframe_live/o%3AFiesta.png?a=nan")[0] == 404
    assert ctx.call("GET", "/api/admin/chroma.jpg")[0] == 401                                       # admin only
    ctx.login()
    code, a = ctx.j("GET", "/api/admin/state")
    assert a["pframes"]["builtin"] == ["Words Only"] and a["pframes"]["own"] == ["Debut", "Fiesta"]
    assert a["backgrounds"]["groups"] == {"Plain": list(BD.BUILTIN)}
    code, cal = ctx.j("POST", "/api/admin/chroma/calibrate", {})
    assert code == 200 and cal["color"][1] > 120 and 10 <= cal["tolerance"] <= 90
    cam["pic"] = pic
    code, bad = ctx.j("POST", "/api/admin/chroma/calibrate", {})
    assert code == 400 and "cloth" in bad["error"]
    code, hdr, jpg = ctx.call("GET", "/api/admin/chroma.jpg?c=" + ",".join(map(str, cal["color"])) + "&t=" + str(cal["tolerance"]) + "&s=30&p=60&bg=g%3AWhite")
    assert code == 200 and jpg[:2] == b"\xff\xd8"
    keyed = np.asarray(Image.open(io.BytesIO(jpg)).convert("RGB"), np.float32)
    assert keyed[5:40, 5:40].min() > 200                                                             # the cloth became the white studio
    assert ctx.call("GET", "/api/admin/chroma.jpg?c=x,y,z&t=abc&bg=../../etc")[0] == 200            # junk falls back to saved values
    code, a = ctx.j("POST", "/api/admin/pframe/add", {"name": "Our Logo Frame", "data_b64": base64.b64encode(_frame_png()).decode()})
    assert code == 200 and "Our Logo Frame" in a["pframes"]["own"]
    assert ctx.call("GET", "/api/admin/pframe/o%3AOur%20Logo%20Frame.png")[0] == 200
    code, err = ctx.j("POST", "/api/admin/pframe/add", {"name": "Solid", "data_b64": base64.b64encode(_frame_png(hole=False)).decode()})
    assert code == 400 and "see-through" in err["error"]
    code, a = ctx.j("POST", "/api/admin/pframe/remove", {"name": "Our Logo Frame"})
    assert "Our Logo Frame" not in a["pframes"]["own"]
