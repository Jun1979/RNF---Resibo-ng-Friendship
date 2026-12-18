"""Masterpiece Me: the guest's face laid into a famous old (public-domain) painting.

Every picture of a face here is drawn by the test itself (no photo of a real person is used or kept)."""
import datetime as dt
import io
import json
import os
import random
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import event as E  # noqa: E402
import humor as H  # noqa: E402
import masterpiece as M  # noqa: E402
import printer as P  # noqa: E402
from settings import Settings, validate_patch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content" / "masterpieces"


# ------------------------------------------------------------------ drawn faces (no real people)
def drawn_face(size=(640, 480), eyes=((270, 200), (370, 200)), mouth=(320, 290), skin=(214, 170, 140),
               back=(40, 60, 90)) -> Image.Image:
    img = Image.new("RGB", size, back)
    d = ImageDraw.Draw(img)
    cx = (eyes[0][0] + eyes[1][0]) / 2
    gap = eyes[1][0] - eyes[0][0]
    d.ellipse((cx - gap * 1.1, eyes[0][1] - gap * 1.0, cx + gap * 1.1, mouth[1] + gap * 0.7), fill=skin)
    for x, y in eyes:
        d.ellipse((x - 14, y - 8, x + 14, y + 8), fill=(250, 250, 250))
        d.ellipse((x - 6, y - 6, x + 6, y + 6), fill=(30, 20, 10))
    d.rectangle((mouth[0] - 30, mouth[1] - 5, mouth[0] + 30, mouth[1] + 5), fill=(160, 40, 50))
    return img


PHOTO_PTS = {"eye_l": (270, 200), "eye_r": (370, 200), "mouth": (320, 290)}


def drawn_painting(size=(600, 800)) -> tuple[Image.Image, dict]:
    """A dark 'old master' style picture with one face, and its face points as fractions."""
    w, h = size
    eyes, mouth = ((250, 300), (350, 300)), (300, 390)
    img = drawn_face(size, eyes, mouth, skin=(200, 160, 110), back=(35, 28, 20))
    rng = np.random.default_rng(3)
    a = np.asarray(img, np.int16) + rng.integers(-6, 7, (h, w, 1))          # a little canvas grain
    img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    pts = {"eye_l": [eyes[0][0] / w, eyes[0][1] / h], "eye_r": [eyes[1][0] / w, eyes[1][1] / h],
           "mouth": [mouth[0] / w, mouth[1] / h]}
    return img, pts


def jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class FakeFinder:
    """Stands in for the face finder: 'sees' a face at fixed points, or none."""

    def __init__(self, pts=None, size=None):
        self.pts, self.size, self.calls = pts, size, 0

    def available(self):
        return True

    def biggest(self, img):
        self.calls += 1
        if self.pts is None:
            return None
        sx = img.width / self.size[0] if self.size else 1.0
        sy = img.height / self.size[1] if self.size else 1.0
        return types.SimpleNamespace(**{k: (v[0] * sx, v[1] * sy) for k, v in self.pts.items()})


@pytest.fixture()
def gallery(tmp_path):
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    img, pts = drawn_painting()
    img.save(builtin / "test-portrait.jpg", quality=90)
    (builtin / "paintings.json").write_text(json.dumps([{"id": "test-portrait", "file": "test-portrait.jpg",
                                                         "title": "Test Portrait", "artist": "Old Painter",
                                                         "year": "1650", **pts}]))
    return M.Gallery(tmp_path / "own", builtin)


# ------------------------------------------------------------------ the maths
def test_fit_warp_lands_three_points_exactly():
    src = [(10.0, 20.0), (60.0, 22.0), (35.0, 70.0)]
    dst = [(110.0, 220.0), (190.0, 230.0), (150.0, 320.0)]
    L, t = M.fit_warp(src, dst)
    for s, d in zip(src, dst):
        assert np.allclose(L @ np.array(s) + t, d, atol=1e-6)


def test_fit_warp_falls_back_to_a_plain_turn_and_scale_for_odd_faces():
    src = [(0.0, 0.0), (10.0, 0.0), (5.0, 10.0)]
    dst = [(0.0, 0.0), (10.0, 0.0), (5.0, -60.0)]          # mouth above the eyes: a mirror, never allowed
    L, _ = M.fit_warp(src, dst)
    assert np.linalg.det(L) > 0
    sv = np.linalg.svd(L, compute_uv=False)
    assert sv[0] / sv[1] < 1.01                            # same stretch both ways: no squashed face


