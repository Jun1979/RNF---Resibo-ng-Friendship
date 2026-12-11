"""AI Photo Fun: the third booth type (online, OFF by default).

The customer picks a scene, a character and a prop by tapping words, takes ONE photo, and the booth sends
that photo plus a prompt built ONLY from those picks to an image AI service (Gemini or OpenAI). The picture
that comes back is shown, printed in one fixed frame and/or offered on the phone with the QR copy.

Privacy and safety:
  * the photo and the result live in RAM only; nothing is written to disk (the booth wipes them when the turn ends)
  * the API key sits in its own file (data/aifun_key.json, mode 0600), never in settings.json, never sent to the browser
  * the customer never types anything: the prompt is made from the owner's word lists, and every word list is checked
    against a block list when the owner saves it (no adult, gore, real weapons, religion, politics or brand characters)
  * the prompt never asks the AI to judge or change anyone's looks, age or body; it asks it to keep each person as they are
  * any failure (no internet, no key, slow answer, refused picture) gives a friendly message; the other booth types
    never depend on this module

Only the mock provider was run here. The Gemini and OpenAI calls follow their public docs (checked Dec 2026) but were
NOT tried with a real key.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

PROVIDERS = ("gemini", "openai", "mock")
PROVIDER_LABEL = {"gemini": "Gemini (Google)", "openai": "GPT Image (OpenAI)", "mock": "Test picture (no internet)"}
PROVIDER_MODEL = {"gemini": "gemini-3.1-flash-image", "openai": "gpt-image-2.5-sunburst", "mock": "mock"}
PROVIDER_URL = {"gemini": "https://generativelanguage.googleapis.com", "openai": "https://api.openai.com"}
HOSTS = {"gemini": "generativelanguage.googleapis.com", "openai": "api.openai.com"}
QUALITIES = ("low", "medium", "high")

# Gemini picture models the owner can pick in Admin. Prices: US$ per picture from Google's price page (read Dec 11, 2026);
# the peso amount shown in Admin uses the owner's exchange rate. "512" = Google's 0.5K size (3.1 Flash only).
GEMINI_MODELS = (
    {"id": "gemini-2.5-flash-image", "label": "Gemini 2.5 Flash Image", "sizes": ("1K",), "usd": {"1K": 0.039}},
    {"id": "gemini-3.1-flash-image", "label": "Gemini 3.1 Flash Image", "sizes": ("512", "1K"), "usd": {"512": 0.045, "1K": 0.067}},
    {"id": "gemini-3-pro-image", "label": "Gemini 3 Pro Image", "sizes": ("1K",), "usd": {"1K": 0.134}},
)
GEMINI_SIZES = ("512", "1K")
SIZE_LABEL = {"512": "0.5K", "1K": "1K"}
QUOTA_MSG = ("Google refused: the quota is used up (429). These picture models have no free use, so the Google project "
             "of this key needs billing turned on (Google AI Studio, Billing). Then try again.")


# OpenAI picture models the owner can pick (OpenAI docs read Dec 11, 2026; the gpt-image-1 family was shut down
# Oct 23, 2026 and OpenAI now answers "model ... does not exist" for gpt-image-1-mini). OpenAI bills by tokens, not
# per picture, so these are ESTIMATES for one 1024x1024 picture from one photo: output tokens at $30 per million
# (low 196, medium 439, high 1756 tokens, a public Sep 2026 measurement for 2.5) plus about $0.008 for the photo and
# the words. 2.6 has the same token rates but no published per-picture numbers, so no price is shown for it.
OPENAI_MODELS = (
    {"id": "gpt-image-2.5-sunburst", "label": "GPT Image 2.5 Sunburst (best at keeping faces)",
     "usd": {"low": 0.014, "medium": 0.021, "high": 0.061}},
    {"id": "gpt-image-2.5-flare", "label": "GPT Image 2.5 Flare (faster)",
     "usd": {"low": 0.014, "medium": 0.021, "high": 0.061}},
    {"id": "gpt-image-2.6-sunburst", "label": "GPT Image 2.6 Sunburst (newest)", "usd": None},
    {"id": "gpt-image-2.6-flare", "label": "GPT Image 2.6 Flare (newest, faster)", "usd": None},
)
# Names OpenAI has shut down. A booth that saved one of these quietly uses the default instead.
OPENAI_RETIRED = ("gpt-image-1", "gpt-image-1-mini", "dall-e-2", "dall-e-3")
OPENAI_MODEL_MSG = ("OpenAI says the model \"{model}\" is not available to this key. Pick a current model in Admin > "
                    "AI Photo Fun (the older gpt-image-1 models were shut down by OpenAI). If a current model also says "
                    "this, the OpenAI organization of this key needs to be verified: on platform.openai.com open Settings, "
                    "Organization, General, then Verify Organization. It can take a few minutes to start working.")
OPENAI_VERIFY_MSG = ("OpenAI refused: the organization of this key must be verified before it can make pictures. On "
                     "platform.openai.com open Settings, Organization, General, then Verify Organization. Then try again.")
OPENAI_CREDIT_MSG = ("OpenAI refused: this key has no credit left (429). API use is paid separately from a ChatGPT Plus "
                     "plan: add credit on platform.openai.com under Settings, Billing. Then try again.")
OPENAI_KEY_MSG = ("OpenAI refused the API key (401). Use a key made on platform.openai.com under API keys (it starts "
                  "with sk-); a ChatGPT login does not work here.")


def list_openai_image_models(key: str, timeout: float = 20.0, base_url: str | None = None) -> list[str]:
    """Ask OpenAI which picture models THIS key may use (GET /v1/models; free, makes no picture).
    Different accounts see different models, so the Admin picker is filled from this answer."""
    if not key:
        raise AiFunError("no API key saved")
    req = urllib.request.Request((base_url or PROVIDER_URL["openai"]).rstrip("/") + "/v1/models", method="GET",
                                 headers={"Authorization": "Bearer " + key})
    try:
        data = _http(req, timeout, {401: "the API key was refused", 403: "the API key has no access"})
    except AiFunError as e:
        raise _openai_plain(e, "") from None
    ids = []
    for m in data.get("data") or []:
        mid = m.get("id") if isinstance(m, dict) else None
        if isinstance(mid, str) and re.fullmatch(r"(gpt-image|chatgpt-image)[a-z0-9.\-]{0,50}", mid) and mid not in OPENAI_RETIRED:
            ids.append(mid)
    known = [m["id"] for m in OPENAI_MODELS]
    return sorted(set(ids), key=lambda x: (known.index(x) if x in known else len(known), x))[:30]


def pick_openai_model(saved: str, usable: list) -> str:
    """The model to use: the owner's pick when the key can use it; otherwise the best one the key can use;
    with no list yet, the owner's pick or the general default."""
    saved = (saved or "").strip()
    if saved and saved not in OPENAI_RETIRED and not saved.startswith("gemini") and (not usable or saved in usable):
        return saved
    if usable:
        for m in OPENAI_MODELS:
            if m["id"] in usable:
                return m["id"]
        return usable[0]
    return PROVIDER_MODEL["openai"]


