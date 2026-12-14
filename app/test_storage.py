"""Saving to this PC (Admin > Storage): settings, the saver's limits, keep-for days, a nearly full drive,
safety of what may be deleted, the folder chooser, the booth turns that save, the privacy notice and the admin API."""
import collections
import json
import os
import random
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import storage as S  # noqa: E402
from settings import Settings  # noqa: E402

Usage = collections.namedtuple("Usage", "total used free")
MB = 1024 * 1024


class FakeDrive:
    """A drive of `total` bytes where other programs use `other` bytes; the booth's real files count too."""

    def __init__(self, root, total=1000 * MB, other=0):
        self.root, self.total, self.other = Path(root), total, other

    def __call__(self, path):
        booth = sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())
        used = self.other + booth
        return Usage(self.total, used, max(0, self.total - used))


def booth_files(root):
    return sorted(p for p in Path(root).rglob("*") if p.is_file() and S.FILE_RE.match(p.name))


def make_saver(tmp_path, clock=None, **settings):
    st = Settings(tmp_path / "data")
    folder = tmp_path / "saves"
    folder.mkdir()
    st.update({"save_enabled": True, "save_folder": str(folder), **settings})
    clk = clock or (lambda: time.time())
    sv = S.Saver(st.get, usage_fn=FakeDrive(folder), clock=clk, sync=True)
    return sv, st, folder


# ------------------------------------------------------------------ settings
def test_settings_defaults_and_validation(tmp_path):
    st = Settings(tmp_path)
    s = st.get()
    assert s["save_enabled"] is False and s["save_folder"] == "" and s["save_keep_days"] == 7
    assert s["save_limits"] == {"friendship": 5, "event": 5, "aifun": 5, "video": 10}
    st.update({"save_limits": {"friendship": 10, "event": 20, "aifun": 0, "video": 60}, "save_keep_days": 0})
    assert st.get()["save_limits"]["video"] == 60 and st.get()["save_keep_days"] == 0
    bad = [{"save_limits": {"video": 91}}, {"save_limits": {"friendship": 40, "event": 40, "video": 20}},
           {"save_limits": {"video": 2.5}}, {"save_limits": {"video": True}}, {"save_limits": {"other": 1}},
           {"save_limits": [5, 5]}, {"save_keep_days": -1}, {"save_keep_days": 3651}, {"save_keep_days": "x"},
           {"save_folder": "relative/folder"}, {"save_folder": "/tmp/../etc"}, {"save_folder": "C:\\a\\..\\Windows"},
           {"save_folder": "\\\\server\\share"}, {"save_folder": "/tmp/a\nb"}, {"save_folder": 5}, {"save_enabled": "yes"}]
    for patch in bad:
        with pytest.raises(ValueError):
            st.update(patch)
    assert st.update({"save_folder": "D:\\Booth  Saves"})["save_folder"] == "D:\\Booth  Saves"   # double space kept
    # a bad saved value is dropped on load, the rest stays
    raw = json.loads((tmp_path / "settings.json").read_text())
    raw["save_limits"] = {"video": 500}
    raw["save_keep_days"] = 14
    (tmp_path / "settings.json").write_text(json.dumps(raw))
    s2 = Settings(tmp_path).get()
    assert s2["save_limits"] == S.DEFAULT_LIMITS and s2["save_keep_days"] == 14


# ------------------------------------------------------------------ saver
def test_saves_one_turn_with_the_booth_naming(tmp_path):
    sv, st, folder = make_saver(tmp_path)
    sv.save("friendship", [("photo", "jpg", b"A" * 1000), ("receipt", "jpg", lambda: b"B" * 2000)],
            when=time.strptime("2026-12-13 14:15:30", "%Y-%m-%d %H:%M:%S"))
    files = booth_files(folder)
    assert [p.name for p in files] == ["rnf-20261213-141530-0001-photo.jpg", "rnf-20261213-141530-0001-receipt.jpg"]
    assert all(p.parent == folder / "Friendship Receipt" / "2026-12-13" for p in files)
    assert files[0].read_bytes() == b"A" * 1000
    assert not list(folder.rglob("*.part"))
    assert sv.saved["friendship"] == 2 and sv.last_error == "" and sv.paused == ""


