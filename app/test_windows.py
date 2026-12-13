"""Windows test copy: things that can be checked without Windows."""
import sys
import types

import camera as C
import coin
import printer as P
import settings as S
from PIL import Image


def test_coin_imports_without_termios():
    assert coin.termios is None or hasattr(coin.termios, "B9600")
    if coin.termios is None:
        try:
            coin.CoinAcceptor("/dev/ttyUSB0", 9600).start()
        except coin.CoinError as e:
            assert "Linux" in str(e)


def test_coin_module_loads_with_termios_blocked():
    import importlib
    saved = sys.modules.pop("termios", None)
    sys.modules["termios"] = None          # makes "import termios" raise ImportError
    try:
        m = importlib.reload(coin)
        assert m.termios is None and m._BAUD == {}
        try:
            m.CoinAcceptor("/dev/ttyUSB0", 9600).start()
            assert False, "should refuse"
        except m.CoinError as e:
            assert "Linux" in str(e)
    finally:
        if saved is not None:
            sys.modules["termios"] = saved
        else:
            del sys.modules["termios"]
        importlib.reload(coin)


def test_bundled_fonts_found():
    import receipt as R
    assert any("fonts" in d and d.endswith("fonts") for d in R.FONT_DIRS)
    assert (R.Path(R.__file__).parent / "fonts" / "DejaVuSansMono.ttf").exists()
    assert (R.Path(R.__file__).parent / "fonts" / "LICENSE.txt").exists()


def test_winspool_setting_validation():
    ok = S._printer({"kind": "winspool", "device": "POS-58 (Copy 1)"})
    assert ok["kind"] == "winspool" and ok["device"] == "POS-58 (Copy 1)"
    for bad in ("",):
        try:
            S._printer({"kind": "winspool", "device": bad})
            assert False, bad
        except ValueError:
            pass


def test_winpage_setting_and_command(monkeypatch, tmp_path):
    ok = S._printer({"kind": "winpage", "device": "Canon G3030 series"})
    assert ok["kind"] == "winpage" and ok["device"] == "Canon G3030 series"
    img = Image.new("L", (576, 300), 255)
    data = P.encode(img, 576, True)
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["exists"] = __import__("os").path.exists(cmd[-1])
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(P.sys, "platform", "win32")
    monkeypatch.setattr(P.subprocess, "run", fake_run)
    P.make_printer(ok).send(data)
    assert seen["exists"] and seen["cmd"][-3] == "-Image" or seen["cmd"][-2] == "-Image"
    assert "Canon G3030 series" in seen["cmd"] and "-ExecutionPolicy" in seen["cmd"]
    assert not __import__("os").path.exists(seen["cmd"][-1])          # temp picture deleted
    monkeypatch.setattr(P.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="boom"))
    try:
        P.make_printer(ok).send(data)
        assert False
    except P.PrinterError as e:
        assert "boom" in str(e)
    assert P.WinPagePrinter.SCRIPT.exists()


def test_winspool_refuses_off_windows():
    if sys.platform != "win32":
        p = P.make_printer({"kind": "winspool", "device": "X"})
        assert isinstance(p, P.WinSpoolPrinter)
        try:
            p.send(b"x")
            assert False
        except P.PrinterError as e:
            assert "Windows" in str(e)
        assert P.list_windows_printers() == []


def test_windows_camera_probe_uses_dshow(monkeypatch):
    calls = []

    class Cap:
        def __init__(self, i, backend=None):
            calls.append((i, backend))
        def isOpened(self):
            return len(calls) == 2          # only camera 1 "exists"
        def release(self):
            pass

    fake = types.SimpleNamespace(VideoCapture=Cap, CAP_DSHOW=700)
    monkeypatch.setitem(sys.modules, "cv2", fake)
    found = C._probe_windows_cameras(3)
    assert found == [{"source": "index:1", "label": "Webcam 2"}]
    assert all(b == 700 for _, b in calls)


def test_hotspot_helper_refused_off_linux(monkeypatch):
    import kiosk
    monkeypatch.setattr(kiosk.sys, "platform", "win32")
    try:
        kiosk.run_hotspot_apply()
        assert False
    except ValueError as e:
        assert "Windows" in str(e)


def test_lan_ips_are_ipv4_not_loopback():
    import kiosk
    for ip in kiosk.lan_ips():
        assert ip.count(".") == 3 and not ip.startswith("127.")


