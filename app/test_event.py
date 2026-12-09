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
    assert s["state"] == "template" and s["mode"] == "event" and len(s["templates"]) == len(E.TEMPLATES)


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
    assert s["stickers_on"] is False and s["copy_enabled"] is False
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
