"""Photo Strip makeover: green screen (chroma key), drawn studio / scenery backgrounds, event frames over each photo."""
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
import scenery as SC  # noqa: E402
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


# ---------------------------------------------------------------- drawn backgrounds
def test_every_drawn_background_renders_exactly_and_the_same_every_time():
    names = list(BD.BUILTIN)
    assert len(names) == len(set(n.casefold() for n in names)) >= 40
    assert all(BD.NAME_RE.match(n) for n in names)
    assert set(BD.GROUPS) == {"Clean", "Scenery", "Party"} and len(BD.GROUPS["Scenery"]) >= 12
    for n in names:
        for size in ((333, 251), (90, 160)):
            img = BD.render("g:" + n, size)
            assert img.mode == "RGB" and img.size == size, n
    a = SC.beach((200, 150)).tobytes()
    assert SC.beach((200, 150)).tobytes() == a                     # fixed seed: the same picture every time
    assert BD.render("g:Garden", (1280, 720)).size == (1280, 720)
    one = BD.render("g:Galaxy", (64, 48))
    ImageDraw.Draw(one).rectangle([0, 0, 63, 47], fill=(255, 0, 0))
    assert BD.render("g:Galaxy", (64, 48)).getpixel((5, 5)) != (255, 0, 0)    # the cache hands out copies
    assert BD.group_of("g:Beach") == "Scenery" and BD.group_of("g:Studio White") == "Clean" and BD.group_of("o:x") == "Yours"
    assert BD.group_of("none") == "Clean"


def test_names_from_files_and_case_insensitive_builtin_names(tmp_path):
    assert BD.name_from_file("C:\\Users\\x\\My_Beach-2.PNG") == "My Beach-2"
    assert BD.name_from_file("folder/../@@@.png") == ""
    assert BD.name_from_file("a" * 40 + ".jpg") == "a" * 24
    assert BD.NAME_RE.match(BD.name_from_file("  ..Wow!! party__time.webp"))
    st = BD.Store(tmp_path / "bg")
    buf = io.BytesIO(); Image.new("RGB", (300, 200), (10, 20, 200)).save(buf, "PNG")
    with pytest.raises(ValueError):
        st.add("beach", buf.getvalue())                            # "Beach" is built in
    st.add("Our Beach", buf.getvalue())
    assert BD.render("o:Our Beach", (40, 30), st).size == (40, 30)


# ---------------------------------------------------------------- event frames
def test_every_frame_fits_any_photo_shape_and_leaves_the_middle_clear():
    assert len(PF.BUILTIN) >= 14
    for wanted in ("Birthday", "Wedding", "Debut", "Christmas", "Graduation", "Fiesta"):
        assert wanted in PF.BUILTIN
    for n in PF.BUILTIN:
        for size in ((480, 360), (300, 480), (600, 220)):
            over = PF.render("g:" + n, size)
            assert over.mode == "RGBA" and over.size == size, n
            a = np.asarray(over.getchannel("A"))
            h, w = a.shape
            assert a[int(h * .35):int(h * .6), int(w * .3):int(w * .7)].max() == 0, n     # the faces stay visible
            assert (a > 200).mean() > 0.015, n                                              # there is a frame to see
    photo = Image.new("RGB", (320, 240), (10, 120, 220))
    framed = PF.apply(photo, "g:Polaroid")
    assert framed.size == photo.size and framed.getpixel((160, 120)) == (10, 120, 220) and framed.getpixel((2, 2)) != (10, 120, 220)
    assert PF.apply(photo, "none") is photo and PF.apply(photo, "g:Nope") is photo
    assert PF.caption_for("Birthday") == "Happy Birthday!" and PF.caption_for("Birthday", "  Happy  7th! ") == "Happy 7th!"
    assert PF.caption_for("Clean White") == "" and PF.caption_for("Nope", "x") == ""
    a = PF.render("g:Birthday", (400, 300)).tobytes()
    assert PF.render("g:Birthday", (400, 300), text="Happy 7th Birthday!").tobytes() != a
    assert PF.group_of("g:Wedding") == "Events" and PF.group_of("g:Polaroid") == "Simple" and PF.group_of("o:x") == "Yours"
    assert PF.thumb("g:Debut").size == (240, 180) and PF.thumb("none").size == (240, 180)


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
    for bad in ("../x", "", "birthday", "No frame"):
        with pytest.raises(ValueError):
            st.add(bad, _frame_png())
    assert [i for i, _ in PF.items(st, ["Birthday", "Company Party"])].count("g:Birthday") == 0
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


