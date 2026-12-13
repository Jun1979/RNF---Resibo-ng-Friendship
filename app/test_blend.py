"""Natural blending of the cut-out person, stickers and companions (blend.py) and the clean cut (segment.py)."""
import io
import os
import random
import sys

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(__file__))
import blend as BL  # noqa: E402
import booth as B  # noqa: E402
import companions as CO  # noqa: E402
import humor as H  # noqa: E402
import segment as SG  # noqa: E402
from settings import Settings, validate_patch  # noqa: E402
import test_kiosk as TK  # noqa: E402

needs_seg = pytest.mark.skipif(not SG.Segmenter().available(), reason="OpenCV or the model file is missing")
RED = (182, 22, 34)
WALL = (240, 238, 230)
SKIN = (200, 150, 120)


def lum(a):
    a = np.asarray(a, np.float32)
    return a[..., 0] * .299 + a[..., 1] * .587 + a[..., 2] * .114


def wall_photo(w=320, h=240, soft=3.0):
    """A person-coloured disc on a near-white wall, with a soft camera edge (edge pixels are part wall): the case that
    left a light rim around the head. Returns (photo, true alpha)."""
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).ellipse([w * .3, h * .15, w * .7, h * .85], fill=255)
    m = m.filter(ImageFilter.GaussianBlur(soft))
    photo = Image.composite(Image.new("RGB", (w, h), SKIN), Image.new("RGB", (w, h), WALL), m)
    return photo, m


# ---------------------------------------------------------------- settings
def test_settings_validate_and_map_to_a_look():
    st = {"blend_colour": 50, "blend_wrap": 50, "blend_shadow": 40, "sticker_look": "blend", "event_cut": "ai"}
    look = BL.Look.from_settings(st)
    assert (look.colour, look.wrap, look.shadow, look.clean, look.sticker) == (0.5, 0.5, 0.4, True, "blend")
    assert BL.Look.from_settings({**st, "event_cut": "green"}).clean is False          # the green screen cleans its own edge
    assert BL.Look.from_settings({**st, "sticker_look": "x"}).sticker == "blend"
    assert not BL.Look.off().any
    good = validate_patch({"cut_quality": "quick", "blend_colour": 0, "blend_wrap": 100, "blend_shadow": 30, "sticker_look": "outline"})
    assert good["cut_quality"] == "quick" and good["sticker_look"] == "outline"
    for bad in ({"cut_quality": "best"}, {"blend_colour": 101}, {"blend_shadow": -1}, {"blend_wrap": True}, {"sticker_look": "glow"}):
        with pytest.raises(ValueError):
            validate_patch(bad)


def test_defaults_are_on(tmp_path):
    s = Settings(tmp_path).get()
    assert s["cut_quality"] == "clean" and s["sticker_look"] == "blend"
    assert s["blend_colour"] > 0 and s["blend_wrap"] > 0 and s["blend_shadow"] > 0


# ---------------------------------------------------------------- the person on a new background
def test_plain_paste_is_unchanged_without_a_look():
    photo, m = wall_photo()
    back = Image.new("RGB", photo.size, RED)
    a = np.asarray(m, np.float32)[..., None] / 255
    want = np.clip(np.asarray(photo, np.float32) * a + np.array(RED, np.float32) * (1 - a) + .5, 0, 255).astype(np.uint8)
    got = np.asarray(BL.place(photo, m, back, None))
    assert np.abs(got.astype(int) - want.astype(int)).max() <= 1
    assert np.array_equal(np.asarray(SG.composite(photo, m, back)), got)


def test_no_light_rim_of_the_old_wall_on_a_dark_cover():
    photo, true = wall_photo()
    m = true.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(4))   # like the model: a little too wide and soft
    back = Image.new("RGB", photo.size, RED)
    edge = (np.asarray(m) > 20) & (np.asarray(m) < 235)
    plain = lum(BL.place(photo, m, back, None))[edge]
    clean = lum(BL.place(photo, m, back, BL.Look(0, 0, 0, True)))[edge]
    ceiling = max(lum(np.array(SKIN)), lum(np.array(RED)))
    # The plain paste makes edge pixels brighter than both the skin and the red (the old white wall shows through).
    assert (plain > ceiling + 8).mean() > 0.2
    assert (clean > ceiling + 8).mean() < min(0.08, (plain > ceiling + 8).mean() / 4)
    # inside the person nothing changes
    inside = np.asarray(m) == 255
    inside = np.asarray(true) == 255
    assert np.abs(lum(BL.place(photo, m, back, BL.Look(0, 0, 0, True)))[inside] - lum(photo)[inside]).max() < 1.5