def test_check_points_rejects_nonsense():
    good = {"eye_l": [0.4, 0.4], "eye_r": [0.6, 0.4], "mouth": [0.5, 0.55]}
    assert M.check_points(good)["eye_r"] == [0.6, 0.4]
    for bad in (None, {}, {**good, "eye_l": [0.7, 0.4]}, {**good, "mouth": [0.5, 0.3]},
                {**good, "eye_r": [0.41, 0.4]}, {**good, "mouth": [1.5, 0.5]}, {**good, "mouth": ["a", 1]},
                {**good, "mouth": [True, 0.5]}, {**good, "eye_l": [0.4]}):
        with pytest.raises(ValueError):
            M.check_points(bad)


@pytest.mark.parametrize("style", M.STYLES)
def test_compose_changes_only_the_face(style):
    painting, pts = drawn_painting()
    pp = {k: (v[0] * painting.width, v[1] * painting.height) for k, v in pts.items()}
    photo = drawn_face(skin=(250, 205, 180))
    out = M.compose(painting, pp, photo, PHOTO_PTS, style)
    assert out.size == painting.size and out.mode == "RGB"
    a, b = np.asarray(painting, np.int16), np.asarray(out, np.int16)
    assert np.abs(a[:150] - b[:150]).max() == 0                     # far above the face: untouched
    assert np.abs(a[600:] - b[600:]).max() == 0                     # far below: untouched
    assert np.abs(a[280:400, 230:370] - b[280:400, 230:370]).mean() > 3   # the face itself changed


def test_blend_takes_the_painting_skin_colour_and_keeps_the_guest_features():
    painting, pts = drawn_painting()
    pp = {k: (v[0] * painting.width, v[1] * painting.height) for k, v in pts.items()}
    photo = drawn_face(skin=(250, 200, 215))                         # pink skin, far from the painting's ochre
    out = np.asarray(M.compose(painting, pp, photo, PHOTO_PTS, "blend"), np.float64)
    src = np.asarray(painting, np.float64)
    cheek = (slice(320, 360), slice(260, 290))                     # plain skin between eye and mouth
    painted = src[cheek].reshape(-1, 3).mean(0)
    got = out[cheek].reshape(-1, 3).mean(0)
    assert np.abs(got - painted).max() < 25                       # cheek keeps the painting's colour
    assert np.abs(got - np.array([250, 200, 215])).max() > 40       # not the photo's pink
    eye = out[296:305, 246:255].mean()                              # guest's dark pupil lands on the painted eye
    assert eye < src[cheek].mean() - 40


def test_compose_with_an_unknown_style_uses_the_blend_and_a_tiny_face_is_refused():
    painting, pts = drawn_painting()
    pp = {k: (v[0] * painting.width, v[1] * painting.height) for k, v in pts.items()}
    photo = drawn_face()
    assert M.compose(painting, pp, photo, PHOTO_PTS, "nope").size == painting.size
    tiny = {"eye_l": (10, 10), "eye_r": (13, 10), "mouth": (11, 14)}
    with pytest.raises(ValueError):
        M.compose(painting, tiny, photo, PHOTO_PTS)


def test_masks_cover_the_face_and_stay_inside_their_range():
    pts = {"eye_l": (80.0, 100.0), "eye_r": (120.0, 100.0), "mouth": (100.0, 145.0)}
    m = M.face_mask((200, 240), (0, 0), pts)
    assert m.shape == (240, 200) and 0 <= m.min() and m.max() <= 1
    assert m[115, 100] > 0.95 and m[5, 5] == 0
    c = M.cutout_mask((200, 240), (0, 0), pts)
    assert c[100, 100] == 1 and c[145, 100] == 1                    # eye band and mouth box
    assert c[122, 40] == 0                                          # cheek beside the nose: painting


