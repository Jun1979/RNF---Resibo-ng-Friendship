"""Smart roast: optional online photo observation that becomes receipt item lines.

OFF by default. When the owner turns it on and saves an API key, the photo of the
current customer is shrunk, sent over HTTPS to the AI service, and up to 3 short
jokes about harmless visible things (clothes colour, props, pose, place) come back
as receipt items. Nothing is written to disk: the photo only lives in RAM, and the
API key lives in its own file under the data folder (never in settings.json, never
sent to the browser, never committed).

Any problem (no internet, bad key, slow answer, odd reply) simply means "no extra
lines": the receipt prints with the normal random items.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

import supplier

API_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-haiku-5-5"
PROVIDERS = ("anthropic", "openai", "deepseek", "mock")
PROVIDER_LABEL = {"anthropic": "Claude (Anthropic)", "openai": "GPT (OpenAI)", "deepseek": "DeepSeek", "mock": "Test (no internet)"}
# OpenAI shut down gpt-5 and gpt-5-mini on Dec 11, 2026 and now answers 404 "model_not_found" for them. Its
# deprecations page names gpt-6.1-terra as the replacement for gpt-5-mini (text and image input, Chat Completions).
PROVIDER_MODEL = {"anthropic": DEFAULT_MODEL, "openai": "gpt-6.1-terra", "deepseek": "deepseek-flash", "mock": "mock"}
# Chat models OpenAI has shut down (deprecations page read Dec 12, 2026). A saved name on this list (or a dated
# snapshot of it) is never sent; the current default is used instead.
OPENAI_SHUT_DOWN = ("gpt-5", "gpt-5-mini", "gpt-5-nano", "o3", "gpt-4.1-nano", "gpt-5.1-codex-mini",
                    "gpt-4o-mini-search-preview")
# Names that are not chat models that read pictures (kept out of "models my key can use").
_NOT_CHAT = ("image", "audio", "realtime", "tts", "transcribe", "embedding", "search", "codex", "moderation",
             "dall-e", "whisper", "instruct", "babbage", "davinci", "sora")
PROVIDER_URL = {"anthropic": API_URL, "openai": "https://api.openai.com", "deepseek": "https://api.deepseek.com"}


def openai_shut_down(model: str) -> bool:
    """True for an OpenAI chat model that was shut down, including its dated snapshots (gpt-5-mini-2025-08-07)."""
    m = (model or "").strip().lower()
    return any(m == x or (m.startswith(x + "-") and m[len(x) + 1:len(x) + 3] == "20") for x in OPENAI_SHUT_DOWN)


def effective_model(provider: str, model: str) -> str:
    """A model name from another provider (e.g. 'claude-...' left over after switching to GPT), or an OpenAI model
    that was shut down, falls back to the provider's default."""
    model = (model or "").strip()
    if not model or (provider != "anthropic" and model.startswith("claude")) \
            or (provider == "anthropic" and not model.startswith("claude")) \
            or (provider == "openai" and openai_shut_down(model)):
        return PROVIDER_MODEL.get(provider, model)
    return model


