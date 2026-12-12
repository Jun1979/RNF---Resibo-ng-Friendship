"""Script titles, drawn decorations and the aesthetic event templates."""
import datetime as dt
import random

import pytest

import booth as B
import copy_share as C
import decor
import event as E
import humor as H
import humor_api as HA
import receipt as R
import settings as S

NEW = ["bunting4", "ribbon2", "elegant3", "scrap3", "arch1"]
WHEN = dt.datetime(2026, 12, 10, 14, 30)


def test_every_title_font_file_is_bundled_with_its_license():
    for fid, (label, fn, _) in decor.TITLE_FONTS.items():
        if fn:
            assert decor.title_font_path(fid), fid
    assert decor.title_font_path("mono") is None and decor.title_font_path("nope") is None
    lic = decor.HERE / "fonts" / "licenses"
    assert len(list(lic.glob("OFL-*.txt"))) == 11          # 7 title fonts + 4 magazine cover fonts


@pytest.mark.parametrize("fid", [f for f in decor.TITLE_FONTS if f != "mono"])
def test_script_fits_width_and_is_1bit(fid):
    im = decor.script("Tindahan ni Mang Kiko at Mga Anak Kasama", fid, 300, 60)
    assert im.mode == "1" and im.width <= 300 + 24 and im.height > 8
    # real ink, not blank and not a black block
    black = im.convert("L").histogram()[0] / (im.width * im.height)
    assert 0.03 < black < 0.5, (fid, black)


def test_script_empty_or_mono_returns_none():
    assert decor.script("", "pacifico", 300, 40) is None
    assert decor.script("Hi", "mono", 300, 40) is None


def test_new_templates_exist_and_render_at_both_widths():
    ph = R.demo_photo()
    for tid in NEW:
        t = E.get(tid)
        for w in (384, 576):
            for tf in ("mono", "cookie"):
                slots = []
                img = E.render_strip(t, [ph] * t["frames"], WHEN, name="Sample Event", tagline="Salamat!", footer="Thanks",
                                     width=w, look=R.Look(margin=24, title_font=tf), slots=slots)
                assert img.mode == "1" and img.width == w and 300 < img.height < 2400, (tid, w, img.size)
                assert len(slots) == t["frames"]
                for x, y, sw, sh, *_ in slots:                  # every picture stays inside the strip
                    assert 0 <= x and x + sw <= w and 0 <= y and y + sh <= img.height


def test_no_overlap_between_pictures():
    ph = R.demo_photo()
    for tid in NEW:
        t = E.get(tid)
        slots = []
        E.render_strip(t, [ph] * t["frames"], WHEN, name="X", width=576, slots=slots)
        for i, a in enumerate(slots):
            for b in slots[i + 1:]:
                ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
                oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
                assert not (ox > 0 and oy > 0), (tid, a, b)


def test_arch_slot_has_mask_and_color_copy_keeps_corners():
    from PIL import Image
    ph = Image.new("RGB", (640, 480), (200, 40, 40))                  # a colour picture
    slots = []
    printed = E.render_strip(E.get("arch1"), [ph], WHEN, name="X", width=576, slots=slots)
    assert len(slots[0]) == 7
    x, y, w, h, *_ = slots[0]
    col = C.color_receipt(printed, slots, [ph])
    assert col.getpixel((x + 1, y + 1)) == (255, 255, 255)          # corner outside the arch stays white paper
    inside = list(col.crop((x + w // 4, y + h // 3, x + 3 * w // 4, y + h - 4)).get_flattened_data() if hasattr(col, 'get_flattened_data') else col.crop((x + w // 4, y + h // 3, x + 3 * w // 4, y + h - 4)).getdata())
    assert any(not (r == g == b) for r, g, b in inside)               # real colour inside the arch


def test_color_receipt_still_accepts_six_part_slots():
    ph = R.demo_photo()
    slots = []
    printed = E.render_strip(E.get("bunting4"), [ph] * 4, WHEN, name="X", width=576, slots=slots)
    assert all(len(s) == 6 for s in slots)
    assert C.color_receipt(printed, slots, [ph]).size == printed.size


def test_script_title_changes_the_event_strip_and_receipt():
    ph = R.demo_photo()
    t = E.get("strip3")
    a = E.render_strip(t, [ph] * 3, WHEN, name="Sample", width=576, look=R.Look(title_font="mono"))
    b = E.render_strip(t, [ph] * 3, WHEN, name="Sample", width=576, look=R.Look(title_font="pacifico"))
    assert a.tobytes() != b.tobytes()
    pool = H.load_pool()
    r = R.make_receipt(pool, random.Random(3), number=7, when=WHEN)
    x = R.render(r, ph, "short", 576, None, look=R.Look(title_font="mono"))
    y = R.render(r, ph, "short", 576, None, look=R.Look(title_font="greatvibes"))
    assert x.tobytes() != y.tobytes()


def test_unknown_title_font_never_breaks_printing():
    ph = R.demo_photo()
    img = E.render_strip(E.get("elegant3"), [ph] * 3, WHEN, name="X", width=576, look=R.Look(title_font="gone"))
    assert img.width == 576


def test_settings_validate_title_font():
    assert S.validate_patch({"title_font": "kalam"}) == {"title_font": "kalam"}
    with pytest.raises(ValueError):
        S.validate_patch({"title_font": "comic"})
    assert R.Look.from_settings({"title_font": "cookie"}).title_font == "cookie"
    assert R.Look.from_settings({}).title_font == "mono"


def test_preview_api_accepts_title_font_and_template(tmp_path):
    api = HA.Api(H.CustomStore(tmp_path / "h.json"))
    plain = api.preview({"tfont": ["cookie"]})
    ev = api.preview({"tfont": ["pacifico"], "tpl": ["bunting4"], "name": ["Your Event"]})
    assert plain[:4] == b"\x89PNG" and ev[:4] == b"\x89PNG" and plain != ev
    for bad in ({"tfont": ["x"]}, {"tpl": ["x"]}):
        with pytest.raises(ValueError):
            api.preview(bad)


def test_sticker_sheet_six_round_stickers_inside_the_page():
    ph = R.demo_photo()
    t = E.get("sticker6")
    assert t["frames"] == 1 and E.frame_aspect(t) == 1.0
    for w in (384, 576):
        slots = []
        img = E.render_strip(t, [ph], WHEN, name="Sample", width=w, slots=slots)
        assert img.width == w and len(slots) == 6 and all(s[4] == 0 and len(s) == 7 for s in slots)
        for x, y, sw, sh, *_ in slots:
            assert sw == sh and 0 <= x - 6 and x + sw + 6 <= w and y + sh <= img.height
        for i, a in enumerate(slots):
            for b in slots[i + 1:]:
                assert not (min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > 0 and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > 0)
    # the corner of each square is paper, not picture (round window)
    m = slots[0][6]
    assert m.getpixel((0, 0)) == 0 and m.getpixel((m.width // 2, m.height // 2)) == 255
    col = C.color_receipt(img, slots, [ph])
    x, y, *_ = slots[0]
    assert col.getpixel((x + 1, y + 1)) == (255, 255, 255)