# ------------------------------------------------------------------ the gallery
def test_gallery_owner_add_points_override_and_remove(gallery):
    assert [p.id for p in gallery.ready()] == ["test-portrait"]
    assert gallery.get("test-portrait").plaque() == ("Test Portrait", "after Old Painter, 1650")
    img, pts = drawn_painting()
    # no face finder: added, but not offered until the owner taps the points
    rec = gallery.add(jpeg(img), "My Old Picture", "Someone Long Ago", "1700")
    assert rec["id"] == "my-old-picture" and rec["ready"] is False
    assert [p.id for p in gallery.ready()] == ["test-portrait"]
    gallery.set_points("my-old-picture", pts)
    assert {p.id for p in gallery.ready()} == {"test-portrait", "my-old-picture"}
    assert gallery.ready(off=["test-portrait"])[0].id == "my-old-picture"
    # with a face finder: ready at once; same title gets its own id
    f = FakeFinder({k: (v[0] * 600, v[1] * 800) for k, v in pts.items()}, (600, 800))
    rec2 = gallery.add(jpeg(img), "My Old Picture", finder=f)
    assert rec2["id"] == "my-old-picture-2" and rec2["ready"] is True and f.calls == 1
    # a built-in's points can be fixed; the fix lives in the owner's folder
    new = {"eye_l": [0.4, 0.37], "eye_r": [0.6, 0.37], "mouth": [0.5, 0.5]}
    gallery.set_points("test-portrait", new)
    assert gallery.get("test-portrait").points == new
    assert json.loads((gallery.own_dir / "points.json").read_text())["test-portrait"] == new
    with pytest.raises(KeyError):
        gallery.set_points("no-such", new)
    # only the owner's own paintings can be removed
    with pytest.raises(ValueError):
        gallery.remove("test-portrait")
    gallery.remove("my-old-picture")
    assert not (gallery.own_dir / "my-old-picture.jpg").exists()
    assert "my-old-picture" not in {p.id for p in gallery.all()}
    assert gallery.thumb_jpeg("test-portrait", 120)[:2] == b"\xff\xd8"


def test_gallery_add_refuses_bad_files(gallery, monkeypatch):
    img, _ = drawn_painting()
    for raw, title in ((b"not a picture", "A"), (jpeg(img), ""), (jpeg(Image.new("RGB", (100, 100))), "Small"),
                       (b"", "Empty")):
        with pytest.raises(ValueError):
            gallery.add(raw, title)
    monkeypatch.setattr(M, "MAX_BYTES", 1000)
    with pytest.raises(ValueError, match="too big"):
        gallery.add(jpeg(img), "Big")
    monkeypatch.setattr(M, "MAX_BYTES", 8_000_000)
    monkeypatch.setattr(M, "MAX_OWN", 1)
    gallery.add(jpeg(img), "One")
    with pytest.raises(ValueError, match="only 1"):
        gallery.add(jpeg(img), "Two")