def test_photo_size_setting_and_width():
    import receipt as R
    assert S.validate_patch({"photo_size": "medium"})["photo_size"] == "medium"
    try:
        S.validate_patch({"photo_size": "huge"})
        assert False
    except ValueError:
        pass
    pool = __import__("humor").load_pool()
    import random
    r = R.make_receipt(pool, random.Random(1), number=1)
    ph = R.demo_photo()

    def height(scale):
        return R.render(r, ph, "short", 576, None, photo_scale=scale).size[1]
    assert height(1.0) > height(0.8) > height(0.62)      # bigger photo = taller receipt


def test_one_line_items_fit_and_margin():
    import random
    import humor
    import numpy as np
    import receipt as R
    r = R.make_receipt(humor.load_pool(), random.Random(2), number=1)
    long_item = R.Item(1, "Napakahabang pangalan ng item na hindi talaga kasya sa isang linya ng papel", 12345)
    r = R.dataclasses.replace(r, items=[long_item])
    look = R.Look(margin=60, font="small", photo_scale=0.8, one_line_items=True)
    img = R.render(r, R.demo_photo(), "short", 576, None, look=look)
    a = np.array(img.convert("L"))
    assert (a[:, :56] > 128).all() and (a[:, -56:] > 128).all()        # nothing drawn in the margins
    two = R.render(r, R.demo_photo(), "short", 576, None, look=R.Look(margin=60, font="small", photo_scale=0.8))
    assert img.size[1] == two.size[1]                                   # too long for one line: wraps, never cut with "..."
    mid = R.dataclasses.replace(r, items=[R.Item(1, "Barkada pack", 0)])
    one = R.render(mid, R.demo_photo(), "short", 576, None, look=look)
    wrapped = R.render(mid, R.demo_photo(), "short", 576, None, look=R.Look(margin=60, font="small", photo_scale=0.8))
    assert one.size[1] <= wrapped.size[1]                                # a name that fits stays on one line at the normal size


def test_look_settings_validate():
    out = S.validate_patch({"receipt_margin": 30, "receipt_font": "normal", "item_one_line": False})
    assert out == {"receipt_margin": 30, "receipt_font": "normal", "item_one_line": False}
    for bad in ({"receipt_margin": 2}, {"receipt_margin": 500}, {"receipt_font": "huge"}, {"item_one_line": "yes"}):
        try:
            S.validate_patch(bad)
            assert False, bad
        except ValueError:
            pass


def test_lan_ips_home_wifi_before_vpn(monkeypatch):
    import kiosk
    import socket as sk
    fake = [(None, None, None, None, (ip, 0)) for ip in ("100.113.109.60", "192.168.254.20", "169.254.1.1")]
    monkeypatch.setattr(sk, "getaddrinfo", lambda *a, **k: fake)
    ips = kiosk.lan_ips()
    assert ips.index("192.168.254.20") < ips.index("169.254.1.1") < ips.index("100.113.109.60")


def test_autostart_script_roundtrip(monkeypatch, tmp_path):
    import winstartup
    monkeypatch.setenv("APPDATA", str(tmp_path))
    root = tmp_path / "RNF"
    msg = winstartup.apply(True, root)
    f = winstartup.startup_dir() / winstartup.NAME
    assert f.exists() and "pythonw.exe" in f.read_text() and "run_windows.py" in f.read_text()
    assert "start" in msg.lower()
    winstartup.apply(False, root)
    assert not f.exists()
    winstartup.apply(False, root)                       # turning it off twice is fine


def test_kiosk_browser_args():
    import run_windows as W
    from pathlib import Path
    a = W.browser_args(r"C:\x\chrome.exe", "http://127.0.0.1:8765/", Path("p"), True)
    assert "--kiosk" in a and "--app=http://127.0.0.1:8765/" in a and "--use-fake-ui-for-media-stream" in a
    e = W.browser_args(r"C:\x\msedge.exe", "http://127.0.0.1:8765/", Path("p"), True)
    assert "--edge-kiosk-type=fullscreen" in e
    w = W.browser_args(r"C:\x\chrome.exe", "http://127.0.0.1:8765/", Path("p"), False)
    assert "--kiosk" not in w and "--window-size=1024,640" in w


def test_kiosk_settings_validate():
    assert S.validate_patch({"win_fullscreen": True, "win_autostart": False}) == {"win_fullscreen": True, "win_autostart": False}


# ---------------- solo companion ----------------
def _png(color=(255, 0, 0, 255), size=(50, 80)):
    import io
    buf = io.BytesIO(); Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def test_no_builtin_companions_and_own_art_composites():
    import random
    import io
    import companions as C
    assert C.BUILTIN == {}
    ph = Image.new("RGB", (640, 480), (200, 200, 200))
    art = Image.open(io.BytesIO(_png())).convert("RGBA")
    out = C.composite(ph, art, random.Random(1))
    assert out.size == ph.size and out.tobytes() != ph.tobytes()


