"""Tests for app/humor.py (pool, tags, picker, buyer's own lines)."""
import datetime as dt
import itertools
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import humor as H  # noqa: E402
import receipt as R  # noqa: E402

MON = dt.datetime(2026, 12, 7, 15, 0)      # Monday afternoon
SAT = dt.datetime(2026, 12, 12, 21, 0)     # Saturday night


# ---- parsing -------------------------------------------------------------
def test_parse_line_basics():
    l = H.parse_line("hulas", "[duo gabi] Hello {araw}, {percent}%")
    assert l.tags == {"duo", "gabi"} and l.needs == {"araw", "percent"}
    it = H.parse_line("items", "2x Kape|12.50")
    assert (it.text, it.cents) == ("Kape", 1250)
    assert H.parse_line("items", "Ganda|0").cents == 0
    assert H.parse_line("items", "Mahal|1,200").cents == 120000


@pytest.mark.parametrize("kind,raw,msg", [
    ("hulas", "[nope] text", "unknown tag"),
    ("hulas", "[] text", "unknown tag"),
    ("hulas", "[solo duo] text", "cannot be combined"),
    ("hulas", "[umaga gabi] text", "cannot be combined"),
    ("hulas", "text {nope}", "unknown placeholder"),
    ("hulas", "text {araw!r}", "unknown placeholder"),
    ("hulas", "text {araw:>5}", "unknown placeholder"),
    ("hulas", "stray { brace", "stray"),
    ("stores", "Store {araw}", "only work in closing"),
    ("items", "Kape {people}|0", "only work in closing"),
    ("items", "no price", "name|price"),
    ("items", "Kape|abc", "bad price"),
    ("items", "Kape|-5", "out of range"),
    ("closings", "a|b", "only allowed in items"),
    ("closings", "   ", "empty"),
    ("stores", "x" * 41, "too long"),
    ("closings", "bad\x07bell", "control"),
    ("nope", "text", "unknown kind"),
])
def test_parse_line_rejects(kind, raw, msg):
    with pytest.raises(ValueError, match=msg):
        H.parse_line(kind, raw)


def test_builtin_files_error_reports_file_and_line(tmp_path):
    for f, body in (("store_names.txt", "S\n"), ("closing.txt", "C\n"),
                    ("items.txt", "a|0\nb|zzz\n")):
        (tmp_path / f).write_text(body)
    with pytest.raises(ValueError, match=r"items.txt:2"):
        H.load_pool(tmp_path)


def test_unknown_theme_lists_available():
    with pytest.raises(ValueError, match="available"):
        H.load_pool(theme="nope")


def test_theme_qty_prefix_stripped_and_closings_split():
    items, closings = H.load_theme("birthday")
    assert "Edad (isang taon na naman)" in {l.text for l in items}
    assert closings


# ---- the built-in pool ---------------------------------------------------
@pytest.fixture(scope="module")
def built():
    return H.load_builtin()


def test_pool_is_big(built):
    assert len(built["stores"]) >= 40
    assert len(built["items"]) >= 100
    assert len(built["closings"]) >= 60
    assert len(built["hulas"]) >= 50
    pool = H.load_pool()
    assert pool.variety() > 10**12      # receipts nobody will see twice


def test_no_duplicate_lines(built):
    for kind, lines in built.items():
        keys = [l.text.casefold() for l in lines]
        assert len(keys) == len(set(keys)), kind


def test_every_situation_has_enough_lines(built):
    """No (people, time, day) combo may leave a pool nearly empty."""
    for people, hour, day in itertools.product(
            (None, 1, 2, 3, 4, 9), (2, 8, 12, 16, 20), (MON, SAT)):
        ctx = H.Context(day.replace(hour=hour), people)
        for kind, need in (("stores", 20), ("items", 50), ("closings", 30),
                           ("hulas", 20)):
            ok = [l for l in built[kind] if ctx.fits(l)]
            assert len(ok) >= need, (kind, people, hour, day.weekday())


def test_tagged_lines_exist_for_every_people_tag(built):
    for tag in H.PEOPLE_TAGS | H.TIME_TAGS | H.DAY_TAGS:
        for kind in ("items", "closings", "hulas"):
            if tag == "many" and kind == "items":
                continue          # items are not worded for a group size
            assert any(tag in l.tags for l in built[kind]), (tag, kind)


