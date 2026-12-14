"""What the AI really cost: one line per paid AI call, counted from the token numbers the service sends back.

Google and OpenAI bill image models by tokens (input, thinking/text output, picture output), not by a fixed price
per picture, so a fixed price list is only a guess. Each answer carries its own token counts; this file keeps them
with the price worked out from the list prices below, so the owner sees the real cost of every picture.

Stored in data/ai_spend.json: daily totals (about 13 months) and the last 60 calls. Numbers only: no photos,
no prompts, no keys.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
from pathlib import Path

# US$ per 1 million tokens: (text in, image in, text out incl. thinking, picture out).
# Google: Gemini API pricing page, Standard (paid) tier, read Dec 14, 2026. No free use for picture models.
# OpenAI: API pricing page, Standard, read Dec 14, 2026 (text output is not listed for picture models: the picture
# rate is used, so a stray text token is never counted as free).
RATES_READ_ON = "Dec 14, 2026"
RATES = {
    "gemini-3.1-flash-lite-image": (0.25, 0.25, 1.50, 30.0),
    "gemini-3.1-flash-image": (0.50, 0.50, 3.00, 60.0),
    "gemini-3-pro-image": (2.00, 2.00, 12.00, 120.0),
    "gemini-2.5-flash-image": (0.30, 0.30, 2.50, 30.0),
    "gemini-nano-banana-2.1": (1.50, 1.50, 7.50, 30.0),
    "gemini-nano-banana-3": (1.50, 1.50, 7.50, 30.0),
    "gpt-image-2.5-sunburst": (5.0, 8.0, 30.0, 30.0),
    "gpt-image-2.5-flare": (5.0, 8.0, 30.0, 30.0),
    "gpt-image-2.6-sunburst": (5.0, 8.0, 30.0, 30.0),
    "gpt-image-2.6-flare": (5.0, 8.0, 30.0, 30.0),
}
KINDS = {"aifun": "AI Photo Fun", "look": "Online strip look", "test": "Owner test", "art": "Art maker",
         "roast": "Smart roast"}
NO_PICTURE_KINDS = ("roast",)       # text-only answers: shown per check, kept out of the per-picture average
TOKEN_KEYS = ("in_text", "in_image", "out_text", "out_image")
KEEP_DAYS = 400
KEEP_RECENT = 60


def rates_for(model: str):
    """List price for a model name, also for a dated or "-preview" name of it (longest known name that fits)."""
    m = str(model or "").strip().lower()
    for known in sorted(RATES, key=len, reverse=True):
        if m == known or m.startswith(known + "-") or m.startswith(known + "@"):
            return RATES[known]
    return None


def _num(v) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return 0
    return n if 0 <= n < 100_000_000 else 0


def _by_modality(details) -> dict:
    out = {}
    if isinstance(details, list):
        for d in details:
            if isinstance(d, dict):
                mod = str(d.get("modality", "")).upper()
                out[mod] = out.get(mod, 0) + _num(d.get("tokenCount"))
    return out


def usage_of(data, provider: str) -> dict | None:
    """Token counts from one answer, split the way the price list splits them. None when the answer has none."""
    if not isinstance(data, dict):
        return None
    if provider == "gemini":
        um = data.get("usageMetadata")
        if isinstance(um, dict):
            prompt, cand, thoughts = _num(um.get("promptTokenCount")), _num(um.get("candidatesTokenCount")), _num(um.get("thoughtsTokenCount"))
            pin, pout = _by_modality(um.get("promptTokensDetails")), _by_modality(um.get("candidatesTokensDetails"))
            in_image = min(pin.get("IMAGE", 0), prompt)
            if pout:
                out_image, out_text = pout.get("IMAGE", 0), cand - pout.get("IMAGE", 0)
            else:
                out_image, out_text = cand, 0          # a picture model's answer is the picture
            u = {"in_text": prompt - in_image, "in_image": in_image, "out_text": max(0, out_text) + thoughts,
                 "out_image": out_image}
            return u if any(u.values()) else None
        us = data.get("usage")                     # the newer interactions call
        if isinstance(us, dict):
            tin = _num(us.get("total_input_tokens") or us.get("input_tokens"))
            tout = _num(us.get("total_output_tokens") or us.get("output_tokens"))
            think = _num(us.get("total_thought_tokens") or us.get("thought_tokens") or us.get("thoughts_tokens"))
            u = {"in_text": tin, "in_image": 0, "out_text": think, "out_image": tout}
            return u if any(u.values()) else None
        return None
    if provider == "openai":
        us = data.get("usage")
        if not isinstance(us, dict):
            return None
        tin, tout = _num(us.get("input_tokens")), _num(us.get("output_tokens"))
        din = us.get("input_tokens_details") if isinstance(us.get("input_tokens_details"), dict) else {}
        dout = us.get("output_tokens_details") if isinstance(us.get("output_tokens_details"), dict) else {}
        in_image = min(_num(din.get("image_tokens")), tin)
        out_text = min(_num(dout.get("text_tokens")), tout)
        u = {"in_text": tin - in_image, "in_image": in_image, "out_text": out_text, "out_image": tout - out_text}
        return u if any(u.values()) else None
    return None


def cost_usd(model: str, u: dict) -> float | None:
    r = rates_for(model)
    if r is None or not u:
        return None
    return round(sum(_num(u.get(k)) * rate for k, rate in zip(TOKEN_KEYS, r)) / 1_000_000, 6)


def _empty() -> dict:
    return {"calls": 0, "pictures": 0, "usd": 0.0, "unpriced": 0, **{k: 0 for k in TOKEN_KEYS}}


class Spend:
    """Thread-safe store of paid AI calls. A broken or missing file starts empty; a full disk never stops the booth."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.d = self._load()
        self.on_add = None          # the booth's AI expense balance: called with every new entry

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("days"), dict) and isinstance(d.get("recent"), list):
                return d
        except (OSError, ValueError):
            pass
        return {"days": {}, "recent": []}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".spend-", suffix=".tmp")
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

    def add(self, *, what: str, provider: str, model: str, usage: dict, picture: bool, now=None, usd=None) -> dict:
        """usd: the price worked out by the caller (Smart roast uses the supplier's prices in the super-admin screen);
        when not given it comes from the list prices above."""
        now = now or dt.datetime.now()
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 <= usd < 1000:
            usd = cost_usd(model, usage)
        else:
            usd = round(float(usd), 6)
        entry = {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "what": what if what in KINDS else "aifun",
                 "provider": provider, "model": str(model)[:60], "picture": bool(picture),
                 **{k: _num(usage.get(k)) for k in TOKEN_KEYS}, "usd": usd}
        with self.lock:
            day = self.d["days"].setdefault(now.strftime("%Y-%m-%d"), {})
            for key in ("all", entry["what"]):
                t = day.setdefault(key, _empty())
                t["calls"] += 1
                t["pictures"] += 1 if picture else 0
                if usd is None:
                    t["unpriced"] += 1
                else:
                    t["usd"] = round(t["usd"] + usd, 6)
                for k in TOKEN_KEYS:
                    t[k] += entry[k]
            self.d["recent"] = ([entry] + self.d["recent"])[:KEEP_RECENT]
            for old in sorted(self.d["days"])[:-KEEP_DAYS]:
                del self.d["days"][old]
            try:
                self._save()
            except OSError:
                pass
        if self.on_add is not None:
            try:
                self.on_add(entry)
            except Exception:      # noqa: BLE001 - the balance never stops a picture
                pass
        return entry

    def clear(self) -> None:
        with self.lock:
            self.d = {"days": {}, "recent": []}
            try:
                self._save()
            except OSError:
                pass

    def _sum(self, days, what="all") -> dict:
        t = _empty()
        for day in days:
            src = self.d["days"].get(day, {}).get(what)
            if src:
                for k in t:
                    t[k] = t[k] + src.get(k, 0) if k != "usd" else round(t[k] + src.get(k, 0.0), 6)
        return t

    def summary(self, usd_php: float, today=None) -> dict:
        today = today or dt.date.today()
        rate = float(usd_php)
        with self.lock:
            month_days = [d for d in self.d["days"] if d.startswith(today.strftime("%Y-%m"))]

            def php(t, days=None):
                out = dict(t)
                out["php"] = round(t["usd"] * rate, 2)
                # the average per picture leaves out the text-only calls (Smart roast), which make no picture
                usd_pics = t["usd"] - (sum(self._sum(days, k)["usd"] for k in NO_PICTURE_KINDS) if days is not None else 0)
                out["php_each"] = round(max(0.0, usd_pics) * rate / t["pictures"], 2) if t["pictures"] else None
                out["php_per_call"] = round(t["usd"] * rate / t["calls"], 2) if t["calls"] else None
                return out
            by_kind = {k: php(self._sum(month_days, k)) for k in KINDS}
            recent = [dict(e, php=None if e["usd"] is None else round(e["usd"] * rate, 2)) for e in self.d["recent"]]
            today_days = [today.isoformat()]
            return {"today": php(self._sum(today_days), today_days), "month": php(self._sum(month_days), month_days),
                    "roast_today": php(self._sum(today_days, "roast")), "roast_month": php(self._sum(month_days, "roast")),
                    "month_name": today.strftime("%B %Y"),
                    "month_by_kind": {k: v for k, v in by_kind.items() if v["calls"]},
                    "recent": recent, "kinds": KINDS, "no_picture_kinds": list(NO_PICTURE_KINDS), "rates_read_on": RATES_READ_ON, "usd_php": rate}


def words(entry, usd_php) -> str:
    """One short line for a log: the peso cost and the tokens behind it ("" when nothing was billed)."""
    if not entry:
        return ""
    toks = (f"{entry.get('in_text', 0) + entry.get('in_image', 0):,} in, {entry.get('out_text', 0):,} thinking/text, "
            f"{entry.get('out_image', 0):,} picture tokens")
    usd = entry.get("usd")
    if usd is None:
        return f"price unknown for this model ({toks})"
    return f"P{usd * float(usd_php):.2f} ({toks})"