def test_a_light_cheek_near_the_outline_keeps_its_alpha():
    """A dark-haired person whose light cheek is close to the outline, on an off-white wall: the cheek has nearly the
    wall's colour, but the cut-out is sure of it, so no hole may open there (seen once in a test photo)."""
    w, h = 320, 240
    true = Image.new("L", (w, h), 0)
    ImageDraw.Draw(true).ellipse([w * .3, h * .15, w * .7, h * .85], fill=255)
    photo = Image.composite(Image.new("RGB", (w, h), (40, 30, 25)), Image.new("RGB", (w, h), (236, 232, 222)), true)
    ImageDraw.Draw(photo).ellipse([w * .55, h * .45, w * .69, h * .62], fill=(242, 212, 186))   # cheek at the edge
    m = true.filter(ImageFilter.GaussianBlur(2))
    a = np.asarray(m, np.float32) / 255
    _, a2 = BL.clean_edges(np.asarray(photo, np.float32) / 255, a)
    sure = a >= 0.95
    assert sure.sum() > 1000 and a2[sure].min() >= 0.9          # nothing the cut-out is sure of loses its alpha
    back = Image.new("RGB", (w, h), RED)
    out = np.asarray(BL.place(photo, m, back, BL.Look()), np.float32)
    inner = np.asarray(true.filter(ImageFilter.MinFilter(9))) == 255
    assert (np.abs(out[inner] - np.array(RED)).sum(-1) < 60).sum() == 0     # no red shows through inside the person


def test_light_match_moves_the_person_a_little_toward_the_background():
    photo, m = wall_photo()
    inside = np.asarray(m) == 255
    dark = Image.new("RGB", photo.size, (20, 30, 90))
    plain = np.asarray(BL.place(photo, m, dark, None), np.float32)[inside].mean(0)
    matched = np.asarray(BL.place(photo, m, dark, BL.Look(1.0, 0, 0, False)), np.float32)[inside].mean(0)
    assert lum(matched) < lum(plain) - 5                       # darker, like the dark backdrop
    assert matched[2] - matched[0] > plain[2] - plain[0]       # a touch bluer
    assert np.abs(matched - plain).max() < 40                  # never a big change: the face stays the face


def test_soft_shadow_only_on_a_plain_background():
    photo, m = wall_photo()
    plain = Image.new("RGB", photo.size, (200, 200, 200))
    with_sh = np.asarray(BL.place(photo, m, plain, BL.Look(0, 0, 1.0, False)), np.float32)
    without = np.asarray(BL.place(photo, m, plain, None), np.float32)
    assert (without - with_sh).max() > 25                      # a shadow appears next to the person
    rng = np.random.default_rng(1)
    busy = Image.fromarray(rng.integers(0, 255, (photo.height, photo.width, 3), dtype=np.uint8))
    b1 = np.asarray(BL.place(photo, m, busy, BL.Look(0, 0, 1.0, False)), np.float32)
    b0 = np.asarray(BL.place(photo, m, busy, None), np.float32)
    assert np.abs(b1 - b0).max() <= 1                          # a busy scene gets no shadow


def test_light_wrap_touches_only_the_edge():
    photo, m = wall_photo()
    back = Image.new("RGB", photo.size, (30, 60, 220))
    a = np.asarray(m)
    wrap = np.asarray(BL.place(photo, m, back, BL.Look(0, 1.0, 0, False)), np.float32)
    plain = np.asarray(BL.place(photo, m, back, None), np.float32)
    diff = np.abs(wrap - plain).sum(-1)
    core = np.zeros_like(a, bool)
    core[100:140, 140:180] = True                              # the middle of the disc
    assert diff[core].max() < 1.5
    assert diff[(a > 200) & (a < 255)].mean() > 3


def test_works_without_opencv(monkeypatch):
    photo, m = wall_photo(160, 120)
    back = Image.new("RGB", photo.size, RED)
    with_cv = BL.place(photo, m, back, BL.Look())
    monkeypatch.setattr(BL, "cv2", None)
    no_cv = BL.place(photo, m, back, BL.Look())
    assert no_cv.size == photo.size
    assert np.abs(np.asarray(no_cv, np.float32) - np.asarray(with_cv, np.float32)).mean() < 6


# ---------------------------------------------------------------- stickers and companions
def sticker(size=(60, 90), color=(250, 200, 0)):
    s = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(s).ellipse([4, 4, size[0] - 4, size[1] - 4], fill=color + (255,))
    return s


def test_sticker_blend_has_no_white_outline_and_a_soft_shadow():
    photo = Image.new("RGB", (320, 240), (90, 110, 140))
    art = sticker()
    flat = np.asarray(CO.composite_many(photo, [(art, .5, .5, .5)]), np.float32)
    outline = np.asarray(CO.composite_many(photo, [(art, .5, .5, .5)], BL.Look(0.5, 0.5, 0.4, True, "outline")), np.float32)
    blended = np.asarray(CO.composite_many(photo, [(art, .5, .5, .5)], BL.Look(0.5, 0.5, 0.4, True, "blend")), np.float32)
    white = lambda a: ((a.min(-1) > 235)).sum()
    assert white(flat) > 50 and white(outline) > 50            # the sticker look keeps its white outline
    assert white(blended) == 0                                 # blended: no white rim
    below = blended[150:175, 150:190]                          # just under the sticker: the contact shadow
    assert lum(below).min() < lum(np.array([90, 110, 140])) - 6
    assert np.abs(blended[5:30, 5:30] - 0).min() >= 0 and np.allclose(blended[5:30, 5:30], [90, 110, 140], atol=1)   # far away: untouched