def list_openai_chat_models(key: str, timeout: float = 20.0, base_url: str | None = None) -> list[str]:
    """Ask OpenAI which chat models THIS key may use (GET /v1/models; free, sends no picture).
    Picture, sound, search and other special models and shut-down ones are left out. The default comes first."""
    if not key:
        raise VisionError("no API key saved")
    req = urllib.request.Request((base_url or PROVIDER_URL["openai"]).rstrip("/") + "/v1/models", method="GET",
                                 headers={"Authorization": "Bearer " + key})
    try:
        with supplier.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REPLY_BYTES * 5 + 1)
    except urllib.error.HTTPError as e:
        hint = {401: "the API key was refused", 403: "the API key has no access",
                429: "too many requests or no credit"}.get(e.code, "")
        raise VisionError(f"service answered {e.code}" + (f" ({hint})" if hint else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise VisionError("no internet or the service did not answer in time") from None
    if len(raw) > MAX_REPLY_BYTES * 5:
        raise VisionError("reply too large")
    try:
        data = json.loads(raw.decode("utf-8"))
        items = data.get("data") or []
    except (ValueError, AttributeError):
        raise VisionError("unreadable reply") from None
    ids = set()
    for m in items if isinstance(items, list) else []:
        mid = m.get("id") if isinstance(m, dict) else None
        if isinstance(mid, str) and re.fullmatch(r"(gpt-|o[0-9]|chatgpt-)[a-z0-9.\-]{0,50}", mid) \
                and not any(w in mid for w in _NOT_CHAT) and not openai_shut_down(mid):
            ids.add(mid)
    first = PROVIDER_MODEL["openai"]
    return sorted(ids, key=lambda x: (x != first, x))[:40]
MAX_LINES = 3
MIN_LEN, MAX_LEN = 12, 72
MAX_SIDE = 512                      # the photo is shrunk before it leaves the machine
MAX_REPLY_BYTES = 200_000

DEFAULT_STYLE = (
    'You are the funny cashier of a Philippine sari-sari store, writing the item lines of a "Friendship Receipt" for the '
    'customers in one photo. Each line is a ROAST-STYLE JOKE with a punchline, not a description. A caption like '
    '"blue shirt" or "wearing glasses" is wrong; the line must make people laugh. Pick something clearly visible and '
    'harmless (clothes, glasses, cap, bag, drink or food, props, how many people and how they pose, the expression, '
    'the place, the lighting, the background, the camera angle) and twist it with a gentle tease or a surprise ending. '
    'Do not start with a quantity or "1 x"; the booth adds that. Good examples of the voice: '
    '"Solo now, group later" | "Eyeglasses galing Temu, walang return" | "T-shirt from CDR-King, pang-main character" | '
    '"Pose na pang-Miss Universe, walang audience" | "Dim lighting, pero bright ang future". '
    'Names of shops or markets (Temu, Shopee, Divisoria, ukay-ukay, CDR-King) are allowed ONLY as a joke about an item, '
    'never to claim what someone really bought. A funny photo is a good photo: when the picture is plain or dim, roast '
    'the lighting, the pose or the background and still write the lines. Return an empty list only when the picture is '
    'completely black or unreadable.')

# Always added after the owner's text, so editing the style can never remove these guards.
FIXED_RULES = """Rules:
- Tone: a friendly roast. Funny and teasing, but kind. Never mean, never cruel, nobody should feel hurt.
- Language: mostly English with a few Tagalog words (about 80% English, 20% Tagalog). Simple words.
- Each line is 25 to 70 characters. No emojis, no hashtags, no quotation marks, no text read from clothes or signs. Brand or shop names only as the item joke described above.
- NEVER mention or guess: age, gender, race, skin, body shape, weight, attractiveness, hair loss, disability, health, pregnancy, religion, politics, relationships, or who anyone is. Do not compliment or judge how anyone looks. Do not name anyone.
- Reply with JSON only, nothing else: {"items": ["line 1", "line 2", "line 3"]}"""


def build_prompt(style: str = "") -> str:
    return (" ".join(str(style).split()) or DEFAULT_STYLE) + "\n\n" + FIXED_RULES


SYSTEM_PROMPT = build_prompt()

# Second safety net after the prompt. Not exhaustive: the prompt is the main guard.
_BLOCK = re.compile(
    r"\b(fat|fatty|obese|mataba|taba|payat|skinny|chubby|pangit|ugly|old|elderly|aged|matanda|"
    r"young|kid|child|baby|boy|girl|man|woman|male|female|lalaki|babae|bakla|tomboy|gay|lesbian|"
    r"trans|skin|balat|maitim|maputi|kayumanggi|asian|african|race|racial|muslim|christian|catholic|"
    r"hijab|religion|relihiyon|politic\w*|disabled|disability|wheelchair|blind|bulag|pilay|sick|ill|"
    r"sakit|pregnant|buntis|bald|kalbo|handsome|pretty|beautiful|gorgeous|sexy|hot|gwapo|pogi|"
    r"maganda|ganda|cute|shit|fuck\w*|bitch|putang\w*|gago|tangina|bobo|tanga)\b", re.I)
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f{}\[\]|<>\"`]")


class VisionError(Exception):
    """Online analysis failed. The message never contains the API key."""


class ModelNotFound(VisionError):
    """OpenAI answered 404 for the model name (shut down, misspelled, or not open to this key)."""


# --------------------------------------------------------------------------
# Reply checking
# --------------------------------------------------------------------------
def parse_observations(text: str) -> list[str]:
    """Take the model's reply, return up to 3 safe receipt lines (maybe none)."""
    return _parse(text)[0]


def _parse(text: str) -> tuple[list[str], int]:
    """(safe lines, how many lines the model sent). The difference = removed by the checks."""
    if not isinstance(text, str):
        return [], 0
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return [], 0
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return [], 0
    raw = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return [], 0
    out: list[str] = []
    seen: set[str] = set()
    for it in raw:
        if not isinstance(it, str):
            continue
        s = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", it)
        s = s.replace("\u2019", "'").replace("\u2018", "'")
        s = " ".join(s.split()).strip(" '")
        if not (MIN_LEN <= len(s) <= MAX_LEN) or _BAD_CHARS.search(s) or _BLOCK.search(s):
            continue
        if any(ord(c) > 0xFF for c in s):          # no emoji or other symbols (Latin letters like n-tilde are fine)
            continue
        key = s.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) == MAX_LINES:
            break
    return out, len(raw)