def openai_model(model_id: str) -> dict | None:
    return next((m for m in OPENAI_MODELS if m["id"] == model_id), None)


def openai_price_php(model_id: str, quality: str, usd_php: float) -> float | None:
    """Estimated pesos for one picture, or None when OpenAI publishes no per-picture number for the model."""
    m = openai_model(model_id)
    if m is None or not m["usd"] or quality not in m["usd"]:
        return None
    return round(m["usd"][quality] * float(usd_php), 2)


_SECRET = re.compile(r"(sk-|AIza)[A-Za-z0-9_\-\*\.]{3,}")


def redact(text: str) -> str:
    """Never keep or show an API key, even a masked one a service echoes back in an error."""
    return _SECRET.sub(lambda m: m.group(1) + "...", str(text))


def gemini_model(model_id: str) -> dict | None:
    return next((m for m in GEMINI_MODELS if m["id"] == model_id), None)


def gemini_size(model_id: str, size: str) -> str:
    """The size actually asked for: the owner's pick if this model has it, else the model's own size."""
    m = gemini_model(model_id)
    if m is None:
        return ""
    return size if size in m["sizes"] else m["sizes"][-1]


def gemini_price_php(model_id: str, size: str, usd_php: float) -> float | None:
    m = gemini_model(model_id)
    if m is None:
        return None
    return round(m["usd"][gemini_size(model_id, size)] * float(usd_php), 2)

MAX_SIDE_IN = 1024              # the photo is shrunk before it leaves the booth
MAX_SIDE_OUT = 1536             # the picture that comes back is kept at most this big (RAM)
MAX_REPLY_BYTES = 30_000_000    # a 2K PNG in base64 is well under this
MIN_OPTIONS, MAX_OPTIONS = 2, 40         # the kiosk shows them in pages of 12, so a long list stays easy to tap
LABEL_MAX, DESC_MAX = 24, 140

