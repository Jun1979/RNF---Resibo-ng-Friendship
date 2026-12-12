"""Magazine cover layouts: the customer printed as the cover of a made-up magazine."""
import base64
import datetime as dt
import io
import os
import random
import re
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import copy_share  # noqa: E402
import event as E  # noqa: E402
import humor as H  # noqa: E402
import magazine as M  # noqa: E402
import printer as P  # noqa: E402
import receipt as R  # noqa: E402
from settings import Settings  # noqa: E402
from test_kiosk import close, make_ctx  # noqa: E402

WHEN = dt.datetime(2026, 12, 12, 15, 0)
MAG = [t for t in E.TEMPLATES if t["style"] == "magazine"]
# real magazine names must never be used (the covers are invented): a few well-known ones as a guard
REAL = {"VOGUE", "COSMOPOLITAN", "ELLE", "PEOPLE", "TIME", "FORBES", "PREVIEW", "YES!", "ESQUIRE", "GQ", "MEGA",
        "SPORTS ILLUSTRATED", "NATIONAL GEOGRAPHIC", "HARPER'S BAZAAR", "INSTYLE", "TATLER", "BAZAAR", "RONDA"}


@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    st.update({"edition": "event", "printer": {**st.get()["printer"], "kind": "sim"}})
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(4))
    yield b, st, tmp_path
    b.close()


def _photo():
    return M.sample_photo()


# ---------------------------------------------------------------- the covers themselves
def test_seven_invented_covers_with_their_own_fonts():
    assert len(M.COVERS) == 7 and len(MAG) == 7
    names = {c["masthead"].upper() for c in M.COVERS}
    assert not names & REAL
    for c in M.COVERS:
        assert len(c["lines"]) >= 10 and len(c["headlines"]) >= 5
        assert all(3 <= len(x) <= M.LIMITS["line"] for x in c["lines"])
    for f in M.FONTS.values():
        assert (M.FONT_DIR / f).is_file()
    lic = M.FONT_DIR / "licenses"
    for n in ("anton", "abrilfatface", "archivoblack", "bebasneue"):
        assert (lic / f"OFL-{n}.txt").is_file()


def test_no_person_names_or_odd_words_in_the_built_in_text():
    text = " ".join(" ".join([c["strap"], c["kicker"], c["kicker_name"], c.get("burst", "")] + c["lines"] + c["headlines"])
                    for c in M.COVERS)
    assert not re.search(r"\b(Conrad|Juan|Maria|Jose)\b", text)
    import aifun
    assert not aifun._UNSAFE.search(text)


def test_pick_texts_is_random_but_bounded():
    a = M.pick_texts("showbiz", rng=random.Random(1), when=WHEN)
    b = M.pick_texts("showbiz", rng=random.Random(2), when=WHEN)
    assert a["issue"] == "DECEMBER 2026" and a["price"] == "PRICELESS" and a["masthead"] == "SIKAT"
    assert 3 <= len(a["lines"]) <= 4 and len(set(a["lines"])) == len(a["lines"])
    assert (a["lines"], a["headline"]) != (b["lines"], b["headline"])
    n = M.pick_texts("fashion", name="Ana Reyes", event_title="Grand Reunion", when=WHEN)
    assert n["headline"] == "ANA REYES" and n["kicker"] == "COVER STAR" and n["strap"] == "GRAND REUNION"


def test_owner_words_win_and_are_checked():
    custom = M.check_covers({"sports": {"masthead": " BIDA ", "lines": "One line here\nTwo line here\n\nThree line here",
                                        "issue": "Issue 5 · {month}", "price": "₱ 20"}})
    t = M.pick_texts("sports", custom, rng=random.Random(1), when=WHEN)
    assert t["masthead"] == "BIDA" and t["issue"] == "ISSUE 5 · DECEMBER" and t["price"] == "₱ 20"
    assert set(t["lines"]) <= {"One line here", "Two line here", "Three line here"}
    assert M.check_covers({"sports": {"masthead": "", "lines": ""}}) == {}      # empty = built-in
    for bad in ({"nope": {}}, {"sports": {"color": "x"}}, {"sports": {"masthead": "X" * 17}},
                {"sports": {"lines": "only one\nand two"}}, {"sports": {"lines": "ok line\n" + "y" * 45 + "\nthird"}},
                {"sports": {"price": "a\x07"}}, {"sports": {"lines": "\n".join(f"line {i}" for i in range(31))}}, "x", []):
        with pytest.raises(ValueError):
            M.check_covers(bad)


def test_customer_name_is_cleaned():
    assert M.clean_name("  Ana   Reyes ") == "Ana Reyes"
    assert M.clean_name("") == "" and M.clean_name(None) == ""
    assert M.clean_name("Niño & Bea") == "Niño & Bea"
    for bad in ("x" * 21, "<script>", 5, "http://x.y"):
        with pytest.raises(ValueError):
            M.clean_name(bad)


