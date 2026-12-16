"""Calendar booth types: one month (printed + colour backup) and whole year (colour only). The 12-months type is retired."""
import datetime as dt
import io
import os
import random
import sys
import threading
import urllib.request

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import calendar_art as CA  # noqa: E402
import copy_share  # noqa: E402
import event as E  # noqa: E402
import humor as H  # noqa: E402
import printer as P  # noqa: E402
import receipt as R  # noqa: E402
from settings import Settings  # noqa: E402

TODAY = dt.date.today()


@pytest.fixture()
def env(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), sync_print=True, rng=random.Random(1))
    yield b, st, tmp_path
    b.close()


def cal_on(st, **more):
    st.update({"edition": "both", "cal_month_on": True, "cal_twelve_on": True, "cal_year_on": True,
               "copy_enabled": True, **more})


def pick(b, mode, month=None, year=None):
    b.start()
    b.set_mode(mode)
    assert b.public_state()["state"] == "calpick"
    b.set_calendar(month, year)


def take_all(b, n):
    for _ in range(n):
        assert b.public_state()["state"] == "shoot"
        b.capture()
    assert b.public_state()["state"] == "review"


# ------------------------------------------------------------------ the drawing module
def test_weeks_start_on_sunday_and_cover_leap_years():
    w = CA.weeks(2026, 12)                         # 1 December 2026 is a Tuesday
    assert w[0] == [0, 0, 1, 2, 3, 4, 5] and w[-1][:5] == [27, 28, 29, 30, 31]
    assert max(max(r) for r in CA.weeks(2028, 2)) == 29 and max(max(r) for r in CA.weeks(2027, 2)) == 28
    assert all(len(r) == 7 for m in range(1, 13) for r in CA.weeks(2027, m))


def test_check_period_rejects_nonsense():
    assert CA.check_period(2027, 5) == (2027, 5)
    for bad in ((True, 1), (2027, True), ("2027", 1), (2027, 0), (2027, 13), (1999, 1), (2101, 1), (2027.0, 1), (None, 1)):
        with pytest.raises(ValueError):
            CA.check_period(*bad)


def test_colour_pages_have_the_right_shapes_and_stay_under_the_copy_limit():
    ph = R.demo_photo().convert("RGB")
    assert CA.render_month_page(ph, 2027, 3).size == CA.PAGE_SIZE
    year = CA.render_year_page(ph, 2027, name="Infinity PC")
    assert year.size == CA.YEAR_SIZE and abs(year.width / year.height - 11 / 17) < 0.002        # tabloid / ledger shape
    sheet = CA.render_sheet([ph] * 12, 2027)
    assert sheet.width > sheet.height > 1500
    for img in (CA.render_month_page(ph, 2027, 12), year, sheet):
        data = CA.jpeg_bytes(img, copy_share.CAL_MAX_BYTES)
        assert data.startswith(b"\xff\xd8") and len(data) <= copy_share.CAL_MAX_BYTES
    assert CA.render_month_page(None, 2027, 1).size == CA.PAGE_SIZE      # no photo yet: a grey placeholder, no crash
    assert CA.preview_jpeg(year).startswith(b"\xff\xd8")


def test_thermal_month_renders_for_every_month_and_both_paper_widths():
    ph = R.demo_photo()
    for width in (384, 576):
        for m in range(1, 13):
            tpl = E.calendar_template("month", 2027, m)
            img = E.render_strip(tpl, [ph], dt.datetime(2026, 12, 16, 13, 0), name="Infinity PC", width=width,
                                 look=R.Look(margin=24 if width == 576 else 16))
            assert img.mode == "1" and img.width == width and 400 < img.height < 1600, (m, width, img.size)
    empty = E.render_strip(E.calendar_template("month", 2027, 2), [], dt.datetime(2026, 1, 1), width=576)
    assert empty.width == 576                                  # hatched empty frame still renders


def test_calendar_templates_are_not_in_the_layout_list():
    assert not any(t["style"] == "calendar" for t in E.TEMPLATES)
    assert [E.calendar_template(k, 2027)["frames"] for k in ("month", "twelve", "year")] == [1, 12, 1]
    with pytest.raises(KeyError):
        E.calendar_template("decade", 2027)
    with pytest.raises(ValueError):
        E.calendar_template("month", 2027, 13)


