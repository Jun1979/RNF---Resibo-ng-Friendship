"""Review screen: the customer moves / zooms the picture before printing. Sticker shapes and cut line."""
import datetime as dt
import random

import pytest
from PIL import Image

import booth as B
import event as E
import humor as H
import receipt as R
from settings import Settings


def make(tmp_path, **settings):
    st = Settings(tmp_path)
    st.update({"countdown": 0, **settings})
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True, rng=random.Random(1))
    return b, st


def test_view_box_math():
    assert B.view_box(1280, 720, 1280 / 720, (1, .5, .5)) == (0, 0, 1280, 720)             # whole picture
    l, t, r, bt = B.view_box(1280, 720, 1.0, (1, .5, .4))                                    # square window = the old centre crop
    assert (r - l, bt - t) == (720, 720) and l == 280 and t == 0
    l, t, r, bt = B.view_box(1280, 720, 1280 / 720, (2, 0, 0))                               # zoom 2 at the top-left
    assert (l, t, r, bt) == (0, 0, 640, 360)
    assert B.view_box(1280, 720, 1280 / 720, (2, 1, 1)) == (640, 360, 1280, 720)             # bottom-right
    for v in ((3, .3, .7), (1.5, 1, 0), (1, .2, .9)):                                        # never outside the picture
        l, t, r, bt = B.view_box(1000, 700, 0.75, v)
        assert 0 <= l < r <= 1000 and 0 <= t < bt <= 700


def test_default_event_frame_equals_the_old_centre_crop(tmp_path):
    from PIL import ImageOps
    b, st = make(tmp_path, edition="event")
    try:
        b.start(); b.set_template("grid4")
        for _ in range(4):
            b.capture()
        raw = b.frames_raw[0]
        old = ImageOps.fit(raw, b.frames[0].size, Image.LANCZOS, centering=(0.5, E.FIT_CENTER_Y))
        assert b.frames[0].size == (raw.height, raw.height) and b.frames[0].tobytes() == old.tobytes()
    finally:
        b.close()


def test_friendship_reframe_crops_and_keeps_the_whole_picture(tmp_path):
    b, st = make(tmp_path)
    try:
        b.start(); b.set_people(1); b.capture()
        full = b.photo_full.size
        assert b.photo.size == full and b.view == (1.0, .5, .5)
        b.reframe(2, 0, 0)
        assert b.photo.size == (full[0] // 2, full[1] // 2) and b.photo_full.size == full           # zoom crops, original stays
        assert b.public_state()["view"] == [2.0, 0.0, 0.0]
        b.reframe(99, 5, -3)                                                                         # clamped, not an error
        assert b.view == (B.MAX_ZOOM, 1.0, 0.0)
        b.reframe(1, .5, .5)
        assert b.photo.size == full
        assert b.full_image().size == full
    finally:
        b.close()


def test_stickers_move_with_the_picture(tmp_path):
    b, st = make(tmp_path)
    try:
        import io as _io
        from PIL import Image as _Im
        buf = _io.BytesIO(); _Im.new("RGBA", (40, 60), (255, 0, 0, 255)).save(buf, "PNG")
        b.companions.add("Pal", buf.getvalue())
        b.start(); b.set_people(1)
        sid = next(i for i, _ in __import__("companions").enabled_items(b.companions, True, [], True))
        b.capture([{"id": sid, "cx": 0.9, "cy": 0.9, "h": 0.2}])
        base = b.photo_full.copy()
        b.reframe(2, 0, 0)                                                   # top-left quarter: the sticker at 0.9,0.9 is cut off
        left = b.photo.copy()
        b.reframe(2, 1, 1)                                                   # bottom-right quarter: the sticker is in view
        right = b.photo.copy()
        assert b.photo_full.tobytes() == base.tobytes()
        box = B.view_box(base.width, base.height, base.width / base.height, (2, 1, 1))
        assert right.tobytes() == base.crop(box).tobytes()
        assert left.tobytes() != right.tobytes()
    finally:
        b.close()


def test_event_frame_reframe_and_strip_uses_it(tmp_path):
    b, st = make(tmp_path, edition="event")
    try:
        b.start(); b.set_template("grid4")
        for _ in range(4):
            b.capture()
        before = b.frames[1].copy()
        b.reframe(2, 0, 0, 1)
        assert b.frames[1].size == (before.width // 2, before.height // 2) and b.frames[0].size == before.size
        assert b.frames_view[1] == (2.0, 0.0, 0.0) and b.frames_view[0] == (1.0, .5, E.FIT_CENTER_Y)
        assert b.public_state()["frame_aspects"] == [1.0] * 4
        assert b.full_image(1).size == b.frames_raw[1].size
        for bad in (None, -1, 4, True, "1"):
            with pytest.raises(B.BoothError):
                b.reframe(1, .5, .5, bad)
        # a retake starts again from the centre
        b.retake(1)
        b.capture()
        assert b.frames_view[1] == (1.0, .5, E.FIT_CENTER_Y)
    finally:
        b.close()


def test_reframe_rules_and_privacy(tmp_path):
    b, st = make(tmp_path)
    try:
        with pytest.raises(B.BoothError):
            b.reframe(1, .5, .5)                                             # not in review
        b.start(); b.set_people(1); b.capture()
        for bad in ((float("nan"), .5, .5), ("x", .5, .5), (1, None, .5)):
            with pytest.raises(B.BoothError):
                b.reframe(*bad)
        b.end()
        assert b.photo is None and b.photo_full is None and b.frames_full == [] and b.full_image() is None
    finally:
        b.close()


def test_printed_receipt_uses_the_chosen_view(tmp_path):
    b, st = make(tmp_path)
    try:
        b.start(); b.set_people(1); b.capture()
        b.reframe(3, 0, 0)
        shown = b.photo.copy()
        b.print()
        assert b.printed is not None and b.photo.tobytes() == shown.tobytes()
        assert b.sim_receipt_png()
    finally:
        b.close()


@pytest.mark.parametrize("tid,shape,count", [("sticker6", "circle", 6), ("stickersq", "square", 6), ("stickerrect", "rect", 4)])
@pytest.mark.parametrize("line", [True, False])
def test_sticker_shapes_with_and_without_cut_line(tid, shape, count, line):
    ph = R.demo_photo()
    t = E.get(tid)
    slots = []
    img = E.render_strip(t, [ph], dt.datetime(2026, 12, 10, 9, 0), name="X", width=576, slots=slots, look=R.Look(cut_line=line))
    assert len(slots) == count and img.width == 576
    w, h = slots[0][2], slots[0][3]
    assert (h > w) == (shape == "rect") and E.frame_aspect(t) == pytest.approx(1 / t["ratio"])
    m = slots[0][6]
    assert m.getpixel((0, 0)) == 0 and m.getpixel((w // 2, h // 2)) == 255
    tight = E.render_strip(t, [ph], dt.datetime(2026, 12, 10, 9, 0), name="X", width=576, look=R.Look(cut_line=not line))
    assert (img.height < tight.height) == (not line)                           # no cut line = stickers closer together
    for x, y, sw, sh, *_ in slots:
        assert 0 <= x and x + sw <= 576


def test_cut_line_setting():
    import settings as S
    assert S.validate_patch({"sticker_cut_line": False}) == {"sticker_cut_line": False}
    assert R.Look.from_settings({"sticker_cut_line": False}).cut_line is False and R.Look.from_settings({}).cut_line is True
    with pytest.raises(ValueError):
        S.validate_patch({"sticker_cut_line": "no"})