def test_nothing_saved_when_off_or_zero_percent(tmp_path):
    sv, st, folder = make_saver(tmp_path)
    st.update({"save_enabled": False})
    sv.save("friendship", [("photo", "jpg", b"x" * 100)])
    st.update({"save_enabled": True, "save_limits": {**st.get()["save_limits"], "video": 0}})
    sv.save("video", [("video", "mp4", b"x" * 100)])
    assert booth_files(folder) == []
    assert sv.active_modes() == ["friendship", "event", "aifun"]
    sv.save("friendship", [("bad kind", "jpg", b"x"), ("photo", "exe", b"x")])     # odd names are never written
    assert booth_files(folder) == [] and not any(folder.rglob("*.exe"))


def test_limit_reached_deletes_oldest_whole_turns_of_that_type_only(tmp_path):
    sv, st, folder = make_saver(tmp_path, save_limits={"friendship": 1, "event": 1, "aifun": 1, "video": 1})
    sv.usage_fn.total = 100 * MB            # 1% = about 1 MB per booth type
    sv.save("event", [("strip", "jpg", b"e" * 300_000)])
    for i in range(6):                      # each turn 300 KB: only 3 fit in about 1 MB
        sv.save("friendship", [("photo", "jpg", bytes([i]) * 150_000), ("receipt", "jpg", bytes([i]) * 150_000)])
        time.sleep(0.01)
    fr = booth_files(folder / "Friendship Receipt")
    assert len(fr) == 6                     # 3 turns of 2 files: whole turns only
    kept = {p.read_bytes()[0] for p in fr}
    assert kept == {3, 4, 5}                # the newest three
    assert sum(p.stat().st_size for p in fr) <= 0.01 * 100 * MB
    assert len(booth_files(folder / "Photo Strip")) == 1     # another booth type is never touched
    assert sv.removed_room["friendship"] == 6


def test_turn_bigger_than_its_share_is_skipped_without_deleting(tmp_path):
    sv, st, folder = make_saver(tmp_path, save_limits={"friendship": 1, "event": 5, "aifun": 5, "video": 1})
    sv.usage_fn.total = 100 * MB
    sv.save("video", [("video", "mp4", b"v" * 500_000)])
    sv.save("video", [("video", "mp4", b"w" * 2 * MB)])      # bigger than 1% of 100 MB
    assert len(booth_files(folder)) == 1
    assert "bigger than its whole share" in sv.last_error and sv.skipped == 1


def test_nearly_full_drive_pauses_saving_and_deletes_nothing(tmp_path):
    notes = []
    sv, st, folder = make_saver(tmp_path)
    sv.note = lambda kind, text: notes.append((kind, text))
    sv.save("friendship", [("photo", "jpg", b"a" * 1000)])
    drive = sv.usage_fn
    drive.total = 100 * 1024 * MB                 # 100 GB drive: reserve = max(1 GB, 3%) = 3 GB
    drive.other = drive.total - 3 * 1024 * MB     # other programs filled it up to the reserve
    sv.save("friendship", [("photo", "jpg", b"b" * 1000)])
    sv.save("friendship", [("photo", "jpg", b"c" * 1000)])
    assert len(booth_files(folder)) == 1          # the first one stays; the new ones were not saved
    assert sv.paused == "full" and "almost full" in sv.last_error
    assert len(notes) == 1 and notes[0][0] == "storage"          # one journal line, not one per customer
    st_ = sv.status()
    assert st_["paused"] == "full" and any(w["level"] == "bad" and "almost full" in w["text"] for w in st_["warnings"])
    drive.other = 0                               # space freed: saving goes on by itself
    sv.save("friendship", [("photo", "jpg", b"d" * 1000)])
    assert len(booth_files(folder)) == 2 and sv.paused == ""


def test_keep_days_expire_old_files_and_never_keeps_forever(tmp_path):
    now = [time.time()]
    sv, st, folder = make_saver(tmp_path, clock=lambda: now[0], save_keep_days=7)
    sv.save("aifun", [("ai", "jpg", b"old")])
    sv.save("video", [("video", "webm", b"older")])
    old = booth_files(folder)
    for p in old:
        os.utime(p, (now[0] - 8 * 86400, now[0] - 8 * 86400))
    sv.save("aifun", [("ai", "jpg", b"new")])     # every save first removes expired files
    left = booth_files(folder)
    assert len(left) == 1 and left[0].read_bytes() == b"new"
    assert sv.removed_old["aifun"] == 1 and sv.removed_old["video"] == 1
    assert not (old[1].parent).exists()           # the empty day folder went too
    # Never (0 days): age alone deletes nothing
    st.update({"save_keep_days": 0})
    os.utime(left[0], (now[0] - 400 * 86400, now[0] - 400 * 86400))
    sv.clean()
    assert booth_files(folder) == left
    # the timed clean-up in the booth's tick
    st.update({"save_keep_days": 1})
    sv._last_clean = now[0]
    sv.maybe_clean()                              # too soon
    assert booth_files(folder) == left
    now[0] += S.CLEAN_EVERY + 1
    sv.maybe_clean()
    assert booth_files(folder) == []


