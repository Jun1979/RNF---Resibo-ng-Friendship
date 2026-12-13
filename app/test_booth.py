import datetime as dt
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import camera  # noqa: E402
import humor as H  # noqa: E402
import printer as P  # noqa: E402
from settings import Settings  # noqa: E402


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture()
def env(tmp_path):
    clk = Clock()
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"),
                clock=clk, sync_print=True, rng=__import__("random").Random(1))
    yield b, st, clk, tmp_path
    b.close()


def run_session(b, people=2):
    b.start()
    b.set_people(people)
    b.capture()
    b.print()


def test_happy_path_and_no_photo_on_disk(env):
    b, st, clk, d = env
    run_session(b)
    s = b.public_state()
    assert s["state"] == "done" and s["last_print_ok"]
    img, cut = P.decode(b.printer.jobs[-1])
    assert img.width == 576 and img.height > 300 and cut
    b.tick()                       # copy off -> photo dropped immediately
    assert b.photo is None
    b.end()
    assert b.public_state()["state"] == "idle" and b.photo is None
    # nothing but small json files in data dir
    names = {p.name for p in d.iterdir()}
    assert names <= {"counters.json", "history.json", "settings.json"} | {"humor_custom.json"}
    assert not any(p.suffix in (".jpg", ".png", ".jpeg") for p in d.rglob("*"))


def test_state_guards(env):
    b, *_ = env
    for fn in (lambda: b.set_people(2), b.capture, b.print, b.retake, b.make_copy):
        with pytest.raises(B.BoothError):
            fn()
    b.start()
    with pytest.raises(B.BoothError):
        b.start()
    for bad in (0, 21, "2", True, None, 2.0):
        with pytest.raises(B.BoothError):
            b.set_people(bad)
    b.set_people(3)
    with pytest.raises(B.BoothError):
        b.print()                  # no photo yet


def test_receipt_numbers_persist_and_wrap(env, tmp_path):
    b, st, clk, d = env
    for _ in range(3):
        run_session(b)
        b.end()
    assert b.counters.snapshot()["next_number"] == 4 and b.counters.snapshot()["prints"] == 3
    c2 = B.Counters(d / "counters.json")
    assert c2.snapshot()["next_number"] == 4
    c2.d["next_number"] = 9999
    assert c2.take_number() == 9999 and c2.take_number() == 1


def test_counter_file_corrupt(tmp_path):
    (tmp_path / "counters.json").write_text("{bad")
    assert B.Counters(tmp_path / "counters.json").take_number() == 1
    (tmp_path / "counters.json").write_text('{"next_number": -5, "prints": "x"}')
    assert B.Counters(tmp_path / "counters.json").snapshot() == {"next_number": 1, "prints": 0, "copies": 0, "vision_ok": 0, "vision_fail": 0, "aifun_ok": 0, "aifun_fail": 0, "videos": 0}


def test_business_name_header(env, monkeypatch):
    b, st, clk, d = env
    seen = []
    real = B.R.render
    monkeypatch.setattr(B.R, "render", lambda r, *a, **k: (seen.append(r.store), real(r, *a, **k))[1])
    st.update({"business_name": "Mang Store", "header_mode": "business"})
    run_session(b); b.end()
    st.update({"header_mode": "auto"})
    run_session(b); b.end()
    st.update({"header_mode": "random"})
    run_session(b); b.end()
    st.update({"business_name": "", "header_mode": "business"})
    run_session(b)
    assert seen[0] == "Mang Store" and seen[1] == "Mang Store"
    assert seen[2] != "Mang Store" and seen[3] != ""        # random pool name / fallback


def test_retakes(env):
    b, st, clk, d = env
    st.update({"retakes": 1})
    b.start(); b.set_people(1); b.capture()
    b.retake()
    assert b.public_state()["state"] == "shoot" and b.photo is None
    b.capture()
    assert b.public_state()["retakes_left"] == 0
    with pytest.raises(B.BoothError):
        b.retake()


def test_idle_wipe(env):
    b, st, clk, d = env
    b.start(); b.set_people(1); b.capture()
    clk.t += 44
    b.tick()
    assert b.photo is not None
    b.idle_ping()
    clk.t += 44
    b.tick()
    assert b.photo is not None
    clk.t += 10
    b.tick()
    assert b.photo is None and b.public_state()["state"] == "idle"


def test_done_wipe_with_copy_enabled(env):
    b, st, clk, d = env
    st.update({"copy_enabled": True}); b.apply_settings()
    run_session(b)
    b.tick()
    assert b.photo is not None     # kept for the optional copy
    clk.t += B.DONE_WIPE + 1
    b.tick()
    assert b.photo is None and b.public_state()["state"] == "idle"


def test_copy_flow(env):
    b, st, clk, d = env
    with pytest.raises(B.BoothError):
        run_session(b); b.make_copy()                    # copy disabled
    b.end()
    st.update({"copy_enabled": True, "hotspot_ip": "10.42.0.1", "copy_port": 8080,
               "hotspot_ssid": "RNF Booth", "hotspot_password": "secret123"})
    b.apply_settings()
    run_session(b)
    t = b.make_copy()
    assert b.make_copy() == t                            # idempotent
    url = b.copy_url()
    assert url == f"http://10.42.0.1:8080/c/{t}"
    assert b.copy.get(t, count=False)[:2] == b"\xff\xd8"
    assert b.wifi_text() == "WIFI:T:WPA;S:RNF Booth;P:secret123;;"
    b.end()
    assert not b.copy.exists(t) and b.copy_url() is None


