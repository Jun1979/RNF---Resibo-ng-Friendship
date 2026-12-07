"""QR encoder tests. The decoder is OpenCV's, an independent implementation."""
import random
import string
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qr  # noqa: E402

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def decode(img, pad=0):
    """Decode with OpenCV. Its detector is picky about module size, so try a
    few integer upscales before giving up (a decoder quirk, not an encoder one)."""
    arr = np.array(img.convert("L"))
    arr = np.pad(arr, pad, constant_values=255)
    for k in (1, 2, 3):
        big = np.kron(arr, np.ones((k, k), dtype=arr.dtype))
        text, pts, _ = cv2.QRCodeDetector().detectAndDecode(big)
        if text:
            return text
    return ""


def test_total_codewords_match_standard():
    expect = {1: 26, 2: 44, 3: 70, 4: 100, 5: 134, 6: 172, 7: 196, 8: 242,
              9: 292, 10: 346}
    for v, total in expect.items():
        assert qr._total_codewords(v) == total
        for ecc in "LM":
            e, b1, d1, b2, d2 = qr._TABLE[ecc][v]
            assert b1 * d1 + b2 * d2 + e * (b1 + b2) == total, (v, ecc)


@pytest.mark.parametrize("ecc", ["L", "M"])
def test_decodes_realistic_versions_at_full_capacity(ecc):
    """Versions 1-7 cover every payload we print (links, Wi-Fi join text)."""
    rng = random.Random(1)
    for v in range(1, 8):
        n = qr.capacity(v, ecc)
        text = "".join(rng.choice(string.ascii_letters + string.digits + " -:/.")
                       for _ in range(n))
        m = qr.make_qr(text, ecc, min_version=v)
        assert len(m) == 17 + 4 * v
        assert decode(qr.qr_image(text, scale=5, ecc=ecc)) == text, (v, ecc)


def test_decodes_many_random_strings():
    rng = random.Random(7)
    for i in range(60):
        n = rng.randint(1, 100)
        text = "".join(rng.choice(string.printable[:94]) for _ in range(n))
        assert decode(qr.qr_image(text, scale=6, ecc=rng.choice("LM"))) == text, i


def test_identical_to_reportlab_for_all_versions_and_masks():
    """Strict check for every version 1-10, ECC L/M and all 8 masks: the module
    matrix must equal reportlab's independent encoder (byte mode)."""
    pytest.importorskip("reportlab")
    from reportlab.graphics.barcode import qrencoder as E
    lvl = {"L": E.QRErrorCorrectLevel.L, "M": E.QRErrorCorrectLevel.M}
    rng = random.Random(3)
    checked = 0
    for ecc in "LM":
        for v in range(1, qr.MAX_VERSION + 1):
            for mask in range(8):
                for n in (qr.capacity(v, ecc), rng.randint(3, qr.capacity(v, ecc))):
                    # a lowercase letter keeps reportlab in byte mode
                    text = "a" + "".join(rng.choice(string.printable[:94])
                                         for _ in range(n - 1))
                    g = qr._Grid(v)
                    g.draw_function_patterns()
                    g.draw_data(qr._codewords(text.encode(), v, ecc))
                    g.apply_mask(mask)
                    g.draw_format(mask, ecc)
                    ref = E.QRCode(v, lvl[ecc])
                    ref.addData(text)
                    ref.makeImpl(False, mask)
                    assert g.m == [[bool(c) for c in r] for r in ref.modules], \
                        (ecc, v, mask, n)
                    checked += 1
    assert checked == 2 * 10 * 8 * 2


def test_real_payloads_and_utf8():
    for text in ("https://example.com/c/abc123_DEF-456",
                 "http://10.42.0.1:8080/c/xYz9Qp_wLk3vNa8T2mR5uA",
                 qr.wifi_payload("RNF-Booth", "pa55word-1234"),
                 qr.wifi_payload('Tindahan; "A"', "p:w,d\\1"),
                 "Salamat po! Pagkakaibigan ñandú 🎉"):
        assert decode(qr.qr_image(text, scale=6)) == text, text


def test_wifi_payload_escaping():
    assert qr.wifi_payload("a;b", "c:d") == "WIFI:T:WPA;S:a\\;b;P:c\\:d;;"
    assert qr.wifi_payload("open", "", "nopass") == "WIFI:T:nopass;S:open;;"


def test_small_scale_still_decodes_with_quiet_zone():
    text = "http://10.42.0.1:8080/c/abcdefghijklmnop"
    assert decode(qr.qr_image(text, scale=3), pad=0) == text


def test_max_px_limits_size_never_below_one():
    img = qr.qr_image("hello", scale=10, max_px=100)
    assert img.width <= 100
    big = qr.qr_image("x" * 100, scale=10, max_px=5)
    assert big.width == (len(qr.make_qr("x" * 100)) + 8) * 1


def test_errors():
    with pytest.raises(ValueError):
        qr.make_qr("")
    with pytest.raises(ValueError, match="too long"):
        qr.make_qr("x" * 500)
    with pytest.raises(ValueError):
        qr.make_qr("x", ecc="H")
    assert qr.make_qr("x" * qr.capacity(10, "M"))      # exact max fits