def test_only_the_booths_own_files_are_ever_deleted(tmp_path):
    now = [time.time()]
    sv, st, folder = make_saver(tmp_path, clock=lambda: now[0], save_keep_days=1,
                                save_limits={"friendship": 1, "event": 5, "aifun": 5, "video": 5})
    sv.usage_fn.total = 100 * MB
    day = folder / "Friendship Receipt" / "2026-01-01"
    day.mkdir(parents=True)
    keep = [folder / "my-wedding.jpg", folder / "Friendship Receipt" / "notes.txt", day / "IMG_0001.jpg",
            day / "rnf-20260101-000000-0001-photo.txt", folder / "Friendship Receipt" / "rnf-20260101-000000-0001-photo.jpg"]
    for p in keep:
        p.write_bytes(b"owner's file" * 1000)
        os.utime(p, (0, 0))                      # very old
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "rnf-20260101-000000-0009-photo.jpg").write_bytes(b"x" * 500_000)
    os.utime(outside / "rnf-20260101-000000-0009-photo.jpg", (0, 0))
    if hasattr(os, "symlink"):
        os.symlink(outside / "rnf-20260101-000000-0009-photo.jpg", day / "rnf-20260101-000000-0002-photo.jpg")
        os.symlink(outside, folder / "Friendship Receipt" / "2026-01-02")
    for i in range(5):
        sv.save("friendship", [("photo", "jpg", b"p" * 400_000)])
    sv.clean()
    for p in keep:
        assert p.exists(), p
    assert (outside / "rnf-20260101-000000-0009-photo.jpg").exists()
    assert len(booth_files(folder / "Friendship Receipt")) >= 1


def test_power_cut_leftover_part_files_are_removed(tmp_path):
    now = [time.time()]
    sv, st, folder = make_saver(tmp_path, clock=lambda: now[0], save_keep_days=0)
    day = folder / "Video Guestbook" / "2026-12-13"
    day.mkdir(parents=True)
    part = day / "rnf-20261213-101010-0001-video.mp4.part"
    part.write_bytes(b"half")
    sv.clean()
    assert part.exists()                          # might still be writing
    os.utime(part, (now[0] - 2 * S.PART_MAX_AGE, now[0] - 2 * S.PART_MAX_AGE))
    sv.clean()
    assert not part.exists()


def test_status_numbers_and_warnings(tmp_path):
    sv, st, folder = make_saver(tmp_path, save_limits={"friendship": 10, "event": 10, "aifun": 10, "video": 50})
    sv.save("friendship", [("photo", "jpg", b"a" * 100_000), ("receipt", "jpg", b"a" * 100_000)])
    sv.save("friendship", [("photo", "jpg", b"b" * 100_000), ("receipt", "jpg", b"b" * 100_000)])
    drive = sv.usage_fn
    drive.other = int(drive.total * 0.6)          # 40% left of a 1000 MB drive
    t = sv.status()
    fr = t["modes"]["friendship"]
    assert fr["turns"] == 2 and fr["files"] == 4 and fr["used"] == 400_000 and fr["avg"] == 200_000
    assert fr["limit"] == drive.total // 10 and fr["fits_more"] > 100
    assert t["assigned"] == 80 and t["room_pct"] < 40 and t["max_pct"] == t["room_pct"]
    assert t["left_pct"] == 0
    assert any("add up to 80%" in w["text"] for w in t["warnings"])
    assert t["reserve"] == S.reserve_bytes(drive.total) and t["active"] == list(S.MODES)
    # a booth type near its share is reported
    st.update({"save_limits": {"friendship": 1, "event": 1, "aifun": 1, "video": 1}})
    drive.other = 0
    sv.save("aifun", [("ai", "jpg", b"z" * int(drive.total * 0.0095))])
    assert any("AI Photo is at" in w["text"] for w in sv.status()["warnings"])


def test_reserve_rules():
    assert S.reserve_bytes(100 * S.GB) == 3 * S.GB                 # 3% of a big drive
    assert S.reserve_bytes(20 * S.GB) == 1 * S.GB                  # at least 1 GB
    assert S.reserve_bytes(4 * S.GB) == int(0.4 * S.GB)            # never more than 10% of a tiny drive