# ------------------------------------------------------------------ settings
def test_settings_validate_calendar_keys(tmp_path):
    st = Settings(tmp_path)
    g = st.get()
    assert not (g["cal_month_on"] or g["cal_twelve_on"] or g["cal_year_on"])           # off until the owner turns them on
    assert g["cal_month_price"] == g["cal_twelve_price"] == g["cal_year_price"] == -1
    st.update({"cal_month_on": True, "cal_twelve_price": 100})
    assert st.get()["cal_month_on"] is True and st.get()["cal_twelve_price"] == 100
    for bad in ({"cal_month_on": "yes"}, {"cal_year_on": 1}, {"cal_twelve_price": -2}, {"cal_month_price": 1001},
                {"cal_year_price": "five"}, {"cal_year_price": True}):
        with pytest.raises(ValueError):
            st.update(bad)


# ------------------------------------------------------------------ first screen and prices
def test_tiles_show_only_what_the_owner_turned_on(env):
    b, st, d = env
    assert not any(m.startswith("cal_") for m in b.modes())
    st.update({"edition": "both", "cal_month_on": True, "cal_twelve_on": True})
    assert b.modes() == ["friendship", "event", "calendar"]      # ONE Calendar tile, whatever number of types is on
    st.update({"cal_year_on": True})
    assert b.cal_kinds(st.get()) == ["cal_month"]               # the year type is only given as a digital copy: needs that switch
    st.update({"copy_enabled": True})
    assert b.cal_kinds(st.get()) == ["cal_month", "cal_year"] and b.modes().count("calendar") == 1
    st.update({"cal_month_on": False, "cal_twelve_on": False, "cal_year_on": False})
    assert "calendar" not in b.modes()


def test_calendar_tile_then_pick_one_of_two_types(env):
    b, st, d = env
    cal_on(st, require_coin=True, price_pesos=10, cal_year_price=100)
    s = b.public_state()
    assert s["prices"]["calendar"] == 10 and s["modes"][-1] == "calendar"       # the tile starts at the cheapest type
    b.coin.give_back(10)
    b.start("calendar")
    b.set_mode("calendar")
    s = b.public_state()
    assert s["state"] == "calkind"
    assert [(k["kind"], k["price"]) for k in s["cal_kinds"]] == [("month", 10), ("year", 100)]
    with pytest.raises(B.BoothError):
        b.set_calendar_kind("cal_nonsense")
    with pytest.raises(B.BoothError, match="Insert P90 more"):
        b.set_calendar_kind("cal_year")                         # more money needed: the customer stays on the pick
    assert b.public_state()["state"] == "calkind"
    b.coin.give_back(90)
    b.set_calendar_kind("cal_year")
    assert b.public_state()["state"] == "calpick" and b.paid == 100 and b.public_state()["cal"]["kind"] == "year"
    b.end()
    with pytest.raises(B.BoothError):
        b.set_calendar_kind("cal_month")                        # only from the pick screen


def test_each_calendar_type_has_its_own_price_and_qr_flow(env):
    b, st, d = env
    cal_on(st, require_coin=True, price_pesos=10, cal_year_price=100, qr_enabled=True)
    s = b.public_state()
    assert s["prices"]["calendar"] == 10                        # the tile: cheapest type that is on
    assert b.price_for("cal_month", st.get()) == 10 and b.price_for("cal_year", st.get()) == 100
    with pytest.raises(B.BoothError, match="Insert P100"):
        b.start("cal_year")
    b.coin.give_back(100)
    b.start("cal_year")
    assert b.paid == 100
    b.set_mode("cal_year")
    assert b.public_state()["state"] == "calpick"
    b.end()                                                     # never shot: the money goes back as credit
    assert b.coin.state()["credit"] == 100
    assert b.public_state()["mode_qr"]["calendar"] is False    # credit is enough now, so no QR is offered


def test_picking_a_cheaper_type_after_paying_gives_the_difference_back(env):
    b, st, d = env
    cal_on(st, require_coin=True, price_pesos=10, cal_year_price=100)
    b.coin.give_back(100)
    b.start("cal_year")
    b.set_mode("cal_month")
    assert b.paid == 10 and b.coin.state()["credit"] == 90


def test_privacy_notice_for_each_calendar_type_is_short_and_specific(env):
    b, st, d = env
    cal_on(st, privacy_notice=True)
    by = b.public_state()["privacy_by_mode"]
    assert "Nothing is printed" in " ".join(b.privacy_for("cal_year"))
    assert "calendar page" in " ".join(b.privacy_for("cal_month"))
    assert "whole year" in " ".join(by["calendar"]) and "strip" not in " ".join(by["calendar"]).lower()
    assert "photo strip" in " ".join(by["event"]).lower()                  # the strip's own notice is unchanged


