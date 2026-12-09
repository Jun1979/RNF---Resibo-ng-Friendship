"""Humor admin operations (used by the PIN-protected kiosk admin).

No HTTP here: kiosk.py routes requests to these methods. Every line goes
through the same validation as the built-in files. The preview uses a
synthetic demo photo; no customer photo is touched.
"""
from __future__ import annotations

import datetime as dt
import dataclasses
import io
import random
import re
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import humor as H  # noqa: E402
import receipt as R  # noqa: E402

_DEMO = None


def _demo_photo():
    global _DEMO
    if _DEMO is None:
        _DEMO = R.demo_photo()
    return _DEMO


def clean_error(e: Exception) -> str:
    """Drop internal 'line: ' style prefixes from messages shown to the buyer."""
    return re.sub(r"^(line|custom|price): ", "", str(e))


def _kind(b: dict) -> str:
    k = b.get("kind")
    if k not in H.KINDS:
        raise ValueError("unknown kind")
    return k


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError("expected a whole number") from None


class Api:
    """All humor operations; the HTTP layer only routes to these."""

    def __init__(self, store: H.CustomStore, brand_provider=None, themes_provider=None,
                 look_provider=None):
        self.store = store
        self.lock = threading.Lock()
        self.look_provider = look_provider        # () -> receipt.Look | None
        self.brand_provider = brand_provider      # () -> receipt.Brand | None
        self.themes_provider = themes_provider

    def state(self) -> dict:
        built = H.load_builtin()
        out = {"settings": dict(self.store.settings), "tags": {
            "people": sorted(H.PEOPLE_TAGS, key=["solo", "many", "duo", "couple", "trio", "group", "double"].index),
            "time": ["umaga", "tanghali", "hapon", "gabi"],
            "day": ["weekend", "weekday"]},
            "fields": sorted(H.FIELDS), "kinds": {}}
        for kind in H.KINDS:
            off = set(self.store.data["disabled"][kind])
            builtin = [{"text": l.text, "tags": sorted(l.tags),
                        "price": f"{l.cents / 100:.2f}" if kind == "items" else None,
                        "disabled": l.text in off} for l in built[kind]]
            mine = [dict(e, index=i)
                    for i, e in enumerate(self.store.entries(kind))]
            out["kinds"][kind] = {
                "label": H.KIND_LABEL[kind], "max_len": H.MAX_LEN[kind],
                "builtin": builtin, "custom": mine}
        try:
            pool = H.load_pool(custom=self.store)
            out["counts"] = pool.counts()
            out["variety"] = pool.variety()
            out["pool_error"] = None
        except ValueError as e:
            out["counts"], out["variety"], out["pool_error"] = None, 0, str(e)
        return out

    def add(self, b: dict) -> dict:
        with self.lock:
            self.store.add(_kind(b), str(b.get("text", "")), b.get("price", "0"),
                           b.get("tags", []))
        return self.state()

    def delete(self, b: dict) -> dict:
        with self.lock:
            self.store.delete(_kind(b), _int(b.get("index")))
        return self.state()

    def disable(self, b: dict) -> dict:
        with self.lock:
            self.store.set_disabled(_kind(b), str(b.get("text", "")),
                                    bool(b.get("disabled")))
        return self.state()

    def settings(self, b: dict) -> dict:
        with self.lock:
            self.store.set_settings(b.get("include_builtin"),
                                    b.get("custom_boost"),
                                    b.get("builtin_off"))
        return self.state()

    def import_(self, b: dict) -> dict:
        if not isinstance(b.get("data"), dict):
            raise ValueError("file is not a RNF humor backup")
        with self.lock:
            res = self.store.import_data(b["data"], bool(b.get("replace")))
        st = self.state()
        st["import"] = res
        return st

    def export(self) -> dict:
        return self.store.export_data()

    def preview(self, q: dict) -> bytes:
        """q is a parse_qs-style dict (values are lists)."""
        layout = q.get("layout", ["short"])[0]
        if layout not in ("short", "full"):
            raise ValueError("layout must be short or full")
        width = _int(q.get("width", ["576"])[0])
        if width not in (384, 576):
            raise ValueError("width must be 384 or 576")
        people_raw = q.get("people", [""])[0]
        kind = people_raw if people_raw in H.KIND_PEOPLE else None
        people = H.KIND_PEOPLE[kind] if kind else (None if people_raw in ("", "0", "none") else _int(people_raw))
        if people is not None and not 1 <= people <= 99:
            raise ValueError("people must be 1-99")
        seed = q.get("seed", [""])[0]
        rng = random.Random(_int(seed) if seed else None)
        theme = q.get("theme", [""])[0] or None
        with self.lock:
            pool = H.load_pool(custom=self.store, theme=theme)
        r = R.make_receipt(pool, rng, number=rng.randint(1, 9999),
                           when=dt.datetime.now(), people=people, kind=kind)
        brand = self.brand_provider() if self.brand_provider else None
        look = self.look_provider() if self.look_provider else None
        # Unsaved choices from the Business tab (font face / size) preview live.
        face = q.get("face", [""])[0]
        if face:
            if face not in R.FACES:
                raise ValueError("unknown font")
            look = dataclasses.replace(look or R.Look(), face=face)
        for key, lo, hi in (("pct", 70, 150),):
            raw = q.get(key, [""])[0]
            if raw:
                v = _int(raw)
                if not lo <= v <= hi:
                    raise ValueError("size must be 70-150")
                look = dataclasses.replace(look or R.Look(), pct=v)
        size = q.get("font", [""])[0]
        if size:
            if size not in R.FONT_FACTORS:
                raise ValueError("font must be small, normal or large")
            look = dataclasses.replace(look or R.Look(), font=size)
        tfont = q.get("tfont", [""])[0]
        if tfont:
            import decor
            if tfont not in decor.TITLE_FONTS:
                raise ValueError("unknown title font")
            look = dataclasses.replace(look or R.Look(), title_font=tfont)
        tpl_id = q.get("tpl", [""])[0]
        if tpl_id:                                           # an event template with the same look settings
            import event as EV
            try:
                tpl = EV.get(tpl_id)
            except KeyError:
                raise ValueError("unknown template") from None
            name = (q.get("name", [""])[0] or "Your Event")[:32]
            img = EV.render_strip(tpl, [_demo_photo()] * tpl["frames"], dt.datetime.now(), name=name,
                                  tagline="Salamat sa pagpunta!", footer="", width=width, brand=brand,
                                  look=look or R.Look())
        else:
            img = R.render(r, _demo_photo(), layout, width, brand, look=look)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