# ------------------------------------------------------------------ folders
def test_folder_checks(tmp_path):
    ok = tmp_path / "ok"
    ok.mkdir()
    assert S.check_folder(str(ok)) == str(ok)
    with pytest.raises(ValueError, match="not there"):
        S.check_folder(str(tmp_path / "missing"))
    assert S.check_folder(str(tmp_path / "made"), create=True) and (tmp_path / "made").is_dir()
    with pytest.raises(ValueError, match="program folder"):
        S.check_folder(str(ok / "inside"), program_dir=ok, create=True)
    for sysdir in ("/", "/etc", "/usr/share", "/proc"):
        if sys.platform.startswith("win"):
            break
        with pytest.raises(ValueError, match="system"):
            S.check_folder(sysdir)
    if os.name == "posix" and os.geteuid() != 0:
        ro = tmp_path / "ro"
        ro.mkdir()
        ro.chmod(0o500)
        with pytest.raises(ValueError, match="not allowed"):
            S.check_folder(str(ro))
        ro.chmod(0o700)
    assert not list(ok.iterdir())                 # the write test leaves nothing behind


def test_folder_chooser_lists_only_folders_and_makes_the_fixed_folder(tmp_path):
    (tmp_path / "Photos").mkdir()
    (tmp_path / "Backup").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "file.txt").write_text("x")
    r = S.list_folder(str(tmp_path))
    assert r["folders"] == ["Backup", "Photos"] and r["allowed"] and r["parent"] == str(tmp_path.parent)
    assert isinstance(r["roots"], list) and r["new_name"] == "RNF Booth Saves" and not r["has_new"]
    made = S.make_new_folder(str(tmp_path))
    assert made == str(tmp_path / "RNF Booth Saves") and S.list_folder(str(tmp_path))["has_new"]
    assert S.make_new_folder(str(tmp_path)) == made                 # pressing it again just opens it
    with pytest.raises(ValueError):
        S.list_folder("relative")
    with pytest.raises(ValueError):
        S.list_folder(str(tmp_path / "nope"))
    if not sys.platform.startswith("win"):
        assert S.list_folder("/etc")["allowed"] is False


# ------------------------------------------------------------------ booth turns
@pytest.fixture()
def booth(tmp_path):
    st = Settings(tmp_path / "data")
    b = B.Booth(tmp_path / "data", st, H.CustomStore(tmp_path / "data" / "humor_custom.json"),
                clock=time.time, sync_print=True, rng=random.Random(3))
    folder = tmp_path / "saves"
    folder.mkdir()
    b.saver.usage_fn = FakeDrive(folder, total=50 * 1024 * MB)
    yield b, st, folder
    b.close()


def test_booth_saves_nothing_by_default(booth):
    b, st, folder = booth
    b.start()
    b.set_people(2)
    b.capture()
    b.print()
    assert booth_files(folder) == [] and not any(Path(b.dir).rglob("*.jpg"))
    assert any(p.startswith("Saved? No.") for p in b.privacy_paragraphs())
    assert b.public_state()["save_line"] == ""


def test_friendship_turn_saves_photo_and_colour_receipt(booth):
    b, st, folder = booth
    st.update({"save_enabled": True, "save_folder": str(folder)})
    b.start()
    b.set_people(2)
    b.capture()
    assert b.public_state()["save_line"] == "A copy is kept on this booth for up to 7 days."
    b.print()
    files = booth_files(folder / "Friendship Receipt")
    assert [p.name.rsplit("-", 1)[1] for p in files] == ["photo.jpg", "receipt.jpg"]
    from PIL import Image
    photo, rcpt = (Image.open(p) for p in files)
    assert photo.size == b.printed[0].size or photo.width >= 64
    assert rcpt.mode == "RGB" and rcpt.height > rcpt.width       # colour receipt, tall
    assert not photo.getexif()                                     # no camera data
    b.end()


def test_event_strip_saves_strip_gif_and_each_photo(booth):
    b, st, folder = booth
    st.update({"save_enabled": True, "save_folder": str(folder), "edition": "event"})
    b.start()
    b.set_template("strip3")
    for _ in range(3):
        b.capture()
    b.print()
    kinds = sorted(p.name.rsplit("-", 1)[1] for p in booth_files(folder / "Photo Strip"))
    assert kinds == ["gif.gif", "photo1.jpg", "photo2.jpg", "photo3.jpg", "strip.jpg"]


