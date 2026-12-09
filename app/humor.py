"""RNF humor engine.

Loads the built-in humor pool (content/humor/*.txt), merges the buyer's own
lines (a small JSON file the admin page edits), and picks lines so that:

  * lines fit the situation (how many people, time of day, weekday),
  * the same line is not printed again too soon,
  * the buyer's own lines show up more often than the built-in ones.

Line format in the .txt files (items also need '|price'):

    [duo gabi] Some text with {placeholders}

Tags    : solo duo trio group | umaga tanghali hapon gabi | weekend weekday
Fields  : {people} {araw} {oras} {percent} {years}   (closing and hula only)

The generator never writes customer photos or personal data anywhere.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import random
import re
import string
import tempfile
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

HUMOR_DIR = Path(__file__).resolve().parent.parent / "content" / "humor"

KINDS = ("stores", "items", "closings", "hulas", "quotes", "totals")
FILES = {"stores": "store_names.txt", "items": "items.txt",
         "closings": "closing.txt", "hulas": "hula.txt", "quotes": "quote.txt",
         "totals": "total.txt"}
KIND_LABEL = {"stores": "Store names", "items": "Items",
              "closings": "Closing lines", "hulas": "Reminders",
              "quotes": "Quotes", "totals": "Totals"}

PEOPLE_TAGS = frozenset({"solo", "many", "duo", "trio", "group", "couple", "double"})
SPECIFIC_PEOPLE = frozenset({"duo", "trio", "group", "couple", "double"})   # narrower than "many": favored
# What each touch-screen button means for line matching. "couple" and "double" lines
# only show for those buttons; "duo" lines (friends) never show for a couple.
KIND_TAGS = {"solo": frozenset({"solo"}), "duo": frozenset({"duo", "many"}),
             "couple": frozenset({"couple", "many"}), "many": frozenset({"trio", "many"}),
             "group": frozenset({"group", "many"}), "double": frozenset({"double", "group", "many"})}
KIND_PEOPLE = {"solo": 1, "duo": 2, "couple": 2, "many": 3, "group": 4, "double": 4}
TIME_TAGS = frozenset({"umaga", "tanghali", "hapon", "gabi"})
DAY_TAGS = frozenset({"weekend", "weekday"})
TAGS = PEOPLE_TAGS | TIME_TAGS | DAY_TAGS
FIELDS = frozenset({"people", "araw", "oras", "percent", "years"})

MAX_LEN = {"stores": 40, "items": 72, "closings": 90, "hulas": 110, "quotes": 90, "totals": 26}
MAX_CUSTOM = 2000           # per kind; keeps a kiosk file small and sane
MAX_PRICE_CENTS = 10_000_000

WEEKDAYS = ["Lunes", "Martes", "Miyerkules", "Huwebes", "Biyernes",
            "Sabado", "Linggo"]
NUMBER_WORDS = {1: "isa", 2: "dalawa", 3: "tatlo", 4: "apat", 5: "lima",
                6: "anim", 7: "pito", 8: "walo", 9: "siyam", 10: "sampu"}

_TAG_PREFIX = re.compile(r"^\[([^\]]*)\]\s*")
_QTY_PREFIX = re.compile(r"^\d+\s*x\s+", re.IGNORECASE)


# --------------------------------------------------------------------------
# One line of humor
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Line:
    text: str
    cents: int = 0                      # items only; 0 prints the peso sign and 0.00
    tags: frozenset = frozenset()
    needs: frozenset = frozenset()      # {placeholders} used in text
    custom: bool = False                # written by the buyer, not built in


def parse_price(raw: str, where: str = "price") -> int:
    try:
        cents = int((Decimal(str(raw).strip().replace(",", "")) * 100)
                    .to_integral_value())
    except InvalidOperation:
        raise ValueError(f"{where}: bad price {raw!r}") from None
    if not 0 <= cents <= MAX_PRICE_CENTS:
        raise ValueError(f"{where}: price out of range")
    return cents


def _fields_in(text: str, where: str) -> frozenset:
    names = set()
    try:
        for _, name, spec, conv in string.Formatter().parse(text):
            if name is None:
                continue
            if spec or conv or name not in FIELDS:
                raise ValueError(
                    f"{where}: unknown placeholder {{{name}}}; "
                    f"valid: {sorted(FIELDS)}")
            names.add(name)
    except ValueError as e:
        if "placeholder" in str(e):
            raise
        raise ValueError(f"{where}: stray '{{' or '}}' in {text!r}") from None
    return frozenset(names)


def parse_line(kind: str, raw: str, where: str = "line",
               custom: bool = False) -> Line:
    """Validate and parse one line. Raises ValueError with a clear message."""
    if kind not in KINDS:
        raise ValueError(f"{where}: unknown kind {kind!r}")
    s = raw.strip()
    tags: frozenset = frozenset()
    m = _TAG_PREFIX.match(s)
    if m:
        tags = frozenset(m.group(1).split())
        bad = tags - TAGS
        if not tags or bad:
            raise ValueError(f"{where}: unknown tag(s) {sorted(bad) or ['']}; "
                             f"valid: {sorted(TAGS)}")
        for group in (PEOPLE_TAGS, TIME_TAGS, DAY_TAGS):
            if len(tags & group) > 1:
                raise ValueError(f"{where}: tags {sorted(tags & group)} "
                                 "cannot be combined")
        s = s[m.end():]

    cents = 0
    if kind == "items":
        name, sep, price = s.rpartition("|")
        if not sep:
            raise ValueError(f"{where}: item needs 'name|price' (0 = free, prints the peso sign and 0.00)")
        if "|" in name:
            raise ValueError(f"{where}: '|' is not allowed in an item name")
        s = _QTY_PREFIX.sub("", name.strip())
        cents = parse_price(price, where)
    elif "|" in s:
        raise ValueError(f"{where}: '|' is only allowed in items")

    text = " ".join(s.split())
    if not text:
        raise ValueError(f"{where}: empty text")
    if len(text) > MAX_LEN[kind]:
        raise ValueError(f"{where}: too long ({len(text)} > {MAX_LEN[kind]})")
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError(f"{where}: control characters not allowed")

    needs = _fields_in(text, where)
    if needs and kind in ("stores", "items", "totals"):
        raise ValueError(f"{where}: placeholders only work in closing and hula")
    return Line(text, cents, tags, needs, custom)


def _read(path: Path, kind: str) -> list[Line]:
    out: list[Line] = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if s and not s.startswith("#"):
            out.append(parse_line(kind, s, f"{path.name}:{n}"))
    return out


def load_builtin(humor_dir: Path = HUMOR_DIR) -> dict[str, list[Line]]:
    humor_dir = Path(humor_dir)
    out = {}
    for kind in KINDS:
        path = humor_dir / FILES[kind]
        out[kind] = _read(path, kind) if path.is_file() else []
    return out


def load_theme(theme: str, humor_dir: Path = HUMOR_DIR):
    """Theme file: lines with '|' are items, the rest are closing lines."""
    path = Path(humor_dir) / "themes" / f"{theme}.txt"
    if not path.is_file():
        have = sorted(p.stem for p in (Path(humor_dir) / "themes").glob("*.txt"))
        raise ValueError(f"unknown theme {theme!r}; available: {have}")
    items, closings = [], []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        kind = "items" if "|" in s else "closings"
        (items if kind == "items" else closings).append(
            parse_line(kind, s, f"{path.name}:{n}"))
    return items, closings


# --------------------------------------------------------------------------
# Buyer's own lines (edited from the admin page)
# --------------------------------------------------------------------------
def _default_data() -> dict:
    return {"version": 1,
            "settings": {"include_builtin": True, "custom_boost": 3,
                         "builtin_off": []},
            "custom": {k: [] for k in KINDS},
            "disabled": {k: [] for k in KINDS}}


def _kinds_off(raw) -> list[str]:
    """Kinds whose built-in lines are switched off (unknown names dropped)."""
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [k for k in KINDS if k in {str(x) for x in raw}]


class CustomStore:
    """JSON file with the buyer's lines, disabled built-ins and settings.

    Writes are atomic (temp file + replace) so a power cut cannot leave a
    half-written file. A corrupt file is moved aside and replaced with an
    empty one so the kiosk always starts.
    """

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.data = self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> dict:
        if not self.path.is_file():
            return _default_data()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return self._sanitize(raw)
        except (ValueError, OSError, TypeError):
            try:
                self.path.replace(self.path.with_suffix(".corrupt"))
            except OSError:
                pass
            return _default_data()

    def _sanitize(self, raw: dict) -> dict:
        """Rebuild the data through the same validation as add(); drops
        anything invalid instead of trusting the file."""
        data = _default_data()
        if not isinstance(raw, dict):
            raise ValueError("not an object")
        st = raw.get("settings", {})
        data["settings"]["include_builtin"] = bool(st.get("include_builtin", True))
        data["settings"]["custom_boost"] = _clamp_boost(st.get("custom_boost", 3))
        data["settings"]["builtin_off"] = _kinds_off(st.get("builtin_off", []))
        for kind in KINDS:
            seen = set()
            for entry in raw.get("custom", {}).get(kind, [])[:MAX_CUSTOM]:
                try:
                    clean = _entry_from(kind, entry)
                except (ValueError, AttributeError, TypeError):
                    continue
                key = clean["text"].casefold()
                if key not in seen:
                    seen.add(key)
                    data["custom"][kind].append(clean)
            data["disabled"][kind] = sorted(
                {str(t) for t in raw.get("disabled", {}).get(kind, [])})
        return data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- editing -----------------------------------------------------------
    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def entries(self, kind: str) -> list[dict]:
        return self.data["custom"][kind]

    def add(self, kind: str, text: str, price="0", tags=()) -> dict:
        entry = _entry_from(kind, {"text": text, "price": price,
                                   "tags": list(tags)})
        lst = self.entries(kind)
        if len(lst) >= MAX_CUSTOM:
            raise ValueError(f"limit of {MAX_CUSTOM} custom lines reached")
        if any(e["text"].casefold() == entry["text"].casefold() for e in lst):
            raise ValueError("this line already exists")
        lst.append(entry)
        self.save()
        return entry

    def delete(self, kind: str, index: int) -> None:
        lst = self.entries(kind)
        if not 0 <= index < len(lst):
            raise ValueError("no such line")
        del lst[index]
        self.save()

    def set_disabled(self, kind: str, text: str, disabled: bool) -> None:
        if kind not in KINDS:
            raise ValueError("unknown kind")
        cur = set(self.data["disabled"][kind])
        (cur.add if disabled else cur.discard)(text)
        self.data["disabled"][kind] = sorted(cur)
        self.save()

    def set_settings(self, include_builtin=None, custom_boost=None,
                     builtin_off=None) -> None:
        if include_builtin is not None:
            self.settings["include_builtin"] = bool(include_builtin)
        if builtin_off is not None:
            self.settings["builtin_off"] = _kinds_off(builtin_off)
        if custom_boost is not None:
            self.settings["custom_boost"] = _clamp_boost(custom_boost)
        self.save()

    # -- backup / restore --------------------------------------------------
    def export_data(self) -> dict:
        return json.loads(json.dumps(self.data))

    def import_data(self, raw: dict, replace: bool = False) -> dict:
        """Merge (or replace with) another file's lines. Returns counts."""
        incoming = self._sanitize(raw)
        added = skipped = 0
        if replace:
            self.data = incoming
            added = sum(len(v) for v in incoming["custom"].values())
        else:
            for kind in KINDS:
                have = {e["text"].casefold() for e in self.entries(kind)}
                for e in incoming["custom"][kind]:
                    if (e["text"].casefold() in have
                            or len(self.entries(kind)) >= MAX_CUSTOM):
                        skipped += 1
                        continue
                    self.entries(kind).append(e)
                    have.add(e["text"].casefold())
                    added += 1
                self.data["disabled"][kind] = sorted(
                    set(self.data["disabled"][kind]) |
                    set(incoming["disabled"][kind]))
        self.save()
        return {"added": added, "skipped": skipped}