# "Label = what the AI is told". The label is what the customer taps; the description goes into the prompt.
DEFAULT_SCENES = """Fantasy kingdom = a bright fairy-tale kingdom with a big castle, colorful flags and friendly dragons far in the sky
Outer space = outer space with planets, stars and a small rocket ship in the background
Real world city = a sunny modern city street with tall buildings, like a movie poster
Under the sea = a colorful coral reef under the sea with fish and bubbles
Jungle adventure = a green jungle with waterfalls and giant leaves, like an adventure movie
Beach sunset = a tropical beach at sunset with palm trees
Snowy mountain = a snowy mountain top with soft snowflakes falling
Superhero city = a comic-book city at night with bright lights and a big full moon
Mayon Volcano = green fields in Albay with the perfect cone of Mayon Volcano under a clear blue sky
Chocolate Hills = the Chocolate Hills of Bohol, rows of round brown hills under a sunny sky
Banaue Rice Terraces = the green Banaue rice terraces climbing up the mountains in soft morning light
Boracay beach = the white sand of Boracay with clear blue water and sailboats with colorful sails
El Nido lagoon = a calm turquoise lagoon in El Nido, Palawan, with tall limestone cliffs
Intramuros = the historic stone walls and cobblestone streets of Intramuros, Manila, with a horse carriage
Vigan street = the Spanish-era heritage houses and stone street of Calle Crisologo in Vigan with a kalesa
Jeepney ride = a busy Philippine street with a shiny, colorful jeepney full of bright decorations
Sari-sari store = the front of a cheerful neighborhood sari-sari store with snacks, candies and a small window
Rice farm = a green Philippine rice field with a friendly carabao and nipa huts far behind
Town fiesta = a happy Philippine town fiesta with colorful banderitas, street dancers and lights
Manila Bay sunset = the Manila Bay boardwalk at golden sunset with boats on the water
Candy land = a sweet candy land with lollipop trees, gumdrop hills and a chocolate river
Dinosaur park = a green valley with friendly cartoon-style dinosaurs walking far behind
Pirate ship = the deck of a wooden pirate ship on the open sea with big white sails
Wild West town = a dusty western town street with wooden buildings and a bright sun
Ancient Egypt = the desert with great pyramids and palm trees under a bright sun
Snow land with penguins = a sparkling ice land with friendly penguins and soft snow
Cloud castle = a castle on fluffy clouds high in the sky with a big rainbow
Robot city = a shiny future city with flying cars and friendly robots
Circus show = the inside of a bright circus tent with lights, balloons and a red curtain
Safari = an African safari plain with giraffes and elephants far away at sunset"""

DEFAULT_CHARACTERS = """King = a king with a golden crown and a red royal cape
Queen = a queen with a sparkling tiara and a royal gown
Astronaut = an astronaut in a white space suit with a helmet under the arm
Knight = a knight in shining silver armor
Macho = a circus strongman in a classic striped strongman costume
Wizard = a wizard with a long robe and a pointed hat with stars
Pirate = a pirate captain with a hat and a long coat
Superhero = an original superhero with a cape and a mask (not any famous hero)
Chef = a chef with a tall white hat and apron
Rock star = a rock star with a shiny jacket on a stage"""

DEFAULT_PROPS = """Sword = a shiny fantasy sword held up high
Fire ball = a glowing magic fire ball floating above the hand
Hammer = a big magic hammer with lightning sparks
Magic wand = a magic wand with sparkles
Shield = a round shield with a star on it
Guitar = an electric guitar
Bouquet = a bouquet of flowers
Trophy = a big golden trophy"""

DEFAULT_STYLE = ("Make it a fun, colorful photo with soft cinematic light. The people from the photo stay the "
                 "main subject, in the middle of the picture.")
# Earlier built-in style. "Movie poster" led the AI to draw a whole made-up cast instead of the people in the photo,
# so an owner who saved this exact text gets the new built-in style instead.
OLD_STYLES = ("Make it look like a fun, colorful movie poster with soft cinematic light. The people stay the "
              "main subject, in the middle of the picture.",)

# Always added after the owner's style, so editing the style can never remove these.
FIXED_RULES = """Rules:
- Edit the given photo. Use the real people in it: the same people, the same number of people, the same faces. Do not add, remove or replace anyone, and do not invent new people or extra characters. If the photo shows one person, the picture shows one person.
- Keep each person recognizable as themselves: their own face, hair and features stay as they are. Only the costume, the props, the pose details and the background change.
- Do not change anyone's skin tone, body, age or gender. Do not make anyone thinner, older, younger or more attractive.
- Family-friendly: no blood, no injuries, nobody is hurt or threatened, no scary, sexy or revealing content.
- No text, letters, numbers, logos, watermarks, brand names or famous characters in the picture.
- Return one picture only."""

