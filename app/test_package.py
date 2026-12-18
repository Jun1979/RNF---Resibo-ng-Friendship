"""The three sellable packages (Friendship / Event / Both) and the edition lock."""
import json
import os
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, os.path.dirname(__file__))
import make_package as MP  # noqa: E402
import settings as S  # noqa: E402


@pytest.fixture(scope="module")
def pk(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    zips = {ed: MP.build(ed, out, ver="2026-01-01 (test)") for ed in ("friendship", "event", "both")}
    return out, zips


def names(z):
    return set(zipfile.ZipFile(z).namelist())


def test_each_package_has_only_what_it_needs_and_its_lock(pk):
    out, zips = pk
    for ed, z in zips.items():
        n = names(z)
        folder = "RNF-" + MP.NAMES[ed]
        assert f"{folder}/edition.lock" in n and f"{folder}/Install_RNF.bat" in n and f"{folder}/run_windows.bat" in n
        assert f"{folder}/README.txt" in n and f"{folder}/THIRD_PARTY.md" in n and f"{folder}/app/kiosk.py" in n
        assert zipfile.ZipFile(z).read(f"{folder}/edition.lock").decode().strip() == ed
        bad = [x for x in n if "/test_" in x or "__pycache__" in x or "/data/" in x or "/review/" in x or x.endswith((".key", ".env"))
               or x.endswith(".jpg") and "/content/masterpieces/" not in x]        # only the public-domain paintings are JPEGs
        assert not bad, bad
        assert f"{folder}/ui/kiosk.html" in n and f"{folder}/ui/admin.html" in n and f"{folder}/content/humor/items.txt" in n
    assert "RNF-Friendship/app/models/selfie_seg.onnx" not in names(zips["friendship"])        # no background changer for the receipt-only unit
    assert "RNF-Event/app/models/selfie_seg.onnx" in names(zips["event"])
    assert "RNF-Event/app/models/LICENSE-mediapipe-Apache-2.0.txt" in names(zips["event"])
    assert "RNF-Both/app/models/selfie_seg.onnx" in names(zips["both"])
    for ed, z in zips.items():                    # Masterpiece Me's offline face finder and its credits go in every edition
        folder = "RNF-" + MP.NAMES[ed]
        assert f"{folder}/app/models/face_detect.npz" in names(z) and f"{folder}/app/facefind.py" in names(z)
        assert f"{folder}/app/models/LICENSE-mediapipe-Apache-2.0.txt" in names(z)
        assert f"{folder}/content/masterpieces/paintings.json" in names(z) and f"{folder}/content/masterpieces/CREDITS.md" in names(z)


def test_batch_files_use_windows_line_endings_and_the_setup_hook(pk):
    out, zips = pk
    z = zipfile.ZipFile(zips["event"])
    bat = z.read("RNF-Event/Install_RNF.bat")
    assert b"\r\n" in bat and b"\n" not in bat.replace(b"\r\n", b"")
    assert b"run_windows.bat setup" in bat and b"edition.lock" in bat and b"CreateShortcut" in bat
    assert b'if /i "%~1"=="setup"' in (ROOT / "run_windows.bat").read_bytes()
    readme = z.read("RNF-Event/README.txt").decode()
    assert "Event Photo Booth" in readme and "2026-01-01" in readme and "Install_RNF.bat" in readme
    assert "friendship" not in readme.lower().split("this copy is fixed as:")[1].split("\n")[0]


def test_lock_overrides_the_saved_setting(tmp_path, monkeypatch):
    st = S.Settings(tmp_path)
    st.update({"edition": "both"})
    assert st.get()["edition"] == "both" and S.locked_edition() is None
    lock = tmp_path / "edition.lock"
    lock.write_text("event\n")
    monkeypatch.setattr(S, "LOCK", lock)
    assert S.locked_edition() == "event" and st.get()["edition"] == "event"
    st.update({"edition": "friendship"})                       # cannot be switched from the screen
    assert st.get()["edition"] == "event"
    lock.write_text("nonsense")
    assert S.locked_edition() is None and st.get()["edition"] == "friendship"
    lock.unlink()
    assert S.locked_edition() is None


def test_run_windows_argument_is_ignored_when_locked(tmp_path, monkeypatch):
    import run_windows as RW
    lock = tmp_path / "edition.lock"
    lock.write_text("friendship")
    monkeypatch.setattr(S, "LOCK", lock)
    assert RW.apply_edition(tmp_path, ["x", "event"]) is None
    lock.unlink()
    assert RW.apply_edition(tmp_path, ["x", "event"]) == "event"


def _serve(folder, tmp_path, port):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.Popen([sys.executable, "-I", str(folder / "app" / "kiosk.py"), "--data", str(tmp_path / "data"), "--port", str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=str(tmp_path))
    for _ in range(60):
        try:
            return p, json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/state", timeout=2).read())
        except Exception:                                     # noqa: BLE001
            time.sleep(0.25)
    p.kill()
    raise AssertionError(p.stdout.read().decode()[-800:])


@pytest.mark.parametrize("ed,port", [("friendship", 18741), ("event", 18742), ("both", 18743)])
def test_an_extracted_package_really_starts_as_its_type(pk, tmp_path, ed, port):
    out, zips = pk
    zipfile.ZipFile(zips[ed]).extractall(tmp_path)
    folder = tmp_path / ("RNF-" + MP.NAMES[ed])
    p, state = _serve(folder, tmp_path, port)
    try:
        assert state["edition"] == ed
        if ed == "friendship":
            assert state["state"] == "idle"
        assert not list((tmp_path / "data").rglob("*.jpg"))
        j = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kiosk/backgrounds", timeout=3).read())
        assert j["enabled"] is (ed != "friendship")          # no model file in the receipt-only package
    finally:
        p.kill()
        p.wait()
