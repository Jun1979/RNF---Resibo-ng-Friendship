"""Online looks: the AI makes the whole photo-strip picture (background, event theme or magazine cover) from the
customer's camera photo, instead of the booth pasting the person onto a ready-made background, frame or cover.

Why: a webcam photo pasted onto a very crisp background, frame or cover never matches it in sharpness and light,
so it looks pasted. An image AI redraws the whole picture in one light, so it looks like one photo.

The owner picks one big switch (setting "picture_mode"):
  * offline (default): the booth's own backgrounds, frames and covers, exactly as before. No internet.
  * online: the AI makes the picture. Paid one of two ways (setting "online_pay"):
      - own_key: the booth uses the client's own API key, service and model saved in Admin > AI Photo Fun.
      - credits: the booth sends the photo to the booth seller's credit server with this booth's own booth code.
        That server holds the seller's API key (the booth never sees it), takes one credit per picture and
        answers with the picture. The booth only keeps the server address and its booth code (key file, never in
        settings, never sent to the browser).

When the internet, the credit, the key or today's limit is missing, the turn quietly uses the offline look (the
booth's own backgrounds, frames and covers), so a booth never stops at an event. If the AI fails during a turn, the
photos get the offline look too and the customer may try the AI once more (the owner's retakes setting).

The looks come from the same ideas as the Art maker (backgrounds, event frames, magazine covers), one look per
former template. The owner can switch each look off and rewrite its description (settings "look_off",
"look_prompts"). Fixed rules (keep the real people and their faces, family-friendly ...) are always added.

Only the "mock" service and local fake servers were used here. No real paid call was made.
"""
from __future__ import annotations

import base64
import dataclasses
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import aifun as A
import artmaker

MODES = ("offline", "online")
PAYS = ("own_key", "credits")
PAY_LABEL = {"own_key": "The client's own API key", "credits": "Credits bought from the booth seller"}
KINDS = ("background", "frame", "cover")
GROUP_OF_KIND = {"frame": "Event themes", "cover": "Magazine covers"}
MAX_EDIT = 400
DESC_MIN = 10
WORKERS = 4                     # pictures asked for at the same time (a strip has at most 4 photos: one round)
MAX_PROMPT = 4000
RELAY_TIMEOUT_EXTRA = 15        # the credit server waits for the AI too: give it a little longer
TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]{24,128}")
URL_RE = re.compile(r"^https://[A-Za-z0-9.\-]+(:[0-9]{2,5})?(/[A-Za-z0-9._~/\-]*)?$")


class LookError(Exception):
    """A problem the owner may read (never holds a key or a booth code)."""


# --------------------------------------------------------------------------
# The looks (one per former template idea)
# --------------------------------------------------------------------------
def _catalog() -> list[dict]:
    out = []
    for kind, group, name, desc, _key in artmaker.CATALOG:
        if kind in KINDS:
            if kind == "frame":
                desc = desc.replace("along the border", "around the edges").replace("in the corners", "around the edges")
            out.append({"id": "l:" + name, "kind": kind, "group": GROUP_OF_KIND.get(kind, group), "name": name,
                        "desc": desc})
    return out


LOOKS = _catalog()
BY_ID = {lk["id"]: lk for lk in LOOKS}
BY_NAME = {lk["name"]: lk for lk in LOOKS}
GROUPS = list(dict.fromkeys(lk["group"] for lk in LOOKS))


def _clean(text: str) -> str:
    return " ".join(str(text).split())


def check_desc(name: str, text) -> str:
    """One owner description: plain words, family-friendly (same block list as AI Photo Fun)."""
    if not isinstance(text, str):
        raise ValueError(f"{name}: the description must be text")
    text = _clean(text)
    if not DESC_MIN <= len(text) <= MAX_EDIT:
        raise ValueError(f"{name}: describe it in {DESC_MIN} to {MAX_EDIT} letters")
    if A._BAD_CHARS.search(text):
        raise ValueError(f"{name}: use plain letters, digits and simple punctuation only")
    m = A._UNSAFE.search(text)
    if m:
        raise ValueError(f"{name}: \"{m.group(0)}\" is not allowed")
    return text


