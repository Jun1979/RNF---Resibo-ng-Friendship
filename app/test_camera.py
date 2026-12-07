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


def test_preview_error_reported_and_recovers():
    calls = []

    def opener(src):
        calls.append(src)
        if len(calls) == 1:
            raise camera.CameraError("camera could not be opened")
        return camera.FakeCamera()
    p = camera.Preview("x", opener=opener)
    with pytest.raises(camera.CameraError):
        p.frame()
    assert "could not" in p.error
    assert p.frame().size                   # next try opens fine
    assert p.error == ""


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
