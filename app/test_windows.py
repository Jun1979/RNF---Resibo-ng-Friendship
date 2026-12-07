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