def check_prompts(v) -> dict:
    """Setting look_prompts: {look name: own description}. Only edits are kept (a text equal to the built-in is dropped)."""
    if not isinstance(v, dict) or len(v) > len(LOOKS):
        raise ValueError("look_prompts: a list of look descriptions")
    out = {}
    for name, text in v.items():
        if name not in BY_NAME:
            raise ValueError(f"look_prompts: there is no look called {str(name)[:30]!r}")
        text = check_desc(name, text)
        if text != BY_NAME[name]["desc"]:
            out[name] = text
    return out


def check_off(v) -> list:
    if not isinstance(v, list) or len(v) > len(LOOKS) or not all(isinstance(x, str) for x in v):
        raise ValueError("look_off: a list of look names")
    bad = [x for x in v if x not in BY_NAME]
    if bad:
        raise ValueError(f"look_off: there is no look called {bad[0][:30]!r}")
    return sorted(set(v), key=list(BY_NAME).index)


def check_default(v) -> str:
    if v != "" and v not in BY_NAME:
        raise ValueError("look_default: pick one of the looks, or none")
    return v


def desc_of(look: dict, s: dict) -> str:
    return (s.get("look_prompts") or {}).get(look["name"]) or look["desc"]


def items(s: dict, magazine: bool) -> list[dict]:
    """Looks the customer may pick for this layout: magazine covers on the Magazine cover layout, backgrounds and
    event themes on the others. Switched-off looks are left out."""
    off = set(s.get("look_off") or ())
    want = ("cover",) if magazine else ("background", "frame")
    return [lk for lk in LOOKS if lk["kind"] in want and lk["name"] not in off]


def start_look(s: dict, magazine: bool, rng=None) -> str:
    """The look a new strip starts with: the owner's default when it fits the layout, else a random cover on the
    magazine layout, else the first look."""
    lst = items(s, magazine)
    if not lst:
        return ""
    want = s.get("look_default") or ""
    if want and any(lk["name"] == want for lk in lst):
        return "l:" + want
    if magazine and rng is not None:
        return rng.choice(lst)["id"]
    return lst[0]["id"]


# --------------------------------------------------------------------------
# Prompt
# --------------------------------------------------------------------------
RULES = """Rules:
- Use the real people in the photo: the same people, the same number of people, the same faces. Do not add, remove or replace anyone, and do not invent new people. If the photo shows one person, the picture shows one person.
- Keep each person recognizable as themselves: their own face, hair, expression, clothes and pose stay as they are.
- Keep each person's facial expression exactly as in the photo. A serious or neutral face stays serious: do not add a smile, do not open the mouth or show teeth, do not make anyone laugh. A smiling face keeps the same smile.
- Do not change anyone's skin tone, body, age or gender. Do not make anyone thinner, older, younger or more attractive.
- Make it look like one real photo taken in one place: the light, colour, sharpness and shadows on the people match the new surroundings. No pasted or cut-out look, no halo around the hair.
- The photo comes from a small webcam and may be soft, grainy, dim or off in colour. Make the final picture look like it was taken with a professional camera: sharp focus on the faces and eyes, clean detail with no blur or grain, good exposure and true colours. This only fixes photo quality; the faces stay the same people.
- Family-friendly: nothing scary, sexy, violent or revealing.
- Return one picture only."""
NO_TEXT = "- No text, letters, numbers, logos, watermarks, brand names or famous characters in the picture."
COVER_TEXT = ("- The only words allowed are the made-up magazine name and cover lines given above, spelled exactly; "
              "no other text, no real magazine names, brands, logos or famous characters.")


def shape_word(aspect: float) -> str:
    if aspect >= 1.15:
        return "landscape (wider than tall)"
    if aspect <= 0.87:
        return "portrait (taller than wide)"
    return "square"