# Words the owner may not put in the word lists (lower case, whole words). The kiosk only offers words from those lists.
_UNSAFE = re.compile(
    r"\b(nude|naked|nsfw|sexy|sex|sexual|bikini|lingerie|underwear|topless|seductive|erotic|porn\w*|"
    r"blood\w*|gore|gory|corpse|dead|death|kill\w*|murder\w*|suicide|torture|wound\w*|injur\w*|"
    r"gun|guns|rifle|pistol|shotgun|bullet\w*|bomb\w*|grenade|explosive|terror\w*|knife|knives|machete|"
    r"drug\w*|cocaine|shabu|marijuana|weed|cigarette\w*|vape|alcohol|beer|whisky|vodka|drunk|"
    r"nazi|swastika|kkk|isis|"
    r"jesus|christ|allah|muhammad|mohammed|buddha|god|goddess|saint|santo|virgin|pope|priest|nun|imam|"
    r"president|senator|mayor|congressman|governor|politician|political|election|"
    r"fat|fatter|skinny|slim\w*|thin|thinner|weight|ugly|old|older|elderly|younger|attractive|skin|race|racial|"
    r"baby|child|kid|teen|"
    r"spider-?man|batman|superman|iron ?man|hulk|thor|captain america|wonder woman|avengers?|marvel|dc comics|"
    r"disney|mickey|minnie|elsa|frozen|pikachu|pokemon|naruto|goku|barbie|hello kitty|sponge ?bob|shrek|"
    r"harry potter|star wars|darth|yoda|jollibee|darna)\b", re.I)
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f{}\[\]<>\"`|\\]")


class AiFunError(Exception):
    """The picture could not be made. The message is safe to show to the owner and never contains the key."""


# --------------------------------------------------------------------------
# Word lists (owner-editable)
# --------------------------------------------------------------------------
def parse_options(text: str, what: str = "list") -> list[dict]:
    """Owner text, one option per line: "Label = description" (or just "Label"). Raises ValueError with the bad line."""
    if not isinstance(text, str):
        raise ValueError(f"{what}: must be text")
    out, seen = [], set()
    for n, line in enumerate(text.replace("\r", "").split("\n"), 1):
        line = " ".join(line.split())
        if not line:
            continue
        label, _, desc = line.partition("=")
        label, desc = label.strip(), desc.strip()
        if not label:
            raise ValueError(f"{what}, line {n}: the name before = is missing")
        if len(label) > LABEL_MAX:
            raise ValueError(f"{what}, line {n}: the name is too long (max {LABEL_MAX} letters)")
        if len(desc) > DESC_MAX:
            raise ValueError(f"{what}, line {n}: the description is too long (max {DESC_MAX} letters)")
        for part in (label, desc):
            if _BAD_CHARS.search(part) or any(ord(c) > 0x17F for c in part):
                raise ValueError(f"{what}, line {n}: use plain letters, digits and simple punctuation only")
            m = _UNSAFE.search(part)
            if m:
                raise ValueError(f"{what}, line {n}: \"{m.group(0)}\" is not allowed (keep it family-friendly, "
                                 "no real weapons, religion, politics, body words or famous characters)")
        key = label.casefold()
        if key in seen:
            raise ValueError(f"{what}, line {n}: \"{label}\" is listed twice")
        seen.add(key)
        out.append({"label": label, "desc": desc or label.lower()})
    if not MIN_OPTIONS <= len(out) <= MAX_OPTIONS:
        raise ValueError(f"{what}: needs {MIN_OPTIONS} to {MAX_OPTIONS} choices (one per line)")
    return out


def options(s: dict) -> dict:
    """The three lists the customer picks from (the owner's text, or the built-in one if empty or broken)."""
    out = {}
    for kind, key, dflt in (("scene", "aifun_scenes", DEFAULT_SCENES), ("character", "aifun_characters", DEFAULT_CHARACTERS),
                            ("prop", "aifun_props", DEFAULT_PROPS)):
        try:
            out[kind] = parse_options(s.get(key) or dflt, kind)
        except ValueError:
            out[kind] = parse_options(dflt, kind)
    return out