def _clamp_boost(v) -> int:
    try:
        return max(1, min(10, int(v)))
    except (TypeError, ValueError):
        return 3


def _entry_from(kind: str, e: dict) -> dict:
    """Validate a custom entry using the same rules as the .txt files."""
    if not isinstance(e, dict):
        raise ValueError("bad entry")
    tags = [str(t) for t in e.get("tags", [])]
    raw = (f"[{' '.join(tags)}] " if tags else "") + str(e.get("text", ""))
    if kind == "items":
        raw += f"|{e.get('price', '0')}"
    line = parse_line(kind, raw, "line", custom=True)
    out = {"text": line.text, "tags": sorted(line.tags)}
    if kind == "items":
        out["price"] = f"{Decimal(line.cents) / 100:.2f}".rstrip("0").rstrip(".") \
            or "0"
    return out


# --------------------------------------------------------------------------
# The pool the generator picks from
# --------------------------------------------------------------------------
@dataclass
class Pool:
    stores: list[Line]
    items: list[Line]
    closings: list[Line]
    hulas: list[Line]
    quotes: list[Line] = field(default_factory=list)
    totals: list[Line] = field(default_factory=list)
    theme: str | None = None
    theme_items: list[Line] = field(default_factory=list)
    theme_closings: list[Line] = field(default_factory=list)
    boost: int = 3

    def counts(self) -> dict:
        return {k: len(getattr(self, k)) for k in KINDS}

    def variety(self) -> int:
        """Rough number of distinct receipts (5 items, ignoring qty/context)."""
        n = len(self.items)
        return (len(self.stores) * math.comb(n, min(5, n)) *
                len(self.closings) * max(1, len(self.hulas)) * max(1, len(self.quotes)))


