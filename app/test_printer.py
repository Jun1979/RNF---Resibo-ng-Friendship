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