# ---- context -------------------------------------------------------------
@pytest.mark.parametrize("hour,tag", [
    (0, "gabi"), (2, "gabi"), (4, "gabi"), (5, "umaga"), (10, "umaga"),
    (11, "tanghali"), (13, "tanghali"), (14, "hapon"), (17, "hapon"),
    (18, "gabi"), (23, "gabi")])
def test_time_of_day_buckets(hour, tag):
    assert tag in H.Context(MON.replace(hour=hour)).tags
    assert H.Context(MON.replace(hour=hour)).values(random.Random(1))["oras"] == tag


def test_people_and_day_tags():
    assert "solo" in H.Context(MON, 1).tags
    assert "duo" in H.Context(MON, 2).tags
    assert "trio" in H.Context(MON, 3).tags
    assert "group" in H.Context(MON, 4).tags and "group" in H.Context(MON, 12).tags
    assert not (H.Context(MON, None).tags & H.PEOPLE_TAGS)
    assert "weekday" in H.Context(MON).tags and "weekend" in H.Context(SAT).tags


def test_fill_placeholders():
    ctx = H.Context(SAT, 3)
    line = H.parse_line("hulas", "{people} / {araw} / {oras} / {percent} / {years}")
    out = H.fill(line, ctx, random.Random(1)).split(" / ")
    assert out[0] == "tatlo" and out[1] == "Sabado" and out[2] == "gabi"
    assert 90 <= int(out[3]) <= 100 and int(out[4]) % 5 == 0
    assert H.Context(SAT, 12).values(random.Random(1))["people"] == "12"


def test_people_placeholder_skipped_when_count_unknown():
    line = H.parse_line("hulas", "Kayong {people}")
    assert not H.Context(MON, None).fits(line)
    assert H.Context(MON, 4).fits(line)


# ---- picker --------------------------------------------------------------
def test_picker_avoids_recent_repeats():
    pool = H.load_pool()
    picker = H.Picker()
    rng = random.Random(5)
    seq = [R.make_receipt(pool, rng, when=MON, picker=picker) for _ in range(40)]
    for key in ("closing", "hula", "store"):
        vals = [getattr(r, key) for r in seq]
        for i in range(len(vals) - 10):
            assert len(set(vals[i:i + 10])) == 10, (key, i)


def test_picker_history_persists_and_survives_garbage(tmp_path):
    path = tmp_path / "h.json"
    pool = H.load_pool()
    a = H.Picker(path)
    R.make_receipt(pool, random.Random(1), when=MON, picker=a)
    b = H.Picker(path)
    assert b.recent["stores"] == a.recent["stores"] != []
    assert b.recent["closings"] == a.recent["closings"] != []
    path.write_text("not json{{")
    assert H.Picker(path).recent["stores"] == []   # ignored, no crash


def test_tagged_lines_match_situation_and_are_favored():
    pool = H.load_pool()
    by_text = {l.text: l for l in pool.hulas}
    duo = 0
    for s in range(300):
        r = R.make_receipt(pool, random.Random(s), when=SAT, people=2)
        # Tag check on lines without placeholders (those print verbatim).
        line = by_text.get(r.hula)
        if line:
            assert not (line.tags & {"solo", "trio", "group", "umaga",
                                     "tanghali", "hapon", "weekday"}), line
            duo += "duo" in line.tags
    assert duo > 45           # favored: duo has 6 of ~35 lines (about 50 of 300 if all were equal)


def test_custom_lines_are_boosted():
    base = [H.Line(f"b{i}") for i in range(20)]
    mine = [H.Line("MINE", custom=True)]
    ctx = H.Context(MON)

    def share(boost):
        rng, hits = random.Random(7), 0
        for _ in range(600):
            hits += H.Picker().pick("stores", base + mine, ctx, rng,
                                    boost)[0].text == "MINE"
        return hits
    assert share(10) > 3 * share(1)


# ---- buyer's own lines ---------------------------------------------------
@pytest.fixture
def store(tmp_path):
    return H.CustomStore(tmp_path / "data" / "humor_custom.json")


def test_add_persist_reload(store):
    store.add("stores", "Tindahan ni Test")
    store.add("items", "Tawa ng barkada", "12.5", ["group"])
    store.add("hulas", "May {araw} na ito", tags=["weekday"])
    again = H.CustomStore(store.path)
    assert again.entries("stores") == [{"text": "Tindahan ni Test", "tags": []}]
    assert again.entries("items") == [{"text": "Tawa ng barkada", "tags": ["group"],
                                       "price": "12.5"}]
    pool = H.load_pool(custom=again)
    assert any(l.custom and l.text == "Tindahan ni Test" for l in pool.stores)
    assert any(l.custom and l.cents == 1250 for l in pool.items)
    assert not list(store.path.parent.glob("*.tmp"))          # atomic write


