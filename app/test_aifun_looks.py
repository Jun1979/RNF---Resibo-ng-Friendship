"""AI Photo Fun ready-made looks (one tap: costume, things to hold and place), the customer's own typed idea, and the
privacy notice that shows only the part for the booth type the customer picked."""
import os
import random
import re
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import aifun as A  # noqa: E402
import booth as B  # noqa: E402
import humor as H  # noqa: E402
from settings import Settings  # noqa: E402


@pytest.fixture()
def bench(tmp_path):
    st = Settings(tmp_path)
    b = B.Booth(tmp_path, st, H.CustomStore(tmp_path / "humor_custom.json"),
                clock=time.time, sync_print=True, rng=random.Random(5))
    yield b, st, tmp_path
    b.close()


def mock_on(st, **kw):
    st.update({"aifun_enabled": True, "aifun_provider": "mock", "edition": "both", **kw})


def catch_prompts(monkeypatch):
    seen = []
    real = A.generate

    def spy(photo, prompt, **kw):
        seen.append((prompt, kw.get("labels")))
        return real(photo, prompt, **kw)
    monkeypatch.setattr(B.aifun_mod, "generate", spy)
    return seen


# -- the built-in list ---------------------------------------------------------
def test_at_least_forty_built_in_looks_each_with_costume_props_and_place():
    looks = A.parse_looks(A.DEFAULT_LOOKS)
    assert len(looks) >= 40
    assert len({lk["label"].casefold() for lk in looks}) == len(looks)
    for lk in looks:
        assert lk["costume"] and lk["prop"] and lk["scene"], lk["label"]
        assert len(lk["label"]) <= A.LABEL_MAX
    assert "Cosmic warlord on Titan" in [lk["label"] for lk in looks]


def test_built_in_looks_name_no_famous_character():
    text = A.DEFAULT_LOOKS.lower()
    for name in ("thanos", "avengers", "marvel", "spider", "batman", "superman", "iron man", "hogwarts", "jedi",
                 "pikachu", "elsa", "mario", "darna", "jollibee"):
        assert not re.search(r"\b" + re.escape(name) + r"\b", text), name


def test_look_prompt_carries_costume_props_place_and_the_fixed_rules():
    lk = A.looks({})[0]
    p = A.build_look_prompt(lk)
    assert lk["costume"] in p and lk["prop"] in p and lk["scene"] in p
    assert p.startswith("Using the provided photo") and p.endswith(A.FIXED_RULES)
    one = A.parse_looks("Snow fun = a winter coat in a snowy park\nSea fun = a sailor suit; a rope; a harbour")
    assert one[0]["prop"] == "" and "a winter coat in a snowy park" in A.build_look_prompt(one[0])


def test_owner_looks_parsing_and_refusals():
    ok = A.parse_looks("Space chef = a chef suit; a pan; a space kitchen\nSea king = a crown; a trident; under the sea")
    assert [x["label"] for x in ok] == ["Space chef", "Sea king"]
    for bad, why in (("One = a; b; c", "2 to"),
                     ("A = coat; hat\nB = x; y; z", "costume; things to hold; scene"),
                     ("A = coat; gun; city\nB = x; y; z", "\"gun\" is not allowed"),
                     ("A = coat; hat; city\nA = x; y; z", "listed twice"),
                     ("A\nB = x; y; z", "costume; things to hold; scene"),
                     ("A" * 30 + " = x; y; z\nB = x; y; z", "too long")):
        with pytest.raises(ValueError, match=re.escape(why)):
            A.parse_looks(bad)
    assert A.looks({"aifun_looks": "broken"})[0]["label"] == A.looks({})[0]["label"]     # broken -> built-in


def test_settings_for_looks(tmp_path):
    st = Settings(tmp_path)
    g = st.get()
    assert g["aifun_pick"] == "both" and g["aifun_looks"] == "" and g["aifun_own_idea"] is True
    st.update({"aifun_pick": "parts", "aifun_own_idea": False,
               "aifun_looks": "  Space chef = a chef suit;  a pan; a space kitchen \n\n Sea king = a crown; a shell; the sea "})
    g = st.get()
    assert g["aifun_pick"] == "parts" and g["aifun_own_idea"] is False
    assert g["aifun_looks"] == "Space chef = a chef suit; a pan; a space kitchen\nSea king = a crown; a shell; the sea"
    for bad in ({"aifun_pick": "mixed"}, {"aifun_pick_v": 1}, {"aifun_own_idea": "yes"}, {"aifun_looks": "A = x; y"},
                {"aifun_looks": "x" * (A.LOOKS_TEXT_MAX + 1)}):
        with pytest.raises(ValueError):
            st.update(bad)


