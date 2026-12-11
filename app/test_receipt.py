"""Tests for app/receipt.py. Run: python3 -m pytest app -q"""
import datetime as dt
import random
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import humor as H  # noqa: E402
import receipt as R  # noqa: E402

WHEN = dt.datetime(2026, 12, 7, 11, 52)        # a Monday
WIDTHS = (576, 384)
WORST_FILL = {"araw": "Miyerkules", "oras": "tanghali", "percent": 100,
              "years": 40, "people": "siyam"}


@pytest.fixture(scope="module")
def pool():
    return R.load_pool()


@pytest.fixture(scope="module")
def photo():
    return R.demo_photo()


def margin_ink(img: Image.Image, pad: int) -> int:
    """Count black dots in the outer margins (text must never reach them)."""
    px, w, h = img.load(), img.width, img.height
    edge = pad - 4
    return sum(1 for y in range(h) for x in list(range(edge)) +
               list(range(w - edge, w)) if px[x, y] == 0)


def texts(lines):
    return {l.text for l in lines}


# ---- generator -----------------------------------------------------------
def test_receipt_has_3_to_5_distinct_items_and_correct_total(pool):
    seen = set()
    for seed in range(300):
        r = R.make_receipt(pool, random.Random(seed))
        seen.add(len(r.items))
        names = [i.name for i in r.items]
        assert 3 <= len(names) <= 5 and len(set(names)) == len(names)
        assert r.total_cents == sum(i.qty * i.cents for i in r.items)
        assert r.store in texts(pool.stores)
        assert "{" not in r.closing and "{" not in (r.hula or "")
        assert r.hula  # the built-in pool always has hula lines
        assert r.quote and "{" not in r.quote  # and quote lines
    assert seen == {3, 4, 5}


def test_same_seed_same_receipt_different_seed_varies(pool):
    a = R.make_receipt(pool, random.Random(3), when=WHEN, people=2)
    b = R.make_receipt(pool, random.Random(3), when=WHEN, people=2)
    assert a == b
    assert len({R.make_receipt(pool, random.Random(s)).hula
                for s in range(60)}) > 10


def test_total_with_real_prices():
    items = [H.Line(f"i{n}", 1250 * n) for n in range(1, 8)]
    pool = R.Pool([H.Line("S")], items, [H.Line("bye")], [])
    r = R.make_receipt(pool, random.Random(1), n_items=5)
    assert r.total_cents == sum(i.qty * i.cents for i in r.items) > 0
    assert r.hula is None                       # no hula lines: still works
    assert R.money(123456) == "\u20b11,234.56" and R.money(0) == "\u20b10.00"


def test_small_custom_pool_never_crashes():
    pool = R.Pool([H.Line("S")], [H.Line("only", 0)], [H.Line("bye")], [])
    r = R.make_receipt(pool, random.Random(1))
    assert len(r.items) == 1 and r.closing == "bye"


def test_theme_guarantees_themed_items_and_closing():
    pool = R.load_pool(theme="kasal")
    themed = texts(pool.theme_items)
    for seed in range(50):
        r = R.make_receipt(pool, random.Random(seed))
        assert sum(i.name in themed for i in r.items) >= 2
        assert r.closing in texts(pool.theme_closings)


def test_people_count_is_recorded_and_changes_picks(pool):
    solo = {R.make_receipt(pool, random.Random(s), people=1).hula
            for s in range(40)}
    group = {R.make_receipt(pool, random.Random(s), people=5).hula
             for s in range(40)}
    assert solo != group
    assert R.make_receipt(pool, random.Random(1), people=2).people == 2


# ---- barcode -------------------------------------------------------------
def test_code128_structure():
    bits = R.code128b_modules("00010712")
    assert bits.startswith("11010010000")        # Start B
    assert bits.endswith("1100011101011")        # Stop + final bar
    assert len(bits) == 11 * (1 + 8 + 1) + 13    # start + data + check + stop


def test_code128_checksum_known_value():
    # 'A' = value 33; check = (104 + 1*33) % 103 = 34
    expected, bar = "", True
    for sym in (104, 33, 34, 106):
        for w in R._C128[sym]:
            expected += ("1" if bar else "0") * int(w)
            bar = not bar
    assert R.code128b_modules("A") == expected