def check_style(text: str) -> str:
    text = " ".join(str(text).split())
    if len(text) > 400:
        raise ValueError("aifun_style: too long (max 400 letters)")
    if _BAD_CHARS.search(text):
        raise ValueError("aifun_style: use plain letters, digits and simple punctuation only")
    m = _UNSAFE.search(text)
    if m:
        raise ValueError(f"aifun_style: \"{m.group(0)}\" is not allowed")
    return text


def build_prompt(scene: dict, character: dict, prop: dict, style: str = "", people: int | None = None) -> str:
    """The whole prompt comes from the three picks (owner's words) plus the fixed rules. Nothing about the people."""
    who = "each person in this photo" if people != 1 else "the person in this photo"
    style = " ".join(str(style).split())
    if not style or style in OLD_STYLES:
        style = DEFAULT_STYLE
    # Worded the way Google's editing examples are ("Using the provided image of ..."): an edit of THIS photo,
    # with the people kept, so the AI does not draw a new scene full of made-up people.
    return (f"Using the provided photo of the real people in front of the booth camera, edit this exact photo. "
            f"Keep exactly the same people from the photo, with their real faces; do not add or replace anyone. "
            f"Scene: put them in {scene['desc']}. Costume: dress {who} as {character['desc']}. "
            f"Prop: {prop['desc']}, held in a playful pose. Style: {style}\n\n{FIXED_RULES}")


# --------------------------------------------------------------------------
# Talking to the services
# --------------------------------------------------------------------------
NO_PHOTO_MSG = "no customer photo, so the AI was not asked (nothing was charged)"
MIN_BRIGHTNESS = 20     # average brightness 0-255 below which a camera photo counts as black (owner can change it)
MIN_DETAIL = 6          # spread of brightness below which a photo counts as blank, one flat colour (owner can change it)


def photo_stats(photo: Image.Image) -> tuple[float, float]:
    """(average brightness 0-255, spread of brightness) of a small grey copy. Cheap; nothing is kept."""
    st = ImageStat.Stat(photo.convert("L").resize((64, 64)))
    return round(st.mean[0], 1), round(st.stddev[0], 1)


def dark_reason(photo, min_brightness: float = MIN_BRIGHTNESS, min_detail: float = MIN_DETAIL) -> str:
    """Why a camera photo is not worth sending ("" = it is fine). Black or blank photos make the AI invent people."""
    if not isinstance(photo, Image.Image) or photo.width < 64 or photo.height < 64:
        return "no photo"
    mean, spread = photo_stats(photo)
    if mean < min_brightness:
        return f"too dark (brightness {mean:g}, needs {min_brightness:g})"
    if spread < min_detail:
        return f"blank, one flat colour (detail {spread:g}, needs {min_detail:g})"
    return ""


def check_photo(photo) -> None:
    """Last guard before any service is asked: no photo, a tiny one or a totally flat one is never sent.
    (The booth checks darkness earlier with the owner's own limits; this floor cannot be turned off.)"""
    if not isinstance(photo, Image.Image) or photo.width < 64 or photo.height < 64:
        raise AiFunError(NO_PHOTO_MSG)
    if photo_stats(photo)[1] < 2:
        raise AiFunError("the camera photo is blank (all one colour), so the AI was not asked (nothing was charged)")


def prep_jpeg(photo: Image.Image) -> bytes:
    check_photo(photo)
    im = photo.convert("RGB")
    im.thumbnail((MAX_SIDE_IN, MAX_SIDE_IN), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)                  # re-encoded: no EXIF or other metadata leaves the booth
    return buf.getvalue()


def effective_model(provider: str, model: str) -> str:
    model = (model or "").strip()
    if not model:
        return PROVIDER_MODEL.get(provider, "")
    if provider == "gemini" and not model.startswith("gemini"):
        return PROVIDER_MODEL["gemini"]                # a model left over from the other service
    if provider == "openai" and (model.startswith("gemini") or model in OPENAI_RETIRED):
        return PROVIDER_MODEL["openai"]                # left over from the other service, or shut down by OpenAI
    return model


