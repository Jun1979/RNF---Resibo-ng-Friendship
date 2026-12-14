"""Camera picture direction (setting camera_orientation): a webcam that sends its picture upside down or on its side
is turned right before the live view, the photo, the print and the admin snapshot use it. Default: not turned."""
import os
import sys

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import camera  # noqa: E402
import humor as H  # noqa: E402
from settings import DEFAULTS, Settings  # noqa: E402

W, H_ = 320, 240
RED, BLUE, GREEN, WHITE = (220, 30, 30), (30, 30, 220), (30, 200, 30), (250, 250, 250)


def upright() -> Image.Image:
    """A dummy 'person' picture: red sky on top, blue floor at the bottom, a green mark in the top-left corner."""
    im = Image.new("RGB", (W, H_), RED)
    im.paste(BLUE, (0, H_ // 2, W, H_))
    im.paste(GREEN, (0, 0, 40, 40))
    im.paste(WHITE, (W - 40, H_ - 40, W, H_))
    return im


def sent_as(how: str) -> Image.Image:
    """What a badly mounted or badly read webcam sends."""
    im = upright()
    return {"none": im,
            "rot180": im.transpose(Image.Transpose.ROTATE_180),
            "flipv": im.transpose(Image.Transpose.FLIP_TOP_BOTTOM),
            "rot90": im.transpose(Image.Transpose.ROTATE_90),          # camera on its side (turned left)
            "rot270": im.transpose(Image.Transpose.ROTATE_270)}[how]


def px(im, x, y):
    return tuple(int(c) for c in np.asarray(im.convert("RGB"))[y, x])


def assert_upright(im):
    assert im.size == (W, H_)
    assert px(im, 10, 10) == GREEN                    # mark still top-left (not mirrored, not upside down)
    assert px(im, W // 2, 60) == RED                   # sky on top
    assert px(im, W // 2, H_ - 60) == BLUE             # floor at the bottom
    assert px(im, W - 10, H_ - 10) == WHITE


class StubCam:
    """A camera that always sends the same picture (a dummy frame, no hardware)."""
    kind = "stub"
    good = True

    def __init__(self, img):
        self.img = img

    def start(self):
        return self

    def stop(self):
        pass

    def frame(self):
        return self.img.copy()


def test_default_is_not_turned():
    assert DEFAULTS["camera_orientation"] == "none"
    assert camera.orient(upright(), "none").tobytes() == upright().tobytes()
    assert camera.orient(upright(), "").tobytes() == upright().tobytes()
    assert camera.orient(upright(), "something else").tobytes() == upright().tobytes()


@pytest.mark.parametrize("how", ["none", "rot180", "flipv", "rot90", "rot270"])
def test_each_choice_turns_its_camera_right_side_up(how):
    assert_upright(camera.orient(sent_as(how), how))


def test_wrong_choice_is_visibly_wrong():
    """A plain upright camera with 'upside down' chosen comes out upside down (so the snapshot shows the mistake)."""
    out = camera.orient(upright(), "rot180")
    assert px(out, W // 2, 60) == BLUE


@pytest.mark.parametrize("how", ["none", "rot180", "flipv", "rot90", "rot270"])
def test_preview_frames_and_live_view_are_turned(how):
    p = camera.Preview("stub", opener=lambda src: StubCam(sent_as(how)))
    p.orientation = how
    assert_upright(p.frame())
    chunk = next(p.mjpeg(stop=lambda: False))             # the live view (MJPEG) uses the same turned picture
    jpg = chunk.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
    import io
    live = Image.open(io.BytesIO(jpg)).convert("RGB")
    assert live.size == (W, H_)
    assert np.abs(np.asarray(live, int)[60, W // 2] - RED).max() < 40
    assert np.abs(np.asarray(live, int)[H_ - 60, W // 2] - BLUE).max() < 40
    p.close()


def test_settings_accept_only_known_choices(tmp_path):
    s = Settings(tmp_path)
    for v in ("rot180", "flipv", "rot90", "rot270", "none"):
        s.update({"camera_orientation": v})
        assert Settings(tmp_path).get()["camera_orientation"] == v
    for bad in (180, "180", "ROT180", None, True, ["rot180"], {"a": 1}, "../x"):
        with pytest.raises(ValueError):
            s.update({"camera_orientation": bad})
    assert s.get()["camera_orientation"] == "none"


def _booth(tmp_path, img):
    st = Settings(tmp_path)
    st.update({"photo_enhance": False})         # these tests check direction by exact colours; enhance has its own tests
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), sync_print=True,
                camera_opener=lambda src: StubCam(img), rng=__import__("random").Random(3))
    return b, st


@pytest.mark.parametrize("mirror", [True, False])
def test_photo_from_upside_down_camera_comes_out_right(tmp_path, mirror):
    b, st = _booth(tmp_path, sent_as("rot180"))
    try:
        st.update({"camera_orientation": "rot180", "mirror": mirror, "mirror_output": False})
        b.apply_settings()
        assert b.preview.orientation == "rot180"
        b.start()
        b.set_people(1)
        b.capture()
        assert_upright(b.photo)                       # the review picture, print and digital copy start from this
        b.print()
        assert b.public_state()["last_print_ok"]
    finally:
        b.close()


def test_upright_camera_with_default_setting_is_unchanged(tmp_path):
    b, st = _booth(tmp_path, upright())
    try:
        assert b.preview.orientation == "none"
        b.start()
        b.set_people(1)
        b.capture()
        assert_upright(b.photo)
    finally:
        b.close()


def test_setting_survives_a_restart(tmp_path):
    st = Settings(tmp_path)
    st.update({"camera_orientation": "flipv"})
    b = B.Booth(tmp_path, Settings(tmp_path), H.CustomStore(tmp_path / "h.json"),
                camera_opener=lambda src: StubCam(sent_as("flipv")))
    try:
        assert b.preview.orientation == "flipv"
        assert_upright(b.preview.frame())
    finally:
        b.close()


def test_admin_tap_saves_and_snapshot_is_turned(tmp_path):
    """The Admin > Camera buttons save camera_orientation through the settings API; the snapshot then comes out right."""
    import http.client
    import io
    import json
    import threading
    import kiosk as K
    app = K.App(tmp_path, pin_iterations=1000, start_copy=False)
    app.booth.preview.opener = lambda src: StubCam(sent_as("rot180"))
    srv = K.create_server(app, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tok = app.auth.set_pin("482915") or app.auth.login("482915")
    port = srv.server_address[1]

    def call(method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Host": f"127.0.0.1:{port}", "X-RNF-Token": tok}
        if body is not None:
            h.update({"Content-Type": "application/json", "X-RNF": "1"})
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data
    try:
        code, _ = call("POST", "/api/admin/settings", {"camera_orientation": "sideways"})
        assert code == 400
        code, data = call("POST", "/api/admin/settings", {"camera_orientation": "rot180"})
        assert code == 200 and json.loads(data)["settings"]["camera_orientation"] == "rot180"
        code, jpg = call("GET", "/api/admin/camera.jpg")
        assert code == 200
        snap = Image.open(io.BytesIO(jpg)).convert("RGB")
        a = np.asarray(snap, int)
        assert np.abs(a[60, W // 2] - RED).max() < 40 and np.abs(a[H_ - 60, W // 2] - BLUE).max() < 40
    finally:
        srv.shutdown()
        srv.server_close()
        app.close()