def test_green_screen_strip_starts_with_the_owners_background_and_frame(env):
    b, st, d = env
    pic, _ = green_scene()
    green_booth(b, st, pic, event_bg_default="g:Studio White", event_frame="g:Birthday")
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["bg_on"] is True and s["bg"] == "g:Studio White" and s["pf"] == "g:Birthday" and s["pf_on"] is True
    b.capture()
    f0 = b.frame_image(0)
    mid_left = f0.getpixel((int(f0.width * .12), int(f0.height * .5)))
    assert min(mid_left) > 200                                      # the green cloth became the white studio
    full = b.frames_full[0]
    assert min(full.getpixel((5, int(full.height * .5)))) > 150     # the whole picture (no frame) is white too
    bottom = f0.getpixel((f0.width // 2, f0.height - 3))
    assert bottom != full.getpixel((full.width // 2, full.height - 3))   # the birthday frame is on the photo
    b.set_photo_frame("g:Christmas")
    assert b.public_state()["pf"] == "g:Christmas" and b.frame_image(0).tobytes() != f0.tobytes()
    b.set_photo_frame("none")
    assert b.frame_image(0).tobytes() == b._view(0).tobytes()
    b.set_background("g:Beach")
    b.capture()
    assert b.public_state()["state"] == "review"
    b.reframe(1.5, 0.5, 0.5, 1)
    b.set_photo_frame("g:Wedding")
    with pytest.raises(B.BoothError):
        b.set_photo_frame("g:Nope")
    b.print()
    assert b.public_state()["state"] == "done"


def test_frames_off_switches_and_sticker_sheets(env):
    b, st, d = env
    pic, _ = green_scene()
    green_booth(b, st, pic, event_frame="g:Wedding", event_frame_pick=False, event_frame_off=["Birthday"])
    b.start(); b.set_template("strip2")
    s = b.public_state()
    assert s["pf"] == "g:Wedding" and s["pf_on"] is False             # the owner fixed the frame for this event
    with pytest.raises(B.BoothError):
        b.set_photo_frame("g:Birthday")
    b.end()
    st.update({"event_frame_pick": True})
    b.start(); b.set_template("strip2")
    with pytest.raises(B.BoothError, match="not available"):
        b.set_photo_frame("g:Birthday")                               # switched off by the owner
    b.end()
    b.start(); b.set_template("sticker6")                             # round stickers: a frame would be cut off
    s = b.public_state()
    assert s["pf"] == "none" and s["pf_on"] is False
    b.end()
    assert b.pframe == "none" and b.bg == "none"


def test_live_preview_and_a_missing_default_background(env):
    b, st, d = env
    pic, _ = green_scene(320, 240)
    green_booth(b, st, pic, event_bg_default="o:Gone", event_frame="o:Gone too")
    b.start(); b.set_template("single")
    assert b.public_state()["bg"] == "none" and b.public_state()["pf"] == "none"   # unknown defaults fall back quietly
    assert b.live_frame(pic) is pic
    b.set_background("g:Party Lights")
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
               "chroma_spill": 100, "event_frame": "g:Debut", "event_frame_text": "  Happy   18th,  Debutante! ",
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
    code, j = ctx.j("GET", "/api/kiosk/backgrounds")
    assert code == 200 and j["groups"][:3] == ["Clean", "Scenery", "Party"] and any(i["id"] == "g:Beach" and i["group"] == "Scenery" for i in j["items"])
    code, _, png = ctx.call("GET", "/api/kiosk/background/g%3ABeach.png")
    assert code == 200 and Image.open(io.BytesIO(png)).size == (240, 180)
    code, j = ctx.j("GET", "/api/kiosk/frames")
    assert code == 200 and j["current"] == "none" and j["items"][0]["id"] == "none" and "Events" in j["groups"]
    code, _, png = ctx.call("GET", "/api/kiosk/pframe/g%3ADebut.png")
    assert code == 200 and png[:4] == b"\x89PNG"
    assert ctx.call("GET", "/api/kiosk/pframe/g%3ANope.png")[0] == 404
    assert ctx.j("POST", "/api/kiosk/pframe", {"id": "g:Debut"})[0] in (400, 409, 422)          # no strip yet
    ctx.j("POST", "/api/kiosk/start", {})
    ctx.j("POST", "/api/kiosk/mode", {"mode": "event"})
    code, st = ctx.j("POST", "/api/kiosk/template", {"id": "strip3"})
    assert code == 200 and st["state"] == "shoot", st
    code, st = ctx.j("POST", "/api/kiosk/pframe", {"id": "g:Fiesta"})
    assert code == 200 and st["pf"] == "g:Fiesta"
    code, _, png = ctx.call("GET", "/api/kiosk/pframe_live/g%3AFiesta.png?a=1.3333")
    over = Image.open(io.BytesIO(png))
    assert code == 200 and over.mode == "RGBA" and abs(over.width / over.height - 1.3333) < 0.01
    assert ctx.call("GET", "/api/kiosk/pframe_live/g%3ADebut.png?a=1.33")[0] == 404              # only the frame in use
    assert ctx.call("GET", "/api/kiosk/pframe_live/g%3AFiesta.png?a=99")[0] == 404
    assert ctx.call("GET", "/api/kiosk/pframe_live/g%3AFiesta.png?a=nan")[0] == 404
    assert ctx.call("GET", "/api/admin/chroma.jpg")[0] == 401                                       # admin only
    ctx.login()
    code, a = ctx.j("GET", "/api/admin/state")
    assert "Birthday" in a["pframes"]["builtin"] and a["pframes"]["captions"]["Wedding"] == "Just Married"
    assert "Beach" in a["backgrounds"]["groups"]["Scenery"]
    code, cal = ctx.j("POST", "/api/admin/chroma/calibrate", {})
    assert code == 200 and cal["color"][1] > 120 and 10 <= cal["tolerance"] <= 90
    cam["pic"] = pic
    code, bad = ctx.j("POST", "/api/admin/chroma/calibrate", {})
    assert code == 400 and "cloth" in bad["error"]
    code, hdr, jpg = ctx.call("GET", "/api/admin/chroma.jpg?c=" + ",".join(map(str, cal["color"])) + "&t=" + str(cal["tolerance"]) + "&s=30&p=60&bg=g%3AStudio%20White")
    assert code == 200 and jpg[:2] == b"\xff\xd8"
    keyed = np.asarray(Image.open(io.BytesIO(jpg)).convert("RGB"), np.float32)
    assert keyed[5:40, 5:40].min() > 200                                                             # the cloth became the white studio
    assert ctx.call("GET", "/api/admin/chroma.jpg?c=x,y,z&t=abc&bg=../../etc")[0] == 200            # junk falls back to saved values
    code, a = ctx.j("POST", "/api/admin/pframe/add", {"name": "Our Logo Frame", "data_b64": base64.b64encode(_frame_png()).decode()})
    assert code == 200 and a["pframes"]["own"] == ["Our Logo Frame"]
    assert ctx.call("GET", "/api/admin/pframe/o%3AOur%20Logo%20Frame.png")[0] == 200
    code, err = ctx.j("POST", "/api/admin/pframe/add", {"name": "Solid", "data_b64": base64.b64encode(_frame_png(hole=False)).decode()})
    assert code == 400 and "see-through" in err["error"]
    code, a = ctx.j("POST", "/api/admin/pframe/remove", {"name": "Our Logo Frame"})
    assert a["pframes"]["own"] == []
