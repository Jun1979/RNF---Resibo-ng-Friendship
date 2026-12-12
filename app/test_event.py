"""Event type (V2.0): photo strips with several frames."""
import datetime as dt
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import event as E  # noqa: E402
import humor as H  # noqa: E402
import receipt as R  # noqa: E402
from settings import Settings  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    yield b, st, tmp_path
    b.close()


def test_every_template_renders_at_both_paper_widths():
    ph = R.demo_photo()
    for t in E.TEMPLATES:
        for w in (384, 576):
            img = E.render_strip(t, [ph] * t["frames"], dt.datetime(2026, 12, 9, 14, 30), name="Sample", footer="Thanks",
                                 width=w, look=R.Look(margin=24))
            assert img.mode == "1" and img.width == w and 300 < img.height < 2400, (t["id"], w, img.size)
        empty = E.render_strip(t, [], dt.datetime(2026, 1, 1), width=576)     # hatched frames still render
        assert empty.width == 576
        assert E.thumbnail(t).width in (384, 576)


def test_available_never_empty_and_unknown_template():
    assert len(E.available()) == len(E.TEMPLATES)
    assert [t["id"] for t in E.available(["single"])][0] != "single"
    assert E.available([t["id"] for t in E.TEMPLATES])
    with pytest.raises(KeyError):
        E.get("nope")


def test_settings_validate(tmp_path):
    st = Settings(tmp_path)
    assert st.get()["edition"] == "friendship"
    st.update({"edition": "both", "event_name": "Party", "event_templates_off": ["single", "single"]})
    assert st.get()["event_templates_off"] == ["single"]
    for bad in ({"edition": "x"}, {"event_name": "x" * 41}, {"event_name": 3}, {"event_templates_off": "a"},
                {"event_footer": "a\nb"}):
        with pytest.raises(ValueError):
            st.update(bad)


def test_friendship_edition_flow_is_unchanged(env):
    b, st, d = env
    b.start()
    assert b.public_state()["state"] == "people" and b.public_state()["mode"] == "friendship"
    with pytest.raises(B.BoothError):
        b.set_template("strip3")


def test_both_edition_asks_which_type(env):
    b, st, d = env
    st.update({"edition": "both"})
    b.start()
    assert b.public_state()["state"] == "mode"
    with pytest.raises(B.BoothError):
        b.set_mode("nope")
    b.set_mode("friendship")
    assert b.public_state()["state"] == "people"
    b.end()
    b.start()
    b.set_mode("event")
    s = b.public_state()
    assert s["state"] == "template" and s["mode"] == "event"
    assert len(s["templates"]) == len(E.TEMPLATES) - 1                 # no magazine cover kept yet: that layout is hidden


def test_event_only_goes_straight_to_layouts_and_hides_off_templates(env):
    b, st, d = env
    st.update({"edition": "event", "event_templates_off": ["gazette", "wanted"]})
    b.start()
    s = b.public_state()
    assert s["state"] == "template" and "gazette" not in [t["id"] for t in s["templates"]]
    with pytest.raises(B.BoothError):
        b.set_template("gazette")                  # switched off by the owner
    with pytest.raises(B.BoothError):
        b.set_template("nope")