# ------------------------------------------------------------------ the three turns
def test_one_month_turn_prints_one_page_and_makes_a_colour_backup(env):
    b, st, d = env
    cal_on(st, event_name="Infinity PC")
    pick(b, "cal_month")                                       # month and year of today by default
    s = b.public_state()
    assert s["state"] == "shoot" and s["frames_total"] == 1 and s["cal"]["month"] == TODAY.month
    assert s["cal"]["year"] == TODAY.year and s["cal"]["print"] is True and s["mode"] == "event"
    take_all(b, 1)
    b.print()
    assert b.public_state()["state"] == "done" and b.last_print_ok
    img, cut = P.decode(b.printer.jobs[-1])
    assert img.width == 576 and 400 < img.height < 1600
    assert len(b.printer.jobs) == 1 and b.counters.snapshot()["prints"] == 1
    tok = b.make_copy()
    kinds = b.copy.kinds(tok)
    assert kinds == ["jpg", "cal"] or kinds == ["cal", "jpg"] or set(kinds) == {"jpg", "cal"}
    cal = Image.open(io.BytesIO(b.copy.get(tok, kind="cal")))
    assert cal.size == CA.PAGE_SIZE and cal.format == "JPEG"
    b.end()
    assert b.public_state()["state"] == "idle" and b.cal is None and b.cal_jpg is None and b.frames == []


def test_choosing_another_month_and_year(env):
    b, st, d = env
    cal_on(st)
    year = TODAY.year + 1
    pick(b, "cal_month", 2, year)
    tpl = b.template
    assert (tpl["cal_month"], tpl["cal_year"]) == (2, year)
    assert b.public_state()["cal"]["month_name"] == "February"


def test_period_checks(env):
    b, st, d = env
    cal_on(st)
    for fn in (lambda: b.set_calendar(1, TODAY.year), b.cal_preview_jpeg):
        try:
            fn()
        except B.BoothError:
            pass                                               # not on the picker yet: refused, or nothing to show
    b.start()
    b.set_mode("cal_month")
    for m, y in ((0, TODAY.year), (13, TODAY.year), (True, TODAY.year), ("3", TODAY.year), (3, TODAY.year + 4),
                 (3, TODAY.year - 2), (3, True), (3, 1.5)):
        with pytest.raises(B.BoothError):
            b.set_calendar(m, y)
        assert b.public_state()["state"] == "calpick"          # a bad pick never moves the turn on
    b.set_calendar(3, TODAY.year + 3)                          # the last year offered
    assert b.public_state()["state"] == "shoot"
    with pytest.raises(B.BoothError):
        b.set_calendar(4, TODAY.year)                          # not twice


def test_twelve_months_type_is_retired(env):
    b, st, d = env
    cal_on(st)                                                  # the old setting may still be on: it is ignored
    assert b.cal_kinds(st.get()) == ["cal_month", "cal_year"]
    b.start()
    b.set_mode("calendar")
    assert [k["kind"] for k in b.public_state()["cal_kinds"]] == ["month", "year"]
    with pytest.raises(B.BoothError):
        b.set_calendar_kind("cal_twelve")


def test_calendar_gets_a_random_design_and_it_can_be_changed_after_the_snap(env):
    b, st, d = env
    cal_on(st)
    seen = set()
    for _ in range(12):
        pick(b, "cal_month")
        seen.add(b.public_state()["cal"]["design"])
        b.end()
    assert len(seen) >= 3 and seen <= set(CA.DESIGN_IDS)       # random, not always the same one
    pick(b, "cal_month")
    s = b.public_state()
    assert s["cal"]["designs"] == []                            # the picker only shows on the check screen
    with pytest.raises(B.BoothError):
        b.set_calendar_design("night")                          # not before the photo is taken
    take_all(b, 1)
    s = b.public_state()
    assert [x["id"] for x in s["cal"]["designs"]] == list(CA.DESIGN_IDS)
    b.set_calendar_design("night")
    assert b.public_state()["cal"]["design"] == "night"
    with pytest.raises(B.BoothError):
        b.set_calendar_design("nonsense")
    prev = Image.open(io.BytesIO(b.cal_review_jpeg()))
    assert prev.format == "JPEG" and prev.height > prev.width
    b.print()
    tok = b.make_copy()
    night = Image.open(io.BytesIO(b.copy.get(tok, kind="cal"))).convert("RGB")
    assert sum(night.getpixel((5, 5))) < 300                    # the Night design's dark page reached the phone copy
    b.end()


def test_every_design_draws_month_and_year_pages():
    ph = Image.new("RGB", (400, 300), (120, 170, 220))
    for did in CA.DESIGN_IDS:
        assert CA.render_month_page(ph, 2027, 2, size=(300, 400), design=did).size == (300, 400)
        assert CA.render_year_page(ph, 2027, size=(300, 464), design=did).size == (300, 464)
    assert CA.render_month_page(ph, 2027, 2, size=(300, 400), design="bogus").size == (300, 400)   # unknown id: Classic