def build_prompt(look: dict, s: dict, people: int | None = None, aspect: float = 1.0) -> str:
    """The whole prompt comes from the look (the owner's words) and fixed rules. Nothing about the people's looks."""
    desc = desc_of(look, s)
    who = "the person" if people == 1 else "the people"
    shape = f"{shape_word(aspect)}, shaped {A.gemini_ratio(aspect)} (width:height)"
    head = ("Using the provided photo of the real people in front of the photo booth camera, make a high quality "
            "photo-booth picture. Keep exactly the same people from the photo with their real faces. ")
    if look["kind"] == "background":
        body = (f"Replace the background with {desc}. Relight {who} so they really stand in that place, "
                f"like a professional photographer took the picture there. Keep {who} as the main subject in the middle. "
                f"The picture is {shape}.")
        rules = RULES + "\n" + NO_TEXT
    elif look["kind"] == "frame":
        body = (f"Make it a cheerful themed event photo: {desc}. Put the decorations around the edges and a matching "
                f"soft backdrop behind {who}, all in the same light as {who}, never covering any face. Keep {who} "
                f"as the main subject in the middle. Every decoration stays fully inside the picture. The picture is {shape}.")
        rules = RULES + "\n" + NO_TEXT
    else:
        body = (f"Make it a premium glossy magazine cover with {who} as the cover star: {desc}. Studio light on {who} "
                f"against one plain studio colour that suits the cover, the head may stand in front of the bottom of the "
                f"magazine name, the cover lines along the sides never cover a face. Portrait cover, sharp print "
                f"quality like a real newsstand magazine. The picture is {shape}. Show the whole cover with a clear margin on "
                f"every side: the full magazine name from its first to its last letter and every cover line fit inside "
                f"the picture, nothing cut off at any edge.")
        rules = RULES + "\n" + COVER_TEXT
    return (head + body + "\n\n" + rules)[:MAX_PROMPT]


# --------------------------------------------------------------------------
# Picker thumbnails (drawn here: no customer data, no art files needed)
# --------------------------------------------------------------------------
_PALETTE = [(37, 99, 235), (219, 39, 119), (5, 150, 105), (217, 119, 6), (124, 58, 237), (220, 38, 38),
            (14, 116, 144), (101, 163, 13), (192, 38, 211), (30, 64, 175)]
_FONT_DIR = Path(__file__).resolve().parent / "fonts"


def _font(size: int):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSansMono-Bold.ttf", "DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(str(_FONT_DIR / name), size)
        except OSError:
            continue
    return ImageFont.load_default()