def test_companion_store_validation(tmp_path):
    import io
    import companions as C
    st = C.Store(tmp_path / "c")
    buf = io.BytesIO(); Image.new("RGBA", (50, 80), (255, 0, 0, 255)).save(buf, "PNG")
    st.add("Mascot Ko", buf.getvalue())
    assert st.names() == ["Mascot Ko"] and st.load("Mascot Ko").mode == "RGBA"
    for bad in ("", "../x", "a/b", "x" * 40):
        try:
            st.add(bad, buf.getvalue()); assert False, bad
        except ValueError:
            pass
    try:
        st.add("Ok name", b"not a picture"); assert False
    except ValueError:
        pass
    st.remove("Mascot Ko"); assert st.names() == []
    for i in range(C.MAX_CUSTOM):
        st.add(f"Own {i}", buf.getvalue())
    try:
        st.add("One too many", buf.getvalue()); assert False
    except ValueError:
        pass
    assert [n for _, n in C.enabled_items(st, False, [])][0].startswith("Own ")


def _booth(tmp_path, **patch):
    import booth as B
    import humor as H
    s = S.Settings(tmp_path)
    if patch:
        s.update(patch)
    return B.Booth(tmp_path, s, H.CustomStore(tmp_path / "humor.json"), sync_print=True)


def _own(b, *names):
    for n in names:
        b.companions.add(n, _png())


def test_stickers_placed_by_customer_are_composited(tmp_path):
    b = _booth(tmp_path)
    _own(b, "Ghost Buddy", "Robot Pal")
    b.start(); b.set_people(2); b.capture([{"id": "o:Ghost Buddy", "cx": 0.8, "cy": 0.7, "h": 0.4},
                                           {"id": "o:Robot Pal", "cx": 0.2, "cy": 0.7, "h": 0.4}])
    assert b.companion == "Ghost Buddy, Robot Pal" and b.state == "review"
    b.print()
    assert b.sim_receipt_png() is not None
    b.end(); assert b.companion is None


def test_no_stickers_left_means_none(tmp_path):
    b = _booth(tmp_path)
    b.start(); b.set_people(1); b.capture([])
    assert b.companion is None
    b.retake(); b.capture()
    assert b.companion is None


def test_bad_or_disabled_stickers_are_ignored(tmp_path):
    b = _booth(tmp_path, sticker_off=["Robot Pal"])
    _own(b, "Robot Pal", "Your Angel", "Alley Cat")
    b.start(); b.set_people(1)
    b.capture([{"id": "o:Robot Pal", "cx": .5, "cy": .5, "h": .4},          # switched off by the owner
               {"id": "o:Nope", "cx": .5, "cy": .5, "h": .4},                 # does not exist
               {"id": "o:../x", "cx": .5, "cy": .5, "h": .4},
               {"id": "o:Your Angel", "cx": 5, "cy": .5, "h": .4},             # outside the picture
               {"id": "o:Your Angel", "cx": float("nan"), "cy": .5, "h": .4},
               {"id": "o:Alley Cat", "cx": .5, "cy": .5, "h": .4}, "junk"])
    assert b.companion == "Alley Cat"


def test_stickers_can_be_turned_off(tmp_path):
    b = _booth(tmp_path, stickers_enabled=False)
    _own(b, "Your Angel")
    b.start(); b.set_people(1); b.capture([{"id": "o:Your Angel", "cx": .5, "cy": .5, "h": .4}])
    assert b.companion is None


def test_sticker_max_zero_is_allowed():
    assert S.validate_patch({"sticker_max": 0}) == {"sticker_max": 0}


def test_sticker_settings_validate():
    out = S.validate_patch({"sticker_max": 4, "sticker_off": ["A", "B", "A"], "snap_mode": "auto", "countdown": 0})
    assert out == {"sticker_max": 4, "sticker_off": ["A", "B"], "snap_mode": "auto", "countdown": 0}
    for bad in ({"sticker_max": -1}, {"sticker_max": 9}, {"snap_mode": "x"}, {"sticker_off": "A"}, {"sticker_off": [""]}, {"sticker_off": [1]}):
        try:
            S.validate_patch(bad); assert False, bad
        except ValueError:
            pass


def test_enabled_items_and_art(tmp_path):
    import io
    import companions as C
    st = C.Store(tmp_path / "c")
    assert C.enabled_items(st, True, []) == []
    buf = io.BytesIO(); Image.new("RGBA", (40, 60), (0, 200, 0, 255)).save(buf, "PNG")
    st.add("Manok", buf.getvalue())
    assert C.enabled_items(st, False, []) == C.enabled_items(st, True, []) == [("o:Manok", "Manok")]
    assert C.enabled_items(st, True, ["Manok"]) == []
    assert C.art_for("o:Manok", st).mode == "RGBA"
    try:
        C.art_for("b:Robot Pal", st); assert False
    except LookupError:
        pass
    try:
        C.art_for("o:Missing", st); assert False
    except LookupError:
        pass


