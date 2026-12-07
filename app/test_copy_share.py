import io
import os
import socket
import sys
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import copy_share as C  # noqa: E402


def jpg(color="red", size=(2000, 1500)):
    return C.soften(Image.new("RGB", size, color))


def test_soften_size_color_no_metadata():
    b = jpg()
    im = Image.open(io.BytesIO(b))
    assert im.format == "JPEG" and max(im.size) <= 1280 and len(b) <= C.MAX_BYTES
    assert "exif" not in im.info
    r, g, bl = Image.open(io.BytesIO(jpg("red"))).convert("RGB").getpixel((5, 5))
    assert r > 200 and g < 80                      # stays colour


def test_ttl_downloads_and_cap():
    now = [0.0]
    s = C.CopyStore(ttl_minutes=10, max_downloads=2, max_items=3, clock=lambda: now[0])
    t = s.add(b"x")
    assert s.get(t) == b"x" and s.get(t) == b"x" and s.get(t) is None   # 2 downloads only
    t = s.add(b"y")
    now[0] = 601
    assert s.get(t) is None and s.count() == 0
    toks = [s.add(bytes([i])) for i in range(5)]
    assert s.count() == 3 and s.get(toks[0]) is None and s.get(toks[4]) is not None
    s.clear()
    assert s.count() == 0
    with pytest.raises(ValueError):
        s.add(b"")
    with pytest.raises(ValueError):
        s.add(b"x" * (C.MAX_BYTES + 1))


def test_tokens_unique_and_long():
    s = C.CopyStore()
    ts = {s.add(b"x") for _ in range(50)}
    assert len(ts) == 50 and all(len(t) >= 16 for t in ts)


@pytest.fixture()
def server():
    s = C.CopyStore(max_downloads=3)
    srv = C.create_copy_server(s, "127.0.0.1", 0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield s, srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def fetch(port, path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        r = urllib.request.urlopen(req, timeout=5)
        return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_server_serves_only_tokens(server):
    s, port = server
    t = s.add(jpg())
    code, body, h = fetch(port, f"/c/{t}")
    assert code == 200 and b"/c/" + t.encode() + b".jpg" in body
    assert "no-store" in h["Cache-Control"] and h["X-Content-Type-Options"] == "nosniff"
    code, body, h = fetch(port, f"/c/{t}.jpg")
    assert code == 200 and h["Content-Type"] == "image/jpeg" and body[:2] == b"\xff\xd8"
    for bad in ["/", "/admin", "/api/admin/state", "/c/", "/c/short", "/c/../etc/passwd",
                f"/c/{t}.png", f"/c/{t}/x", "/c/" + "A" * 40, "/%2e%2e/etc/passwd",
                "/c/" + "z" * 16 + ".jpg"]:
        assert fetch(port, bad)[0] == 404, bad
    for m in ("POST", "PUT", "DELETE"):
        assert fetch(port, f"/c/{t}.jpg", m)[0] == 405


def test_expires_after_downloads(server):
    s, port = server
    t = s.add(jpg())
    assert [fetch(port, f"/c/{t}.jpg")[0] for _ in range(4)] == [200, 200, 200, 404]
    assert fetch(port, f"/c/{t}")[0] == 404          # page also gone


def test_not_on_disk_listing(server, tmp_path):
    s, port = server
    s.add(jpg())
    assert not any(tmp_path.iterdir())
