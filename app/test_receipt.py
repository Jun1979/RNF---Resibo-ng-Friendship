"""Tests for app/receipt.py. Run: python3 -m pytest app/test_receipt.py -q"""
import datetime as dt
import random
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import receipt as R  # noqa: E402

WHEN = dt.datetime(2026, 12, 7, 11, 52)
WIDTHS = (576, 384)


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


# ---- pool ----------------------------------------------------------------
def test_pool_loads_from_content_humor(pool):
    assert len(pool.store_names) >= 8
    assert len(pool.items) >= 15
    assert len(pool.closings) >= 9


def test_leading_qty_is_stripped_from_theme_items():
    pool = R.load_pool(theme="birthday")
    names = [n for n, _ in pool.theme_items]
    assert "Edad (isang taon na naman)" in names
    assert all(not n[0].isdigit() for n in names)
    assert pool.theme_closings  # lines without '|' are closings


def test_unknown_theme_lists_available():
    with pytest.raises(ValueError, match="available"):
        R.load_pool(theme="nope")


def test_bad_price_reports_file_and_line(tmp_path):
    for f in ("store_names.txt", "closing.txt"):
        (tmp_path / f).write_text("x\n")
    (tmp_path / "items.txt").write_text("a|0\nb|0\nc|0\nd|0\ne|0\nf|abc\n")
    with pytest.raises(ValueError, match=r"items.txt:6"):
        R.load_pool(tmp_path)


def test_price_parsing():
    p = Path("x")
    assert R.parse_item(p, 1, "Ganda|0") == ("Ganda", 0)
    assert R.parse_item(p, 1, "Kape|12.50") == ("Kape", 1250)
    assert R.parse_item(p, 1, "2x Kape|1,200") == ("Kape", 120000)


# ---- generator -----------------------------------------------------------
def test_receipt_has_4_to_6_distinct_items_and_correct_total(pool):
    seen = set()
    for seed in range(500):
        r = R.make_receipt(pool, random.Random(seed))
        seen.add(len(r.items))
        names = [i.name for i in r.items]
        assert 4 <= len(names) <= 6 and len(set(names)) == len(names)
        assert r.total_cents == sum(i.qty * i.cents for i in r.items)
        assert r.store in pool.store_names and r.closing in pool.closings
    assert seen == {4, 5, 6}


def test_same_seed_same_receipt_different_seed_varies(pool):
    a = R.make_receipt(pool, random.Random(3), when=WHEN)
    b = R.make_receipt(pool, random.Random(3), when=WHEN)
    assert a == b
    assert len({R.make_receipt(pool, random.Random(s)).closing
                for s in range(50)}) > 3


def test_total_with_real_prices():
    pool = R.Pool(["S"], [(f"i{n}", 1250 * n) for n in range(1, 8)], ["bye"])
    r = R.make_receipt(pool, random.Random(1), n_items=5)
    assert r.total_cents == sum(i.qty * i.cents for i in r.items) > 0
    assert R.money(123456) == "P1,234.56" and R.money(0) == "P0.00"


def test_theme_guarantees_themed_items_and_closing():
    pool = R.load_pool(theme="kasal")
    for seed in range(50):
        r = R.make_receipt(pool, random.Random(seed))
        themed = {n for n, _ in pool.theme_items}
        assert sum(i.name in themed for i in r.items) >= 2
        assert r.closing in pool.theme_closings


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
        R.code128b_modules("\u00f1")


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
    r = R.make_receipt(pool, random.Random(7), when=WHEN)
    short = R.render(r, photo, "short", 576).height
    full = R.render(r, photo, "full", 576).height
    assert short < 0.65 * full
    assert short <= 950  # about 118 mm of paper at 203 dpi


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("layout", ("short", "full"))
def test_no_text_clipping_across_many_seeds(pool, photo, width, layout):
    pad = 24 if width >= 576 else 16
    for seed in range(40):
        r = R.make_receipt(pool, random.Random(seed), when=WHEN)
        assert margin_ink(R.render(r, photo, layout, width), pad) == 0, seed


@pytest.mark.parametrize("width", WIDTHS)
def test_every_pool_line_fits(pool, photo, width):
    """Force each store name, item and closing line (and theme lines)."""
    pad = 24 if width >= 576 else 16
    base = R.make_receipt(pool, random.Random(0), when=WHEN)
    names = [("store", s) for s in pool.store_names]
    names += [("closing", c) for c in pool.closings]
    names += [("item", n) for n, _ in pool.items]
    for theme in ("birthday", "kasal", "debut", "barkada", "graduation"):
        tp = R.load_pool(theme=theme)
        names += [("closing", c) for c in tp.theme_closings]
        names += [("item", n) for n, _ in tp.theme_items]
    assert len(names) >= 57  # 8 stores + 9 closings + 15 items + 25 theme lines
    for kind, text in names:
        r = R.Receipt(base.store, 1, WHEN, list(base.items), base.closing)
        if kind == "store":
            r.store = text
        elif kind == "closing":
            r.closing = text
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
    assert "pang-isang" in R.wrap_text("Good vibes (pang-isang araw)", 20)[0] \
        or "pang-isang" in R.wrap_text("Good vibes (pang-isang araw)", 20)[1]
    text = "Isang taon pa, mas maganda pa rin."
    plain = R.wrap_text(text, 30)
    bal = R.wrap_text(text, 30, balance=True)
    assert plain[-1] == "rin." and len(bal) == len(plain) == 2
    assert min(len(b) for b in bal) > 10          # no orphan word


def test_photo_area_has_real_photo_content(pool, photo):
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
    assert R.main(["--seed", "5", "--layout", "short", "--out", str(out)]) == 0
    assert Image.open(out).width == 576
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.png"]