def test_code128_matches_reportlab_reference_for_all_symbols():
    """Independent check: reportlab's Code128 must give identical modules."""
    pytest.importorskip("reportlab")
    from reportlab.graphics.barcode.code128 import Code128
    widths = {"A": 1, "B": 2, "C": 3, "D": 4}
    # All 95 Code-B symbols, permuted so no digit run triggers Code C.
    data = "".join(chr(32 + (i * 7) % 95) for i in range(95))
    ref = Code128(data, barWidth=1, quiet=0, checksum=1)
    ref.validate(), ref.encode(), ref.decompose()
    assert 99 not in ref.encoded[1:-2]
    bits = "".join(("1" if c.isupper() else "0") * widths[c.upper()]
                   for c in ref.decomposed)
    assert R.code128b_modules(data) == bits


def test_code128_rejects_non_ascii():
    with pytest.raises(ValueError):
        R.code128b_modules("ñ")


def test_code128_table_is_sane():
    t = R._C128
    assert len(t) == 107 and len(set(t)) == 107
    for p in t[:-1]:
        assert sum(map(int, p)) == 11
        assert (int(p[0]) + int(p[2]) + int(p[4])) % 2 == 0  # bar parity


# ---- rendering -----------------------------------------------------------
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("layout", ("short", "full"))
def test_render_shape_and_mode(pool, photo, width, layout):
    r = R.make_receipt(pool, random.Random(1), when=WHEN)
    img = R.render(r, photo, layout, width)
    assert img.mode == "1" and img.width == width
    assert img.height < 4000  # fits inside the working canvas


def test_short_is_much_shorter_than_full(pool, photo):
    r = R.make_receipt(pool, random.Random(7), when=WHEN, people=3)
    short = R.render(r, photo, "short", 576).height
    full = R.render(r, photo, "full", 576).height
    assert short < 0.7 * full
    assert short <= 1150  # about 140 mm of paper at 203 dpi, with the hula


def test_hula_is_printed(pool, photo):
    r = R.make_receipt(pool, random.Random(7), when=WHEN)
    with_hula = R.render(r, photo, "short", 576)
    r.hula = None
    without = R.render(r, photo, "short", 576)
    assert with_hula.height > without.height + 30


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("layout", ("short", "full"))
def test_no_text_clipping_across_many_seeds(pool, photo, width, layout):
    pad = 24 if width >= 576 else 16
    for seed in range(40):
        r = R.make_receipt(pool, random.Random(seed), when=WHEN,
                           people=(None, 1, 2, 3, 6)[seed % 5])
        assert margin_ink(R.render(r, photo, layout, width), pad) == 0, seed


@pytest.mark.parametrize("width", WIDTHS)
def test_every_pool_line_fits(pool, photo, width):
    """Force every built-in line (worst-case placeholders) into a receipt."""
    pad = 24 if width >= 576 else 16
    base = R.make_receipt(pool, random.Random(0), when=WHEN)
    cases = [("store", l.text) for l in pool.stores]
    cases += [("closing", l.text.format_map(WORST_FILL)) for l in pool.closings]
    cases += [("hula", l.text.format_map(WORST_FILL)) for l in pool.hulas]
    cases += [("item", l.text) for l in pool.items]
    for theme in ("birthday", "kasal", "debut", "barkada", "graduation"):
        ti, tc = H.load_theme(theme)
        cases += [("closing", l.text) for l in tc]
        cases += [("item", l.text) for l in ti]
    assert len(cases) >= 300
    for kind, text in cases:
        r = R.Receipt(base.store, 1, WHEN, list(base.items), base.closing,
                      hula=base.hula)
        if kind == "store":
            r.store = text
        elif kind == "closing":
            r.closing = text
        elif kind == "hula":
            r.hula = text
        else:
            r.items[0] = R.Item(3, text, 123456)  # worst case: wide price too
        for layout in ("short", "full"):
            img = R.render(r, photo, layout, width)
            assert margin_ink(img, pad) == 0, (kind, text, layout, width)


def test_long_unbreakable_store_name_does_not_crash(pool, photo):
    r = R.make_receipt(pool, random.Random(2), when=WHEN)
    r.store = "X" * 60
    assert margin_ink(R.render(r, photo, "short", 576), 24) == 0