def test_gallery_ignores_broken_rows_and_unsafe_file_names(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    drawn_painting()[0].save(d / "ok.jpg")
    (d / "paintings.json").write_text(json.dumps([
        {"id": "ok", "file": "ok.jpg", "title": "Ok"},
        {"id": "Bad Id", "file": "ok.jpg"},
        {"id": "escape", "file": "../ok.jpg"},
        {"id": "missing", "file": "nope.jpg"},
        {"id": "noid"},
        {"id": "badpts", "file": "ok.jpg", "eye_l": [2, 2], "eye_r": [0.5, 0.5], "mouth": [0.5, 0.6]},
    ]))
    g = M.Gallery(tmp_path / "own", d)
    assert [p.id for p in g.all()] == ["ok", "badpts"]
    assert g.ready() == []                                  # neither has usable face points
    (d / "paintings.json").write_text("{broken")
    assert g.all() == []


# ------------------------------------------------------------------ the built-in starter set
def test_built_in_paintings_are_complete_credited_and_public_domain():
    rows = json.loads((CONTENT / "paintings.json").read_text(encoding="utf-8"))
    credits = (CONTENT / "CREDITS.md").read_text(encoding="utf-8")
    assert len(rows) >= 8
    files = {p.name for p in CONTENT.glob("*.jpg")}
    assert files == {r["file"] for r in rows}                       # no stray picture, no missing one
    for r in rows:
        assert re.match(M.ID_RE.pattern, r["id"]) and r["file"] == r["id"] + ".jpg"
        for k in ("title", "artist", "year", "museum", "source", "license"):
            assert r[k], (r["id"], k)
        assert r["source"].startswith("https://") and "public domain" in r["license"].lower()
        M.check_points({k: r[k] for k in ("eye_l", "eye_r", "mouth")})
        assert f"`{r['file']}`" in credits and r["source"] in credits
        with Image.open(CONTENT / r["file"]) as im:
            assert im.format == "JPEG" and max(im.size) <= M.LONG_SIDE and min(im.size) >= 600
    g = M.Gallery(Path("/nonexistent-own-folder"), CONTENT)
    assert len(g.ready()) == len(rows)


def test_built_in_face_points_sit_on_the_painted_faces():
    import facefind
    f = facefind.default()
    if not f.available():
        pytest.skip("face finder model not available")
    g = M.Gallery(Path("/nonexistent-own-folder"), CONTENT)
    for p in g.all():
        img = g.load(p.id)
        face = f.biggest(img)
        assert face is not None, p.id
        pts = g.points_px(p.id, img.size)
        x0, y0, x1, y1 = face.box
        for k in ("eye_l", "eye_r", "mouth"):
            x, y = pts[k]
            assert x0 <= x <= x1 and y0 <= y <= y1, (p.id, k)


# ------------------------------------------------------------------ settings
def test_settings_validate_masterpiece_keys():
    ok = validate_patch({"mp_on": True, "mp_price": 80, "mp_style": "cutout", "mp_pick": False,
                         "mp_off": ["b-one", "a-two", "a-two"]})
    assert ok["mp_off"] == ["a-two", "b-one"] and ok["mp_style"] == "cutout"
    for bad in ({"mp_on": "yes"}, {"mp_style": "glitter"}, {"mp_price": 5000}, {"mp_off": ["../x"]},
                {"mp_off": "x"}, {"mp_pick": 1}, {"mp_off": ["a"] * 201}):
        with pytest.raises(ValueError):
            validate_patch(bad)


# ------------------------------------------------------------------ the booth turn
@pytest.fixture()
def env(tmp_path, gallery):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(2))
    b.masterpieces = gallery
    b.faces = FakeFinder(PHOTO_PTS, (640, 480))
    yield b, st
    b.close()


def mp_on(st, **more):
    st.update({"mp_on": True, "copy_enabled": True, **more})


def add_second(b):
    img, pts = drawn_painting((700, 700))
    rec = b.masterpieces.add(jpeg(img), "Second Portrait", "Another Painter", "1600")
    b.masterpieces.set_points(rec["id"], {"eye_l": [250 / 600, 300 / 700], "eye_r": [350 / 600, 300 / 700],
                                          "mouth": [300 / 600, 390 / 700]})
    return rec["id"]


def to_shoot(b):
    b.start()
    if b.public_state()["state"] == "mode":
        b.set_mode("masterpiece")
    assert b.public_state()["state"] == "shoot"


def test_tile_shows_only_when_on_and_a_painting_is_ready(env):
    b, st = env
    assert "masterpiece" not in b.modes()
    mp_on(st)
    assert "masterpiece" in b.modes()
    st.update({"mp_off": ["test-portrait"]})
    assert "masterpiece" not in b.modes()                  # every painting switched off: no empty tile
    st.update({"mp_off": []})
    b.masterpieces.set_points("test-portrait", {"eye_l": [0.4, 0.37], "eye_r": [0.6, 0.37], "mouth": [0.5, 0.5]})
    assert "masterpiece" in b.modes()


def test_price_of_its_own_or_the_booth_price(env):
    b, st = env
    mp_on(st, price_pesos=50)
    assert B.Booth.price_for("masterpiece", st.get()) == 50
    st.update({"mp_price": 120})
    assert B.Booth.price_for("masterpiece", st.get()) == 120
    st.update({"mp_price": 0})
    assert B.Booth.price_for("masterpiece", st.get()) == 0


def test_one_snap_gives_the_painting_with_the_face_then_it_prints(env):
    b, st = env
    mp_on(st)
    to_shoot(b)
    ps = b.public_state()
    assert ps["mp"]["id"] == "test-portrait" and ps["mp"]["title"] == "Test Portrait"
    assert ps["mp"]["line"] == "after Old Painter, 1650"
    assert ps["bg_on"] is False and ps["pf_on"] is False and ps["stickers_on"] is False
    b.capture()
    ps = b.public_state()
    assert ps["state"] == "review" and b.faces.calls == 1
    assert b.frames_full[0].size == (600, 800)
    b.print()
    assert b.public_state()["state"] == "done"
    img, cut = P.decode(b.printer.jobs[-1])
    assert img.width in (384, 576) and cut and img.height > img.width