@pytest.mark.parametrize("kind,text,tags,price", [
    ("stores", "", [], "0"),
    ("stores", "Store {araw}", [], "0"),
    ("stores", "x" * 50, [], "0"),
    ("hulas", "text", ["bogus"], "0"),
    ("hulas", "text {zzz}", [], "0"),
    ("items", "Kape", [], "abc"),
    ("items", "Kape", [], "-1"),
    ("closings", "a|b", [], "0"),
    ("items", "a|b", [], "0"),
    ("nope", "text", [], "0"),
])
def test_add_rejects_invalid(store, kind, text, tags, price):
    with pytest.raises(ValueError):
        store.add(kind, text, price, tags)
    assert not store.path.exists() or not any(store.data["custom"].values())


def test_duplicates_rejected_case_insensitive(store):
    store.add("closings", "Salamat po")
    with pytest.raises(ValueError, match="already"):
        store.add("closings", "salamat PO")


def test_delete_and_bad_index(store):
    store.add("stores", "A")
    store.add("stores", "B")
    store.delete("stores", 0)
    assert [e["text"] for e in store.entries("stores")] == ["B"]
    with pytest.raises(ValueError):
        store.delete("stores", 5)


def test_limit_per_kind(store, monkeypatch):
    monkeypatch.setattr(H, "MAX_CUSTOM", 3)
    for i in range(3):
        store.add("stores", f"S{i}")
    with pytest.raises(ValueError, match="limit"):
        store.add("stores", "S3")


def test_disable_builtin_line_hides_it_and_can_be_restored(store):
    built = H.load_builtin()["stores"][0].text
    store.set_disabled("stores", built, True)
    assert built not in {l.text for l in H.load_pool(custom=store).stores}
    store.set_disabled("stores", built, False)
    assert built in {l.text for l in H.load_pool(custom=store).stores}


def test_custom_only_mode(store):
    store.set_settings(include_builtin=False)
    with pytest.raises(ValueError, match="turn on built-in"):
        H.load_pool(custom=store)
    store.add("stores", "Tindahan Ko")
    store.add("items", "Tawa")
    store.add("closings", "Salamat")
    pool = H.load_pool(custom=store)
    assert [l.text for l in pool.stores] == ["Tindahan Ko"]
    assert pool.hulas == []                       # optional: receipt still works
    r = R.make_receipt(pool, random.Random(1))
    assert r.store == "Tindahan Ko" and r.hula is None


def test_settings_are_clamped(store):
    store.set_settings(custom_boost=999)
    assert store.settings["custom_boost"] == 10
    store.set_settings(custom_boost="junk")
    assert store.settings["custom_boost"] == 3
    store.set_settings(custom_boost=0)
    assert store.settings["custom_boost"] == 1


def test_export_import_merge_and_replace(store, tmp_path):
    store.add("stores", "A")
    store.add("items", "Tawa", "1.50", ["gabi"])
    store.set_disabled("hulas", "some built-in", True)
    dump = store.export_data()
    other = H.CustomStore(tmp_path / "other.json")
    other.add("stores", "A")
    other.add("stores", "Z")
    res = other.import_data(dump)
    assert res == {"added": 1, "skipped": 1}      # item added, duplicate A skipped
    assert {e["text"] for e in other.entries("stores")} == {"A", "Z"}
    assert "some built-in" in other.data["disabled"]["hulas"]
    res = other.import_data(dump, replace=True)
    assert res["added"] == 2 and len(other.entries("stores")) == 1


def test_tampered_file_is_sanitized(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({
        "settings": {"include_builtin": 1, "custom_boost": 99},
        "custom": {"stores": [{"text": "Ok"}, {"text": ""}, {"text": "x" * 99},
                              {"text": "Dup"}, {"text": "dup"}, 5, None],
                   "items": [{"text": "Bad", "price": "oops"}],
                   "closings": [{"text": "{evil}"}],
                   "hulas": [{"text": "Fine", "tags": ["solo", "duo"]}]},
        "disabled": {"stores": ["Old"]}}))
    s = H.CustomStore(path)
    assert [e["text"] for e in s.entries("stores")] == ["Ok", "Dup"]
    assert s.entries("items") == s.entries("closings") == s.entries("hulas") == []
    assert s.settings["custom_boost"] == 10 and s.data["disabled"]["stores"] == ["Old"]