def test_wrap_keeps_hyphenated_words_whole_and_balances_lines():
    assert R.wrap_text("Selfie na hindi pang-ID", 17) == [
        "Selfie na hindi", "pang-ID"]
    text = "Isang taon pa, mas maganda pa rin."
    plain = R.wrap_text(text, 30)
    bal = R.wrap_text(text, 30, balance=True)
    assert plain[-1] == "rin." and len(bal) == len(plain) == 2
    assert min(len(b) for b in bal) > 10          # no orphan word


def test_photo_area_has_real_photo_content(photo):
    """The dithered photo must contain both black and white dots."""
    tile = R.prepare_photo(photo, 200, 150)
    hist = tile.convert("L").histogram()
    assert hist[0] > 500 and hist[255] > 500


def test_bad_layout_rejected(pool, photo):
    r = R.make_receipt(pool, random.Random(1))
    with pytest.raises(ValueError):
        R.render(r, photo, "huge", 576)


def test_cli_writes_png_and_leaves_no_photo_files(tmp_path):
    out = tmp_path / "r.png"
    assert R.main(["--seed", "5", "--people", "2", "--out", str(out)]) == 0
    assert Image.open(out).width == 576
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.png"]


def test_cli_uses_custom_file_and_history(tmp_path):
    store = H.CustomStore(tmp_path / "mine.json")
    store.add("stores", "Tindahan ni Test")
    store.set_settings(custom_boost=10)
    out, hist = tmp_path / "r.png", tmp_path / "hist.json"
    assert R.main(["--seed", "1", "--custom", str(tmp_path / "mine.json"),
                   "--history", str(hist), "--out", str(out)]) == 0
    assert hist.is_file()


def test_fixed_receipt_labels_are_english():
    """Only the humor pool is Taglish; the receipt's own labels, months and sticker captions are English."""
    import re
    import companions
    bad = re.compile(r"\b(resibo|petsa|suki|ngayon|bayad|halaga|diskuwento|utang|kasama|ene|abr|hun|hul|ago|okt|nob|dis)\b", re.I)
    fixed = [R.LABEL_NO, R.LABEL_DATE, R.LABEL_CUSTOMER, R.LABEL_SUKI, R.VALUE_SUKI, R.LABEL_HULA, R.LABEL_FEATURING, R.LABEL_QUOTE, R.DEFAULT_TOTAL,
             *R.MONTHS, *companions.BUILTIN]
    assert not [t for t in fixed if bad.search(t)]
    assert R.MONTHS[0] == "JAN" and R.MONTHS[-1] == "DEC"
    src = Path(R.__file__).read_text(encoding="utf-8")
    for old in ("HALAGA", "DISKUWENTO", "UTANG", "Kasama mo"):
        assert old not in src


def test_kiosk_screens_are_english():
    import re
    page = (Path(R.__file__).resolve().parent.parent / "ui" / "kiosk.html").read_text(encoding="utf-8")
    for old in ("Ilan kayo", "Sandali", "Salamat", "Kunin na", "Hilahin", "Ayos ba", "para makapag", "Photo lang", "Solo ka lang"):
        assert old not in page, old


def test_story_items_fit_in_three_lines_on_paper(pool):
    """Long joke items wrap with a hanging indent: first line leaves room for the price, never more than 3 lines."""
    cols = 34
    for line in pool.items:
        assert len(R.wrap_item(line.text, cols - 12, cols - 4)) <= 3, line.text


def test_receipt_prints_reminder_closing_and_quote_in_order(pool):
    r = R.make_receipt(pool, random.Random(11), people=1)
    txt = R.receipt_text(r)
    flat = " ".join(txt.split())
    assert r.quote and r.closing and r.hula
    assert flat.index(" ".join(r.hula.split()[:3])) < flat.index(" ".join(r.closing.split()[:3])) < flat.index(" ".join(r.quote.split()[:3]))


def test_quote_pool_fits_people_tags(pool):
    for seed in range(60):
        solo = R.make_receipt(pool, random.Random(seed), people=1)
        assert not any(w in solo.quote.lower().split() for w in ("kayo", "ninyo", "natin"))
        many = R.make_receipt(pool, random.Random(seed), people=4)
        assert not any(w in many.quote.lower().replace(",", " ").split() for w in ("ka", "mo", "ikaw"))


