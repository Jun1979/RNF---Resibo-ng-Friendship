"""Idle screen robot (walk-up detection, greetings) and the robot buddy for solo photos."""
import base64
import io
import os
import random
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import receipt as R  # noqa: E402
import robot as RB  # noqa: E402
import settings as S  # noqa: E402
from settings import Settings  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def scene(person=None, light=0, noise=0, seed=0):
    """A fake shop scene, 320 x 240. person = (x, y, w, h) block in the picture (a dark shape)."""
    rng = np.random.default_rng(seed)
    a = np.zeros((240, 320, 3), np.float32)
    a[:, :] = (150, 140, 130)
    a[150:, :] = (90, 80, 70)                     # floor
    a[40:120, 30:110] = (200, 190, 60)            # a poster
    if person:
        x, y, w, h = person
        a[y:y + h, x:x + w] = (40, 30, 35)
    a += light
    if noise:
        a += rng.normal(0, noise, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def feed(w, clk, img, n=1, dt=0.2, sens=50, lines=("Hi!", "Hello!", "Tara!")):
    out = None
    for _ in range(n):
        clk.t += dt
        out = w.step(img, sens, list(lines))
    return out


# ------------------------------------------------------------------ watcher
def test_empty_scene_stays_asleep_and_noise_does_not_count():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(1))
    for i in range(40):
        r = feed(w, clk, scene(noise=6, seed=i))
    assert not r["seen"] and r["seq"] == 0 and r["line"] == ""


def test_brightness_change_alone_is_not_a_person():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(1))
    feed(w, clk, scene(), 5)
    r = feed(w, clk, scene(light=35), 5)            # the webcam's auto exposure jumps
    assert not r["seen"] and r["seq"] == 0


def test_walk_up_greets_once_and_looks_toward_the_person():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(2))
    feed(w, clk, scene(), 10)
    r = feed(w, clk, scene(person=(20, 40, 70, 190)), 1)
    assert not r["seen"]                             # one look is not enough (could be a flicker)
    r = feed(w, clk, scene(person=(22, 40, 70, 190)), 1)
    assert r["seen"] and r["mood"] == "greet" and r["seq"] == 1 and r["line"] in ("Hi!", "Hello!", "Tara!")
    # person on the LEFT of the camera picture = on the customer's RIGHT side of the screen (camera faces them)
    assert r["x"] > 0.5
    assert 0 < r["near"] <= 1
    r = feed(w, clk, scene(person=(24, 40, 70, 190)), 10)
    assert r["seq"] == 1                             # not every look gets a new line


def test_person_on_the_other_side_mirrors_the_gaze():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(2))
    feed(w, clk, scene(), 10)
    r = feed(w, clk, scene(person=(230, 40, 70, 190)), 3)
    assert r["seen"] and r["x"] < -0.5


def test_new_line_while_the_person_stays_and_at_most_three():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(3))
    feed(w, clk, scene(), 10)
    seqs = []
    for i in range(300):                             # 60 s, the person sways a little
        r = feed(w, clk, scene(person=(100 + (i % 10) * 4, 40, 80, 190)))
        seqs.append(r["seq"])
    assert seqs[-1] == 3
    lines = set()
    w2 = RB.Watcher(clock=clk, rng=random.Random(3))
    w2._say(["A", "B"], "greet")
    first = w2.line
    w2._say(["A", "B"], "greet")
    assert w2.line != first                          # never the same line twice in a row
    lines.add(first)


def test_walk_away_says_bye_then_calms_and_dozes():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(4))
    feed(w, clk, scene(), 10)
    feed(w, clk, scene(person=(120, 40, 80, 190)), 5)
    r = feed(w, clk, scene(), 20)                     # 4 s empty
    assert not r["seen"] and r["mood"] == "bye" and r["seq"] == 2
    w.step(None, 50, ["Hi"])
    clk.t += 10
    assert w.step(None, 50, ["Hi"])["mood"] == "calm"
    clk.t += RB.Watcher.SLEEP_S + 1
    assert w.step(None, 50, ["Hi"])["mood"] == "sleep"


def test_coming_right_back_is_not_greeted_again_at_once():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(5))
    feed(w, clk, scene(), 10)
    feed(w, clk, scene(person=(120, 40, 80, 190)), 5)
    feed(w, clk, scene(), 17)                         # left (bye)
    seq = w.seq
    r = feed(w, clk, scene(person=(120, 40, 80, 190)), 3)
    assert r["seen"] and r["seq"] == seq             # looked at, not greeted again