def test_no_face_asks_to_snap_again_twice_then_places_it_itself(env):
    b, st = env
    mp_on(st)
    b.faces = FakeFinder(None)
    to_shoot(b)
    for n in (1, 2):
        b.capture()
        ps = b.public_state()
        assert ps["state"] == "shoot" and "could not see your face" in ps["error"] and ps["mp"]["misses"] == n
    b.capture()
    ps = b.public_state()
    assert ps["state"] == "review" and not ps["error"]


def test_a_broken_face_finder_never_stops_the_turn(env):
    b, st = env
    mp_on(st)

    class Broken(FakeFinder):
        def biggest(self, img):
            raise RuntimeError("model crashed")
    b.faces = Broken()
    to_shoot(b)
    for _ in range(B.MP_MISSES + 1):
        b.capture()
    assert b.public_state()["state"] == "review"


def test_customer_can_pick_another_painting_after_the_snap(env):
    b, st = env
    mp_on(st)
    second = add_second(b)
    b.rng = random.Random(0)
    to_shoot(b)
    first = b.public_state()["mp"]["id"]
    with pytest.raises(B.BoothError):
        b.set_masterpiece(second)                           # not before the snap
    b.capture()
    ps = b.public_state()
    assert {p["id"] for p in ps["mp"]["paintings"]} == {"test-portrait", second}
    other = second if first == "test-portrait" else "test-portrait"
    b.set_masterpiece(other)
    ps = b.public_state()
    assert ps["mp"]["id"] == other and b.faces.calls == 1  # the same face, no new snap
    with pytest.raises(B.BoothError):
        b.set_masterpiece("no-such-painting")
    st.update({"mp_off": [first]})
    with pytest.raises(B.BoothError):
        b.set_masterpiece(first)                            # switched off by the owner
    st.update({"mp_off": [], "mp_pick": False})
    assert "paintings" not in b.public_state()["mp"] or not b.public_state()["mp"]["paintings"]
    with pytest.raises(B.BoothError):
        b.set_masterpiece(first)


def test_retake_goes_back_to_the_camera(env):
    b, st = env
    mp_on(st)
    to_shoot(b)
    b.capture()
    b.retake(0)
    assert b.public_state()["state"] == "shoot"
    b.capture()
    assert b.public_state()["state"] == "review" and b.faces.calls == 2


def test_digital_copy_and_no_photo_left_after_the_turn(env):
    b, st = env
    mp_on(st)
    to_shoot(b)
    b.capture()
    b.print()
    tok = b.make_copy()
    assert tok
    b.end()
    assert b.mp is None and all(f is None for f in b.frames_raw)


def test_privacy_notice_says_what_happens_to_the_photo(env):
    b, st = env
    mp_on(st)
    lines = " ".join(b.privacy_for("masterpiece"))
    assert "one photo of you" in lines and "famous old painting" in lines and "not sent over the internet" in lines


def test_other_turns_are_not_touched(env):
    b, st = env
    mp_on(st)
    b.start()
    b.set_mode("friendship")
    assert b.mp is None and b.public_state().get("mp") is None


# ------------------------------------------------------------------ the printed page
@pytest.mark.parametrize("width", [384, 576])
def test_print_layout_has_frame_plaque_and_footer(width):
    tpl = E.masterpiece_template(800 / 600, "Girl with a Pearl Earring", "after Johannes Vermeer, c. 1665")
    painting, _ = drawn_painting()
    img = E.render_strip(tpl, [painting], dt.datetime(2026, 12, 18, 19, 30), name="Grand Opening", width=width)
    assert img.width == width and img.mode == "1" and img.height > width
    a = np.asarray(img.convert("L"))
    assert (a < 128).mean() > 0.05                         # frame and picture are drawn, not a blank page


def test_template_ratio_is_kept_in_a_sane_range():
    assert E.masterpiece_template(10, "T", "L")["ratio"] == 1.8
    assert E.masterpiece_template(0.1, "T", "L")["ratio"] == 0.5
    t = E.masterpiece_template(1.2, "T", "L")
    assert t["frames"] == 1 and t["style"] == "masterpiece" and t["id"] == "masterpiece"