def test_print_failure_keeps_photo_and_refunds(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 10})
    b.coin.add(10)
    class Bad:
        def send(self, data):
            raise P.PrinterError("paper out")
    b.start()
    assert b.coin.state()["credit"] == 0
    b.set_people(2); b.capture()
    b.printer = Bad()
    b.print()
    s = b.public_state()
    assert s["state"] == "review" and "Printer problem" in s["error"] and b.photo is not None
    assert s["credit"] == 10                              # refunded as credit
    b.printer = P.SimPrinter()
    b.start() if False else None
    b.coin.take(10)                                       # simulate paying again
    b.print()
    assert b.public_state()["state"] == "done"


def test_coin_gate(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 10})
    assert not b.public_state()["can_start"]
    with pytest.raises(B.BoothError, match="Insert"):
        b.start()
    b.coin.add(5)
    with pytest.raises(B.BoothError):
        b.start()
    b.coin.add(5)
    assert b.public_state()["can_start"]
    b.start()
    assert b.public_state()["state"] == "people" and b.coin.state()["credit"] == 0
    b.end()                                               # walked away before printing
    assert b.coin.state()["credit"] == 10


def test_coin_module_missing_is_reported(env, tmp_path):
    b, st, clk, d = env
    st.update({"coin": {"enabled": True, "device": "/dev/ttyUSB9", "baud": 9600},
               "require_coin": True})
    b.apply_settings()
    s = b.public_state()
    assert "cannot open" in s["coin_error"]
    b.coin.add(10)
    with pytest.raises(B.BoothError, match="Coin slot"):
        b.start()


def test_camera_failure_message(tmp_path):
    def bad_opener(src):
        raise camera.CameraError("camera could not be opened")
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True,
                camera_opener=bad_opener)
    b.start(); b.set_people(1)
    with pytest.raises(B.BoothError, match="Camera problem"):
        b.capture()
    assert b.public_state()["state"] == "shoot"            # can try again


def test_mirror_applied(env):
    b, st, clk, d = env
    class One(camera.FakeCamera):
        def frame(self):
            from PIL import Image
            im = Image.new("RGB", (64, 48), "white"); im.putpixel((0, 0), (255, 0, 0)); return im
    b.preview.close(); b.preview.opener = lambda s: One()
    b.start(); b.set_people(1); b.capture()
    assert b.photo.getpixel((0, 0)) == (255, 0, 0)         # default: printed photo is NOT mirrored
    st.update({"mirror_output": True})
    b.end(); b.start(); b.set_people(1); b.capture()
    assert b.photo.getpixel((63, 0)) == (255, 0, 0)        # mirrored output: red moved right
    st.update({"mirror": False})                           # the live view setting does not touch the photo
    b.end(); b.start(); b.set_people(1); b.capture()
    assert b.photo.getpixel((63, 0)) == (255, 0, 0)


def test_sticker_stays_where_the_customer_put_it(env):
    """Live view mirrored, printed photo not: a sticker on the right of the view lands on the right of the person."""
    from PIL import Image
    b, st, clk, d = env
    class Left(camera.FakeCamera):
        def frame(self):
            im = Image.new("RGB", (200, 100), "white")
            for x in range(0, 20):
                for y in range(100):
                    im.putpixel((x, y), (0, 0, 255))        # blue bar at the camera's left edge
            return im
    b.preview.close(); b.preview.opener = lambda s: Left()
    st.update({"mirror": True, "mirror_output": False})
    seen = {}
    import companions as C
    orig = C.composite_many
    C.composite_many = lambda photo, placed, look=None: (seen.setdefault("cx", [p[1] for p in placed]), photo)[1]
    try:
        import io as _io
        buf = _io.BytesIO(); Image.new("RGBA", (40, 60), (255, 0, 0, 255)).save(buf, "PNG")
        b.companions.add("Angel", buf.getvalue())
        b.start(); b.set_people(1); b.capture([{"id": "o:Angel", "cx": 0.9, "cy": 0.5, "h": 0.4}])
    finally:
        C.composite_many = orig
    assert abs(seen["cx"][0] - 0.1) < 1e-9


def test_async_print_thread(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"))
    b.start(); b.set_people(2); b.capture(); b.print()
    import time
    for _ in range(100):
        if b.public_state()["state"] == "done":
            break
        time.sleep(0.05)
    assert b.public_state()["state"] == "done"
    b.close()


def test_bad_humor_line_is_not_reported_as_printer_problem(env, monkeypatch):
    b, st, clk, tmp = env
    def boom(*a, **k):
        raise ValueError("items.txt:149: too long (69 > 60)")
    monkeypatch.setattr(B.H, "load_pool", boom)
    run_session(b)
    s = b.public_state()
    assert s["state"] == "review"                       # photo kept, customer can try again
    assert "Receipt text problem" in s["error"] and "Printer" not in s["error"]
    assert "too long" in b.last_error_detail