def test_after_a_turn_the_same_person_is_not_greeted_again():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(5))
    feed(w, clk, scene(), 10)
    feed(w, clk, scene(person=(120, 40, 80, 190)), 5)
    seq = w.seq
    w.pause()                                         # the customer started
    clk.t += 60
    r = feed(w, clk, scene(person=(120, 40, 80, 190)), 5)
    assert r["seq"] == seq and r["mood"] == "greet"
    clk.t += 30
    feed(w, clk, scene(), 50)
    r = feed(w, clk, scene(person=(20, 40, 80, 190)), 5)   # a new visitor later is greeted
    assert r["seq"] > seq


def test_someone_standing_still_for_long_becomes_background():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(6))
    feed(w, clk, scene(), 10)
    feed(w, clk, scene(person=(120, 40, 80, 190)), 3)
    r = feed(w, clk, scene(person=(120, 40, 80, 190)), int((RB.Watcher.STILL_S + 5) / 0.2))
    assert not r["seen"]                              # a box left in front of the booth does not keep it awake


def test_sensitivity_changes_what_counts():
    lo_thr, lo_area = RB.sensitivity_limits(1)
    hi_thr, hi_area = RB.sensitivity_limits(100)
    assert hi_thr < lo_thr and hi_area < lo_area
    # a small shape far away: only the sensitive setting notices it
    for sens, expect in ((5, False), (95, True)):
        clk = Clock()
        w = RB.Watcher(clock=clk, rng=random.Random(7))
        feed(w, clk, scene(), 10, sens=sens)
        r = feed(w, clk, scene(person=(150, 120, 22, 40)), 4, sens=sens)
        assert r["seen"] is expect, sens


def test_force_and_relearn_and_overlay():
    clk = Clock()
    w = RB.Watcher(clock=clk, rng=random.Random(8))
    w.force(3)
    r = w.step(None, 50, ["Test hi"])
    assert r["seen"] and r["line"] == "Test hi"
    clk.t += 10
    assert not w.step(None, 50, ["Test hi"])["seen"]
    feed(w, clk, scene(), 5)
    feed(w, clk, scene(person=(120, 40, 80, 190)), 2)
    over = w.overlay(scene(person=(120, 40, 80, 190)), 160)
    assert over.size == (160, 120)
    px = np.asarray(over)
    red = px[..., 0].astype(int) - px[..., 1].astype(int)
    assert (red > 80).sum() > 100                                   # the changed part is shown in red
    w.relearn()
    assert w.bg is None


def test_small_picture_is_tiny_and_kept_in_memory_only():
    a = RB.Watcher.small(scene())
    assert a.shape == (60, 80) and abs(float(a.mean())) < 1e-3


# ------------------------------------------------------------------ lines and settings
def test_lines_validation():
    assert RB.check_lines("  Hi!  \n\n Hello   po ", "x") == "Hi!\nHello po"
    assert RB.check_lines("", "x") == ""
    with pytest.raises(ValueError):
        RB.check_lines("x" * 91, "x")
    with pytest.raises(ValueError):
        RB.check_lines("\n".join(f"Line {i}" for i in range(41)), "x")
    with pytest.raises(ValueError):
        RB.check_lines("ok\x07bell", "x")
    with pytest.raises(ValueError):
        RB.check_lines(5, "x")


def test_settings_defaults_off_and_validate():
    d = S.DEFAULTS
    assert d["robot_idle"] is False and d["robot_buddy"] is False and d["robot_sensitivity"] == 50
    assert S.validate_patch({"robot_sensitivity": 100, "robot_theme": "gold"}) == {"robot_sensitivity": 100, "robot_theme": "gold"}
    for bad in ({"robot_sensitivity": 0}, {"robot_sensitivity": 101}, {"robot_theme": "red"}, {"robot_idle": "yes"},
                {"robot_lines": "x" * 200}):
        with pytest.raises(ValueError):
            S.validate_patch(bad)


def test_builtin_lines_fit_and_greet_pool():
    for pool in (RB.BUILTIN_GREET, RB.BUILTIN_GREET_BUDDY, RB.BUILTIN_BYE, RB.BUILTIN_BUDDY, RB.BUDDY_ITEMS):
        assert pool and all(RB.LINE_MIN <= len(x) <= RB.LINE_MAX for x in pool)
    assert RB.greet_lines({"robot_lines": "", "robot_buddy": False}) == RB.BUILTIN_GREET
    assert set(RB.BUILTIN_GREET_BUDDY) <= set(RB.greet_lines({"robot_lines": "", "robot_buddy": True}))
    assert RB.greet_lines({"robot_lines": "Mine\nOurs", "robot_buddy": True}) == ["Mine", "Ours"]
    assert RB.buddy_lines({"robot_buddy_lines": ""}) == RB.BUILTIN_BUDDY