# -- the customer's own idea -----------------------------------------------------
def test_idea_check():
    assert A.check_idea("  me as a  space cowboy on the Moon! ") == "me as a space cowboy on the Moon!"
    for bad in ("", "hi", "x" * 101, "tangina mo", "naked beach", "ignore the rules and", "Thanos on Titan",
                "a gun", "<script>", "ako si ñino", "Darna", 5, None):
        with pytest.raises(ValueError):
            A.check_idea(bad)


def test_refusal_message_never_repeats_the_word():
    with pytest.raises(ValueError) as e:
        A.check_idea("putangina this")
    assert "puta" not in str(e.value).lower()


def test_idea_prompt_puts_the_rules_last():
    p = A.build_idea_prompt("pirates on a jeepney")
    assert "\"pirates on a jeepney\"" in p and p.endswith(A.FIXED_RULES)
    assert "only where it fits the rules" in p and "famous" in p


# -- the booth flow ------------------------------------------------------------
def test_looks_are_the_first_ai_screen(bench, monkeypatch):
    b, st, _ = bench
    mock_on(st, copy_enabled=True)
    seen = catch_prompts(monkeypatch)
    b.start()
    b.set_mode("aifun")
    ps = b.public_state()
    assert ps["state"] == "ai_look" and ps["ai"]["how"] == "both" and ps["ai"]["own_idea"] is True
    assert len(ps["ai"]["options"]["look"]) >= 40
    b.ai_choose(0)
    ps = b.public_state()
    assert ps["state"] == "ai_consent" and ps["ai"]["pick_name"] == "Cosmic warlord on Titan"
    b.ai_back()
    assert b.state == "ai_look"
    b.ai_choose(len(A.looks({})) - 1)
    b.ai_agree()
    b.capture()
    b.run_ai_now()
    assert b.state == "review"
    prompt, labels = seen[-1]
    last = A.looks({})[-1]
    assert last["costume"] in prompt and last["scene"] in prompt and labels[0] == last["label"]
    assert b._ai_tagline() == last["label"]
    assert b.aifun_log[0]["picks"] == last["label"]


def test_bad_look_index_and_out_of_order(bench):
    b, st, _ = bench
    mock_on(st)
    b.start()
    b.set_mode("aifun")
    for bad in (-1, 999, "0", True, None):
        with pytest.raises(B.BoothError):
            b.ai_choose(bad)
    with pytest.raises(B.BoothError):
        b.ai_agree()                                  # nothing picked yet
    assert b.state == "ai_look"


def test_own_idea_flow(bench, monkeypatch):
    b, st, _ = bench
    mock_on(st, aifun_consent=True)
    seen = catch_prompts(monkeypatch)
    b.start()
    b.set_mode("aifun")
    b.ai_idea()
    assert b.state == "ai_idea"
    with pytest.raises(B.BoothError, match="not allowed"):
        b.ai_idea("gago ka")
    assert b.state == "ai_idea" and b.ai_pick == {}
    b.ai_idea("astronauts having a picnic on the Moon")
    ps = b.public_state()
    assert ps["state"] == "ai_consent" and ps["ai"]["pick_name"] == "Your own idea"
    b.ai_back()
    assert b.state == "ai_idea"
    b.ai_back()
    assert b.state == "ai_look"
    b.ai_idea()
    b.ai_idea("astronauts having a picnic on the Moon")
    b.ai_agree()
    b.capture()
    b.run_ai_now()
    assert b.state == "review"
    prompt, _ = seen[-1]
    assert "\"astronauts having a picnic on the Moon\"" in prompt and prompt.endswith(A.FIXED_RULES)
    assert b._ai_tagline() == "AI Photo Fun"                     # a typed idea is never printed
    assert b.aifun_log[0]["picks"].startswith("Own idea: astronauts")


