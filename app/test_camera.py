import io
import os
import sys
import time

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import camera  # noqa: E402


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    import cv2
    p = str(tmp_path_factory.mktemp("v") / "t.avi")
    w = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*"MJPG"), 25, (320, 240))
    if not w.isOpened():
        pytest.skip("OpenCV cannot write MJPG here")
    for i in range(30):
        f = np.zeros((240, 320, 3), np.uint8)
        f[:, :, 2] = 255            # BGR red
        f[:, i * 10 % 320:i * 10 % 320 + 20] = (255, 255, 255)
        w.write(f)
    w.release()
    return p


def test_fake_frames_change():
    c = camera.FakeCamera().start()
    a = c.frame()
    time.sleep(0.2)
    b = c.frame()
    assert a.size == camera.PREVIEW_SIZE
    assert np.asarray(a).tobytes() != np.asarray(b).tobytes()


def test_opencv_file_source_colors_and_loop(video):
    c = camera.open_camera("file:" + video)
    try:
        fr = c.frame()
        assert fr.mode == "RGB" and fr.size == (320, 240)
        r, g, b = np.asarray(fr)[100, 300]       # background: red must be RED in RGB
        assert r > 200 and g < 60 and b < 60
        time.sleep(2.0)                          # 30 frames at 25 fps: must wrap, not die
        c.frame()
    finally:
        c.stop()


def test_opencv_bad_source():
    with pytest.raises(camera.CameraError):
        camera.open_camera("file:/nonexistent.avi")
    with pytest.raises(camera.CameraError):
        camera.OpenCVCamera("bogus:1").start()


def test_list_cameras_always_has_fake():
    lst = camera.list_cameras()
    assert lst[0]["source"] == "fake"


def test_jpeg_and_mjpeg_stream():
    p = camera.Preview("fake")
    n = [0]

    def stop():
        n[0] += 1
        return n[0] > 3
    chunks = list(p.mjpeg(fps=100, stop=stop))
    assert len(chunks) == 3
    body = chunks[0].split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
    assert Image.open(io.BytesIO(body)).size[0] <= 640
    p.close()


def test_preview_retries_once_then_recovers():
    calls = []

    def opener(src):
        calls.append(src)
        if len(calls) == 1:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("x", opener=opener)
    assert p.frame().size and len(calls) == 2      # a busy camera is retried before giving up
    assert p.error == ""


def test_preview_error_reported_and_recovers():
    state = {"ok": False}

    def opener(src):
        if not state["ok"]:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("x", opener=opener)
    with pytest.raises(camera.CameraError):
        p.frame()
    assert "could not" in p.error
    state["ok"] = True
    assert p.frame().size
    assert p.error == ""


def test_windows_falls_back_to_another_camera_number(monkeypatch):
    monkeypatch.setattr(camera.sys, "platform", "win32")
    tried = []

    def opener(src):
        tried.append(src)
        if src != "index:1":
            raise camera.CameraError("no")
        return camera.FakeCamera()
    p = camera.Preview("index:0", opener=opener)
    assert p.frame().size
    assert p.note == "using Webcam 2 because Webcam 1 did not open"
    assert tried[:2] == ["index:0", "index:0"] and tried[-1] == "index:1"


def test_camera_list_is_cached_on_windows(monkeypatch):
    monkeypatch.setattr(camera.sys, "platform", "win32")
    monkeypatch.setattr(camera, "_WIN_CAMS", None)
    n = []
    monkeypatch.setattr(camera, "_probe_windows_cameras", lambda *a: n.append(1) or [{"source": "index:0", "label": "Webcam 1"}])
    assert [c["source"] for c in camera.list_cameras(busy=True)] == ["fake"]       # busy and never probed: nothing opened
    assert n == []
    assert len(camera.list_cameras()) == 2 and n == [1]
    camera.list_cameras(); camera.list_cameras(busy=True)
    assert n == [1]                                                            # cached, camera not disturbed
    camera.list_cameras(rescan=True)
    assert n == [1, 1]


def test_opencv_skips_black_start_frames(monkeypatch):
    import types
    import numpy as np

    class Cap:
        n = 0
        def __init__(self, *a): pass
        def isOpened(self): return True
        def set(self, *a): return True
        def release(self): pass
        def read(self):
            Cap.n += 1
            v = 0 if Cap.n <= 4 else 120          # a webcam waking up: black first frames
            return True, np.full((48, 64, 3), v, dtype="uint8")
    cv = types.SimpleNamespace(VideoCapture=Cap, CAP_PROP_FOURCC=6, CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4,
                               CAP_PROP_BUFFERSIZE=38, CAP_DSHOW=700, VideoWriter_fourcc=lambda *a: 1)
    monkeypatch.setitem(__import__("sys").modules, "cv2", cv)
    monkeypatch.setattr(camera.sys, "platform", "win32")
    cam = camera.OpenCVCamera("index:0").start()
    try:
        assert cam.latest.mean() > 100
    finally:
        cam.stop()