def test_buddy_art_is_see_through():
    for p in RB.POSES:
        a = RB.buddy_art(p)
        assert a.mode == "RGBA" and a.size == (520, 650)
        al = np.asarray(a)[..., 3]
        assert al[0, 0] == 0 and (al > 200).mean() > 0.2
    with pytest.raises(LookupError):
        RB.buddy_art("../x")


# ------------------------------------------------------------------ booth
@pytest.fixture()
def env(tmp_path):
    clk = Clock()
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "h.json"), clock=clk, sync_print=True, rng=random.Random(1))
    yield b, st, clk
    b.close()


def capture_leads(monkeypatch):
    got = {}
    orig = R.make_receipt

    def spy(*a, **kw):
        got["lead"] = list(kw.get("lead_items") or [])
        r = orig(*a, **kw)
        got["items"] = [i.name for i in r.items] if hasattr(r.items[0], "name") else list(r.items)
        return r
    monkeypatch.setattr(R, "make_receipt", spy)
    return got


BUDDY = [{"id": "r:wave", "cx": 0.78, "cy": 0.58, "h": 0.62, "r": 0}]


def test_buddy_off_by_default_is_ignored(env, monkeypatch):
    b, st, clk = env
    got = capture_leads(monkeypatch)
    s = b.public_state()
    assert s["robot_idle"] is False and s["robot_buddy"] is False
    b.start()
    b.set_people(kind="solo", buddy=True)
    assert b.buddy is False and b.public_state()["buddy"] is False
    b.capture(BUDDY)
    assert not b.buddy_used
    b.print()
    assert not any(x in RB.BUDDY_ITEMS for x in got["lead"])


def test_solo_with_robot_buddy_photo_and_receipt(env, monkeypatch):
    b, st, clk = env
    st.update({"robot_buddy": True, "stickers_enabled": False})    # the buddy works even when stickers are off
    got = capture_leads(monkeypatch)
    b.start()
    assert b.public_state()["robot_buddy"] is True
    b.set_people(kind="solo", buddy=True)
    s = b.public_state()
    assert s["buddy"] is True and 1 <= len(s["buddy_lines"]) <= 4 and s["buddy_lines"] == b.public_state()["buddy_lines"]
    plain = Image.new("RGB", (640, 480), (128, 128, 128))
    monkeypatch.setattr(b.preview, "frame", lambda: plain.copy())
    b.capture(BUDDY + [{"id": "r:cheer", "cx": 0.2, "cy": 0.5, "h": 0.5}])   # only one robot is placed
    assert b.buddy_used and b.companion == "Robot buddy"
    diff = np.abs(np.asarray(b.photo, np.int16) - np.asarray(plain.resize(b.photo.size), np.int16)).sum(axis=2)
    w = diff.shape[1]
    # placed on the mirrored live view at the right, so it is on the left of the (not mirrored) photo
    assert (diff[:, :int(w * 0.4)] > 60).mean() > 0.05
    assert (diff[:, int(w * 0.65):] > 60).mean() < 0.01         # the second robot was refused
    b.print()
    assert got["lead"][0] in RB.BUDDY_ITEMS
    assert b.public_state()["last_print_ok"]


def test_buddy_swiped_away_is_a_plain_solo_photo(env, monkeypatch):
    b, st, clk = env
    st.update({"robot_buddy": True})
    got = capture_leads(monkeypatch)
    b.start()
    b.set_people(kind="solo", buddy=True)
    b.capture([])
    assert not b.buddy_used
    b.print()
    assert not any(x in RB.BUDDY_ITEMS for x in got["lead"])


def test_buddy_only_for_solo_and_friendship(env):
    b, st, clk = env
    st.update({"robot_buddy": True})
    b.start()
    b.set_people(kind="duo", buddy=True)
    assert b.buddy is False
    b.capture(BUDDY)
    assert not b.buddy_used
    b.end()
    b.start()
    b.set_people(kind="solo", buddy="yes")             # only a real true counts
    assert b.buddy is False


def test_robot_step_only_when_idle_and_on(env):
    b, st, clk = env
    assert not b.robot_wanted()
    st.update({"robot_idle": True})
    assert b.robot_wanted()
    r = b.robot_step()
    assert set(r) >= {"seen", "x", "y", "mood", "seq", "line"}
    b.start()
    assert not b.robot_wanted()
    assert b.robot_public()["on"] is True