def test_ai_picture_saved_on_print_and_on_qr_only(booth):
    b, st, folder = booth
    st.update({"save_enabled": True, "save_folder": str(folder), "aifun_enabled": True, "aifun_provider": "mock",
               "edition": "both", "copy_enabled": True, "aifun_pick": "parts"})

    def to_review():
        b.start()
        b.set_mode("aifun")
        for i in (1, 2, 2):
            b.ai_choose(i)
        if b.state == "ai_consent":
            b.ai_agree()
        b.capture()
        b.run_ai_now()
        assert b.state == "review"
    to_review()
    b.print()
    b.end()
    to_review()
    b.make_copy()                                  # QR instead of printing
    b.make_copy()                                  # asked again: not saved twice
    b.end()
    names = [p.name.rsplit("-", 1)[1] for p in booth_files(folder / "AI Photo")]
    assert sorted(names) == ["ai.jpg", "ai.jpg", "print.jpg"]
    consent = " ".join(b.ai_consent_paragraphs())
    assert "keeps a copy of the AI picture" in consent and "for up to 7 days" in consent


def test_video_saved_and_notice_says_so(booth):
    b, st, folder = booth
    st.update({"save_enabled": True, "save_folder": str(folder), "video_enabled": True, "save_keep_days": 0})
    b.preview.paused = False
    b.start("video")
    b.set_mode("video")
    b.video_upload(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes(range(256)) * 40)
    assert b.public_state()["state"] == "done"
    vids = booth_files(folder / "Video Guestbook")
    assert len(vids) == 1 and vids[0].suffix == ".mp4"
    text = " ".join(b.privacy_paragraphs())
    assert "Saved? Yes." in text and "until the space set aside for it is full" in text and "video" in text
    assert "not uploaded" in text


def test_saving_problem_never_breaks_the_turn(booth):
    b, st, folder = booth
    st.update({"save_enabled": True, "save_folder": str(folder)})
    folder.rename(folder.with_name("gone"))        # USB drive unplugged
    b.start()
    b.set_people(1)
    b.capture()
    b.print()
    assert b.state == "done" and b.last_print_ok
    assert b.saver.paused == "folder" and "not there" in b.saver.last_error


# ------------------------------------------------------------------ admin API
def test_admin_storage_endpoints(tmp_path):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path / "data", sync_print=True)
    try:
        c.login()
        folder = tmp_path / "pick"
        (folder / "Sub").mkdir(parents=True)
        code, st = c.j("GET", "/api/admin/state")
        assert code == 200 and st["storage"]["modes"]["video"]["label"] == "Video Guestbook"
        code, r = c.j("POST", "/api/admin/storage/folders", {"path": str(folder)})
        assert code == 200 and r["folders"] == ["Sub"]
        code, r = c.j("POST", "/api/admin/storage/newfolder", {"path": str(folder)})
        assert code == 200 and r["path"] == str(folder / "RNF Booth Saves")
        if not sys.platform.startswith("win"):
            code, r = c.j("POST", "/api/admin/settings", {"save_folder": "/etc"})
            assert code == 400 and "system folder" in r["error"]
        code, r = c.j("POST", "/api/admin/settings", {"save_folder": str(tmp_path / "missing")})
        assert code == 400 and "not there" in r["error"]
        code, r = c.j("POST", "/api/admin/settings", {"save_enabled": True, "save_folder": r_path(folder),
                                                     "save_limits": {"friendship": 20, "event": 20, "aifun": 20, "video": 20},
                                                     "save_keep_days": 30})
        assert code == 200 and r["settings"]["save_enabled"] and r["storage"]["folder"] == str(folder / "RNF Booth Saves")
        code, r = c.j("POST", "/api/admin/settings", {"save_limits": {"friendship": 50, "event": 50, "aifun": 0, "video": 0}})
        assert code == 400 and "at most 90%" in r["error"]
        code, r = c.j("POST", "/api/admin/storage/clean", {})
        assert code == 200 and "storage" in r
        code, r = c.j("POST", "/api/admin/storage/status", {})
        assert code == 200 and r["storage"]["assigned"] == 80
        c.token = None
        code, _ = c.j("POST", "/api/admin/storage/folders", {"path": "/"})
        assert code == 401                          # PIN needed
    finally:
        TK.close(c)


def r_path(folder):
    return str(folder / "RNF Booth Saves")
