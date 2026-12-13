"""Video Guestbook: the video store, the ffmpeg step, the booth's video turn, prices, the phone page and the upload."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import camera  # noqa: E402
import copy_share  # noqa: E402
import humor as H  # noqa: E402
import kiosk as K  # noqa: E402
import videoshare as V  # noqa: E402
from settings import Settings, validate_patch  # noqa: E402

FAKE_MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes(range(256)) * 40
FAKE_WEBM = b"\x1a\x45\xdf\xa3" + bytes(range(256)) * 40


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(scope="module")
def real_webm(tmp_path_factory):
    """A real 3-second WebM with picture and sound, like the one Chromium records (VP8 + Opus)."""
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("ffmpeg is not installed here")
    out = tmp_path_factory.mktemp("vid") / "greeting.webm"
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=24",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3",
                        "-c:v", "libvpx", "-b:v", "1M", "-c:a", "libopus", str(out)], capture_output=True, timeout=120)
    if r.returncode != 0:
        pytest.skip("this ffmpeg cannot make a WebM: " + r.stderr.decode()[-200:])
    return out.read_bytes()


# ------------------------------------------------------------------ videoshare
def test_sniff_and_limits():
    assert V.sniff(FAKE_MP4) == "mp4" and V.sniff(FAKE_WEBM) == "webm"
    assert V.sniff(b"<html>hello there</html>") is None and V.sniff(b"\x1a\x45") is None
    assert V.sniff(b"\x89PNG\r\n\x1a\n" + b"0" * 30) is None
    assert V.max_bytes(20) == 34_000_000 and V.max_bytes(60) == V.MAX_HARD


def test_parse_range():
    assert V.parse_range(None, 100) is None
    assert V.parse_range("bytes=0-", 100) == (0, 99)
    assert V.parse_range("bytes=10-19", 100) == (10, 19)
    assert V.parse_range("bytes=90-500", 100) == (90, 99)
    assert V.parse_range("bytes=-10", 100) == (90, 99)
    assert V.parse_range("bytes=100-", 100) == "bad"
    assert V.parse_range("bytes=5-2", 100) == "bad"
    assert V.parse_range("bytes=0-1,4-5", 100) is None and V.parse_range("items=0-1", 100) is None


def test_store_expiry_downloads_and_limits():
    clk = Clock()
    st = V.VideoStore(max_items=2, clock=clk)
    st.set_limits(2)
    t = st.add(FAKE_MP4, "mp4", 60)
    assert len(t) == 24 and st.exists(t) and st.info(t) == (len(FAKE_MP4), "mp4") and st.remaining(t) == 60
    assert st.get(t)[1] == "mp4" and st.downloads_left(t) == 2           # playing on the page is free
    assert st.get(t, count=True) and st.get(t, count=True) and st.downloads_left(t) == 0
    assert st.get(t, count=True) is None                                   # third download refused
    assert st.get(t) is not None                                           # but the page still plays it
    clk.t += 61
    assert not st.exists(t) and st.get(t) is None                          # link over
    a, b2, c = (st.add(FAKE_MP4, "mp4", 60) for _ in range(3))
    assert not st.exists(a) and st.exists(b2) and st.exists(c)            # oldest dropped (2 kept)
    with pytest.raises(ValueError):
        st.add(b"<html>" + b"x" * 100, "mp4", 60)
    with pytest.raises(ValueError):
        st.add(FAKE_WEBM, "mp4", 60)                                       # kind must match the bytes
    st.revoke(c)
    assert not st.exists(c)
    st.clear()
    assert st.count() == 0


def test_to_mp4_without_ffmpeg_or_ram_folder_keeps_the_recording(tmp_path):
    out = V.to_mp4(FAKE_WEBM, "webm", 20, ffmpeg=None, tmp=str(tmp_path)) if not shutil.which("ffmpeg") else None
    if out:
        assert out[0] == FAKE_WEBM and "not installed" in out[2]
    data, kind, note = V.to_mp4(FAKE_WEBM, "webm", 20, ffmpeg="/nonexistent/ffmpeg", tmp=str(tmp_path))
    assert data == FAKE_WEBM and kind == "webm" and "could not run" in note


def test_convert_args_are_fixed():
    a = V.convert_args("ffmpeg", "/r/in.webm", "/r/out.mp4", "webm", 20)
    assert a[a.index("-t") + 1] == "21" and "libx264" in a and "+faststart" in a and a[-1] == "/r/out.mp4"
    m = V.convert_args("ffmpeg", "/r/in.mp4", "/r/out.mp4", "mp4", 20)
    assert m[m.index("-c:v") + 1] == "copy" and m[m.index("-c:a") + 1] == "aac"


def test_real_webm_becomes_phone_mp4_and_is_trimmed(real_webm, tmp_path):
    data, kind, note = V.to_mp4(real_webm, "webm", 2, tmp=str(tmp_path))
    assert kind == "mp4" and note == "" and V.sniff(data) == "mp4"
    assert data[:200].find(b"moov") != -1 or data.find(b"moov") < data.find(b"mdat")      # faststart: index first
    assert list(tmp_path.iterdir()) == []                                  # temp folder removed
    probe = shutil.which("ffprobe")
    if probe:
        f = tmp_path / "x.mp4"
        f.write_bytes(data)
        r = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration:stream=codec_name",
                            "-of", "json", str(f)], capture_output=True, text=True)
        info = json.loads(r.stdout)
        codecs = sorted(s["codec_name"] for s in info["streams"])
        assert codecs == ["aac", "h264"]
        assert float(info["format"]["duration"]) <= 3.2                    # cut at seconds + 1


def test_bad_bytes_fall_back(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed here")
    data, kind, note = V.to_mp4(FAKE_WEBM, "webm", 20, tmp=str(tmp_path))
    assert data == FAKE_WEBM and kind == "webm" and note.startswith("ffmpeg could not convert")


# ------------------------------------------------------------------ settings
def test_video_settings_validation():
    assert validate_patch({"video_enabled": True, "video_price": -1, "video_seconds": 20,
                           "video_qr_seconds": 120, "video_prompt": "  Say  hi  "})["video_prompt"] == "Say hi"
    for bad in ({"video_price": -2}, {"video_price": 1001}, {"video_seconds": 4}, {"video_seconds": 61},
                {"video_qr_seconds": 29}, {"video_prompt": "x" * 121}, {"video_enabled": "yes"},
                {"video_prompt": "a\x00b"}):
        with pytest.raises(ValueError):
            validate_patch(bad)


# ------------------------------------------------------------------ booth
class FakeCam:
    def __init__(self):
        self.stopped = False

    def frame(self):
        from PIL import Image
        return Image.new("RGB", (64, 48), (120, 120, 120))

    def stop(self):
        self.stopped = True


@pytest.fixture()
def env(tmp_path):
    clk = Clock()
    st = Settings(tmp_path)
    cams = []

    def opener(src):
        c = FakeCam()
        cams.append(c)
        return c
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"), clock=clk, sync_print=True,
                rng=__import__("random").Random(1), camera_opener=opener)
    b.cams = cams
    st.update({"video_enabled": True})
    yield b, st, clk, tmp_path
    b.close()


def video_turn(b, data=FAKE_MP4):
    b.start("video")
    b.set_mode("video")
    assert b.public_state()["state"] == "video"
    b.video_upload(data)


def test_tile_privacy_and_free_turn_to_qr(env):
    b, st, clk, d = env
    s = b.public_state()
    assert s["modes"] == ["friendship", "video"] and s["mode_can"]["video"]
    assert any("Video Guestbook" in p and "20 seconds" in p for p in b.privacy_paragraphs())
    b.preview.frame()                                   # the booth holds the camera (keep_on / robot)
    b.start("video")
    assert b.public_state()["state"] == "mode"          # the notice / mode screen comes first, as for photos
    b.set_mode("video")
    s = b.public_state()
    assert s["state"] == "video" and s["video"]["seconds"] == 20 and s["video"]["qr_seconds"] == 120
    assert not s["stickers_on"] and not s["smart_roast"]
    assert b.preview.paused and b.cams[0].stopped        # camera lent to the touch screen
    with pytest.raises(camera.CameraError):
        b.preview.frame()
    assert b.preview.error == ""                         # not reported as a camera problem
    b.video_upload(FAKE_MP4)
    s = b.public_state()
    assert s["state"] == "done" and s["copy_ready"] and s["copy_left"] == 120
    assert not b.preview.paused                          # camera given back
    url = b.copy_url()
    assert url.startswith("http://10.42.0.1:8080/v/") and len(url.rsplit("/", 1)[1]) == 24
    assert b.counters.snapshot()["videos"] == 1 and b.paid == 0
    assert not (d / "photos").exists()
    clk.t += 121
    b.tick()
    assert b.public_state()["state"] == "idle" and b.videos.count() == 0      # QR time over: wiped


def test_done_on_qr_screen_wipes_the_video(env):
    b, st, clk, d = env
    video_turn(b)
    tok = b.token
    assert b.videos.exists(tok)
    b.end()
    assert not b.videos.exists(tok) and b.public_state()["state"] == "idle" and b.copy_url() is None


def test_bad_or_big_upload_is_refused(env):
    b, st, clk, d = env
    b.start("video")
    b.set_mode("video")
    with pytest.raises(B.BoothError, match="did not record"):
        b.video_upload(b"<script>alert(1)</script>" * 4)
    with pytest.raises(B.BoothError, match="too big"):
        b.video_upload(FAKE_MP4[:20] + b"0" * (V.max_bytes(20) + 1))
    assert b.public_state()["state"] == "video" and "too big" in b.video_error
    with pytest.raises(B.BoothError):
        b.start()                                        # still busy
    b.end()
    with pytest.raises(B.BoothError, match="Not now"):
        b.video_upload(FAKE_MP4)                         # no upload outside the record screen


def test_slow_save_goes_back_to_record_screen(env, monkeypatch):
    b, st, clk, d = env
    b.sync_print = False
    gate = threading.Event()
    real = V.to_mp4

    def slow(*a, **k):
        gate.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(V, "to_mp4", slow)
    b.start("video")
    b.set_mode("video")
    b.video_upload(FAKE_MP4)
    s = b.public_state()
    assert s["state"] == "video_save" and s["video"]["saving"]
    clk.t += B.VIDEO_SAVE_MAX + 1
    b.tick()
    s = b.public_state()
    assert s["state"] == "video" and "too long" in s["error"]
    gate.set()
    time.sleep(0.5)
    assert b.public_state()["state"] == "video" and b.videos.count() == 0     # the late video is dropped


def test_saving_is_not_ended_by_idle_timer(env, monkeypatch):
    b, st, clk, d = env
    b.sync_print = False
    gate = threading.Event()
    monkeypatch.setattr(V, "to_mp4", lambda data, kind, sec: (gate.wait(5), (data, kind, ""))[1])
    b.start("video")
    b.set_mode("video")
    b.video_upload(FAKE_MP4)
    clk.t += st.get()["idle_seconds"] + 5
    b.tick()
    assert b.public_state()["state"] == "video_save"
    gate.set()
    for _ in range(50):
        if b.public_state()["state"] == "done":
            break
        time.sleep(0.05)
    assert b.public_state()["state"] == "done"


def test_idle_on_record_screen_ends_and_returns_credit(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 30})
    b.coin.give_back(30)
    b.start("video")
    b.set_mode("video")
    clk.t += st.get()["idle_seconds"] + 1
    b.tick()
    s = b.public_state()
    assert s["state"] == "idle" and s["credit"] == 30 and not b.preview.paused


def test_prices_same_free_and_own(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 30})
    s = b.public_state()
    assert s["prices"] == {"friendship": 30, "video": 30} and not s["mode_can"]["video"]
    st.update({"video_price": 0})
    s = b.public_state()
    assert s["prices"]["video"] == 0 and s["mode_can"]["video"] and not s["mode_can"]["friendship"]
    video_turn(b)                                        # free: no coins needed
    assert b.public_state()["state"] == "done" and b.paid == 0
    b.end()
    st.update({"video_price": 50})
    b.coin.give_back(30)
    s = b.public_state()
    assert s["mode_can"]["friendship"] and not s["mode_can"]["video"]
    with pytest.raises(B.BoothError, match="Insert P50"):
        b.start("video")
    b.coin.give_back(20)
    b.start("video")
    assert b.paid == 50 and b.public_state()["credit"] == 0
    b.end()                                              # cancel on the notice: all 50 back
    assert b.public_state()["credit"] == 50


def test_mode_screen_takes_or_gives_back_the_difference(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 30, "video_price": 10})
    b.coin.give_back(30)
    b.start()                                            # no tile given: photo price
    assert b.paid == 30
    b.set_mode("video")
    assert b.paid == 10 and b.public_state()["credit"] == 20
    b.end()
    assert b.public_state()["credit"] == 30
    st.update({"video_price": 50})
    b.start()
    with pytest.raises(B.BoothError, match="Insert P20 more"):
        b.set_mode("video")
    assert b.public_state()["state"] == "mode"
    b.set_mode("friendship")
    assert b.paid == 30


def test_qr_payment_uses_the_video_price(env):
    b, st, clk, d = env
    st.update({"require_coin": True, "price_pesos": 30, "video_price": 50, "qr_enabled": True, "qr_provider": "simulate"})
    b.coin.give_back(20)
    s = b.public_state()
    assert s["mode_qr"]["video"] and s["mode_qr"]["friendship"]
    b.pay_qr("video")
    s = b.public_state()
    assert s["pay"]["amount"] == 30 and s["pay"]["price"] == 50
    assert b.qr_simulate_paid() == 30
    clk.t += B.PAID_SHOW
    b.tick()
    s = b.public_state()
    assert s["state"] == "mode" and b.paid == 50 and s["credit"] == 0
    b.set_mode("video")
    b.video_upload(FAKE_MP4)
    assert b.public_state()["state"] == "done"


def test_video_off_hides_the_tile(env):
    b, st, clk, d = env
    st.update({"video_enabled": False})
    assert b.public_state()["modes"] == ["friendship"]
    with pytest.raises(B.BoothError):
        b.start("video") or b.set_mode("video")


# ------------------------------------------------------------------ phone page (share server)
@pytest.fixture()
def share():
    clk = Clock()
    videos = V.VideoStore(clock=clk)
    videos.set_limits(2)
    srv = copy_share.create_copy_server(copy_share.CopyStore(), "127.0.0.1", 0, videos=videos)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield videos, srv.server_address[1], clk
    srv.shutdown()
    srv.server_close()


def get(port, path, headers=None, method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, body


def test_phone_page_play_range_save_and_expiry(share):
    videos, port, clk = share
    t = videos.add(FAKE_MP4, "mp4", 120)
    code, h, body = get(port, f"/v/{t}")
    assert code == 200 and b"<video" in body and f"/v/{t}/save".encode() in body
    assert "media-src 'self'" in h["content-security-policy"] and h["cache-control"] == "no-store"
    code, h, body = get(port, f"/v/{t}/play", {"Range": "bytes=0-99"})
    assert code == 206 and body == FAKE_MP4[:100] and h["content-range"] == f"bytes 0-99/{len(FAKE_MP4)}"
    assert h["content-type"] == "video/mp4" and h["accept-ranges"] == "bytes"
    code, h, body = get(port, f"/v/{t}/play", {"Range": f"bytes={len(FAKE_MP4)}-"})
    assert code == 416
    for _ in range(5):
        assert get(port, f"/v/{t}/play")[0] == 200       # playing does not use up downloads
    code, h, body = get(port, f"/v/{t}/save")
    assert code == 200 and body == FAKE_MP4 and "attachment" in h["content-disposition"]
    assert get(port, f"/v/{t}/save", {"Range": "bytes=100-"})[0] == 206     # rest of the same download: free
    assert get(port, f"/v/{t}/save")[0] == 200
    assert get(port, f"/v/{t}/save")[0] == 410           # limit of 2 used up
    assert get(port, f"/v/{t}")[0] == 200
    clk.t += 121
    assert get(port, f"/v/{t}")[0] == 404 and get(port, f"/v/{t}/play")[0] == 404


def test_phone_page_refuses_bad_links_and_writes(share):
    videos, port, clk = share
    t = videos.add(FAKE_WEBM, "webm", 120)
    assert get(port, "/v/short")[0] == 404
    assert get(port, "/v/" + "A" * 24)[0] == 404
    assert get(port, f"/v/{t}/../../etc/passwd")[0] == 404
    assert get(port, f"/v/{t}/other")[0] == 404
    assert get(port, f"/v/{t}", method="POST")[0] == 405
    code, h, body = get(port, f"/v/{t}/play")
    assert code == 200 and h["content-type"] == "video/webm"
    code, h, body = get(port, f"/v/{t}/save", method="HEAD")
    assert code == 200 and body == b"" and videos.downloads_left(t) == 2   # HEAD does not count


def test_share_server_without_videos_has_no_video_pages():
    srv = copy_share.create_copy_server(copy_share.CopyStore(), "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert get(srv.server_address[1], "/v/" + "A" * 24)[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ kiosk server
class KCtx:
    def __init__(self, tmp_path):
        self.app = K.App(tmp_path, pin_iterations=1000, start_copy=False, sync_print=True)
        self.srv = K.create_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def call(self, path, body=b"", headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        c.request("POST", path, body=body, headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        return r.status, out

    def post(self, name, body=None):
        code, out = self.call("/api/kiosk/" + name, json.dumps(body or {}).encode(), {"X-RNF": "1"})
        return code, json.loads(out)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.app.close()


@pytest.fixture()
def kctx(tmp_path):
    c = KCtx(tmp_path)
    c.app.settings.update({"video_enabled": True, "copy_wifi_qr": True})
    yield c
    c.close()


def test_kiosk_upload_flow_and_qr(kctx):
    code, s = kctx.post("start", {"mode": "video"})
    assert code == 200 and s["state"] == "mode"
    code, s = kctx.post("mode", {"mode": "video"})
    assert code == 200 and s["state"] == "video"
    code, out = kctx.call("/api/kiosk/video_upload", FAKE_MP4)                       # no X-RNF header
    assert code == 403
    code, out = kctx.call("/api/kiosk/video_upload", FAKE_MP4, {"X-RNF": "1"}, host="evil.example:80")
    assert code in (400, 403)
    code, out = kctx.call("/api/kiosk/video_upload", FAKE_MP4, {"X-RNF": "1", "Content-Type": "video/mp4"})
    s = json.loads(out)
    assert code == 200 and s["state"] == "done" and s["copy_ready"]
    assert kctx.app.qr_png("url").startswith(b"\x89PNG") and kctx.app.qr_png("wifi").startswith(b"\x89PNG")
    adm = kctx.app.admin_state()
    assert adm["video"]["waiting"] == 1 and adm["video"]["made"] == 1
    code, s = kctx.post("end")
    assert s["state"] == "idle" and kctx.app.video_store.count() == 0


def test_kiosk_upload_too_big_and_problem_note(kctx):
    kctx.post("start", {"mode": "video"})
    kctx.post("mode", {"mode": "video"})
    c = http.client.HTTPConnection("127.0.0.1", kctx.port, timeout=10)
    c.putrequest("POST", "/api/kiosk/video_upload", skip_host=True)
    c.putheader("Host", f"127.0.0.1:{kctx.port}")
    c.putheader("X-RNF", "1")
    c.putheader("Content-Length", str(V.max_bytes(20) + 1))
    c.endheaders()
    r = c.getresponse()
    assert r.status == 413
    c.close()
    code, s = kctx.post("video_problem", {"msg": "NotAllowedError: Permission denied"})
    assert code == 200 and "Permission denied" in kctx.app.admin_state()["video"]["last_error"]
    assert kctx.app.booth.public_state()["state"] == "video"


def test_copy_runner_starts_for_video_alone(tmp_path):
    app = K.App(tmp_path, pin_iterations=1000, start_copy=False)
    try:
        app.settings.update({"copy_enabled": False, "video_enabled": True, "copy_port": 18093})
        r = K.CopyRunner(app.settings, app.copy_store, bind_host="127.0.0.1", videos=app.video_store)
        r.step()
        assert r.srv is not None and r.bound_port == 18093
        t = app.video_store.add(FAKE_MP4, "mp4", 60)
        assert get(18093, f"/v/{t}")[0] == 200
        app.settings.update({"video_enabled": False})
        r.step()
        assert r.srv is None
        r._close()
    finally:
        app.close()


def test_kiosk_page_allows_camera_media():
    assert "media-src 'self' blob: mediastream:" in K.CSP


def test_browser_mp4_keeps_picture_and_gets_aac_sound(tmp_path):
    """Chromium may record MP4 (H.264) with Opus sound: the picture is kept as it is, the sound becomes AAC."""
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("ffmpeg is not installed here")
    src = tmp_path / "rec.mp4"
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24",
                        "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000", "-t", "2", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "libopus", "-strict", "-2", str(src)], capture_output=True, timeout=120)
    if r.returncode != 0:
        pytest.skip("this ffmpeg cannot make the sample: " + r.stderr.decode()[-200:])
    ram = tmp_path / "ram"
    ram.mkdir()
    data, kind, note = V.to_mp4(src.read_bytes(), "mp4", 20, tmp=str(ram))
    assert kind == "mp4" and note == "" and V.sniff(data) == "mp4"
    probe = shutil.which("ffprobe")
    if probe:
        out = tmp_path / "out.mp4"
        out.write_bytes(data)
        r = subprocess.run([probe, "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", str(out)],
                           capture_output=True, text=True)
        assert sorted(s["codec_name"] for s in json.loads(r.stdout)["streams"]) == ["aac", "h264"]