def _http(req: urllib.request.Request, timeout: float, hints: dict) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REPLY_BYTES + 1)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read(20_000).decode("utf-8", "replace"))
            info = (detail.get("error") or {}) if isinstance(detail, dict) else {}
            info = info if isinstance(info, dict) else {}
            msg = redact(str(info.get("message", "")))[:200]
            api_code = str(info.get("code") or info.get("status") or "")[:60]
        except Exception:      # noqa: BLE001
            msg, api_code = "", ""
        hint = hints.get(e.code, "")
        err = AiFunError(f"service answered {e.code}" + (f" ({hint})" if hint else "") + (f": {msg}" if msg else ""))
        err.code = e.code
        err.api_code = api_code
        err.api_message = msg
        raise err from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise AiFunError("no internet or the service did not answer in time") from None
    if len(raw) > MAX_REPLY_BYTES:
        raise AiFunError("reply too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise AiFunError("unreadable reply") from None
    if not isinstance(data, dict):
        raise AiFunError("unreadable reply")
    return data


def find_image_b64(obj) -> str | None:
    """The final picture in a reply. Gemini 3 picture models can send draft pictures from their thinking
    (parts marked "thought": true) before the final one, so those are skipped and the LAST picture of the
    first answer is used; anything else falls back to the first picture found anywhere in the reply."""
    if isinstance(obj, dict) and isinstance(obj.get("candidates"), list):
        for c in obj["candidates"]:
            parts = ((c or {}).get("content") or {}).get("parts") if isinstance(c, dict) else None
            if not isinstance(parts, list):
                continue
            pics = [p for p in parts if isinstance(p, dict) and not p.get("thought") and _part_image(p)]
            if pics:
                return _part_image(pics[-1])
            if any(isinstance(p, dict) and p.get("thought") and _part_image(p) for p in parts):
                return None                           # only drafts came back: no final picture
    return _first_image_b64(obj)


def _part_image(p: dict) -> str | None:
    for k in ("inlineData", "inline_data"):
        v = p.get(k)
        if isinstance(v, dict) and isinstance(v.get("data"), str) and \
                str(v.get("mimeType") or v.get("mime_type") or "image/").startswith("image/"):
            return v["data"]
    return None


def _first_image_b64(obj) -> str | None:
    """Walk any JSON reply and return the first base64 picture in it. Gemini's generateContent puts it at
    candidates[].content.parts[].inlineData.data, its newer interactions call under steps/outputs with type "image",
    OpenAI at data[].b64_json. Walking the tree keeps working if a service moves the field."""
    stack = [obj]
    while stack:
        o = stack.pop(0)
        if isinstance(o, dict):
            if isinstance(o.get("b64_json"), str):
                return o["b64_json"]
            for k in ("inlineData", "inline_data"):
                v = o.get(k)
                if isinstance(v, dict) and isinstance(v.get("data"), str) and \
                        str(v.get("mimeType") or v.get("mime_type") or "image/").startswith("image/"):
                    return v["data"]
            mt = o.get("mimeType") or o.get("mime_type")
            if isinstance(o.get("data"), str) and (o.get("type") == "image" or (isinstance(mt, str) and mt.startswith("image/"))):
                return o["data"]
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


def _blocked_reason(data: dict) -> str:
    """Why a service sent no picture (safety filter, refusal), in plain words."""
    pf = data.get("promptFeedback") or {}
    if isinstance(pf, dict) and pf.get("blockReason"):
        return "the service's safety filter refused this photo"
    for c in data.get("candidates") or []:
        if isinstance(c, dict) and str(c.get("finishReason", "")).upper() in ("SAFETY", "IMAGE_SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"):
            return "the service's safety filter refused this photo"
    return "the service answered but sent no picture"


def call_gemini(jpeg: bytes, prompt: str, key: str, model: str, timeout: float, base_url: str, size: str = "") -> bytes:
    """Gemini image editing. Tried in this order, moving on only when the service says the request shape or
    address is unknown (400 / 404): 1) generateContent as Google's docs show it today (Dec 2026:
    /v1, generationConfig.responseFormat.image), 2) the older shape (/v1beta, responseModalities + imageConfig),
    3) the interactions call. A refused key, no quota (429) or a busy service stops at once. Returns picture bytes."""
    if not jpeg or jpeg[:2] != b"\xff\xd8":
        raise AiFunError(NO_PHOTO_MSG)                 # never ask Google without the customer's photo
    b64 = base64.b64encode(jpeg).decode("ascii")
    hints = {400: "the request was refused (check the model name)", 401: "the API key was refused",
             403: "the API key has no access or billing is off", 404: "model not found",
             429: "quota used up", 503: "the service is busy"}
    headers = {"x-goog-api-key": key, "content-type": "application/json"}
    base = base_url.rstrip("/")
    img = {"aspectRatio": "1:1"}
    size = gemini_size(model, size) if gemini_model(model) else (size if size in GEMINI_SIZES else "")
    if size and not model.startswith("gemini-2.5"):
        img["imageSize"] = size                                  # 2.5 Flash takes no size (it makes its own 1K)
    # Photo first, then the words: Google's tip for one picture plus text. The words refer to "the provided photo".
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": b64}}, {"text": prompt}]
    tries = [
        (f"{base}/v1/models/{model}:generateContent",
         {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"responseFormat": {"image": img}}}),
        (f"{base}/v1beta/models/{model}:generateContent",
         {"contents": [{"role": "user", "parts": parts}],
          "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": img}}),
        (f"{base}/v1beta/interactions",
         {"model": model, "input": [{"type": "image", "mime_type": "image/jpeg", "data": b64}, {"type": "text", "text": prompt}],
          "response_format": {"type": "image", "aspect_ratio": "1:1", **({"image_size": img["imageSize"]} if "imageSize" in img else {})}}),
    ]
    data = None
    for i, (url, body) in enumerate(tries):
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers=headers)
        try:
            data = _http(req, timeout, hints)
            break
        except AiFunError as e:
            code = getattr(e, "code", None)
            if code == 429:
                err = AiFunError(QUOTA_MSG)
                err.code = 429
                raise err from None
            if code not in (400, 404) or i == len(tries) - 1:
                raise
    found = find_image_b64(data)
    if not found:
        raise AiFunError(_blocked_reason(data))
    return _b64(found)