def test_wide_photo_is_not_cropped_edge_stickers_print():
    """A 16:9 webcam picture must print whole: marks at the far left/right edges survive."""
    from PIL import ImageDraw
    ph = Image.new("RGB", (1280, 720), (230, 230, 230))
    d = ImageDraw.Draw(ph)
    for x in (0, 1200):
        d.rectangle([x, 300, x + 80, 420], fill=(0, 0, 0))
    w = 240
    h = R.tile_height(ph, w)
    assert abs(h - w * 720 / 1280) <= 1
    tile = R.prepare_photo(ph, w, h).convert("L")
    assert tile.getpixel((4, h // 2)) == 0 and tile.getpixel((w - 5, h // 2)) == 0


def test_tile_height_limits():
    assert R.tile_height(Image.new("RGB", (100, 400)), 240) == round(240 * 1.34)
    assert R.tile_height(Image.new("RGB", (400, 100)), 240) == 120


def test_dark_photo_is_lifted_not_a_black_blob():
    from PIL import ImageEnhance
    dark = ImageEnhance.Brightness(R.demo_photo(640, 480)).enhance(0.25)
    t = R.prepare_photo(dark, 240, 180).convert("L")
    white = t.histogram()[255] / (240 * 180)
    assert 0.15 < white < 0.85


def test_free_receipt_has_no_zero_peso_lines_and_a_creative_total():
    import humor as H
    pool = H.load_pool()
    assert pool.totals
    for kind in ("solo", "duo", "couple", "many", "group", "double"):
        r = R.make_receipt(pool, number=1, kind=kind, people=H.KIND_PEOPLE[kind])
        assert not r.priced and r.total_label
        txt = R.receipt_text(r)
        assert "0.00" not in txt and R.PESO not in txt
        assert r.total_label in txt and R.LABEL_QUOTE in txt
        assert r.total_label in {l.text for l in pool.totals}
        tags = {l.text: l.tags for l in pool.totals}[r.total_label]
        assert not tags or tags & H.KIND_TAGS[kind]
        img = R.render(r, H and R.demo_photo())
        assert img.width > 0


def test_priced_receipt_still_shows_amounts():
    import humor as H
    r = R.Receipt("S", 1, WHEN, [R.Item(2, "Kape", 1500)], "bye", total_label="X")
    txt = R.receipt_text(r)
    assert "TOTAL: \u20b130.00" in txt and "\u20b115.00" in txt


def test_total_lines_are_valid_and_short():
    import humor as H
    for l in H.load_builtin()["totals"]:
        assert len(l.text) <= 26


def test_photo_tune_defaults_and_dithers():
    import time
    from PIL import ImageChops
    ph = R.demo_photo(400, 300)
    base = R.prepare_photo(ph, 360, 270)
    assert R.prepare_photo(ph, 360, 270, R.PhotoTune()).tobytes() == base.tobytes()
    seen = {}
    for m in R.DITHERS:
        t0 = time.time()
        img = R.prepare_photo(ph, 360, 270, R.PhotoTune(dither=m))
        assert img.mode == "1" and img.size == (360, 270)
        assert time.time() - t0 < 6, m
        seen[m] = img.tobytes()
    assert len(set(seen.values())) == 4            # each method really differs
    bright = R.prepare_photo(ph, 360, 270, R.PhotoTune(brightness=50, lift=False)).convert("L")
    dark = R.prepare_photo(ph, 360, 270, R.PhotoTune(brightness=-50, lift=False)).convert("L")
    mean = lambda i: sum(i.getdata()) / (i.width * i.height)
    assert mean(bright) > mean(dark)


def test_photo_tune_from_settings():
    t = R.PhotoTune.from_settings({"photo_dither": "atkinson", "photo_contrast": 20})
    assert t.dither == "atkinson" and t.contrast == 20 and t.local == 100
    assert R.Look.from_settings({"photo_sharpen": 10}).tune.sharpen == 10


def test_item_that_names_a_count_prints_once():
    """'2x Ka-chika (isa)' or '3x Bestfriend (set of 2)' must never print."""
    for text in ("Ka-chika (isa)", "Bestfriend (set of 2)", "Two people, one brain cell",
                 "Three people, one gulo", "Isang picture, sampung opinyon"):
        assert {R.item_qty(text, random.Random(s)) for s in range(60)} == {1}, text
    assert {R.item_qty("Saya (large, extra toppings)", random.Random(s)) for s in range(60)} == {1, 2, 3}
    for s in range(200):
        r = R.make_receipt(H.load_pool(), random.Random(s), people=1, kind="solo")
        for it in r.items:
            if R.COUNTED.search(it.name):
                assert it.qty == 1, it
