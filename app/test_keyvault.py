"""Saved API keys stay saved: a spare copy outside the booth folder puts a lost key back."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import keyvault as KV  # noqa: E402
import vision as V  # noqa: E402
from test_kiosk import close, make_ctx  # noqa: E402

OA = "sk-proj-" + "a1B2c3D4" * 6 + "WXYZ"
GEM = "AIza" + "Q9r8S7t6" * 4 + "gemK"
CLAUDE = "sk-ant-api03-" + "x" * 40 + "LAST"


def test_aifun_key_comes_back_after_the_booth_folder_loses_it(tmp_path):
    data, spare = tmp_path / "data", tmp_path / "spare"
    ks = A.KeyStore(data / "aifun_key.json", spare)
    ks.set(OA, "openai")
    assert (data / "aifun_key.json").exists() and (spare / "aifun_key.json").exists()
    assert json.loads((spare / "aifun_key.json").read_text())["keys"]["openai"] == OA
    # a fresh copy of the booth, a new install folder or a cleaned data folder: the file is gone
    (data / "aifun_key.json").unlink()
    ks2 = A.KeyStore(data / "aifun_key.json", spare)
    assert ks2.get("openai") == OA and ks2.has_key("openai")
    assert (data / "aifun_key.json").exists(), "the key is put back into the booth's own folder"
    assert ks2.files.restored
    assert ks2.ends_with("openai") == "WXYZ"


def test_removing_a_key_removes_both_copies(tmp_path):
    data, spare = tmp_path / "data", tmp_path / "spare"
    ks = A.KeyStore(data / "aifun_key.json", spare)
    ks.set(OA, "openai")
    ks.set(GEM, "gemini")
    ks.clear("openai")
    assert ks.get("openai") == "" and ks.get("gemini") == GEM
    assert "openai" not in json.loads((spare / "aifun_key.json").read_text())["keys"]
    ks.clear("gemini")
    assert not (data / "aifun_key.json").exists() and not (spare / "aifun_key.json").exists()
    assert A.KeyStore(data / "aifun_key.json", spare).get("gemini") == "", "a removed key never comes back"


def test_key_saved_by_an_older_version_gets_its_spare_copy(tmp_path):
    data, spare = tmp_path / "data", tmp_path / "spare"
    A.KeyStore(data / "aifun_key.json").set(GEM, "gemini")          # older booth: no spare copy
    assert not (spare / "aifun_key.json").exists()
    A.KeyStore(data / "aifun_key.json", spare)                       # this version starts
    assert json.loads((spare / "aifun_key.json").read_text())["keys"]["gemini"] == GEM


def test_broken_key_file_is_repaired_from_the_spare(tmp_path):
    data, spare = tmp_path / "data", tmp_path / "spare"
    A.KeyStore(data / "aifun_key.json", spare).set(GEM, "gemini")
    (data / "aifun_key.json").write_text("{not json")
    assert A.KeyStore(data / "aifun_key.json", spare).get("gemini") == GEM


def test_vision_keys_use_the_same_spare(tmp_path):
    data, spare = tmp_path / "data", tmp_path / "spare"
    ks = V.KeyStore(data / "vision_key.json", spare)
    ks.set(CLAUDE, "anthropic")
    ks.set(OA, "openai")
    (data / "vision_key.json").unlink()
    ks2 = V.KeyStore(data / "vision_key.json", spare)
    assert ks2.get("anthropic") == CLAUDE and ks2.get("openai") == OA
    assert ks2.ends_with("anthropic") == "LAST"
    ks2.clear("anthropic")
    ks2.clear("openai")
    assert not (spare / "vision_key.json").exists()


def test_without_a_spare_folder_nothing_is_written_outside_data(tmp_path):
    data = tmp_path / "data"
    ks = A.KeyStore(data / "aifun_key.json")
    ks.set(OA, "openai")
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["aifun_key.json"]
    (data / "aifun_key.json").unlink()
    assert A.KeyStore(data / "aifun_key.json").get("openai") == ""


def test_spare_folder_choice(monkeypatch, tmp_path):
    monkeypatch.setenv(KV.ENV, str(tmp_path / "mine"))
    assert KV.default_dir() == tmp_path / "mine"
    monkeypatch.delenv(KV.ENV)
    d = KV.default_dir()
    assert d is not None and "rnf" in str(d).lower()
    data = Path(__file__).resolve().parent.parent / "data"
    assert data not in d.parents and d != data, "the spare copy must live outside the booth folder"
    assert KV.ends_with("short") == "" and KV.ends_with(OA) == "WXYZ"


def test_admin_shows_which_key_is_saved_but_never_the_key(tmp_path):
    c = make_ctx(tmp_path / "data", key_backup_dir=tmp_path / "spare")
    try:
        c.login()
        code, st = c.j("POST", "/api/admin/aifun/key", {"key": OA, "provider": "openai"})
        assert code == 200, st
        assert st["aifun"]["has_keys"]["openai"] and st["aifun"]["key_ends"]["openai"] == "WXYZ"
        assert st["aifun"]["key_backup"] is True
        code, st = c.j("POST", "/api/admin/vision/key", {"key": CLAUDE, "provider": "anthropic"})
        assert code == 200 and st["vision"]["key_ends"]["anthropic"] == "LAST"
        blob = json.dumps(st)
        assert OA not in blob and CLAUDE not in blob
        assert (tmp_path / "spare" / "aifun_key.json").exists()
    finally:
        close(c)
    # the booth folder is replaced (new install / fresh copy): the key is still there
    for f in (tmp_path / "data").glob("*_key.json"):
        f.unlink()
    c = make_ctx(tmp_path / "data", key_backup_dir=tmp_path / "spare")
    try:
        c.login()
        code, st = c.j("GET", "/api/admin/state")
        assert code == 200
        assert st["aifun"]["has_keys"]["openai"] and st["vision"]["has_keys"]["anthropic"]
    finally:
        close(c)


def test_key_pasted_under_the_wrong_service_is_refused(tmp_path):
    import pytest
    ks = A.KeyStore(tmp_path / "aifun_key.json", tmp_path / "spare")
    with pytest.raises(ValueError, match="OpenAI"):
        ks.set(OA, "gemini")
    with pytest.raises(ValueError, match="Gemini"):
        ks.set(GEM, "openai")
    assert not ks.has_key("gemini") and not ks.has_key("openai")
