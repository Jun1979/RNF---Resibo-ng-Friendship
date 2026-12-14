"""AI expense balance: prepaid load in pesos that the booth's own AI use really takes from.

The booth supplier loads pesos (super-admin screen). Every paid AI answer that the cost ledger (aispend.py) writes
down is taken from the balance at its real cost: tokens x list price x the exchange rate, times the supplier's
price multiplier (1 = the real cost). When the balance is used up and "stop when empty" is on, the booth stops
asking the AI (AI Photo Fun hides, online strips use the booth's own look, Smart roast prints the normal jokes).

Pictures made with the Art maker are the supplier's own and are not taken from the client's load.
Stored in data/ai_wallet.json: numbers and dates only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
from pathlib import Path

FREE_KINDS = ("art",)          # the supplier's own pictures (hidden Art maker): not taken from the client's load
NO_PICTURE_KINDS = ("roast",)  # Smart roast makes no picture: left out of the "pictures left" estimate
KEEP_LOADS = 30
MAX_PHP = 1_000_000.0


def _money(v, what: str, lo: float = 0.0, hi: float = MAX_PHP) -> float:
    if isinstance(v, bool):
        raise ValueError(f"{what}: type a number")
    try:
        x = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"{what}: type a number") from None
    if x != x or not lo <= x <= hi:          # x != x: NaN
        raise ValueError(f"{what} must be {lo:,.0f} to {hi:,.0f}")
    return round(x, 2)


def _default() -> dict:
    return {"on": False, "balance_php": 0.0, "loaded_php": 0.0, "used_php": 0.0, "pic_used_php": 0.0,
            "charges": 0, "pictures": 0, "markup": 1.0, "stop_when_empty": True, "since": "", "loads": []}


class Wallet:
    """Thread-safe prepaid AI load. A broken or missing file starts with the balance off (nothing is blocked)."""

    def __init__(self, path, clock=dt.datetime.now):
        self.path = Path(path)
        self.clock = clock
        self.lock = threading.Lock()
        self.d = self._load()

    def _load(self) -> dict:
        d = _default()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return d
        if not isinstance(raw, dict):
            return d
        for k in ("balance_php", "loaded_php", "used_php", "pic_used_php"):
            v = raw.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and -MAX_PHP <= v <= 10 * MAX_PHP:
                d[k] = float(v)
        for k in ("charges", "pictures"):
            if isinstance(raw.get(k), int) and not isinstance(raw.get(k), bool) and raw[k] >= 0:
                d[k] = raw[k]
        m = raw.get("markup")
        if isinstance(m, (int, float)) and not isinstance(m, bool) and 0.1 <= m <= 100:
            d["markup"] = float(m)
        for k in ("on", "stop_when_empty"):
            if isinstance(raw.get(k), bool):
                d[k] = raw[k]
        if isinstance(raw.get("since"), str):
            d["since"] = raw["since"][:20]
        if isinstance(raw.get("loads"), list):
            d["loads"] = [x for x in raw["loads"] if isinstance(x, dict)][-KEEP_LOADS:]
        return d

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".wallet-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.d, f, separators=(",", ":"))
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _now(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M")

    # -- supplier (super-admin) -------------------------------------------
    def load(self, php) -> None:
        """Add load: the amount is added to what is left. The balance is switched on."""
        amt = _money(php, "Load amount")
        if amt <= 0:
            raise ValueError("Load amount must be more than 0")
        with self.lock:
            if not self.d["on"] and not self.d["loads"]:
                self.d["since"] = self.clock().date().isoformat()
            self.d["on"] = True
            self.d["balance_php"] = round(self.d["balance_php"] + amt, 4)
            self.d["loaded_php"] = round(self.d["loaded_php"] + amt, 4)
            self.d["loads"] = (self.d["loads"] + [{"at": self._now(), "php": amt, "after": round(self.d["balance_php"], 2)}])[-KEEP_LOADS:]
            self._save()

    def set_balance(self, php) -> None:
        """Correct the balance to an exact amount (kept in the load list as a correction)."""
        amt = _money(php, "Balance")
        with self.lock:
            self.d["on"] = True
            if not self.d["since"]:
                self.d["since"] = self.clock().date().isoformat()
            self.d["balance_php"] = amt
            self.d["loads"] = (self.d["loads"] + [{"at": self._now(), "set": amt, "after": amt}])[-KEEP_LOADS:]
            self._save()

    def set_options(self, markup=None, stop_when_empty=None, on=None) -> None:
        with self.lock:
            if markup is not None:
                m = _money(markup, "Price multiplier", 0.1, 100)
                self.d["markup"] = m
            if stop_when_empty is not None:
                if not isinstance(stop_when_empty, bool):
                    raise ValueError("stop_when_empty must be true or false")
                self.d["stop_when_empty"] = stop_when_empty
            if on is not None:
                if not isinstance(on, bool):
                    raise ValueError("on must be true or false")
                self.d["on"] = on
            self._save()

    # -- every paid AI answer ---------------------------------------------
    def charge(self, entry: dict, usd_php) -> float | None:
        """Take one paid AI answer from the balance. Returns the pesos taken (None: nothing taken)."""
        if not isinstance(entry, dict) or entry.get("what") in FREE_KINDS:
            return None
        usd = entry.get("usd")
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd < 0:
            return None
        try:
            rate = float(usd_php)
        except (TypeError, ValueError):
            return None
        if not rate > 0:
            return None
        with self.lock:
            if not self.d["on"]:
                return None
            php = round(float(usd) * rate * float(self.d["markup"]), 4)
            self.d["balance_php"] = round(self.d["balance_php"] - php, 4)
            self.d["used_php"] = round(self.d["used_php"] + php, 4)
            self.d["charges"] += 1
            if entry.get("what") not in NO_PICTURE_KINDS:
                self.d["pic_used_php"] = round(self.d["pic_used_php"] + php, 4)
                self.d["pictures"] += 1 if entry.get("picture") else 0
            try:
                self._save()
            except OSError:
                pass                     # a full disk never stops the booth; the amount stays counted in memory
            return php

    def blocked(self) -> bool:
        """True when the balance is on, used up, and the booth should stop asking the AI."""
        with self.lock:
            return bool(self.d["on"] and self.d["stop_when_empty"] and self.d["balance_php"] <= 0)

    # -- what the screens see ---------------------------------------------
    def _view(self) -> dict:
        d = json.loads(json.dumps(self.d))
        each = d["pic_used_php"] / d["pictures"] if d["pictures"] else None
        bal = d["balance_php"]
        last_load = next((x.get("php") or x.get("set") for x in reversed(d["loads"]) if x.get("php") or x.get("set")), 0) or 0
        return {"on": d["on"], "balance_php": round(bal, 2), "stop_when_empty": d["stop_when_empty"],
                "empty": d["on"] and bal <= 0, "low": d["on"] and 0 < bal <= 0.2 * float(last_load),
                "blocked": bool(d["on"] and d["stop_when_empty"] and bal <= 0),
                "pictures_left": int(bal / each) if (each and bal > 0) else None,
                "since": d["since"], "loads": [dict(x) for x in reversed(d["loads"])][:10]}

    def public(self) -> dict:
        """For the client's admin: the balance only. No cost per picture, no multiplier."""
        with self.lock:
            v = self._view()
        for x in v["loads"]:
            x.pop("after", None)
        return v

    def snapshot(self) -> dict:
        """For the super-admin screen: everything."""
        with self.lock:
            d = json.loads(json.dumps(self.d))
            v = self._view()
        v["loads"] = [dict(x) for x in reversed(d["loads"])]
        v.update({"loaded_php": round(d["loaded_php"], 2), "used_php": round(d["used_php"], 2), "charges": d["charges"],
                  "pictures": d["pictures"], "markup": d["markup"],
                  "php_each": round(d["pic_used_php"] / d["pictures"], 2) if d["pictures"] else None})
        return v