def test_preview_reap_and_switch():
    p = camera.Preview("fake", idle_close=0.05)
    p.frame()
    assert p.cam is not None
    time.sleep(0.1)
    p.reap()
    assert p.cam is None
    p.frame()
    p.set_source("fake")
    assert p.cam is not None               # same source: kept
    p.set_source("index:0")
    assert p.cam is None and p.source == "index:0"


def test_stuck_black_picture_makes_the_camera_reopen(monkeypatch):
    import types
    import numpy as np
    state = {"black": False, "opens": 0}

    class Cap:
        def __init__(self, *a): state["opens"] += 1
        def isOpened(self): return True
        def set(self, *a): return True
        def release(self): pass
        def read(self):
            time.sleep(0.001)
            v = 0 if (state["black"] and state["opens"] == 1) else 120
            return True, np.full((48, 64, 3), v, dtype="uint8")
    cv = types.SimpleNamespace(VideoCapture=Cap, CAP_PROP_FOURCC=6, CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4,
                               CAP_PROP_BUFFERSIZE=38, CAP_DSHOW=700, VideoWriter_fourcc=lambda *a: 1, cvtColor=lambda f, c: f, COLOR_BGR2RGB=4)
    monkeypatch.setitem(sys.modules, "cv2", cv)
    monkeypatch.setattr(camera.sys, "platform", "linux")
    p = camera.Preview("index:0")
    assert p.frame().size and state["opens"] == 1
    state["black"] = True                                  # the webcam freezes into black
    deadline = time.time() + 5
    with pytest.raises(camera.CameraError):
        while time.time() < deadline:
            p.frame(); time.sleep(0.01)
    assert p.black_restarts == 1
    assert p.frame().size and state["opens"] == 2          # next request opens it again and the picture is back
    p.close()


def test_keep_on_stops_the_idle_close():
    p = camera.Preview("fake", idle_close=0.01)
    p.keep_on = True
    p.frame()
    time.sleep(0.05)
    p.reap()
    assert p.cam is not None
    p.keep_on = False
    p.reap()
    assert p.cam is None


# ---- DSLR / mirrorless through gphoto2 (a fake gphoto2 program stands in for the camera) ----
def _fake_gphoto2(tmp_path, mode="stream"):
    import io as _io
    import stat
    from PIL import Image as _I
    buf = _io.BytesIO()
    _I.new("RGB", (320, 240), (30, 120, 200)).save(buf, "JPEG")
    (tmp_path / "frame.jpg").write_bytes(buf.getvalue())
    script = tmp_path / "gphoto2"
    script.write_text(f"""#!/usr/bin/env python3
import sys, time
mode = {mode!r}
if "--auto-detect" in sys.argv:
    print("Model                          Port")
    print("----------------------------------------------------------")
    if mode != "none":
        print("Canon EOS 600D                 usb:001,004")
    sys.exit(0)
if mode == "dead":
    sys.exit(1)
jpg = open({str(tmp_path / 'frame.jpg')!r}, "rb").read()
out = sys.stdout.buffer
out.write(b"garbage")                      # a half frame before the first real one
for _ in range(40):
    out.write(jpg); out.flush(); time.sleep(0.05)
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def test_gphoto_camera_streams_frames_and_stops(tmp_path):
    cam = camera.GPhotoCamera("gphoto:auto", binary=_fake_gphoto2(tmp_path)).start()
    try:
        im = cam.frame()
        assert im.size == (320, 240) and im.getpixel((10, 10))[2] > 150
    finally:
        cam.stop()
    assert cam.proc is None


def test_gphoto_camera_missing_program_or_dead_camera_gives_clear_error(tmp_path):
    with pytest.raises(camera.CameraError, match="not installed"):
        camera.GPhotoCamera("gphoto:auto", binary=str(tmp_path / "nope")).start()
    with pytest.raises(camera.CameraError, match="no live view|stopped sending"):
        camera.GPhotoCamera("gphoto:auto", binary=_fake_gphoto2(tmp_path, "dead")).start()


def test_gphoto_detect_lists_one_camera_or_none(tmp_path):
    found = camera.detect_gphoto(_fake_gphoto2(tmp_path))
    assert found == [{"source": "gphoto:auto", "label": "Camera with gphoto2: Canon EOS 600D"}]
    assert camera.detect_gphoto(_fake_gphoto2(tmp_path, "none")) == []
    assert camera.detect_gphoto(str(tmp_path / "missing")) == []


def test_settings_accept_gphoto_source():
    import settings as S
    assert S.validate_patch({"camera": {"source": "gphoto:auto"}}) == {"camera": {"source": "gphoto:auto"}}
    with pytest.raises(ValueError):
        S.validate_patch({"camera": {"source": "gphoto:../../x"}})