def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    boundary = "rnf" + secrets.token_hex(12)
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n".encode())
        out.write(str(v).encode("utf-8") + b"\r\n")
    for k, (fname, ctype, data) in files.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fname}\"\r\n"
                  f"Content-Type: {ctype}\r\n\r\n".encode())
        out.write(data + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def _openai_plain(e: "AiFunError", model: str) -> "AiFunError":
    """OpenAI's refusals in words the owner can act on (the fix is usually on the OpenAI account)."""
    code, api, msg = getattr(e, "code", None), getattr(e, "api_code", ""), getattr(e, "api_message", "").lower()
    text = None
    if api == "model_not_found" or "does not exist" in msg or (code == 404 and "model" in msg):
        text = OPENAI_MODEL_MSG.format(model=model[:60])
    elif "verif" in msg:
        text = OPENAI_VERIFY_MSG
    elif code == 429 and (api == "insufficient_quota" or "quota" in msg or "billing" in msg or "credit" in msg):
        text = OPENAI_CREDIT_MSG
    elif code == 402 or api in ("billing_hard_limit_reached", "billing_not_active"):
        text = OPENAI_CREDIT_MSG
    elif code == 401:
        text = OPENAI_KEY_MSG
    if text is None:
        return e
    out = AiFunError(text)
    out.code, out.api_code = code, api
    return out


def call_openai(jpeg: bytes, prompt: str, key: str, model: str, timeout: float, base_url: str,
                quality: str = "medium") -> bytes:
    """OpenAI image edit (multipart upload, answer in data[0].b64_json)."""
    if not jpeg or jpeg[:2] != b"\xff\xd8":
        raise AiFunError(NO_PHOTO_MSG)
    body, ctype = _multipart({"model": model, "prompt": prompt, "size": "1024x1024", "quality": quality, "n": "1"},
                             {"image": ("photo.jpg", "image/jpeg", jpeg)})
    req = urllib.request.Request(base_url.rstrip("/") + "/v1/images/edits", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "content-type": ctype})
    try:
        data = _http(req, timeout, {400: "the request was refused (the photo may have been refused by the safety check)",
                                    401: "the API key was refused", 402: "no credit left",
                                    403: "the API key has no access", 404: "model or address not found",
                                    429: "too many requests"})
    except AiFunError as e:
        raise _openai_plain(e, model) from None
    found = find_image_b64(data)
    if not found:
        raise AiFunError("the service answered but sent no picture")
    return _b64(found)


def _b64(s: str) -> bytes:
    try:
        return base64.b64decode(s, validate=False)
    except (ValueError, TypeError):
        raise AiFunError("the picture in the reply could not be read") from None


