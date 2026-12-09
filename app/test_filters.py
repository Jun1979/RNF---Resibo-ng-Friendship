"""Preset colour filters on the phone copy page, and the time window of the copy."""
import io
import random
import threading
import urllib.request

import numpy as np
import pytest
from PIL import Image

import booth as B
import copy_share as C
import filters as F
import humor as H
from settings import Settings


def colour_photo(w=320, h=240):
    x = np.linspace(0, 1, w)[None, :, None]
    y = np.linspace(0, 1, h)[:, None, None]
    a = np.concatenate([np.broadcast_to(x, (h, w, 1)), np.broadcast_to(y, (h, w, 1)), np.broadcast_to(1 - x, (h, w, 1))], 2)
    return Image.fromarray((a * 255).astype("uint8"))


def test_every_filter_keeps_size_and_original_is_identity():
    ph = colour_photo()
    assert F.apply(ph, "original").tobytes() == ph.tobytes()
    assert F.apply(ph, "nope").tobytes() == ph.tobytes()
    for fid in F.IDS:
        out = F.apply(ph, fid)
        assert out.size == ph.size and out.mode == "RGB"
        if fid != "original":
            assert out.tobytes() != ph.tobytes(), fid


def test_filter_looks_as_named():
    ph = colour_photo()
    bw = np.asarray(F.apply(ph, "bw"))
    assert np.all(bw[..., 0] == bw[..., 1]) and np.all(bw[..., 1] == bw[..., 2])
    warm = np.asarray(F.apply(ph, "warm")).astype(int)
    cool = np.asarray(F.apply(ph, "cool")).astype(int)
    assert warm[..., 0].mean() > warm[..., 2].mean() - 10 and warm[..., 0].mean() - warm[..., 2].mean() > cool[..., 0].mean() - cool[..., 2].mean()
    plain = np.asarray(ph).astype(int)
    assert np.asarray(F.apply(ph, "vivid")).std() >= plain.std() * 0.9
    fade = np.asarray(F.apply(ph, "fade"))
    assert fade.min() >= 20                                   # blacks are lifted (matte)
    assert F.apply(ph, "film").tobytes() == F.apply(ph, "film").tobytes()   # same grain every time: preview = download


def test_filter_bytes_jpeg_and_gif():
    jpeg = C.soften(colour_photo())
    out = C.filter_bytes(jpeg, "jpg", "sepia")
    assert out[:2] == b"\xff\xd8" and Image.open(io.BytesIO(out)).size == Image.open(io.BytesIO(jpeg)).size
    small = C.filter_bytes(jpeg, "jpg", "warm", side=100)
    assert max(Image.open(io.BytesIO(small)).size) == 100
    gif = C.make_gif([colour_photo(), colour_photo(200, 200), colour_photo(300, 100)])
    g2 = Image.open(io.BytesIO(C.filter_bytes(gif, "gif", "bw")))
    assert g2.n_frames == 3 and g2.info.get("loop") == 0


def test_store_filtered_downloads_count_and_cache():
    now = [0.0]
    s = C.CopyStore(max_downloads=3, clock=lambda: now[0])
    t = s.add(jpeg=C.soften(colour_photo()), gif=C.make_gif([colour_photo()] * 2))
    plain = s.get(t, count=False, kind="gif")
    warm = s.get(t, count=False, kind="gif", fid="warm")
    assert plain != warm and s.get(t, count=False, kind="gif", fid="warm") is warm        # cached, same object
    files = s.get_many(t, ["jpg", "gif"], "bw")
    assert len(files) == 2 and s.items[t]["n"] == 1                                       # a filtered pick is still ONE download
    s.revoke(t)
    now[0] += 1
    s.add(jpeg=b"\xff\xd8x")                                                                # purge runs
    assert not any(k[0] == t for k in s.fcache)