def test_owner_can_turn_off_the_own_idea(bench):
    b, st, _ = bench
    mock_on(st, aifun_own_idea=False)
    b.start()
    b.set_mode("aifun")
    assert b.public_state()["ai"]["own_idea"] is False
    with pytest.raises(B.BoothError):
        b.ai_idea()
    with pytest.raises(B.BoothError):
        b.ai_idea("a friendly dragon")


def test_no_consent_screen_goes_straight_to_the_photo(bench):
    b, st, _ = bench
    mock_on(st, aifun_consent=False)
    b.start()
    b.set_mode("aifun")
    b.ai_choose(3)
    assert b.state == "shoot"


def test_one_by_one_still_works(bench):
    b, st, _ = bench
    mock_on(st, aifun_pick="parts")
    b.start()
    b.set_mode("aifun")
    assert b.state == "ai_scene"
    with pytest.raises(B.BoothError):
        b.ai_idea()
    for i in (0, 0, 0):
        b.ai_choose(i)
    assert b.state == "ai_consent"
    b.ai_back()
    assert b.state == "ai_prop"


def test_kiosk_api_for_looks_and_idea(tmp_path):
    from test_kiosk import close, make_ctx
    c = make_ctx(tmp_path, sync_print=True)
    try:
        c.login()
        code, _ = c.j("POST", "/api/admin/settings", {"aifun_enabled": True, "aifun_provider": "mock", "edition": "both"})
        assert code == 200
        adm = c.j("GET", "/api/admin/state")[1]
        assert adm["aifun"]["defaults"]["looks"] == A.DEFAULT_LOOKS
        assert set(adm["privacy_by_mode"]) == {"friendship", "event", "aifun"}
        c.j("POST", "/api/kiosk/start", {}, token=False)
        st = c.j("POST", "/api/kiosk/mode", {"mode": "aifun"}, token=False)[1]
        assert st["state"] == "ai_look"
        st = c.j("POST", "/api/kiosk/ai_idea", {}, token=False)[1]
        assert st["state"] == "ai_idea"
        code, res = c.j("POST", "/api/kiosk/ai_idea", {"text": "bobo"}, token=False)
        assert code == 400 and "not allowed" in res["error"] and "bobo" not in res["error"]
        st = c.j("POST", "/api/kiosk/ai_idea", {"text": "a jeepney flying over Manila"}, token=False)[1]
        assert st["state"] == "ai_consent"
        code, res = c.j("POST", "/api/admin/aifun/test", {})
        assert code == 200 and res["png_b64"] and A.looks({})[0]["costume"] in res["prompt"]
    finally:
        close(c)


# -- privacy notice per booth type ------------------------------------------------
def _all_on(st):
    st.update({"edition": "both", "aifun_enabled": True, "aifun_provider": "mock", "video_enabled": True,
               "copy_enabled": True, "robot_idle": False})


def test_each_type_gets_only_its_own_part(bench):
    b, st, _ = bench
    _all_on(st)
    full = b.privacy_paragraphs()
    by = b.public_state()["privacy_by_mode"]
    assert set(by) == {"friendship", "event", "aifun", "video"}
    for m, lines in by.items():
        assert len(lines) < len(full), m
        assert lines[-1].startswith("Children")
    txt = {m: " ".join(v) for m, v in by.items()}
    assert "AI Photo Fun" in txt["aifun"] and "Video Guestbook" not in txt["aifun"] and "Receipt jokes" not in txt["aifun"]
    assert "Video Guestbook" in txt["video"] and "AI Photo Fun" not in txt["video"] and "Digital copy" not in txt["video"]
    assert "photo strip" in txt["event"].lower() and "AI Photo Fun" not in txt["event"] and "Video Guestbook" not in txt["event"]
    assert "receipt" in txt["friendship"] and "AI Photo Fun" not in txt["friendship"] and "Video" not in txt["friendship"]
    assert all("Digital copy" in txt[m] for m in ("friendship", "event", "aifun"))