def call_mock(jpeg: bytes, prompt: str, labels: tuple = ("", "", "")) -> bytes:
    """Offline stand-in for tests and demos: a colorful poster made from the photo, clearly marked as a test."""
    src = Image.open(io.BytesIO(jpeg)).convert("RGB")
    side = 768
    bg = Image.new("RGB", (side, side))
    d = ImageDraw.Draw(bg)
    for y in range(side):                                     # sky-like gradient
        t = y / side
        d.line([(0, y), (side, y)], fill=(int(40 + 160 * t), int(30 + 60 * t), int(120 + 80 * (1 - t))))
    for i in range(40):                                       # "stars"
        x, y = (i * 97) % side, (i * 53) % (side // 2)
        d.ellipse([x, y, x + 4, y + 4], fill=(255, 245, 200))
    pic = ImageOps.fit(src, (int(side * 0.78), int(side * 0.62)), Image.LANCZOS)
    pic = ImageOps.posterize(ImageEnhance.Color(pic).enhance(1.6), 4).filter(ImageFilter.SMOOTH_MORE)
    bg.paste(pic, ((side - pic.width) // 2, int(side * 0.2)))
    d.rectangle([(side - pic.width) // 2 - 6, int(side * 0.2) - 6, (side + pic.width) // 2 + 6,
                 int(side * 0.2) + pic.height + 6], outline=(255, 214, 64), width=6)
    try:
        font = ImageFont.truetype(str(Path(__file__).resolve().parent / "fonts" / "DejaVuSansMono-Bold.ttf"), 30)
    except OSError:
        font = ImageFont.load_default()
    text = " / ".join(x for x in labels if x) or "AI PHOTO FUN"
    d.text((side // 2, int(side * 0.1)), "TEST PICTURE (NO AI)", fill=(255, 255, 255), font=font, anchor="mm")
    d.text((side // 2, int(side * 0.9)), text[:40], fill=(255, 214, 64), font=font, anchor="mm")
    buf = io.BytesIO()
    bg.save(buf, "PNG")
    return buf.getvalue()


@dataclass
class Result:
    image: Image.Image | None = None
    error: str = ""
    seconds: float = 0.0


def load_picture(data: bytes) -> Image.Image:
    """Bytes from the service -> RGB picture (checked: really a picture, not absurdly big)."""
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > 40_000_000:
            raise AiFunError("the picture in the reply is too large")
        im.load()
    except AiFunError:
        raise
    except Exception:      # noqa: BLE001
        raise AiFunError("the reply was not a picture") from None
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((MAX_SIDE_OUT, MAX_SIDE_OUT), Image.LANCZOS)
    return im


def generate(photo: Image.Image, prompt: str, *, provider: str, key: str, model: str = "", timeout: float = 60.0,
             base_url: str | None = None, quality: str = "medium", labels: tuple = ("", "", ""), size: str = "") -> Result:
    """Never raises: a Result with the picture, or with an error text."""
    t0 = time.monotonic()
    try:
        jpeg = prep_jpeg(photo)
        if provider == "mock":
            data = call_mock(jpeg, prompt, labels)
        elif provider in ("gemini", "openai"):
            if not key:
                raise AiFunError("no API key saved")
            fn = call_gemini if provider == "gemini" else call_openai
            extra = {"quality": quality if quality in QUALITIES else "medium"} if provider == "openai" else {"size": size}
            data = fn(jpeg, prompt, key, effective_model(provider, model), timeout,
                      base_url or PROVIDER_URL[provider], **extra)
        else:
            raise AiFunError("unknown AI service")
        return Result(load_picture(data), "", round(time.monotonic() - t0, 1))
    except AiFunError as e:
        return Result(None, str(e), round(time.monotonic() - t0, 1))
    except Exception as e:      # noqa: BLE001 - the booth must keep going
        return Result(None, f"unexpected problem ({type(e).__name__})", round(time.monotonic() - t0, 1))


# --------------------------------------------------------------------------
# Key file (not settings.json)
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


class KeyStore:
    """One key per service in its own file. get() is for the server only; the browser only learns has_key."""

    def __init__(self, path):
        self.path = Path(path)

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) and isinstance(d.get("keys"), dict) else {"keys": {}}
        except (OSError, ValueError):
            return {"keys": {}}

    def get(self, provider: str) -> str:
        k = self._read()["keys"].get(provider, "")
        return k if isinstance(k, str) else ""

    def has_key(self, provider: str) -> bool:
        return bool(self.get(provider))

    def set(self, key: str, provider: str) -> None:
        if provider not in ("gemini", "openai"):
            raise ValueError("unknown AI service")
        if not isinstance(key, str):
            raise ValueError("key must be text")
        key = key.strip()
        if not key:
            self.clear(provider)
            return
        if not (20 <= len(key) <= 300) or not re.fullmatch(r"[A-Za-z0-9_\-.]+", key):
            raise ValueError("That does not look like an API key (letters, digits, . - and _ only).")
        d = self._read()
        d["keys"][provider] = key
        _atomic_write(self.path, d)

    def clear(self, provider: str) -> None:
        d = self._read()
        d["keys"].pop(provider, None)
        if any(d["keys"].values()):
            _atomic_write(self.path, d)
        else:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
