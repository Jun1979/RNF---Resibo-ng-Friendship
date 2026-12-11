"""Owner switches for built-in lines, receipt font options, and the multi-pick colour copy page."""
import io
import json
import threading
import urllib.error
import urllib.request
import zipfile

import pytest
from PIL import Image

import copy_share as C
import humor as H
import humor_api
import receipt as R
import settings as S


# ---- built-in lines per kind ------------------------------------------------
def test_builtin_off_per_kind(tmp_path):
    store = H.CustomStore(tmp_path / "h.json")
    full = H.load_pool(custom=store)
    assert len(full.quotes) > 0 and len(full.hulas) > 0
    store.set_settings(builtin_off=["quotes", "hulas"])
    pool = H.load_pool(custom=store)
    assert pool.quotes == [] and pool.hulas == []
    assert len(pool.items) == len(full.items)
    store.add("quotes", "Salamat sa pagpunta")
    assert [l.text for l in H.load_pool(custom=store).quotes] == ["Salamat sa pagpunta"]
    # survives reload, junk names are dropped
    store.set_settings(builtin_off=["quotes", "nonsense"])
    assert H.CustomStore(tmp_path / "h.json").settings["builtin_off"] == ["quotes"]


def test_required_kinds_keep_a_safety_net(tmp_path):
    store = H.CustomStore(tmp_path / "h.json")
    store.set_settings(builtin_off=["stores", "items", "closings"])
    pool = H.load_pool(custom=store)                 # nothing of the owner's: built-ins still print
    assert pool.stores and pool.items and pool.closings
    store.add("stores", "Mang Tindahan")
    assert [l.text for l in H.load_pool(custom=store).stores] == ["Mang Tindahan"]


def test_builtin_off_api_and_receipt(tmp_path):
    import random
    store = H.CustomStore(tmp_path / "h.json")
    api = humor_api.Api(store)
    st = api.settings({"builtin_off": ["totals", "quotes"]})
    assert st["settings"]["builtin_off"] == ["quotes", "totals"] or set(st["settings"]["builtin_off"]) == {"quotes", "totals"}
    r = R.make_receipt(H.load_pool(custom=store), random.Random(1), number=1)
    assert r.quote is None and r.total_label == R.DEFAULT_TOTAL


# ---- font face / size -------------------------------------------------------
def test_fonts_bundled_and_selectable():
    for face in R.FACES:
        reg, bold, obl = R._find_fonts(face)
        assert reg.endswith(R.FACES[face][1]) and bold.endswith(R.FACES[face][2])
    assert R._find_fonts("nope") == R._find_fonts("dejavu")


def test_face_and_scale_change_the_receipt():
    import random
    from humor import load_pool
    pool = load_pool()
    r = R.make_receipt(pool, random.Random(3), number=7)
    photo = R.demo_photo()
    base = R.render(r, photo, "short", 576, None, look=R.Look())
    lib = R.render(r, photo, "short", 576, None, look=R.Look(face="liberation"))
    big = R.render(r, photo, "short", 576, None, look=R.Look(pct=130))
    small = R.render(r, photo, "short", 576, None, look=R.Look(pct=70))
    assert lib.size != base.size or list(lib.getdata()) != list(base.getdata())
    assert big.height > base.height > small.height


def test_settings_validate_face_and_scale(tmp_path):
    out = S.validate_patch({"receipt_face": "liberation", "receipt_scale": 120})
    assert out == {"receipt_face": "liberation", "receipt_scale": 120}
    for bad in ({"receipt_face": "comic"}, {"receipt_scale": 20}, {"receipt_scale": 400}):
        with pytest.raises(ValueError):
            S.validate_patch(bad)
    look = R.Look.from_settings({"receipt_face": "liberation", "receipt_scale": 90, "receipt_font": "small"})
    assert look.face == "liberation" and look.pct == 90


def test_preview_overrides(tmp_path):
    api = humor_api.Api(H.CustomStore(tmp_path / "h.json"))
    a = api.preview({"seed": ["5"]})
    b = api.preview({"seed": ["5"], "face": ["liberation"], "pct": ["130"], "font": ["large"]})
    assert a[:4] == b"\x89PNG" and a != b
    for bad in ({"face": ["x"]}, {"pct": ["999"]}, {"font": ["huge"]}):
        with pytest.raises(ValueError):
            api.preview({"seed": ["5"], **bad})