def test_whole_year_turn_prints_nothing_and_gives_one_big_colour_picture(env):
    b, st, d = env
    cal_on(st, event_name="Barkada")
    pick(b, "cal_year", None, TODAY.year + 1)
    s = b.public_state()
    assert s["frames_total"] == 1 and s["cal"]["print"] is False
    take_all(b, 1)
    assert b.cal_preview_jpeg() is None                        # nothing to show before it is made
    b.print()                                                  # "Make my calendar": no printer is touched
    s = b.public_state()
    assert s["state"] == "done" and s["cal"]["ready"] is True and b.last_print_ok
    assert b.printer.jobs == [] and b.sim_receipt_png() is None
    prev = Image.open(io.BytesIO(b.cal_preview_jpeg()))
    assert prev.format == "JPEG" and max(prev.size) <= 1100 and prev.height > prev.width
    tok = b.make_copy()
    assert b.copy.kinds(tok) == ["cal"]
    full = Image.open(io.BytesIO(b.copy.get(tok, kind="cal")))
    assert full.size[1] > full.size[0] and abs(full.size[0] / full.size[1] - 11 / 17) < 0.003
    assert b.copy_url() and "/c/" in b.copy_url()
    b.end()
    assert b.cal_jpg is None and b.cal_preview is None and b.cal_preview_jpeg() is None


def test_year_turn_without_a_phone_copy_is_not_offered_and_failures_refund(env, monkeypatch):
    b, st, d = env
    cal_on(st, require_coin=True, price_pesos=10)
    b.coin.give_back(10)
    pick(b, "cal_year") if False else None
    b.start("cal_year")
    b.set_mode("cal_year")
    b.set_calendar()
    take_all(b, 1)
    monkeypatch.setattr(CA, "render_year_page", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    b.print()
    s = b.public_state()
    assert s["state"] == "review" and "Something went wrong" in s["error"]       # photo is kept for another try
    assert b.paid == 10 or b.coin.state()["credit"] == 10                          # the customer was not charged for nothing
    monkeypatch.undo()
    b.print()
    assert b.public_state()["state"] == "done"


def test_calendar_turn_wipes_with_the_idle_timer(env):
    b, st, d = env
    cal_on(st, idle_seconds=30)
    clk = [1000.0]
    b.clock = lambda: clk[0]
    b._touch()
    b.start()
    b.set_mode("cal_year")
    assert b.public_state()["state"] == "calpick"
    clk[0] += 31
    b.tick()
    assert b.public_state()["state"] == "idle" and b.cal is None


def test_calendar_pick_does_not_change_friendship_or_strip_turns(env):
    b, st, d = env
    cal_on(st)
    b.start()
    b.set_mode("event")
    s = b.public_state()
    assert s["state"] == "template" and "cal" not in s
    assert not any(t["id"].startswith("cal_") for t in s["templates"])
    b.end()
    b.start()
    b.set_mode("friendship")
    assert b.public_state()["state"] == "people" and "cal" not in b.public_state()


# ------------------------------------------------------------------ the phone page
def test_calendar_copy_kind_on_the_share_page_and_download():
    store = copy_share.CopyStore(max_downloads=5)
    ph = R.demo_photo().convert("RGB")
    jpg = CA.jpeg_bytes(CA.render_year_page(ph, 2027), copy_share.CAL_MAX_BYTES)
    tok = store.add(cal=jpg)
    assert store.kinds(tok) == ["cal"]
    with pytest.raises(ValueError):
        store.add(cal=b"not a jpeg")
    with pytest.raises(ValueError):
        store.add(cal=b"\xff\xd8" + b"0" * copy_share.CAL_MAX_BYTES)
    srv = copy_share.create_copy_server(store, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        page = urllib.request.urlopen(f"{base}/c/{tok}").read().decode()
        assert "Calendar, in color" in page and f"/c/{tok}-calendar.jpg" in page
        r = urllib.request.urlopen(f"{base}/c/{tok}-calendar.jpg?p=1")
        assert r.headers["Content-Type"] == "image/jpeg" and r.read().startswith(b"\xff\xd8")
        r = urllib.request.urlopen(f"{base}/c/{tok}/get?k=cal")
        assert "calendar.jpg" in r.headers["Content-Disposition"]
        r = urllib.request.urlopen(f"{base}/c/{tok}-calendar.jpg?f=mono&p=1")                # a filter still works on it
        assert r.read().startswith(b"\xff\xd8")
        assert urllib.request.urlopen(f"{base}/c/{tok}/th").read().startswith(b"\xff\xd8")   # filter chip picture
    finally:
        srv.shutdown()