def test_window_shortens_the_link_and_remaining_counts_down():
    now = [0.0]
    s = C.CopyStore(ttl_minutes=10, clock=lambda: now[0])
    t = s.add(b"x" * 10)
    s.set_window(t, 60)
    assert s.remaining(t) == 60
    now[0] = 45
    assert s.remaining(t) == 15
    now[0] = 61
    assert s.get(t) is None and s.remaining(t) == 0


@pytest.fixture
def server():
    st = C.CopyStore()
    srv = C.create_copy_server(st, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield st, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read(), dict(r.headers)


def test_page_has_filter_chips_countdown_and_filtered_download(server):
    st, base = server
    t = st.add(jpeg=C.soften(colour_photo()))
    st.set_window(t, 60)
    _, page, hdr = _get(f"{base}/c/{t}")
    html = page.decode()
    assert html.count('/th?f=') == len(F.IDS) and "animation-duration:60s" in html and "Time is up" in html
    assert "script-src" not in hdr["Content-Security-Policy"] and "<script" not in html            # still no JavaScript
    _, chip, h = _get(f"{base}/c/{t}/th?f=warm")
    assert h["Content-Type"] == "image/jpeg" and max(Image.open(io.BytesIO(chip)).size) == 160
    _, sel, _ = _get(f"{base}/c/{t}?f=bw")
    assert 'class="on"' in sel.decode() and "f=bw" in sel.decode() and 'name="f" value="bw"' in sel.decode()
    _, plain, _ = _get(f"{base}/c/{t}.jpg?p=1")
    _, bw, _ = _get(f"{base}/c/{t}.jpg?p=1&f=bw")
    px = Image.open(io.BytesIO(bw)).convert("RGB").getpixel((50, 50))
    assert plain != bw and abs(px[0] - px[1]) < 6 and abs(px[1] - px[2]) < 6
    _, dl, _ = _get(f"{base}/c/{t}/get?k=jpg&f=bw")
    assert dl == _get(f"{base}/c/{t}/get?k=jpg&f=bw")[1]                                       # same filter = same bytes


def test_unknown_filter_or_filters_off_gives_original(server):
    st, base = server
    t = st.add(jpeg=C.soften(colour_photo()))
    _, a, _ = _get(f"{base}/c/{t}.jpg?p=1")
    _, b, _ = _get(f"{base}/c/{t}.jpg?p=1&f=../../etc")
    assert a == b
    st.filters_on = False
    _, c, _ = _get(f"{base}/c/{t}.jpg?p=1&f=bw")
    _, page, _ = _get(f"{base}/c/{t}")
    assert c == a and "/th?f=" not in page.decode()


def test_expired_window_returns_link_expired(server):
    st, base = server
    now = [0.0]
    st.clock = lambda: now[0]
    t = st.add(jpeg=C.soften(colour_photo()))
    st.set_window(t, 60)
    now[0] = 61
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(f"{base}/c/{t}")
    assert e.value.code == 404


import urllib.error  # noqa: E402


def test_booth_clears_the_photo_after_the_phone_window(tmp_path):
    now = [1000.0]
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True, rng=random.Random(1), clock=lambda: now[0])
    try:
        st.update({"copy_enabled": True, "copy_seconds": 60})
        b.start()
        b.set_people(2)
        b.capture()
        b.print()
        tok = b.make_copy()
        assert b.copy.exists(tok) and b.public_state()["copy_left"] == 60
        now[0] += 30
        b.tick()
        assert b.public_state()["copy_left"] == 30 and b.state == "done"
        now[0] += 31
        b.tick()
        assert b.state == "idle" and not b.copy.exists(tok)
    finally:
        b.close()


def test_settings_validate_copy_window_and_filters():
    import settings as S
    assert S.validate_patch({"copy_seconds": 90, "copy_filters": False}) == {"copy_seconds": 90, "copy_filters": False}
    for bad in ({"copy_seconds": 5}, {"copy_seconds": 9999}, {"copy_filters": "yes"}):
        with pytest.raises(ValueError):
            S.validate_patch(bad)