def load_pool(humor_dir: Path = HUMOR_DIR, theme: str | None = None,
              custom: CustomStore | None = None) -> Pool:
    built = load_builtin(humor_dir)
    include = custom.settings["include_builtin"] if custom else True
    kinds_off = set(custom.settings.get("builtin_off", [])) if custom else set()
    lists: dict[str, list[Line]] = {}
    for kind in KINDS:
        off = {t.casefold() for t in custom.data["disabled"][kind]} if custom \
            else set()
        base = [l for l in built[kind] if l.text.casefold() not in off] \
            if include and kind not in kinds_off else []
        mine = []
        if custom:
            for e in custom.entries(kind):
                raw = (f"[{' '.join(e['tags'])}] " if e["tags"] else "") + e["text"]
                if kind == "items":
                    raw += f"|{e.get('price', '0')}"
                mine.append(parse_line(kind, raw, "custom", custom=True))
        lists[kind] = base + mine

    for kind in ("stores", "items", "closings"):
        # A kind switched off with nothing of the owner's in it still needs a
        # line to print, so the built-in lines stay as a safety net.
        if not lists[kind] and kind in kinds_off and include:
            off = {t.casefold() for t in custom.data["disabled"][kind]}
            lists[kind] = [l for l in built[kind] if l.text.casefold() not in off]
        if not lists[kind]:
            raise ValueError(
                f"no {KIND_LABEL[kind].lower()} left: turn on built-in lines "
                "or add your own")
    pool = Pool(boost=custom.settings["custom_boost"] if custom else 3,
                **lists)
    if theme:
        pool.theme = theme
        pool.theme_items, pool.theme_closings = load_theme(theme, humor_dir)
    return pool


