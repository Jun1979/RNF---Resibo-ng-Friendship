import datetime as dt
import os
import sys

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import receipt  # noqa: E402
from receipt import Brand, Item, Receipt  # noqa: E402


def rcpt():
    return Receipt(store="Tindahan ni Mang", number=12, when=dt.datetime(2026, 3, 5, 14, 30),
                   items=[Item(1, "Kape", 1000), Item(2, "Tinapay", 500)],
                   closing="Salamat po, balik kayo!", hula="Next week, may libre ka.")


def logo_img():
    im = Image.new("RGB", (900, 300), "white")
    d = ImageDraw.Draw(im)
    d.ellipse([20, 20, 280, 280], fill=(200, 30, 30))
    d.rectangle([320, 80, 860, 220], fill=(20, 20, 140))
    return im


def decode_qr(img1bit):
    g = np.asarray(img1bit.convert("L"))
    det = cv2.QRCodeDetector()
    for up in (1, 2, 3):
        a = cv2.resize(g, None, fx=up, fy=up, interpolation=cv2.INTER_NEAREST)
        a = cv2.copyMakeBorder(a, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
        txt, _, _ = det.detectAndDecode(a)
        if txt:
            return txt
    return ""


@pytest.mark.parametrize("width", [384, 576])
@pytest.mark.parametrize("layout", ["short", "full"])
def test_brand_taller_and_same_width(width, layout):
    ph = receipt.demo_photo()
    base = receipt.render(rcpt(), ph, layout, width)
    b = receipt.render(rcpt(), ph, layout, width,
                       Brand(logo_img(), "Follow us sa FB", "https://example.com/p"))
    assert b.width == width and b.height > base.height + 100
    # no brand object == old output, byte for byte
    same = receipt.render(rcpt(), ph, layout, width, Brand())
    assert same.tobytes() == base.tobytes()


@pytest.mark.parametrize("width", [384, 576])
def test_promo_qr_decodes_from_printed_image(width):
    url = "https://example.com/promo?code=KAPE10"
    img = receipt.render(rcpt(), receipt.demo_photo(), "short", width,
                         Brand(None, "Scan para sa promo", url))
    assert decode_qr(img) == url


def test_long_url_still_decodes_and_fits():
    url = "https://example.com/" + "a" * 90 + "?x=1"
    assert len(url) <= 120
    img = receipt.render(rcpt(), receipt.demo_photo(), "short", 384, Brand(None, "", url))
    assert img.width == 384
    assert decode_qr(img) == url


def test_logo_is_dithered_and_centered():
    img = receipt.render(rcpt(), receipt.demo_photo(), "short", 576, Brand(logo_img()))
    a = np.asarray(img.convert("L"))
    top = a[:150]
    assert (top < 128).any()                        # logo dots exist
    cols = np.where((top < 128).any(axis=0))[0]
    assert cols.min() > 20 and cols.max() < 576 - 20
    # centered within a few dots (logo block is the widest thing up there)
    assert abs((cols.min() + cols.max()) / 2 - 288) < 40


def test_tiny_and_tall_logos_do_not_break():
    for size in [(1, 1), (20, 600), (2000, 10)]:
        im = Image.new("L", size, 0)
        out = receipt.render(rcpt(), receipt.demo_photo(), "short", 384, Brand(im))
        assert out.width == 384 and out.height < 1500


def test_promo_text_only_and_edges_clear():
    img = receipt.render(rcpt(), receipt.demo_photo(), "short", 384,
                         Brand(None, "Mahaba mahaba mahaba na promo text dito po", ""))
    a = np.asarray(img.convert("L"))
    assert (a[:, :8] > 128).all() and (a[:, -8:] > 128).all()   # nothing touches paper edge