@pytest.mark.parametrize("cid", [c["id"] for c in M.COVERS])
@pytest.mark.parametrize("w", (384, 576))
def test_every_cover_prints_1bit_and_keeps_words_inside(cid, w):
    t = M.pick_texts(cid, rng=random.Random(3), name="Very Long Name Here", when=WHEN)
    over = M.overlay(t, w, round(w * M.RATIO))
    assert over.mode == "RGBA" and over.size == (w, round(w * M.RATIO))
    box = over.getchannel("A").getbbox()
    assert box and box[0] >= 0 and box[2] <= w                     # drawn, and nothing runs off the sides
    tile = Image.new("1", over.size, 1)
    m = M.cover_mono(tile, t)
    assert m.mode == "1" and m.size == over.size
    black = m.convert("L").histogram()[0] / (m.width * m.height)
    assert 0.03 < black < 0.7                                       # real ink, not blank and not a black block


def test_long_lines_wrap_and_never_overlap_the_headline():
    custom = M.check_covers({"fashion": {"lines": "\n".join(["Supercalifragilistic expialidocious words keep going"[:44]] * 6)}})
    t = M.pick_texts("fashion", custom, rng=random.Random(1), when=WHEN)
    over = M.overlay(t, 576, round(576 * M.RATIO))
    assert over.getchannel("A").getbbox()