def thumb(look: dict, size=(240, 180)) -> Image.Image:
    w, h = size
    c = _PALETTE[zlib.crc32(look["name"].encode()) % len(_PALETTE)]
    im = Image.new("RGB", (w, h), c)
    d = ImageDraw.Draw(im)
    for i in range(h):                                   # soft top-to-bottom shade
        k = 1 - 0.35 * i / h
        d.line([(0, i), (w, i)], fill=tuple(int(v * k + 255 * (1 - k) * 0.15) for v in c))
    d.rounded_rectangle([w * 0.06, h * 0.06, w * 0.94, h * 0.94], radius=int(min(w, h) * 0.08),
                        outline=(255, 255, 255), width=max(2, w // 80))
    tag = {"background": "AI background", "frame": "AI event theme", "cover": "AI cover"}[look["kind"]]
    f1, f2 = _font(max(12, w // 9)), _font(max(10, w // 16))
    words, lines, line = look["name"].split(), [], ""
    for wd in words:
        t = (line + " " + wd).strip()
        if d.textlength(t, font=f1) > w * 0.8 and line:
            lines.append(line)
            line = wd
        else:
            line = t
    lines.append(line)
    lh = f1.size * 1.15
    y = h / 2 - lh * len(lines) / 2 - f2.size * 0.3
    for ln in lines:
        d.text(((w - d.textlength(ln, font=f1)) / 2, y), ln, font=f1, fill=(255, 255, 255))
        y += lh
    d.text(((w - d.textlength(tag, font=f2)) / 2, h * 0.94 - f2.size * 1.7), tag, font=f2, fill=(255, 255, 255))
    return im


# --------------------------------------------------------------------------
# Credit server (the seller's API key stays on that server)
# --------------------------------------------------------------------------
def check_url(v) -> str:
    v = _clean(v) if isinstance(v, str) else v
    if v == "":
        return ""
    if not isinstance(v, str) or len(v) > 200 or not URL_RE.match(v):
        raise ValueError("relay_url: the credit server address must start with https:// (no spaces)")
    return v.rstrip("/")


def relay_host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _relay_request(method: str, url: str, token: str, body: dict | None, timeout: float) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": "RNF-Booth"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(A.MAX_REPLY_BYTES + 1)
    except urllib.error.HTTPError as e:
        try:
            msg = str(json.loads(e.read(4000) or b"{}").get("error", ""))[:160]
        except (ValueError, AttributeError, OSError):
            msg = ""
        msg = A.redact(msg)
        if e.code == 401:
            raise LookError("the credit server does not know this booth code (401). Check the booth code.") from None
        if e.code == 402:
            raise LookError("no credits left for this booth (402). Buy more credits from the booth seller.") from None
        if e.code == 429:
            raise LookError("the credit server is busy or this booth sent too many pictures (429). Try again soon.") from None
        raise LookError(f"the credit server refused ({e.code}){': ' + msg if msg else ''}") from None
    except (TimeoutError, OSError) as e:
        if "timed out" in str(e).lower() or isinstance(e, TimeoutError):
            raise LookError("the credit server did not answer in time") from None
        raise LookError("the credit server cannot be reached (no internet?)") from None
    if len(raw) > A.MAX_REPLY_BYTES:
        raise LookError("the credit server reply is too large")
    try:
        out = json.loads(raw)
    except ValueError:
        raise LookError("the credit server sent something that is not JSON") from None
    if not isinstance(out, dict):
        raise LookError("the credit server sent an odd reply")
    return out


def _credits(d: dict):
    v = d.get("credits")
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def relay_balance(url: str, token: str, timeout: float = 15.0) -> dict:
    """{credits, booth} from the credit server. No picture is made, nothing is charged."""
    if not url or not token:
        raise LookError("set the credit server address and this booth's code first")
    d = _relay_request("GET", url + "/v1/balance", token, None, timeout)
    c = _credits(d)
    if c is None:
        raise LookError("the credit server did not say how many credits are left")
    return {"credits": c, "booth": _clean(str(d.get("booth", "")))[:40]}


def relay_picture(jpeg: bytes, prompt: str, kind: str, aspect: float, url: str, token: str,
                  timeout: float) -> tuple[bytes, int | None]:
    """One picture through the credit server. Returns (picture bytes, credits left)."""
    body = {"prompt": prompt, "kind": kind, "aspect": round(float(aspect), 4),
            "image_b64": base64.b64encode(jpeg).decode()}
    d = _relay_request("POST", url + "/v1/picture", token, body, timeout + RELAY_TIMEOUT_EXTRA)
    b64 = d.get("image_b64")
    if not isinstance(b64, str) or not b64:
        raise LookError(A.redact(str(d.get("error") or "the credit server sent no picture"))[:160])
    try:
        data = base64.b64decode(b64, validate=False)
    except (ValueError, TypeError):
        raise LookError("the credit server sent a broken picture") from None
    return data, _credits(d)


class TokenStore:
    """This booth's code for the credit server, in its own file (never in settings, never sent to the browser)."""

    def __init__(self, path, backup_dir=None):
        import keyvault
        self.path = Path(path)
        self.files = keyvault.Mirrored(self.path, backup_dir, lambda d: bool(d.get("token")), A._atomic_write)

    def get(self) -> str:
        t = self.files.read().get("token", "")
        return t if isinstance(t, str) else ""

    def has(self) -> bool:
        return bool(self.get())

    def ends_with(self) -> str:
        import keyvault
        return keyvault.ends_with(self.get())

    def set(self, token: str) -> None:
        if not isinstance(token, str):
            raise ValueError("the booth code must be text")
        token = token.strip()
        if not token:
            self.files.remove()
            return
        if not TOKEN_RE.fullmatch(token):
            raise ValueError("That does not look like a booth code (24 to 128 letters, digits, - and _).")
        self.files.write({"token": token})


# --------------------------------------------------------------------------
# Making one picture (never raises)
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Result:
    image: Image.Image | None = None
    error: str = ""
    seconds: float = 0.0
    credits: int | None = None


CROP_MAX = 0.04         # a cover or frame picture loses at most 4 % of its width or height to fit; the rest is padded


def fit_aspect(img: Image.Image, aspect: float, kind: str) -> Image.Image:
    """The AI picture in exactly the frame's shape, so the strip shows all of it.
    A background may be trimmed (its edges hold nothing that matters). A cover or a themed frame keeps its edges
    (magazine name, cover lines, decorations): it is trimmed by at most CROP_MAX, and any shape still missing is
    filled with a soft, blurred copy of the picture's own edges instead of cutting text off."""
    img = img.convert("RGB")
    w, h = img.size
    try:
        aspect = float(aspect)
    except (TypeError, ValueError):
        return img
    if not (0.2 < aspect < 5) or w < 8 or h < 8:
        return img
    have = w / h
    if abs(have / aspect - 1) < 0.005:
        return img
    if kind == "background":
        return ImageOps.fit(img, (round(h * aspect), h) if have > aspect else (w, round(w / aspect)),
                            Image.LANCZOS, centering=(0.5, 0.45))
    if have > aspect:                                     # too wide: trim the sides a little, then pad top and bottom
        cw = max(round(w * (1 - CROP_MAX)), round(h * aspect))
        img = img.crop(((w - cw) // 2, 0, (w - cw) // 2 + cw, h))
        W, H = img.width, max(h, round(img.width / aspect))
    else:                                                 # too tall: trim top and bottom a little, then pad the sides
        ch = max(round(h * (1 - CROP_MAX)), round(w / aspect))
        img = img.crop((0, (h - ch) // 2, w, (h - ch) // 2 + ch))
        W, H = max(w, round(img.height * aspect)), img.height
    if (W, H) == img.size:
        return img
    back = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(max(W, H) / 30))
    back = ImageEnhance.Brightness(back).enhance(0.9)
    back.paste(img, ((W - img.width) // 2, (H - img.height) // 2))
    return back


def make(photo: Image.Image, prompt: str, *, kind: str, aspect: float, pay: str, timeout: float,
         provider: str = "gemini", key: str = "", model: str = "", quality: str = "medium", size: str = "",
         base_url: str | None = None, relay_url: str = "", token: str = "", label: str = "") -> Result:
    t0 = time.monotonic()
    try:
        if pay == "credits":
            jpeg = A.prep_jpeg(photo)                  # shrunk, re-encoded: no EXIF leaves the booth
            if not relay_url or not token:
                raise LookError("the credit server address or this booth's code is not set")
            data, left = relay_picture(jpeg, prompt, kind, aspect, relay_url, token, timeout)
            return Result(fit_aspect(A.load_picture(data), aspect, kind), "", round(time.monotonic() - t0, 1), left)
        res = A.generate(photo, prompt, provider=provider, key=key, model=model, timeout=timeout, base_url=base_url,
                         quality=quality, labels=(label, "online look", ""), size=size, aspect=aspect, what="look")
        return Result(fit_aspect(res.image, aspect, kind) if res.image is not None else None, res.error, res.seconds, None)
    except (LookError, A.AiFunError) as e:
        return Result(None, A.redact(str(e)), round(time.monotonic() - t0, 1))
    except Exception as e:      # noqa: BLE001 - the booth must keep going
        return Result(None, f"unexpected problem ({type(e).__name__})", round(time.monotonic() - t0, 1))


def price_text(s: dict, frames: int = 1) -> str:
    """Owner's cost note for the current own-key service (credits: the seller's price)."""
    if s.get("online_pay") == "credits":
        return f"{frames} credit(s) per strip of {frames} photo(s): one credit per photo."
    prov = s.get("aifun_provider")
    php = None
    if prov == "gemini":
        php = A.gemini_price_php(A.effective_model("gemini", s.get("aifun_model", "")), s.get("aifun_gemini_size", "1K"),
                                 s.get("aifun_usd_php", 64.065))
    elif prov == "openai":
        php = A.openai_price_php(A.effective_model("openai", s.get("aifun_model", "")), s.get("aifun_quality", "medium"),
                                 s.get("aifun_usd_php", 64.065))
    elif prov == "mock":
        return "Test pictures: free, no internet."
    if php is None:
        return "Price not known for this model: check the service's usage page after a test picture."
    return f"About P{php:.2f} per photo, P{php * frames:.2f} for a strip of {frames} photo(s) (list price, estimate)."


def thumb_png(look: dict, size=(240, 180)) -> bytes:
    buf = io.BytesIO()
    thumb(look, size).save(buf, "PNG")
    return buf.getvalue()
