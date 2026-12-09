import os
import socket
import sys
import threading

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import printer  # noqa: E402


def sample(width, h=700):
    rng = np.random.default_rng(3)
    a = (rng.random((h, width)) > 0.5).astype(np.uint8) * 255
    a[:5] = 0                       # solid black top rows
    a[:, 0] = 0                     # left edge
    a[:, -1] = 0                    # right edge
    return Image.fromarray(a, "L").convert("1")


@pytest.mark.parametrize("width", [384, 576])
def test_roundtrip_exact(width):
    img = sample(width)            # 700 rows -> three bands (255+255+190)
    s = printer.encode(img, width)
    out, cut = printer.decode(s)
    assert cut
    assert out.size == img.size
    assert np.array_equal(np.asarray(out), np.asarray(img))


def test_black_is_bit_one():
    img = Image.new("1", (384, 2), 1)
    img.putpixel((0, 0), 0)         # one black dot, top-left
    s = printer.encode(img, 384, cut=False)
    start = len(printer.INIT) + 8
    assert s[start] == 0x80 and s[start + 1] == 0 and s[start + 48] == 0


def test_no_cut_and_feed():
    s = printer.encode(sample(384, 10), 384, cut=False)
    assert b"\x1dV" not in s and s.endswith(b"\n" * printer.FEED_BEFORE_CUT)


def test_width_errors():
    with pytest.raises(printer.PrinterError):
        printer.encode(sample(384), 576)
    with pytest.raises(printer.PrinterError):
        printer.image_to_raster(Image.new("1", (100, 5)), 100)


def test_sim_printer_keeps_last_five():
    p = printer.make_printer({"kind": "sim"})
    for i in range(7):
        printer.print_image(p, sample(384, 8 + i), 384)
    assert len(p.jobs) == 5 and p.last_image().height == 14


def test_device_printer_writes_file(tmp_path):
    f = tmp_path / "lp0"
    f.write_bytes(b"")
    p = printer.make_printer({"kind": "device", "device": str(f)})
    img = sample(384, 30)
    printer.print_image(p, img, 384)
    out, _ = printer.decode(f.read_bytes())
    assert np.array_equal(np.asarray(out), np.asarray(img))
    with pytest.raises(printer.PrinterError, match="cannot open"):
        printer.DevicePrinter(str(tmp_path / "missing")).send(b"x")


def test_tcp_printer_receives_bytes():
    got = bytearray()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        c, _ = srv.accept()
        while True:
            d = c.recv(65536)
            if not d:
                break
            got.extend(d)
        c.close()
    t = threading.Thread(target=serve)
    t.start()
    img = sample(576, 300)
    printer.print_image(printer.make_printer({"kind": "tcp", "host": "127.0.0.1", "port": port}),
                        img, 576)
    t.join(5)
    srv.close()
    out, _ = printer.decode(bytes(got))
    assert np.array_equal(np.asarray(out), np.asarray(img))


def test_tcp_unreachable():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(printer.PrinterError, match="cannot reach"):
        printer.TcpPrinter("127.0.0.1", port, timeout=1).send(b"x")


def test_test_page_and_real_receipt_fit():
    for w in (384, 576):
        t = printer.test_page(w)
        assert t.size[0] == w
        out, _ = printer.decode(printer.encode(t, w))
        assert out.size == t.size
    sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
    import receipt
    img = receipt.render(receipt.Receipt(
        store="TEST", number=1, when=__import__("datetime").datetime(2026, 1, 1, 12, 0),
        items=[receipt.Item(1, "Tubig", 1000)], closing="Salamat"), receipt.demo_photo(), "short", 576)
    assert img.size[0] == 576
    out, _ = printer.decode(printer.encode(img, 576))
    assert out.size == img.convert("1").size


# ---- photo printer (colour, photo paper) ----
def test_compose_photo_page_single_and_twin_strip():
    from PIL import Image
    rec = Image.new("RGB", (576, 900), (10, 10, 10))
    page = printer.compose_photo_page(rec, "4x6", twin=True)
    assert page.size == (1200, 1800)
    strip = Image.new("RGB", (576, 1500), (0, 0, 0))
    two = printer.compose_photo_page(strip, "4x6", twin=True)
    one = printer.compose_photo_page(strip, "4x6", twin=False)
    assert two.getpixel((300, 900)) == (0, 0, 0) and two.getpixel((900, 900)) == (0, 0, 0)   # two copies
    assert one.getpixel((100, 900)) == (255, 255, 255)                                       # single copy stays centred
    assert printer.compose_photo_page(strip, "6x8").size == (1800, 2400)


def test_photo_printer_sends_png_through_os_and_removes_it(monkeypatch):
    from PIL import Image
    seen = {}

    def fake_run(self, cmd):
        path = cmd[-1] if cmd[0] == "lp" else cmd[cmd.index("-Image") + 1]
        seen["cmd"], seen["size"] = cmd, Image.open(path).size
        seen["path"] = path
    monkeypatch.setattr(printer.PhotoPrinter, "_run", fake_run)
    monkeypatch.setattr(printer.sys, "platform", "linux")
    p = printer.make_printer({"kind": "photo", "device": "SELPHY", "paper": "4x6"})
    printer.print_image(p, Image.new("1", (576, 400), 1), 576)
    assert seen["cmd"][:3] == ["lp", "-d", "SELPHY"] and seen["size"] == (1200, 1800)
    import os
    assert not os.path.exists(seen["path"])
    with pytest.raises(printer.PrinterError):
        p.send(b"x")


def test_photo_printer_failure_is_a_printer_error(monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", "no such printer"
    monkeypatch.setattr(printer.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(printer.PrinterError, match="no such printer"):
        printer.PhotoPrinter("X")._run(["lp"])


def test_settings_accept_photo_printer_and_reject_bad_paper():
    import settings as S
    out = S.validate_patch({"printer": {"kind": "photo", "device": "Canon SELPHY CP1500", "paper": "5x7", "twin": False}})
    assert out["printer"]["kind"] == "photo" and out["printer"]["paper"] == "5x7" and out["printer"]["twin"] is False
    for bad in ({"kind": "photo", "device": ""}, {"kind": "photo", "device": "X", "paper": "a4"}):
        with pytest.raises(ValueError):
            S.validate_patch({"printer": bad})


def test_booth_prints_colour_page_on_photo_printer(tmp_path):
    import random
    import booth as B
    import humor as H
    from settings import Settings

    class Fake:
        kind, wants_image = "photo", True

        def __init__(self):
            self.pages = []

        def send_image(self, img):
            self.pages.append(img)

    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True, rng=random.Random(1))
    try:
        st.update({"edition": "event"})
        b.printer = fake = Fake()
        b.start()
        b.set_template("arch1")
        b.capture()
        b.print()
        assert len(fake.pages) == 1
        pg = fake.pages[0]
        assert pg.mode == "RGB" and pg.width == 1152 and pg.height > pg.width      # 2x the 576-dot receipt
        assert b.public_state()["state"] in ("done", "printing")
    finally:
        b.close()
