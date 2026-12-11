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
    p.black_seconds = 0.3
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


# ------------------------------------------------------------------ self-repair (camera going black)
def _fake_cv(monkeypatch, read):
    import types

    class Cap:
        opens = 0
        released = []

        def __init__(self, *a):
            Cap.opens += 1
            self.n = Cap.opens
        def isOpened(self): return True
        def set(self, *a): return True
        def release(self): Cap.released.append(self.n)
        def read(self): return read(self)
    cv = types.SimpleNamespace(VideoCapture=Cap, CAP_PROP_FOURCC=6, CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4,
                               CAP_PROP_BUFFERSIZE=38, CAP_DSHOW=700, CAP_V4L2=200, VideoWriter_fourcc=lambda *a: 1,
                               cvtColor=lambda f, c: f, COLOR_BGR2RGB=4, CAP_PROP_POS_FRAMES=1)
    monkeypatch.setitem(sys.modules, "cv2", cv)
    monkeypatch.setattr(camera.sys, "platform", "linux")
    return Cap


def _noise(mean, spread, shape=(48, 64, 3)):
    rnd = np.random.default_rng(1)
    return np.clip(rnd.normal(mean, spread, shape), 0, 255).astype("uint8")


def test_dead_black_means_flat_and_dark_not_a_dark_room():
    assert camera.is_dead_black(np.zeros((48, 64, 3), "uint8"))
    assert camera.is_dead_black(_noise(5, 2))                      # a webcam "black": a little sensor noise
    assert not camera.is_dead_black(_noise(8, 25))                 # a dark room still has detail
    assert not camera.is_dead_black(np.full((48, 64, 3), 120, "uint8"))
    assert camera.is_dead_black(Image.new("RGB", (64, 48), (6, 6, 6)))
    assert not camera.is_dead_black(Image.fromarray(_noise(9, 30)))


def test_nearly_black_noisy_picture_now_restarts_the_camera(monkeypatch):
    """The old check only caught a perfectly black picture (below 1.5); a webcam's black has a little noise."""
    state = {"black": False}
    events = []
    Cap = _fake_cv(monkeypatch, lambda cap: (time.sleep(0.002), (True, _noise(5, 2) if state["black"] and cap.n == 1
                                                                     else np.full((48, 64, 3), 120, "uint8")))[1])
    p = camera.Preview("index:0")
    p.black_seconds = 0.3
    p.on_event = lambda k, t: events.append((k, t))
    assert p.frame().size and Cap.opens == 1
    state["black"] = True
    deadline = time.time() + 5
    with pytest.raises(camera.CameraError):
        while time.time() < deadline:
            p.frame(); time.sleep(0.01)
    assert p.fixing and p.black_restarts == 1
    assert p.frame().size and Cap.opens == 2 and not p.fixing        # reopened by itself, picture is back
    assert [k for k, _ in events] == ["camera_problem", "camera_fixed"]
    assert "black" in events[0][1] and "restarted by itself" in events[1][1]
    assert p.fixes == 1
    p.close()


def test_camera_that_stays_black_waits_longer_each_time(monkeypatch):
    _fake_cv(monkeypatch, lambda cap: (True, np.zeros((48, 64, 3), "uint8")))
    p = camera.Preview("index:0")
    p.black_seconds = 0.2
    with pytest.raises(camera.CameraError):
        deadline = time.time() + 5
        while time.time() < deadline:
            p.frame(); time.sleep(0.01)
    assert p.black_streak == 1 and p.next_try > time.monotonic()   # opened black from the start: wait before the next try
    p.next_try = 0                                         # ... the wait is over
    p.frame()                                              # opens again (still black)
    with pytest.raises(camera.CameraError):
        deadline = time.time() + 5
        while time.time() < deadline:
            p.frame(); time.sleep(0.01)
    assert p.black_streak >= 2 and p.next_try > time.monotonic()
    t = time.monotonic()
    with pytest.raises(camera.CameraError):
        p.frame()                                          # waiting: no new open right away (a covered lens, a dark shop)
    assert time.monotonic() - t < 0.5 and p.cam is None
    p.close()