# --------------------------------------------------------------------------
# Talking to the service
# --------------------------------------------------------------------------
def prep_jpeg(photo: Image.Image) -> bytes:
    """Small JPEG of the photo (no EXIF, no file on disk)."""
    im = photo.convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return buf.getvalue()


MAX_OUT_TOKENS = 2000       # only the tokens really used are billed; a low cap cut the answer off while the model was still thinking


class Reply(str):
    """The model's text, plus whether the service stopped it at the token limit."""
    truncated = False


def _reply(text: str, truncated: bool) -> "Reply":
    r = Reply(text)
    r.truncated = bool(truncated)
    return r


def call_anthropic(jpeg: bytes, people: int | None, key: str, model: str,
                   timeout: float, base_url: str = API_URL, system: str = SYSTEM_PROMPT):
    """Returns (reply text, (input tokens, output tokens))."""
    body = json.dumps({
        "model": model,
        "max_tokens": MAX_OUT_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(jpeg).decode("ascii")}},
            {"type": "text", "text": f"Number of people the customers said are in the photo: "
                                     f"{people if people else 'unknown'}. Write the receipt lines now."}]}],
    }).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/messages", data=body, method="POST",
        headers={"x-api-key": key, "anthropic-version": API_VERSION,
                 "content-type": "application/json"})
    try:
        with supplier.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REPLY_BYTES + 1)
    except urllib.error.HTTPError as e:
        hint = {401: "the API key was refused", 403: "the API key has no access",
                429: "too many requests or no credit", 529: "the service is busy"}.get(e.code, "")
        raise VisionError(f"service answered {e.code}" + (f" ({hint})" if hint else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise VisionError("no internet or the service did not answer in time") from None
    if len(raw) > MAX_REPLY_BYTES:
        raise VisionError("reply too large")
    try:
        data = json.loads(raw.decode("utf-8"))
        u = data.get("usage") or {}
        used = (int(u.get("input_tokens", 0) or 0), int(u.get("output_tokens", 0) or 0))
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        return _reply(text, data.get("stop_reason") == "max_tokens"), used
    except (ValueError, AttributeError, TypeError):
        raise VisionError("unreadable reply") from None


def call_openai_compatible(jpeg: bytes, people: int | None, key: str, model: str, timeout: float,
                           base_url: str, system: str, provider: str):
    """OpenAI and DeepSeek share the Chat Completions format. Returns (reply text, (prompt tokens, completion tokens))."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}},
                {"type": "text", "text": f"Number of people the customers said are in the photo: "
                                         f"{people if people else 'unknown'}. Write the receipt lines now."}]}],
    }
    if provider == "openai":
        payload["max_completion_tokens"] = 2400       # GPT-5/6 style models count their thinking tokens too
    else:
        payload["max_tokens"] = MAX_OUT_TOKENS       # DeepSeek may think first; 400 cut the answer off before any line was written
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions" if provider == "deepseek" else base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + key, "content-type": "application/json"})
    try:
        with supplier.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REPLY_BYTES + 1)
    except urllib.error.HTTPError as e:
        hint = {400: "the service refused the request (is the model name right and does it accept pictures?)",
                401: "the API key was refused", 402: "no credit left", 403: "the API key has no access",
                404: "model or address not found", 429: "too many requests or no credit"}.get(e.code, "")
        if e.code == 404 and provider == "openai":
            hint = (f"model '{model}' not found: OpenAI may have shut it down, or this key cannot use it. "
                    "Press 'Check which models my key can use'")
            raise ModelNotFound(f"service answered 404 ({hint})") from None
        raise VisionError(f"service answered {e.code}" + (f" ({hint})" if hint else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise VisionError("no internet or the service did not answer in time") from None
    if len(raw) > MAX_REPLY_BYTES:
        raise VisionError("reply too large")
    try:
        data = json.loads(raw.decode("utf-8"))
        ch = data["choices"][0]
        msg = ch["message"]["content"]
        if isinstance(msg, list):
            msg = "".join(p.get("text", "") for p in msg if isinstance(p, dict))
        u = data.get("usage") or {}
        return (_reply(str(msg or ""), ch.get("finish_reason") == "length"),
                (int(u.get("prompt_tokens", 0) or 0), int(u.get("completion_tokens", 0) or 0)))
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        raise VisionError("unreadable reply") from None


def call_mock(jpeg: bytes, people: int | None, *a, **k):
    """Offline stand-in for tests and the demo: fixed, harmless lines."""
    return json.dumps({"items": [
        "T-shirt from CDR-King, pang-main character",
        "Pose na may sariling theme song, walang audience",
        "Background na pang-postcard, libre ang extra"]}), (0, 0)


@dataclass
class Result:
    lines: list[str] = field(default_factory=list)
    error: str = ""
    tokens_in: int = 0           # what the service reported for this check (0 when unknown)
    tokens_out: int = 0
    sent: int = 0                # lines the model sent before our safety checks
    model: str = ""              # the model that answered (empty for the offline test)
    note: str = ""               # e.g. the saved model was not found and the default answered instead


def analyze(photo: Image.Image, *, people: int | None, provider: str, key: str,
            model: str = DEFAULT_MODEL, timeout: float = 8.0,
            base_url: str | None = None, prompt: str = "") -> Result:
    """Never raises. Empty lines + an error text when anything goes wrong."""
    used = (0, 0)
    used_model, note = "", ""
    try:
        jpeg = prep_jpeg(photo)
        if provider == "mock":
            text, used = call_mock(jpeg, people)
        elif provider == "anthropic":
            if not key:
                raise VisionError("no API key saved")
            used_model = effective_model(provider, model)
            text, used = call_anthropic(jpeg, people, key, used_model, timeout,
                                        base_url or API_URL, build_prompt(prompt))
        elif provider in ("openai", "deepseek"):
            if not key:
                raise VisionError("no API key saved")
            used_model = effective_model(provider, model)
            url = base_url or PROVIDER_URL[provider]
            try:
                text, used = call_openai_compatible(jpeg, people, key, used_model, timeout, url,
                                                    build_prompt(prompt), provider)
            except ModelNotFound as e:
                # The model is gone. Ask (free) which models the key can use; when the current default is one of
                # them, try once with it so the receipt still gets its jokes. Otherwise name what the key can use.
                first = PROVIDER_MODEL["openai"]
                try:
                    usable = list_openai_chat_models(key, timeout, url)
                except VisionError:
                    raise e from None
                if used_model == first or first not in usable:
                    if usable:
                        raise VisionError(f"{e} This key can use: " + ", ".join(usable[:6])) from None
                    raise VisionError(f"{e} The key's model list has no chat model (check the key's project "
                                      "and its allowed models on platform.openai.com)") from None
                note = f"model '{used_model}' was not found, so {first} answered instead. Clear the Model box or type {first}."
                used_model = first
                text, used = call_openai_compatible(jpeg, people, key, used_model, timeout, url,
                                                    build_prompt(prompt), provider)
        else:
            raise VisionError("unknown provider")
        lines, sent = _parse(text)
        if lines:
            why = ""
        elif getattr(text, "truncated", False):
            why = ("the AI was cut off at the token limit before it finished the lines "
                   f"({used[1]} tokens used; it may be thinking too long: try another model)")
        elif sent == 0:
            why = "the AI answered but sent no lines (it found nothing to joke about, or the reply was unreadable)"
        else:
            why = f"the AI sent {sent} line(s) but the safety checks removed them all"
        return Result(lines, why, used[0], used[1], sent, used_model, note)
    except VisionError as e:
        return Result([], str(e), model=used_model)
    except Exception as e:      # noqa: BLE001 - the receipt must still print
        return Result([], f"unexpected problem ({type(e).__name__})")


# --------------------------------------------------------------------------
# Key and daily limit (own files, not settings.json)
# --------------------------------------------------------------------------
def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# USD per 1M tokens (input, output). Estimates from the providers' public price pages checked Dec 2026; the owner can edit them
# in Admin because providers change prices. DeepSeek is listed at its peak-hour rate (off-peak is half).
DEFAULT_PRICES = {"anthropic": [0.10, 0.50], "openai": [1.00, 5.00], "deepseek": [0.30, 1.20], "mock": [0.0, 0.0]}
# Starting prices of earlier versions. A saved price still equal to one of these was never edited by the owner,
# so it follows the new default (gpt-5-mini 0.25/2.00 -> gpt-6.1-terra 1.00/5.00).
OLD_DEFAULT_PRICES = {"openai": ([0.25, 2.00],), "deepseek": ([0.44, 1.32],)}
DEFAULT_USD_PHP = 58.0         # placeholder exchange rate: the owner should set the real one


class Meter:
    """A prepaid-load style meter for the online jokes, in pesos. The owner says how much credit was loaded (top-up); every
    online check subtracts its estimated cost (tokens x price x exchange rate). Only an estimate: the AI service's own
    dashboard is the real bill. Saved to a file so a restart does not lose it."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.d = {"topup_php": 0.0, "spent_usd": 0.0, "usd_php": DEFAULT_USD_PHP, "since": "",
                  "checks": 0, "tokens": {}, "prices": {k: list(v) for k, v in DEFAULT_PRICES.items()}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for k in ("topup_php", "spent_usd", "usd_php"):
                if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool) and raw[k] >= 0:
                    self.d[k] = float(raw[k])
            if isinstance(raw.get("since"), str):
                self.d["since"] = raw["since"][:20]
            if isinstance(raw.get("checks"), int) and raw["checks"] >= 0:
                self.d["checks"] = raw["checks"]
            for p, t in (raw.get("tokens") or {}).items():
                if p in DEFAULT_PRICES and isinstance(t, list) and len(t) == 2 and all(isinstance(x, int) and x >= 0 for x in t):
                    self.d["tokens"][p] = t
            for p, pr in (raw.get("prices") or {}).items():
                if p in DEFAULT_PRICES and isinstance(pr, list) and len(pr) == 2 and all(isinstance(x, (int, float)) and x >= 0 for x in pr):
                    if [float(pr[0]), float(pr[1])] in [list(o) for o in OLD_DEFAULT_PRICES.get(p, ())]:
                        continue                         # untouched old starting price: use the new default
                    self.d["prices"][p] = [float(pr[0]), float(pr[1])]
        except (OSError, ValueError, AttributeError):
            pass
        if self.d["usd_php"] <= 0:
            self.d["usd_php"] = DEFAULT_USD_PHP

    def _save(self):
        _atomic_write(self.path, self.d)

    def add(self, provider: str, tin: int, tout: int) -> None:
        if provider not in DEFAULT_PRICES or (tin <= 0 and tout <= 0):
            return
        with self.lock:
            pin, pout = self.d["prices"][provider]
            self.d["spent_usd"] += (tin * pin + tout * pout) / 1_000_000
            t = self.d["tokens"].setdefault(provider, [0, 0])
            t[0] += int(tin)
            t[1] += int(tout)
            self.d["checks"] += 1
            self._save()

    def topup(self, php: float) -> None:
        """New load: the credit becomes `php` and the used amount starts again from zero."""
        php = float(php)
        if not (0 <= php <= 1_000_000):
            raise ValueError("Amount must be 0 to 1,000,000 pesos")
        with self.lock:
            self.d.update({"topup_php": php, "spent_usd": 0.0, "checks": 0, "tokens": {},
                           "since": dt.date.today().isoformat()})
            self._save()

    def set_rates(self, usd_php=None, prices=None) -> None:
        with self.lock:
            if usd_php is not None:
                x = float(usd_php)
                if not (1 <= x <= 1000):
                    raise ValueError("Exchange rate must be between 1 and 1000 pesos per US dollar")
                self.d["usd_php"] = x
            for p, pr in (prices or {}).items():
                if p not in DEFAULT_PRICES or p == "mock" or not isinstance(pr, (list, tuple)) or len(pr) != 2:
                    raise ValueError("Bad price table")
                a, b = float(pr[0]), float(pr[1])
                if not (0 <= a <= 1000 and 0 <= b <= 1000):
                    raise ValueError("Price must be 0 to 1000 US dollars per million tokens")
                self.d["prices"][p] = [a, b]
            self._save()

    def snapshot(self, provider: str) -> dict:
        with self.lock:
            d = json.loads(json.dumps(self.d))
        rate = d["usd_php"]
        spent = d["spent_usd"] * rate
        left = d["topup_php"] - spent
        pin, pout = d["prices"].get(provider, [0.0, 0.0])
        avg = (spent / d["checks"]) if d["checks"] else None
        if avg is None:                                             # first guess before any check: ~1000 in, ~300 out
            avg = (1000 * pin + 300 * pout) / 1_000_000 * rate
        return {"topup_php": d["topup_php"], "spent_php": round(spent, 4), "left_php": round(left, 4),
                "usd_php": rate, "since": d["since"], "checks": d["checks"], "prices": d["prices"],
                "tokens": d["tokens"], "avg_php": round(avg, 5),
                "checks_left": int(left / avg) if (avg > 0 and left > 0) else 0,
                "set": d["topup_php"] > 0}


def _vision_has_keys(d: dict) -> bool:
    keys = d.get("keys") if isinstance(d.get("keys"), dict) else {}
    return bool(isinstance(d.get("key"), str) and d.get("key")) or any(isinstance(v, str) and v for v in keys.values())


class KeyStore:
    """API keys on their own file, one per provider. get() is for the server only; the browser only learns has_key.
    File: {"key": <Claude key>, "keys": {"openai": ..., "deepseek": ...}} (the old one-key file still works)."""

    def __init__(self, path, backup_dir=None):
        import keyvault
        self.path = Path(path)
        self.files = keyvault.Mirrored(self.path, backup_dir, _vision_has_keys, _atomic_write)
        self.remote = None          # the supplier server (supplier.Supplier) when this booth uses it: it holds the keys

    def _read(self) -> dict:
        return self.files.read()

    def ends_with(self, provider: str = "anthropic") -> str:
        import keyvault
        return keyvault.ends_with(self.get(provider))

    def get(self, provider: str = "anthropic") -> str:
        if self.remote is not None and self.remote.active() and provider != "mock":
            return supplier.PLACEHOLDER_KEY
        d = self._read()
        k = d.get("key", "") if provider == "anthropic" else (d.get("keys") or {}).get(provider, "")
        return k if isinstance(k, str) else ""

    def has_key(self, provider: str = "anthropic") -> bool:
        if self.remote is not None and self.remote.active():
            return self.remote.ready(provider)
        return bool(self.get(provider))

    def set(self, key: str, provider: str = "anthropic") -> None:
        if not isinstance(key, str):
            raise ValueError("key must be text")
        if provider not in ("anthropic", "openai", "deepseek"):
            raise ValueError("unknown provider")
        key = key.strip()
        if not key:
            self.clear(provider)
            return
        if not (20 <= len(key) <= 300) or not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
            raise ValueError("That does not look like an API key (letters, digits, - and _ only).")
        d = self._read()
        if provider == "anthropic":
            d["key"] = key
        else:
            d.setdefault("keys", {})[provider] = key
        self.files.write(d)

    def clear(self, provider: str = "anthropic") -> None:
        d = self._read()
        if provider == "anthropic":
            d.pop("key", None)
        else:
            (d.get("keys") or {}).pop(provider, None)
        if _vision_has_keys(d):
            self.files.write(d)
        else:
            self.files.remove()


class DailyLimit:
    """Calls per day, saved so a restart does not reset the count. 0 = no limit."""

    def __init__(self, path, clock=dt.date.today):
        self.path, self.clock, self.lock = Path(path), clock, threading.Lock()

    def _load(self) -> int:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return int(d["n"]) if d.get("date") == self.clock().isoformat() else 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return 0

    def today(self) -> int:
        with self.lock:
            return self._load()

    def take(self, limit: int) -> bool:
        with self.lock:
            n = self._load()
            if limit and n >= limit:
                return False
            try:
                _atomic_write(self.path, {"date": self.clock().isoformat(), "n": n + 1})
            except OSError:
                pass
            return True