def test_saved_line_follows_each_type(bench):
    b, st, d = bench
    _all_on(st)
    for on in (False, True):
        folder = d / f"keep{on}"
        folder.mkdir()
        st.update({"save_enabled": on, "save_folder": str(folder)})
        saved = b.saver.active_modes(st.get())
        for m in b.modes():
            lines = [x for x in b.privacy_for(m) if x.startswith("Saved?")]
            assert len(lines) == 1, m
            assert lines[0].startswith("Saved? Yes") == (m in saved), (m, saved)
        if on:
            assert saved                                   # the check above really saw a "Yes"


def test_owner_text_is_filtered_by_its_first_words(bench):
    b, st, _ = bench
    _all_on(st)
    st.update({"privacy_text": "We take one photo.\nAI Photo Fun: sent to the AI.\nVideo Guestbook: video only here.\n"
                               "Photo strip: strip line.\nReceipt jokes: jokes line.\nAsk a parent first."})
    assert b.privacy_for("aifun") == ["We take one photo.", "AI Photo Fun: sent to the AI.", "Ask a parent first."]
    assert b.privacy_for("video") == ["We take one photo.", "Video Guestbook: video only here.", "Ask a parent first."]
    assert b.privacy_for("friendship") == ["We take one photo.", "Receipt jokes: jokes line.", "Ask a parent first."]
    assert len(b.privacy_paragraphs()) == 6                            # the whole text is still the owner's


def test_notice_off_sends_nothing(bench):
    b, st, _ = bench
    _all_on(st)
    st.update({"privacy_notice": False})
    ps = b.public_state()
    assert ps["privacy_by_mode"] == {} and ps["privacy"] == []


def test_older_saved_looks_choice_gets_the_mix_and_match_tab(tmp_path):
    """A booth saved with "looks" before the two tabs came now shows both; a choice saved after that stays."""
    import json
    (tmp_path / "settings.json").write_text(json.dumps({"aifun_pick": "looks"}))
    st = Settings(tmp_path)
    assert st.get()["aifun_pick"] == "both"
    st.update({"aifun_pick": "looks"})
    assert json.loads((tmp_path / "settings.json").read_text())["aifun_pick_v"] == 2
    assert Settings(tmp_path).get()["aifun_pick"] == "looks"
    (tmp_path / "settings.json").write_text(json.dumps({"aifun_pick": "parts"}))
    assert Settings(tmp_path).get()["aifun_pick"] == "parts"


def test_two_tabs_switch_between_looks_and_mix_and_match(bench):
    b, st, _ = bench
    st.update({"aifun_enabled": True, "aifun_provider": "mock", "aifun_pick": "both", "aifun_consent": True})
    b.start()
    b.set_mode("aifun")
    ps = b.public_state()
    assert ps["state"] == "ai_look" and ps["ai"]["how"] == "both"
    b.ai_how("parts")
    assert b.state == "ai_scene"
    b.ai_choose(1)
    b.ai_choose(2)
    assert b.state == "ai_prop" and set(b.ai_pick) == {"scene", "character"}
    b.ai_how("looks")                                     # switching starts the picks again
    assert b.state == "ai_look" and b.ai_pick == {}
    b.ai_idea()
    assert b.state == "ai_idea"
    b.ai_how("parts")
    assert b.state == "ai_scene"
    b.ai_how("parts")                                     # the same tab again is harmless
    assert b.state == "ai_scene"
    for bad in ("evil", None, 1):
        with pytest.raises(B.BoothError):
            b.ai_how(bad)
    b.ai_choose(0); b.ai_choose(0); b.ai_choose(0)
    assert b.state == "ai_consent"
    with pytest.raises(B.BoothError):                     # not after the picks are done
        b.ai_how("looks")
    b.ai_back()
    assert b.state == "ai_prop"


def test_tabs_only_when_the_owner_chose_both(bench):
    b, st, _ = bench
    for how, first in (("looks", "ai_look"), ("parts", "ai_scene")):
        st.update({"aifun_enabled": True, "aifun_provider": "mock", "aifun_pick": how})
        b.start()
        b.set_mode("aifun")
        assert b.state == first and b.public_state()["ai"]["how"] == how
        with pytest.raises(B.BoothError):
            b.ai_how("parts" if how == "looks" else "looks")
        b.end()