def test_corrupt_file_is_moved_aside_and_kiosk_still_starts(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{ definitely not json")
    s = H.CustomStore(path)
    assert s.entries("stores") == [] and path.with_suffix(".corrupt").is_file()
    s.add("stores", "Works")                      # and it is writable again
    assert H.CustomStore(path).entries("stores")[0]["text"] == "Works"


# ---- audience: one person gets one-person wording, two or more get group wording --------------
import re  # noqa: E402

GROUP_WORDS = re.compile(r"\b(kayo|kayong|ninyo|ninyong|inyo|tayo|mga|isa't isa|everyone|you two|two of you|three of you|"
                         r"one of you|of the three)\b", re.I)
SOLO_WORDS = re.compile(r"\b(ka|mo|ikaw|ako|sa'yo|mag-isa|nag-iisa|solo|sarili)\b", re.I)
THEMES = ("barkada", "birthday", "debut", "graduation", "kasal")


def _pattern(text):
    return re.compile("^" + re.sub(r"\\\{\w+\\\}", ".+", re.escape(text)) + "$")


def test_every_builtin_closing_and_reminder_has_a_people_tag():
    pool = H.load_pool()
    lines = pool.closings + pool.hulas
    for t in THEMES:
        lines += H.load_pool(theme=t).theme_closings
    for l in lines:
        assert l.tags & H.PEOPLE_TAGS, l.text


def test_solo_lines_are_not_worded_for_a_group_and_vice_versa():
    pool = H.load_pool()
    lines = pool.closings + pool.hulas
    for t in THEMES:
        lines += H.load_pool(theme=t).theme_closings
    for l in lines:
        if "solo" in l.tags:
            assert not GROUP_WORDS.search(l.text), l.text
        else:
            assert not SOLO_WORDS.search(l.text), l.text


@pytest.mark.parametrize("people", [1, 2, 3, 4, 7])
@pytest.mark.parametrize("theme", [None, "barkada", "kasal"])
def test_receipt_closing_and_reminder_match_group_size(people, theme):
    pool = H.load_pool(theme=theme)
    solo = people == 1
    for s in range(150):
        r = R.make_receipt(pool, random.Random(s), when=SAT, people=people)
        for text, lines in ((r.closing, pool.closings + pool.theme_closings), (r.hula, pool.hulas)):
            hits = [l for l in lines if _pattern(l.text).match(text)]
            assert hits, text
            assert all(("solo" in l.tags) == solo for l in hits), (people, text)


def test_kind_buttons_pick_the_right_lines(built):
    """Couple and double date have their own lines; friends' (duo) lines never reach a couple."""
    for kind in H.KIND_PEOPLE:
        for hour in (2, 8, 12, 16, 20):
            ctx = H.Context(SAT.replace(hour=hour), H.KIND_PEOPLE[kind], kind)
            for k, need in (("stores", 20), ("items", 50), ("closings", 30), ("hulas", 20), ("quotes", 20)):
                ok = [l for l in built[k] if ctx.fits(l)]
                assert len(ok) >= need, (kind, hour, k, len(ok))
    couple = H.Context(MON, 2, "couple")
    for k in ("items", "closings", "hulas", "quotes"):
        fit = [l for l in built[k] if couple.fits(l)]
        assert any("couple" in l.tags for l in fit) and not any("duo" in l.tags or "double" in l.tags for l in fit)
    duo = H.Context(MON, 2, "duo")
    assert not any(("couple" in l.tags or "double" in l.tags) for k in ("items", "quotes") for l in built[k] if duo.fits(l))
    double = H.Context(MON, 4, "double")
    assert any("double" in l.tags for l in built["items"] if double.fits(l))


def test_two_people_never_get_group_size_items(built):
    """A Duo or Couple receipt must not print an item worded for a big group."""
    for kind in ("duo", "couple"):
        ctx = H.Context(SAT, H.KIND_PEOPLE[kind], kind)
        texts = [l.text for l in built["items"] if ctx.fits(l)]
        assert "Yakap (group size)" not in texts, kind
        assert not any("group" in l.tags for l in built["items"] if ctx.fits(l)), kind