def test_sticker_takes_on_the_photos_light():
    dark = Image.new("RGB", (320, 240), (25, 25, 35))
    art = sticker()
    plain = np.asarray(CO.composite_many(dark, [(art, .5, .5, .5)]), np.float32)[110:130, 150:170].mean()
    blended = np.asarray(CO.composite_many(dark, [(art, .5, .5, .5)], BL.Look(1.0, 0, 0, True, "blend")), np.float32)[110:130, 150:170].mean()
    assert blended < plain - 4


def test_sticker_at_the_photo_edge_and_turned_does_not_fail():
    photo = Image.new("RGB", (200, 150), (120, 120, 120))
    out = CO.composite_many(photo, [(sticker(), 0.0, 0.0, .6, 30), (sticker(), 1.0, 1.0, .9, 200), (sticker(), 2.0, 2.0, .3)],
                            BL.Look())
    assert out.size == photo.size


# ---------------------------------------------------------------- the clean cut
def test_snap_edges_lines_a_blurry_mask_up_with_the_real_edge():
    cv2 = pytest.importorskip("cv2")
    w, h = 400, 300
    img = np.zeros((h, w, 3), np.float32)
    img[:, :] = (0.9, 0.9, 0.88)
    img[:, 200:] = (0.55, 0.35, 0.3)                           # sharp edge at x = 200
    blurry = np.zeros((h, w), np.float32)
    blurry[:, 197:] = 1.0
    blurry = cv2.GaussianBlur(blurry, (0, 0), 4)               # the model's soft, slightly wrong edge
    q = SG.snap_edges(img, blurry, cv2)
    assert q[150, 199] < 0.5 < q[150, 201]                     # the edge now jumps right at x = 200
    assert q[150, 203] > 0.95                                  # the person side is solid
    _, a2 = BL.clean_edges(img, q)                             # the wall side: the wall's own colour gets no alpha
    soft = lambda r: int(((r > 0.05) & (r < 0.95)).sum())
    assert soft(a2[150]) <= 3 < soft(blurry[150])


def test_keep_people_drops_small_stray_bits_but_keeps_two_people():
    cv2 = pytest.importorskip("cv2")
    a = np.zeros((300, 400), np.float32)
    a[50:300, 40:160] = 1.0                                    # person 1
    a[80:300, 230:340] = 1.0                                   # person 2
    a[10:16, 370:376] = 1.0                                    # a stray bit (a lamp)
    out = SG._keep_people(a, cv2)
    assert out[200, 100] == 1 and out[200, 300] == 1 and out[12, 372] == 0


@needs_seg
def test_clean_cut_is_sharper_than_the_quick_cut_and_falls_back_safely():
    photo, _ = wall_photo(320, 240)
    sg = SG.Segmenter()
    q = np.asarray(sg.alpha(photo, "quick"))
    c = np.asarray(sg.alpha(photo, "clean"))
    assert c.shape == q.shape and c.dtype == np.uint8
    soft = lambda a: ((a > 20) & (a < 235)).sum()
    if (q > 128).mean() > 0.05:                                # the model saw a person in the test picture
        assert soft(c) <= soft(q)
    empty = Image.new("RGB", (320, 240), WALL)                 # nobody there: no crash, (almost) nothing cut
    assert (np.asarray(sg.alpha(empty, "clean")) > 128).mean() < 0.05


# ---------------------------------------------------------------- the booth uses it
@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    yield b, st, tmp_path
    b.close()


def test_booth_photo_uses_the_owners_quality_and_the_live_view_the_quick_cut(env):
    b, st, _ = env
    asked = []
    b.segmenter.alpha = lambda img, quality="clean": (asked.append(quality), Image.new("L", img.size, 255))[1]
    b.segmenter.available = lambda: True
    img = Image.new("RGB", (64, 48), (10, 200, 10))
    b._cutout(img)
    b._cutout(img, live=True)
    st.update({"cut_quality": "quick"})
    b._cutout(img)
    assert asked == ["clean", "quick", "quick"]
    assert b._look(st.get()).clean and not b._look(st.get(), live=True).clean


def test_admin_blend_test_picture(tmp_path):
    ctx = TK.make_ctx(tmp_path, sync_print=True)
    try:
        photo, _ = wall_photo(320, 240)
        ctx.app.booth.preview.cam = type("Cam", (), {"frame": lambda self: photo, "stop": lambda self: None, "kind": "fake"})()
        assert ctx.call("GET", "/api/admin/blend.jpg")[0] == 401                     # admin only
        ctx.login()
        code, _, jpg = ctx.call("GET", "/api/admin/blend.jpg?q=clean&c=60&w=40&s=30&bg=studio")
        if SG.Segmenter().available():
            assert code == 200 and jpg[:2] == b"\xff\xd8"
            both = Image.open(io.BytesIO(jpg))
            assert both.width > both.height * 2                                         # before | after
            assert ctx.call("GET", "/api/admin/blend.jpg?q=zz&c=x&s=999&bg=../../etc")[0] == 200   # junk -> saved values
        else:
            assert code == 400
    finally:
        TK.close(ctx)