# ---- colour receipt copies --------------------------------------------------
def _photos(n):
    return [Image.new("RGB", (640, 480), c) for c in [(220, 40, 40), (40, 200, 60), (40, 60, 220)][:n]]


def _render_receipt(photos):
    import random
    r = R.make_receipt(H.load_pool(), random.Random(2), number=3)
    slots = []
    img = R.render(r, photos[0], "short", 576, None, slots=slots)
    return img, slots


def test_receipt_slots_and_colour():
    img, slots = _render_receipt(_photos(1))
    assert len(slots) == 1 and slots[0][5] == "pad"
    col = C.color_receipt(img, slots, _photos(1))
    x, y, w, h, *_ = slots[0]
    assert col.mode == "RGB" and col.size == img.size
    r, g, b = col.getpixel((x + w // 2, y + h // 2))
    assert r > 150 and g < 120                            # the red photo is back in colour
    assert col.getpixel((2, 2)) == (255, 255, 255)        # paper stays white
    assert C.receipt_jpeg(img, slots, _photos(1))[:2] == b"\xff\xd8"


def test_event_strip_slots_and_animated_receipt():
    import datetime as dt
    import event as E
    tpl = E.get("strip3")
    photos = _photos(3)
    slots = []
    img = E.render_strip(tpl, photos, dt.datetime(2026, 1, 1, 12, 0), name="Test", slots=slots)
    assert sorted({s[4] for s in slots}) == [0, 1, 2]
    gif = C.receipt_gif(img, slots, photos)
    im = Image.open(io.BytesIO(gif))
    assert im.is_animated and im.n_frames == 3 and len(gif) <= C.MAX_BYTES * 2
    first = [im.seek(k) or im.convert("RGB").getpixel((0, 0)) for k in range(3)]
    assert first[0] == (255, 255, 255)
    with pytest.raises(ValueError):
        C.receipt_gif(img, slots, photos[:1])


# ---- share page: pick one, two or all ---------------------------------------
@pytest.fixture
def server():
    store = C.CopyStore(max_downloads=2)
    srv = C.create_copy_server(store, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield store, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _all(store):
    img, slots = _render_receipt(_photos(3))
    ph = _photos(3)
    return store.add(C.soften(ph[0]), gif=C.make_gif(ph), rjpg=C.receipt_jpeg(img, slots, ph),
                     rgif=C.receipt_gif(img, slots, ph))


def test_page_lists_four_options_and_previews_are_free(server):
    store, base = server
    tok = _all(store)
    page = urllib.request.urlopen(f"{base}/c/{tok}").read().decode()
    for label in ("Colored photo", "Animated photos", "Receipt, in color", "Receipt, animated"):
        assert label in page
    assert page.count('type="checkbox"') == 4 and "<script" not in page
    for _ in range(5):                                    # previews never use up the downloads
        urllib.request.urlopen(f"{base}/c/{tok}-receipt.gif?p=1").read()
    assert store.exists(tok)


def test_one_pick_is_a_file_many_is_one_zip(server):
    store, base = server
    tok = _all(store)
    r = urllib.request.urlopen(f"{base}/c/{tok}/get?k=rjpg")
    assert r.headers["Content-Type"] == "image/jpeg" and "receipt.jpg" in r.headers["Content-Disposition"]
    assert r.read()[:2] == b"\xff\xd8"
    r = urllib.request.urlopen(f"{base}/c/{tok}/get?k=jpg&k=gif&k=rgif")
    assert r.headers["Content-Type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.read()))
    assert sorted(z.namelist()) == ["photo.jpg", "photos.gif", "receipt.gif"]
    # two downloads were used (max 2): the link is spent
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{base}/c/{tok}/get?k=jpg")
    assert e.value.code == 404


def test_nothing_ticked_and_unknown_kinds(server):
    store, base = server
    tok = _all(store)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{base}/c/{tok}/get")
    assert e.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{base}/c/{tok}/get?k=../../etc")
    assert e.value.code == 400
    tok2 = store.add(C.soften(_photos(1)[0]))             # a plain link offers only the photo
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"{base}/c/{tok2}-receipt.jpg")
    assert urllib.request.urlopen(f"{base}/c/{tok2}/get?k=jpg&k=gif").headers["Content-Type"] == "image/jpeg"


def test_zip_has_no_real_timestamps():
    z = zipfile.ZipFile(io.BytesIO(C.make_zip([("a.jpg", b"x")])))
    assert z.infolist()[0].date_time == (2020, 1, 1, 0, 0, 0)


# ---- booth: which copies a customer is offered --------------------------------
def _env(tmp_path):
    import random
    import booth as B
    from settings import Settings
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    return b, st


def test_event_strip_offers_all_four_copies(tmp_path):
    b, st = _env(tmp_path)
    try:
        st.update({"edition": "event", "copy_enabled": True, "printer": {**st.get()["printer"], "kind": "sim"}})
        b.start()
        b.set_template("strip3")
        for _ in range(3):
            b.capture()
        b.print()
        tok = b.make_copy()
        assert b.copy.kinds(tok) == ["jpg", "gif", "rjpg", "rgif"]
        im = Image.open(io.BytesIO(b.copy.get(tok, kind="rgif", count=False)))
        assert im.n_frames == 3
        assert b.public_state()["copy_opts"] == ["photo", "gif", "receipt", "receipt_gif"]
        b.end()
        assert not b.copy.exists(tok)
    finally:
        b.close()


def test_single_photo_never_gets_a_gif_and_owner_can_trim_the_list(tmp_path):
    b, st = _env(tmp_path)
    try:
        st.update({"edition": "friendship", "copy_enabled": True, "copy_photo": False, "copy_gif": False,
                   "printer": {**st.get()["printer"], "kind": "sim"}})
        b.start()
        b.set_people(1)
        b.capture()
        b.print()
        tok = b.make_copy()
        assert b.copy.kinds(tok) == ["rjpg"]                 # one picture: no GIFs; photo switched off by the owner
        b.end()
    finally:
        b.close()


def test_all_copies_off_is_a_clear_error(tmp_path):
    import booth as B
    b, st = _env(tmp_path)
    try:
        st.update({"edition": "friendship", "copy_enabled": True, "copy_photo": False, "copy_gif": False,
                   "copy_receipt": False, "copy_receipt_gif": False, "printer": {**st.get()["printer"], "kind": "sim"}})
        b.start()
        b.set_people(1)
        b.capture()
        b.print()
        with pytest.raises(B.BoothError):
            b.make_copy()
    finally:
        b.close()


# ---- camera guide: the preview follows the frame shape ------------------------
def test_frame_aspect_follows_template():
    import event as E
    assert E.frame_aspect(E.get("grid4")) == 1.0                       # square
    assert abs(E.frame_aspect(E.get("strip3")) - 4 / 3) < 1e-9         # 4:3 landscape
    assert E.frame_aspect(E.get("strip4")) > 1.5                       # wide and short
    tall = E.get("tall3")
    assert E.frame_aspect(tall, 0) < 1 < E.frame_aspect(E.get("mosaic3"), 0)   # portrait vs wide big frame
    assert E.frame_aspect(tall, 1) != E.frame_aspect(tall, 0)          # free layouts differ per frame


def test_public_state_gives_current_frame_aspect(tmp_path):
    b, st = _env(tmp_path)
    try:
        st.update({"edition": "event", "printer": {**st.get()["printer"], "kind": "sim"}})
        b.start()
        b.set_template("tall3")
        a0 = b.public_state()["frame_aspect"]
        b.capture()
        a1 = b.public_state()["frame_aspect"]
        assert a0 < 1 and a1 != a0
    finally:
        b.close()


# ---- sticker names on the receipt, own sticker limit --------------------------
@pytest.mark.parametrize("on", [False, True])
def test_featuring_line_only_when_owner_turns_it_on(tmp_path, monkeypatch, on):
    b, st = _env(tmp_path)
    seen = {}
    real = R.render

    def spy(*a, **kw):
        seen["companion"] = kw.get("companion")
        return real(*a, **kw)
    monkeypatch.setattr(R, "render", spy)
    try:
        st.update({"edition": "friendship", "print_sticker_names": on, "printer": {**st.get()["printer"], "kind": "sim"}})
        buf = io.BytesIO(); Image.new("RGBA", (40, 60), (255, 0, 0, 255)).save(buf, "PNG")
        b.companions.add("Pal", buf.getvalue())
        b.start()
        b.set_people(1)
        import companions as C2
        sid = next(i for i, _ in C2.enabled_items(b.companions, True, [], False))
        b.capture(stickers=[{"id": sid, "cx": 0.5, "cy": 0.5, "h": 0.3}])
        b.print()
        assert bool(seen["companion"]) is on
    finally:
        b.close()


def test_own_sticker_limit_is_60():
    import companions as C2
    assert C2.MAX_CUSTOM == 60


# ---- own stickers can be marked "Dress up" ------------------------------------
def test_own_dress_up_sticker_goes_to_dress_group_and_not_on_receipt(tmp_path, monkeypatch):
    import kiosk as K
    import companions as C2
    app = K.App(tmp_path)
    try:
        buf = io.BytesIO()
        Image.new("RGBA", (60, 60), (200, 30, 30, 255)).save(buf, "PNG")
        app.booth.companions.add("horn", buf.getvalue())
        app.booth.companions.add("pal", buf.getvalue())
        app.settings.update({"sticker_dress": ["horn"]})
        items = {i["id"]: i for i in app.stickers_list()["items"]}
        assert items["o:horn"]["acc"] is True and items["o:horn"]["h"] < 0.36
        assert items["o:pal"]["acc"] is False
        placed, names = app.booth._placed_stickers([{"id": "o:horn", "cx": .5, "cy": .5, "h": .3},
                                                    {"id": "o:pal", "cx": .5, "cy": .5, "h": .3}], app.settings.get(), False)
        assert names == ["pal"] and len(placed) == 2
        with pytest.raises(ValueError):
            app.settings.update({"sticker_dress": "horn"})
    finally:
        app.close()


# ---- sticker rotation ----------------------------------------------------------
def test_rotation_turns_the_sticker_clockwise_like_the_preview():
    import companions as C2
    art = Image.new("RGBA", (40, 120), (255, 0, 0, 255))                 # tall red bar
    photo = Image.new("RGB", (400, 400), (255, 255, 255))

    def red_bbox(rot):
        out = C2.composite_many(photo, [(art, 0.5, 0.5, 0.3, rot)])
        px = out.load()
        pts = [(x, y) for x in range(400) for y in range(400) if px[x, y][0] > 200 and px[x, y][1] < 80]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return max(xs) - min(xs), max(ys) - min(ys)

    w0, h0 = red_bbox(0)
    w90, h90 = red_bbox(90)
    assert h0 > w0 * 2 and w90 > h90 * 2                                 # upright vs lying down
    assert C2.composite_many(photo, [(art, .5, .5, .3)]) is not None     # old 4-tuples still work
    # a clockwise 45 deg turn moves the top of the bar to the right
    out = C2.composite_many(photo, [(art, 0.5, 0.5, 0.4, 45)])
    px = out.load()
    top = [x for x in range(400) for y in range(100, 190) if px[x, y][0] > 200 and px[x, y][1] < 80]
    bot = [x for x in range(400) for y in range(210, 300) if px[x, y][0] > 200 and px[x, y][1] < 80]
    assert sum(top) / len(top) > sum(bot) / len(bot)


def test_booth_reads_rotation_and_mirrors_it(tmp_path):
    b, st = _env(tmp_path)
    try:
        s = st.get()
        buf = io.BytesIO(); Image.new("RGBA", (40, 60), (255, 0, 0, 255)).save(buf, "PNG")
        b.companions.add("Crown", buf.getvalue())
        raw = [{"id": "o:Crown", "cx": .3, "cy": .5, "h": .2, "r": 30},
               {"id": "o:Crown", "cx": .3, "cy": .5, "h": .2, "r": "junk"},
               {"id": "o:Crown", "cx": .3, "cy": .5, "h": .2}]
        placed, _ = b._placed_stickers(raw, st.get(), False)
        assert [p[4] for p in placed[:1]] == [30.0] and len(placed) == 2   # the junk rotation entry is skipped as a bad entry
        flipped, _ = b._placed_stickers(raw[:1], st.get(), True)
        assert flipped[0][4] == 330.0 and abs(flipped[0][1] - 0.7) < 1e-9
    finally:
        b.close()