def test_robot_step_skips_black_and_broken_camera(env, monkeypatch):
    b, st, clk = env
    st.update({"robot_idle": True})
    import camera as C
    seen = []
    monkeypatch.setattr(b.robot, "step", lambda img, *a, **k: seen.append(img) or {})
    monkeypatch.setattr(b.preview, "frame", lambda: Image.new("RGB", (64, 48)))
    b.robot_step()

    def broken():
        raise C.CameraError("unplugged")
    monkeypatch.setattr(b.preview, "frame", broken)
    b.robot_step()
    assert seen == [None, None]


def test_privacy_notice_mentions_the_robot_only_when_on(env):
    b, st, clk = env
    assert not any("robot" in p.lower() for p in b.privacy_paragraphs())
    st.update({"robot_idle": True})
    assert any("notice movement" in p and "Nothing is recorded" in p for p in b.privacy_paragraphs())


# ------------------------------------------------------------------ kiosk server
def test_kiosk_endpoints(tmp_path):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path, sync_print=True)
    try:
        code, r = c.j("GET", "/api/kiosk/robot")
        assert code == 200 and r["on"] is False and "mood" in r
        assert c.call("GET", "/api/kiosk/sticker/r:wave.png")[0] == 404          # buddy off
        c.app.settings.update({"robot_buddy": True, "robot_idle": True})
        code, h, png = c.call("GET", "/api/kiosk/sticker/r:heart.png")
        assert code == 200 and Image.open(io.BytesIO(png)).mode == "RGBA"
        assert c.call("GET", "/api/kiosk/sticker/r:nope.png")[0] == 404
        st = c.j("GET", "/api/kiosk/state")[1]
        assert st["robot_idle"] and st["robot_buddy"] and st["robot_theme"] == "blue"
        c.j("POST", "/api/kiosk/start", {})
        st = c.j("POST", "/api/kiosk/people", {"kind": "solo", "buddy": True})[1]
        assert st["buddy"] is True and st["buddy_lines"]
        st = c.j("POST", "/api/kiosk/capture", {"stickers": BUDDY})[1]
        assert st["state"] == "review"
        assert c.app.booth.buddy_used
        assert c.j("POST", "/api/kiosk/print", {})[1]["last_print_ok"]
        # admin: needs the PIN
        assert c.j("POST", "/api/admin/robot/preview", {"sensitivity": 60}, token=False)[0] in (401, 403)
        c.login()
        code, r = c.j("POST", "/api/admin/robot/preview", {"sensitivity": 60})
        assert code == 200 and r["ok"] and "need" in r and "level" in r
        Image.open(io.BytesIO(base64.b64decode(r["jpg_b64"]))).verify()
        assert c.j("POST", "/api/admin/robot/preview", {"sensitivity": 500})[0] == 400
        assert c.j("POST", "/api/admin/robot/relearn", {})[1]["ok"]
        assert c.j("POST", "/api/admin/robot/test", {})[1]["ok"]
        code, r = c.j("POST", "/api/admin/settings", {"robot_lines": "Hi po!\nPicture tayo!", "robot_sensitivity": 70})
        assert code == 200
        assert c.app.settings.get()["robot_lines"] == "Hi po!\nPicture tayo!"
        assert c.j("POST", "/api/admin/settings", {"robot_lines": "x" * 100})[0] == 400
    finally:
        TK.close(c)


def test_robot_loop_greets_on_the_idle_screen(tmp_path):
    """The server's own robot thread: a forced visitor makes a greeting the kiosk can read."""
    import time
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path, sync_print=True)
    try:
        c.app.settings.update({"robot_idle": True, "robot_lines": "Hello from the test"})
        c.app.booth.robot.force(3)
        t0 = time.monotonic()
        r = {}
        while time.monotonic() - t0 < 3:
            r = c.j("GET", "/api/kiosk/robot")[1]
            if r["seq"]:
                break
            time.sleep(0.1)
        assert r["seen"] and r["line"] == "Hello from the test" and r["mood"] == "greet"
    finally:
        TK.close(c)


# ------------------------------------------------------------------ files
def test_package_includes_the_robot_art():
    sys.path.insert(0, str(ROOT / "tools"))
    import make_package as MP
    for p in RB.POSES:
        assert MP.wanted(Path("app") / "robot_art" / f"buddy_{p}.png", "friendship")
    assert MP.wanted(Path("app") / "robot.py", "friendship")
    assert not MP.wanted(Path("app") / "test_robot.py", "friendship")