def test_sticker_endpoints(tmp_path):
    import json
    import kiosk
    import urllib.request
    import threading
    app = kiosk.App(tmp_path)
    srv = kiosk.create_server(app, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        j = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/stickers").read())
        assert not j["enabled"] and j["items"] == []                    # nothing of the owner's yet: no Sticker button
        for n in ("Mascot", "Pal"):
            app.booth.companions.add(n, _png())
        j = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/stickers").read())
        assert j["enabled"] and j["max"] == 3 and len(j["items"]) == 2
        sid = j["items"][0]["id"]
        png = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/sticker/{sid.replace(' ', '%20')}.png").read()
        assert png[:4] == b"\x89PNG"
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/sticker/b:Nope.png"); assert False
        except urllib.error.HTTPError as e:
            assert e.code in (404, 400)
    finally:
        srv.shutdown(); app.close()


def test_receipt_has_companion_caption():
    import random
    import humor
    import receipt as R
    r = R.make_receipt(humor.load_pool(), random.Random(1), number=1, people=1)
    a = R.render(r, R.demo_photo(), "short", 576, None)
    b = R.render(r, R.demo_photo(), "short", 576, None, companion="Ghost Buddy")
    assert b.size[1] > a.size[1]


def test_first_own_companion_turns_builtin_off(tmp_path):
    import base64
    import io
    import kiosk
    app = kiosk.App(tmp_path)
    try:
        buf = io.BytesIO(); Image.new("RGBA", (40, 60), (0, 200, 0, 255)).save(buf, "PNG")
        b64 = base64.b64encode(buf.getvalue()).decode()
        assert app.settings.get()["companion_builtin"] is True
        app.admin_companion_add({"name": "Manok", "data_b64": b64})
        assert app.settings.get()["companion_builtin"] is False
        app.settings.update({"companion_builtin": True})
        app.admin_companion_add({"name": "Nena", "data_b64": b64})
        assert app.settings.get()["companion_builtin"] is True      # second one does not override the owner
    finally:
        app.close()


def _fake_sticker(bg_a, bg_b, size=(200, 300)):
    """A coloured figure with a white outline on a baked-in checkerboard (what AI tools export)."""
    import numpy as np
    w, h = size
    a = np.zeros((h, w, 3), np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    chk = ((yy // 12 + xx // 12) % 2 == 0)
    a[chk] = bg_a; a[~chk] = bg_b
    img = Image.fromarray(a)
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    d.ellipse([40, 40, w - 40, h - 40], fill=(255, 255, 255))             # white sticker outline
    d.ellipse([52, 52, w - 52, h - 52], fill=(220, 60, 90))               # figure
    return img


def test_baked_in_checkerboard_is_removed():
    import companions as C
    for pair in (((60, 60, 60), (110, 110, 110)), ((255, 255, 255), (204, 204, 204)), ((20, 20, 20), (90, 90, 90))):
        out = C.strip_background(_fake_sticker(*pair))
        assert C.has_real_alpha(out)
        assert out.getpixel((2, 2))[3] == 0 and out.getpixel((197, 297))[3] == 0     # corners cleared
        assert out.getpixel((100, 150))[3] == 255                                    # figure kept
        assert out.getpixel((100, 150))[:3] == (220, 60, 90)


def test_real_transparency_and_plain_pictures_untouched():
    import companions as C
    rgba = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    rgba.paste((200, 0, 0, 255), (30, 30, 70, 70))
    assert C.strip_background(rgba).tobytes() == rgba.tobytes()
    plain = Image.new("RGBA", (100, 100), (200, 30, 30, 255))
    assert C.strip_background(plain).tobytes() == plain.tobytes()                   # whole picture is "background": leave it


def test_photo_tone_settings_validate():
    ok = S.validate_patch({"photo_brightness": -10, "photo_contrast": 50, "photo_local": 0, "photo_sharpen": 100,
                           "photo_lift": False, "photo_dither": "ordered", "vision_mark": True})
    assert ok["photo_dither"] == "ordered" and ok["vision_mark"] is True
    for bad in ({"photo_brightness": 51}, {"photo_local": 101}, {"photo_dither": "x"}, {"photo_lift": "yes"}):
        try:
            S.validate_patch(bad); assert False, bad
        except ValueError:
            pass