def cover_png(key=(255, 255, 255, 0)):
    """A portrait magazine cover overlay like the Art maker keeps: masthead band, see-through middle."""
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (300, 400), key)
    ImageDraw.Draw(im).rectangle([0, 0, 300, 70], fill=(160, 20, 60, 255))
    ImageDraw.Draw(im).rectangle([240, 350, 290, 390], fill=(255, 255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_magazine_layout_shows_only_with_a_cover_and_uses_the_covers(env):
    b, st, d = env
    st.update({"edition": "event", "event_name": "Reunion", "printer": {**st.get()["printer"], "kind": "sim"},
               "event_frame_pick": False})
    b.start()
    assert E.MAGAZINE not in [t["id"] for t in b.public_state()["templates"]]
    with pytest.raises(B.BoothError):
        b.set_template(E.MAGAZINE)                    # hidden while there is no cover
    b.end()
    b.covers.add("Luxe", cover_png())
    b.covers.add("Sikat", cover_png())
    b.pframes.add("Party", cover_png())               # an event frame of the same picture never shows on a cover layout
    st.update({"event_cover_off": ["Sikat"]})
    b.start()
    assert E.MAGAZINE in [t["id"] for t in b.public_state()["templates"]]
    b.set_template(E.MAGAZINE)
    s = b.public_state()
    assert s["magazine"] is True and s["pf"] == "m:Luxe" and s["pf_on"] is False   # one cover on: nothing to change
    assert abs(s["frame_aspect"] - 0.75) < 1e-3
    assert b.pf_items() == [("m:Luxe", "Luxe")]
    st.update({"event_cover_off": []})
    assert b.public_state()["pf_on"] is True        # two covers: the customer may change it (even with frame pick off)
    with pytest.raises(B.BoothError):
        b.set_photo_frame("o:Party")
    with pytest.raises(B.BoothError):
        b.set_photo_frame("none")
    b.capture()
    assert b.public_state()["state"] == "review"
    img = b.frame_image(0)
    px = img.convert("RGB").getpixel((img.width // 2, 5))
    assert px[0] > 120 and px[1] < 60                 # the cover's masthead is on the photo
    b.set_photo_frame("m:Sikat")
    assert b.public_state()["pf"] == "m:Sikat"
    b.print()
    assert b.public_state()["state"] == "done" and b.last_print_ok
    b.end()
    st.update({"event_cover_off": ["Luxe", "Sikat"]})
    b.start()
    assert E.MAGAZINE not in [t["id"] for t in b.public_state()["templates"]]   # every cover switched off


def test_other_layouts_keep_event_frames_not_covers(env):
    b, st, d = env
    st.update({"edition": "event", "event_frame": "o:Party"})
    b.covers.add("Luxe", cover_png())
    b.pframes.add("Party", cover_png())
    b.start()
    b.set_template("single")
    s = b.public_state()
    assert s["magazine"] is False and s["pf"] == "o:Party"
    assert all(i.startswith(("o:", "g:", "none")) for i, _ in b.pf_items())


def take_all(b, n):
    for _ in range(n):
        assert b.public_state()["state"] == "shoot"
        b.capture()


def test_three_frame_strip_one_snap_per_frame_then_print(env):
    b, st, d = env
    st.update({"edition": "event", "event_name": "Test Party", "printer": {**st.get()["printer"], "kind": "sim"}})
    b.start()
    b.set_template("strip3")
    s = b.public_state()
    assert (s["state"], s["frames_total"], s["frame_i"], s["frames_done"]) == ("shoot", 3, 0, 0)
    b.capture()
    s = b.public_state()
    assert (s["state"], s["frame_i"], s["frames_done"]) == ("shoot", 1, 1)       # next frame, same shoot screen
    b.capture()
    assert b.public_state()["frame_i"] == 2
    b.capture()
    s = b.public_state()
    assert s["state"] == "review" and s["frames_done"] == 3 and s["frame_ready"] == [True] * 3
    assert s["stickers_on"] is True and s["sticker_max"] == 0 and s["copy_gif"] is True
    assert b.frame_image(0) is not None and b.frame_image(3) is None
    b.print()
    assert b.public_state()["state"] == "done" and b.last_print_ok
    png = b.sim_receipt_png()
    assert png and png[:4] == b"\x89PNG"
    assert b.counters.snapshot()["prints"] == 1


def test_retake_one_frame_counts_and_returns_to_review(env):
    b, st, d = env
    st.update({"edition": "event", "retakes": 1})
    b.start()
    b.set_template("strip3")
    take_all(b, 3)
    for bad in (None, -1, 3, True, "1"):
        with pytest.raises(B.BoothError):
            b.retake(bad)
    b.retake(1)
    s = b.public_state()
    assert (s["state"], s["frame_i"], s["frames_done"], s["retakes_left"]) == ("shoot", 1, 2, 0)
    b.capture()
    assert b.public_state()["state"] == "review"
    with pytest.raises(B.BoothError):
        b.retake(0)                                   # no retakes left


def test_cannot_print_before_all_frames_and_end_wipes(env):
    b, st, d = env
    st.update({"edition": "event"})
    b.start()
    b.set_template("grid4")
    b.capture()
    with pytest.raises(B.BoothError):
        b.print()
    b.end()
    s = b.public_state()
    assert s["state"] == "idle" and s["frames_total"] == 0 and b.frame_image(0) is None


def test_printer_error_keeps_frames_for_a_retry(env):
    b, st, d = env
    st.update({"edition": "event"})
    b.start()
    b.set_template("single")
    b.capture()
    b.printer.send = lambda data: (_ for _ in ()).throw(B.printer_mod.PrinterError("paper out"))
    b.print()
    s = b.public_state()
    assert s["state"] == "review" and s["frames_done"] == 1 and "Printer problem" in s["error"]


def test_no_picture_is_written_to_disk(env):
    b, st, d = env
    st.update({"edition": "event"})
    b.start()
    b.set_template("strip2")
    take_all(b, 2)
    b.print()
    b.end()
    files = [p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    assert files == [], files


def test_run_windows_edition_argument(tmp_path):
    import run_windows as RW
    assert RW.apply_edition(tmp_path, ["x"]) is None and RW.apply_edition(tmp_path, ["x", "bogus"]) is None
    assert RW.apply_edition(tmp_path, ["x", "both"]) == "both"
    assert Settings(tmp_path).get()["edition"] == "both"


# ------------------------------------------------------------- GIF copy of a strip
def test_make_gif_is_animated_color_and_small():
    import copy_share as C
    from PIL import Image
    ph = [R.demo_photo(), R.demo_photo().rotate(8), R.demo_photo().rotate(-8)]
    g = C.make_gif(ph)
    assert g[:4] == b"GIF8" and len(g) <= C.MAX_BYTES
    im = Image.open(__import__("io").BytesIO(g))
    assert im.n_frames == 3 and im.info.get("loop") == 0 and im.info.get("duration") == C.GIF_MS
    assert max(im.size) <= C.GIF_SIDE
    assert len(set(im.convert("RGB").getdata())) > 20                # colour, not black and white
    with pytest.raises(ValueError):
        C.make_gif([])
    with pytest.raises(ValueError):
        C.make_gif([None])


def test_store_gif_counts_one_download_and_page_offers_it():
    import copy_share as C
    st = C.CopyStore(max_downloads=2)
    tok = st.add(b"\xff\xd8jpg", gif=b"GIF89a....")
    assert st.has_gif(tok) and st.get(tok, kind="jpg") == b"\xff\xd8jpg"
    assert st.get(tok, kind="jpg") == b"\xff\xd8jpg"                  # still image: free while a GIF exists
    assert st.get(tok, kind="gif") == b"GIF89a...."                    # download 1
    assert st.get(tok, kind="gif") == b"GIF89a...."                    # download 2 -> link is spent
    assert st.get(tok, kind="gif") is None
    t2 = st.add(b"\xff\xd8jpg")
    assert not st.has_gif(t2) and st.get(t2, kind="gif") is None
    for bad in (b"", b"x" * (C.MAX_BYTES + 1)):
        with pytest.raises(ValueError):
            st.add(bad)
    with pytest.raises(ValueError):
        st.add(b"jpg", gif=b"not a gif")


def test_copy_server_serves_the_gif_page():
    import copy_share as C
    import threading
    import urllib.request
    store = C.CopyStore()
    gif = C.make_gif([R.demo_photo(), R.demo_photo()])
    tok = store.add(C.soften(R.demo_photo()), gif=gif)
    plain = store.add(C.soften(R.demo_photo()))
    srv = C.create_copy_server(store, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        page = urllib.request.urlopen(f"{base}/c/{tok}").read().decode()
        assert f"/c/{tok}.gif" in page and "Save what is ticked" in page
        r = urllib.request.urlopen(f"{base}/c/{tok}.gif")
        assert r.headers["Content-Type"] == "image/gif" and r.read() == gif
        assert "Animated photos" not in urllib.request.urlopen(f"{base}/c/{plain}").read().decode()
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{base}/c/{plain}.gif")
    finally:
        srv.shutdown()
        srv.server_close()


def test_event_strip_digital_copy_is_a_gif(env):
    b, st, d = env
    st.update({"edition": "event", "copy_enabled": True, "printer": {**st.get()["printer"], "kind": "sim"}})
    b.start()
    b.set_template("strip3")
    take_all(b, 3)
    with pytest.raises(B.BoothError):
        b.make_copy()                                  # not printed yet
    b.print()
    assert b.public_state()["copy_enabled"] and b.public_state()["copy_gif"]
    tok = b.make_copy()
    assert b.copy.has_gif(tok) and b.make_copy() == tok
    from PIL import Image
    assert Image.open(__import__("io").BytesIO(b.copy.get(tok, kind="gif"))).n_frames == 3
    b.end()
    assert not b.copy.exists(tok)                      # the link dies with the turn


def test_event_pictures_are_wiped_after_printing_when_no_copy(env):
    b, st, d = env
    st.update({"edition": "event", "copy_enabled": False, "printer": {**st.get()["printer"], "kind": "sim"}})
    b.start()
    b.set_template("single")
    b.capture()
    b.print()
    b.tick()
    assert b.frame_image(0) is None
    with pytest.raises(B.BoothError):
        b.make_copy()