# ------------------------------------------------------------------ the kiosk and admin web endpoints
@pytest.fixture()
def ctx(tmp_path, gallery):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    c.app.booth.masterpieces = gallery
    c.app.booth.faces = FakeFinder(PHOTO_PTS, (640, 480))
    yield c
    close(c)


def test_kiosk_turn_and_painting_pictures(ctx):
    ctx.app.settings.update({"mp_on": True, "mp_off": []})
    second = add_second(ctx.app.booth)
    st = ctx.j("GET", "/api/kiosk/state")[1]
    assert "masterpiece" in st["modes"]
    ctx.j("POST", "/api/kiosk/start", {})
    if ctx.j("GET", "/api/kiosk/state")[1]["state"] == "mode":
        assert ctx.j("POST", "/api/kiosk/mode", {"mode": "masterpiece"})[0] == 200
    st = ctx.j("POST", "/api/kiosk/capture", {})[1]
    assert st["state"] == "review" and len(st["mp"]["paintings"]) == 2
    other = second if st["mp"]["id"] == "test-portrait" else "test-portrait"
    code, st = ctx.j("POST", "/api/kiosk/masterpiece", {"id": other})
    assert code == 200 and st["mp"]["id"] == other
    assert ctx.j("POST", "/api/kiosk/masterpiece", {"id": "../../etc"})[0] == 400
    code, hdr, body = ctx.call("GET", f"/api/kiosk/mp/{other}.jpg")
    assert code == 200 and hdr["Content-Type"] == "image/jpeg" and Image.open(io.BytesIO(body)).width == 240
    ctx.app.settings.update({"mp_off": [second]})
    assert ctx.call("GET", f"/api/kiosk/mp/{second}.jpg")[0] == 404          # switched off: not shown to guests
    assert ctx.call("GET", "/api/kiosk/mp/..%2Fsecrets.jpg")[0] == 404
    assert ctx.j("POST", "/api/kiosk/print", {})[1]["state"] == "done"


def test_admin_add_points_remove_need_the_pin(ctx):
    import base64
    img, pts = drawn_painting()
    body = {"data_b64": base64.b64encode(jpeg(img)).decode(), "title": "Owner Painting", "artist": "", "year": ""}
    assert ctx.j("POST", "/api/admin/mp/add", body)[0] == 401
    assert ctx.j("POST", "/api/admin/mp/remove", {"id": "test-portrait"})[0] == 401
    assert ctx.call("GET", "/api/admin/mp/test-portrait.jpg")[0] == 401
    ctx.login()
    ctx.app.booth.faces = FakeFinder(None)                                     # no face found: owner taps points
    code, a = ctx.j("POST", "/api/admin/mp/add", body)
    assert code == 200 and a["added"]["id"] == "owner-painting" and a["added"]["ready"] is False
    ids = {p["id"]: p for p in a["masterpieces"]["all"]}
    assert set(ids) == {"test-portrait", "owner-painting"} and a["masterpieces"]["max"] == M.MAX_OWN
    code, a = ctx.j("POST", "/api/admin/mp/points", {"id": "owner-painting", "points": pts})
    assert code == 200 and {p["id"]: p for p in a["masterpieces"]["all"]}["owner-painting"]["ready"] is True
    assert ctx.j("POST", "/api/admin/mp/points", {"id": "owner-painting", "points": {"eye_l": [9, 9]}})[0] == 400
    assert ctx.j("POST", "/api/admin/mp/points", {"id": "nope", "points": pts})[0] == 400
    code, _, big = ctx.call("GET", "/api/admin/mp/owner-painting.jpg")
    assert code == 200 and Image.open(io.BytesIO(big)).width == 560
    assert ctx.j("POST", "/api/admin/mp/add", {**body, "data_b64": "!!!"})[0] == 400
    assert ctx.j("POST", "/api/admin/mp/remove", {"id": "test-portrait"})[0] == 400    # built-ins stay
    code, a = ctx.j("POST", "/api/admin/mp/remove", {"id": "owner-painting"})
    assert code == 200 and [p["id"] for p in a["masterpieces"]["all"]] == ["test-portrait"]
    code, a = ctx.j("POST", "/api/admin/settings", {"mp_on": True, "mp_style": "cutout", "mp_off": ["test-portrait"]})
    assert code == 200 and ctx.app.settings.get()["mp_style"] == "cutout"