def test_live_view_stays_open_while_the_camera_restarts():
    calls = {"n": 0}

    def opener(src):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("x", opener=opener)
    chunks = []

    def stop():
        return len(chunks) >= 3
    for c in p.mjpeg(fps=50, stop=stop):
        chunks.append(c)
    grey = camera.Preview._waiting_jpeg()
    assert grey in chunks[0]                       # grey picture while the camera is not there
    assert grey not in chunks[-1]                  # then the real picture, in the same stream
    p.close()


def test_live_view_ends_on_error_when_self_repair_is_off():
    def opener(src):
        raise camera.CameraError("camera could not be opened")
    p = camera.Preview("x", opener=opener)
    p.auto_fix = False
    assert list(p.mjpeg(fps=50, stop=lambda: False)) == []


def test_moved_camera_is_found_again_by_name(monkeypatch):
    events = []
    monkeypatch.setattr(camera.sys, "platform", "linux")
    cams = [{"source": "fake", "label": "Test pattern"}, {"source": "dev:/dev/video0", "label": "USB Webcam C270 (video0)"}]
    monkeypatch.setattr(camera, "list_cameras", lambda rescan=False, busy=False: list(cams))
    alive = {"dev:/dev/video0"}

    def opener(src):
        if src not in alive:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("dev:/dev/video0", opener=opener)
    p.on_event = lambda k, t: events.append((k, t))
    assert p.frame().size and p.name == "USB Webcam C270"
    # unplugged and back: the same webcam is now /dev/video2
    alive.clear(); alive.add("dev:/dev/video2")
    cams[1] = {"source": "dev:/dev/video2", "label": "USB Webcam C270 (video2)"}
    p._lost("camera stopped responding (unplugged or asleep?)")
    assert p.frame().size and p.active == "dev:/dev/video2"
    assert [k for k, _ in events] == ["camera_problem", "camera_switched", "camera_fixed"]
    assert p.source == "dev:/dev/video0"            # the owner's setting is not changed
    p.close()


def test_second_try_looks_for_cameras_again_like_the_owner_button(monkeypatch):
    scans = []
    monkeypatch.setattr(camera, "list_cameras", lambda rescan=False, busy=False: scans.append(rescan) or [])
    state = {"ok": False}

    def opener(src):
        if not state["ok"]:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("dev:/dev/video9", opener=opener)
    for _ in range(2):
        with pytest.raises(camera.CameraError):
            p.frame()
    assert True in scans                           # the rescan ran with the camera closed
    state["ok"] = True
    assert p.frame().size and not p.fixing


def test_stuck_driver_is_not_released_while_it_is_still_reading(monkeypatch):
    import threading
    gate = threading.Event()
    reading = {"now": False}

    def read(cap):
        if cap.n == 1 and reading.get("stick"):
            reading["now"] = True
            gate.wait(10)                          # the driver hangs inside read()
            reading["now"] = False
        time.sleep(0.002)
        return True, np.full((48, 64, 3), 120, "uint8")
    Cap = _fake_cv(monkeypatch, read)
    cam = camera.OpenCVCamera("index:0").start()
    reading["stick"] = True
    time.sleep(0.1)
    assert reading["now"]
    t = time.monotonic()
    cam.stop()                                     # must not block the booth, and must not release during read()
    assert time.monotonic() - t < 3
    assert Cap.released == []
    gate.set()
    deadline = time.time() + 3
    while not Cap.released and time.time() < deadline:
        time.sleep(0.02)
    assert Cap.released == [1]                     # released once read() returned


def test_tick_notices_a_dead_camera_and_reopens_it_in_the_background(monkeypatch):
    events = []
    p = camera.Preview("fake")
    p.keep_on = True
    p.on_event = lambda k, t: events.append(k)
    p.frame()
    p.cam.error = "camera stopped responding (unplugged or asleep?)"
    p.tick()
    assert p.fixing
    deadline = time.time() + 3
    while p.fixing and time.time() < deadline:
        p.tick(); time.sleep(0.05)
    assert not p.fixing and p.cam is not None
    assert events == ["camera_problem", "camera_fixed"]
    p.close()