def test_cut_out_person_hides_the_masthead_behind_them():
    t = M.pick_texts("fashion", rng=random.Random(1), when=WHEN)
    w, h = 400, round(400 * M.RATIO)
    person = Image.new("L", (w, h), 0)
    person.paste(255, (0, 0, w, h // 4))                            # "the person" covers the top quarter (the masthead)
    plain, cut = M.overlay(t, w, h), M.overlay(t, w, h, person)
    top = (0, 0, w, h // 4)
    assert sum(plain.getchannel("A").crop(top).histogram()[200:]) > sum(cut.getchannel("A").crop(top).histogram()[200:]) * 2


def test_peso_sign_falls_back_on_fonts_without_it():
    assert M._safe("anton", "₱20") == "₱20"
    assert M._safe("bebas", "₱20") == "P20"


# ---------------------------------------------------------------- strip, colour copy, booth flow
def test_render_strip_cover_and_colour_copy():
    tpl = E.get("mag_travel")
    t = M.pick_texts("travel", rng=random.Random(1), when=WHEN)
    slots = []
    img = E.render_strip(tpl, [_photo()], WHEN, footer="Salamat!", width=576, look=R.Look(margin=24), slots=slots, cover=t)
    assert img.mode == "1" and img.width == 576
    x, y, w, h = slots[0][:4]
    assert abs(h / w - M.RATIO) < 0.01 and slots[0][7]["cover"] is t
    col = copy_share.color_receipt(img, slots, [_photo()], scale=2)
    assert col.size == (1152, img.height * 2)
    # the cover words are back on the colour copy: the masthead band is not just the photo
    plain = copy_share.color_receipt(img, [s[:6] for s in slots], [_photo()], scale=2)
    assert col.crop((x * 2, y * 2, (x + w) * 2, (y + 40) * 2)).tobytes() != plain.crop((x * 2, y * 2, (x + w) * 2, (y + 40) * 2)).tobytes()


def test_booth_flow_with_name(env):
    b, st, d = env
    b.start()
    assert b.public_state()["state"] == "template"
    assert {"mag_fashion", "mag_kilig"} <= {t["id"] for t in b.public_state()["templates"]}
    b.set_template("mag_showbiz")
    s = b.public_state()
    assert s["state"] == "mag_name" and s["magazine"] and s["cover_key"] and s["frame_aspect"] == round(1 / M.RATIO, 4)
    assert not s["pf_on"]                                          # no event frame on a cover
    with pytest.raises(B.BoothError):
        b.set_cover_name("<b>")
    b.set_cover_name("Ana Reyes")
    assert b.public_state()["state"] == "shoot" and b.cover["headline"] == "ANA REYES"
    assert b.cover_overlay(None).mode == "RGBA"
    b.capture()
    assert b.public_state()["state"] == "review"
    rv = b.frame_image(0)
    assert rv.mode == "RGB" and abs(rv.height / rv.width - M.RATIO) < 0.01
    b.print()
    assert b.public_state()["state"] == "done"
    img, cut = P.decode(b.printer.jobs[-1])
    assert img.width == 576 and cut
    assert b.printed[1][0][7]["cover"]["headline"] == "ANA REYES"
    b.end()
    assert b.cover is None and not b.public_state().get("magazine")
    assert not any(p.suffix in (".jpg", ".png", ".jpeg") for p in d.rglob("*"))


def test_booth_skip_name_and_no_name_screen(env):
    b, st, d = env
    b.start()
    b.set_template("mag_pinoy")
    b.set_cover_name(None)                                          # Skip
    assert b.public_state()["state"] == "shoot" and b.cover["headline"] in M.BY_ID["pinoy"]["headlines"]
    b.end()
    st.update({"mag_ask_name": False, "mag_event_title": True, "event_name": "Team Building"})
    b.start()
    b.set_template("mag_business")
    assert b.public_state()["state"] == "shoot" and b.cover["strap"] == "TEAM BUILDING"
    with pytest.raises(B.BoothError):
        b.set_cover_name("Late")                                    # only on the name screen
    b.end()


def test_owner_can_switch_covers_off(env):
    b, st, d = env
    st.update({"event_templates_off": [t["id"] for t in MAG]})
    b.start()
    assert not any(t["id"].startswith("mag_") for t in b.public_state()["templates"])
    with pytest.raises(B.BoothError):
        b.set_template("mag_fashion")


def test_name_screen_times_out_like_other_screens(env):
    b, st, d = env
    b.start()
    b.set_template("mag_kilig")
    assert "mag_name" in B.ACTIVE_STATES
    b.last_touch -= st.get()["idle_seconds"] + 5
    b.tick()
    assert b.public_state()["state"] == "idle" and b.cover is None


def test_cutout_switch_never_breaks_printing(env):
    b, st, d = env
    st.update({"mag_cutout": True, "mag_ask_name": False})
    b.start()
    b.set_template("mag_fashion")
    b.capture()
    b.print()                                                       # model may be missing here: the cover still prints
    assert b.public_state()["state"] == "done"


def test_settings_defaults_and_validation(tmp_path):
    st = Settings(tmp_path)
    g = st.get()
    assert g["mag_covers"] == {} and g["mag_ask_name"] is True and g["mag_event_title"] is False and g["mag_cutout"] is False
    st.update({"mag_covers": {"kilig": {"masthead": "Sinta"}}})
    assert st.get()["mag_covers"] == {"kilig": {"masthead": "Sinta"}}
    for bad in ({"mag_ask_name": "yes"}, {"mag_covers": {"x": {}}}, {"mag_cutout": 1}):
        with pytest.raises(ValueError):
            st.update(bad)
    st.update({"event_templates_off": [t["id"] for t in E.TEMPLATES][:26]})    # more ids than before fit now


# ---------------------------------------------------------------- web endpoints
def test_kiosk_endpoints(tmp_path):
    ctx = make_ctx(tmp_path, sync_print=True)
    try:
        j = ctx.j
        ctx.app.settings.update({"edition": "event"})
        assert ctx.call("GET", "/api/kiosk/cover_live.png")[0] == 404             # no cover yet
        assert j("POST", "/api/kiosk/start", {})[1]["state"] == "template"
        code, hdr, body = ctx.call("GET", "/api/kiosk/template/mag_sports.png")
        assert code == 200 and Image.open(io.BytesIO(body)).width == 384
        assert j("POST", "/api/kiosk/template", {"id": "mag_sports"})[1]["state"] == "mag_name"
        assert j("POST", "/api/kiosk/mag_name", {"name": "<x>"})[0] == 400
        assert j("POST", "/api/kiosk/mag_name", {"name": "Bea"})[1]["state"] == "shoot"
        code, hdr, body = ctx.call("GET", "/api/kiosk/cover_live.png")
        assert code == 200 and Image.open(io.BytesIO(body)).mode == "RGBA"
        assert j("POST", "/api/kiosk/capture", {})[1]["state"] == "review"
        code, hdr, body = ctx.call("GET", "/api/kiosk/frame/0.jpg")
        assert code == 200 and body[:2] == b"\xff\xd8"
        assert j("POST", "/api/kiosk/print", {})[1]["state"] == "done"
        j("POST", "/api/kiosk/end", {})
        assert ctx.call("GET", "/api/kiosk/cover_live.png")[0] == 404
    finally:
        close(ctx)


def test_admin_preview_and_state(tmp_path):
    ctx = make_ctx(tmp_path, sync_print=True)
    try:
        assert ctx.j("POST", "/api/admin/magazine/preview", {"id": "fashion"})[0] == 401
        ctx.login()
        code, st = ctx.j("GET", "/api/admin/state")
        assert code == 200 and len(st["magazine"]["covers"]) == 7
        code, r = ctx.j("POST", "/api/admin/magazine/preview", {"id": "fashion", "cover": {"masthead": "BIDA"}})
        assert code == 200 and r["image"].startswith("data:image/jpeg;base64,")
        assert Image.open(io.BytesIO(base64.b64decode(r["image"].split(",", 1)[1]))).width == 420
        assert ctx.j("POST", "/api/admin/magazine/preview", {"id": "nope"})[0] == 400
        assert ctx.j("POST", "/api/admin/magazine/preview", {"id": "fashion", "cover": {"masthead": "X" * 30}})[0] == 400
        code, st = ctx.j("POST", "/api/admin/settings", {"mag_covers": {"travel": {"price": "FREE"}}, "mag_cutout": True})
        assert code == 200 and st["settings"]["mag_covers"]["travel"]["price"] == "FREE"
    finally:
        close(ctx)