# --------------------------------------------------------------------------
# Situation (who, when) and picking
# --------------------------------------------------------------------------
def time_tag(hour: int) -> str:
    return ("umaga" if 5 <= hour < 11 else "tanghali" if 11 <= hour < 14
            else "hapon" if 14 <= hour < 18 else "gabi")


@dataclass(frozen=True)
class Context:
    when: dt.datetime
    people: int | None = None   # None = unknown (the touch UI asks who is in the photo)
    kind: str | None = None     # what the customer pressed: solo duo couple many group double

    @property
    def tags(self) -> frozenset:
        t = set()
        if self.kind in KIND_TAGS:
            t |= KIND_TAGS[self.kind]
        elif self.people:
            t.add({1: "solo", 2: "duo", 3: "trio"}.get(self.people, "group"))
            if self.people >= 2:
                t.add("many")          # two or more: group wording
        t.add(time_tag(self.when.hour))
        t.add("weekend" if self.when.weekday() >= 5 else "weekday")
        return frozenset(t)

    def values(self, rng: random.Random) -> dict:
        v = {"araw": WEEKDAYS[self.when.weekday()],
             "oras": time_tag(self.when.hour),
             "percent": rng.randint(90, 100),
             "years": rng.choice(range(5, 41, 5))}
        if self.people:
            v["people"] = NUMBER_WORDS.get(self.people, str(self.people))
        return v

    def fits(self, line: Line) -> bool:
        # Group size unknown (CLI, tests): ignore the people tags so a line is still found.
        need = line.tags if self.people else line.tags - PEOPLE_TAGS
        if not need <= self.tags:
            return False
        return "people" not in line.needs or bool(self.people)


def fill(line: Line, ctx: Context, rng: random.Random) -> str:
    """Return the line's text with {placeholders} filled in."""
    return line.text.format_map(ctx.values(rng)) if line.needs else line.text


class Picker:
    """Weighted, context-aware picking with a short memory of recent picks."""

    def __init__(self, history_path: str | os.PathLike | None = None):
        self.history_path = Path(history_path) if history_path else None
        self.recent: dict[str, list[str]] = {k: [] for k in KINDS}
        if self.history_path and self.history_path.is_file():
            try:
                raw = json.loads(self.history_path.read_text(encoding="utf-8"))
                for k in KINDS:
                    self.recent[k] = [str(x) for x in raw.get(k, [])][-60:]
            except (ValueError, OSError):
                pass

    def pick(self, kind: str, lines: list[Line], ctx: Context,
             rng: random.Random, boost: int = 3, k: int = 1,
             exclude: frozenset = frozenset()) -> list[Line]:
        ok = [l for l in lines if ctx.fits(l) and l.text not in exclude]
        remember = set(self.recent[kind][-max(1, min(40, len(lines) // 3)):])
        fresh = [l for l in ok if l.text not in remember]
        pool = fresh if len(fresh) >= min(k, len(ok)) else ok
        chosen: list[Line] = []
        for _ in range(min(k, len(pool))):
            weights = [(6 if l.tags & SPECIFIC_PEOPLE else 3 if l.tags else 1)
                       * (boost if l.custom else 1) for l in pool]
            c = rng.choices(pool, weights)[0]
            chosen.append(c)
            pool = [l for l in pool if l is not c]
        self.recent[kind] += [c.text for c in chosen]
        self.recent[kind] = self.recent[kind][-60:]
        return chosen

    def save(self) -> None:
        if not self.history_path:
            return
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.history_path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.recent, f, ensure_ascii=False)
        os.replace(tmp, self.history_path)
