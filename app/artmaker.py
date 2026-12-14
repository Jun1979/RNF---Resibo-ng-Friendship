"""Art maker: the owner makes backgrounds, event frames, magazine covers, stickers and companions with the AI picture service that is
saved in Admin > AI Photo Fun (same key, same service, same model). It lives in the hidden Art maker screen of Admin
(Ctrl+Shift+Alt+S). Nothing here runs for customers.

How it works:
  * a fixed list of ideas, each with an editable description (the owner's edits are kept in settings "art_prompts");
    the technical words (size, plain key colour, no text, family-friendly) are always added and cannot be edited
  * the owner picks a category and how many, sees the estimated peso cost first, and presses a confirm button
  * the pictures are made a few at a time in the background; each one waits in RAM until the owner presses Keep
    (saved into the same folders that Browse import uses) or Discard. Nothing is written to disk before Keep.
  * frames and stickers need real see-through parts. The service is asked for a flat green (or blue) background and
    the booth's own green-screen cut (chroma.py) removes it, so it also works when the service cannot make
    transparent pictures. A frame whose middle is not see-through is refused, exactly like a Browse import.
  * magazine covers are portrait overlays for the "Magazine cover" layout: the AI draws a premium made-up magazine
    (masthead, cover lines, barcode) around a flat key-colour middle where the customer stands. They are the only art
    that asks the AI for words, so the owner checks the spelling before Keep (AI pictures can misspell).
  * after Keep the art is on the booth: it works with no internet.

Safety: the API key is read from the key file only when a picture is asked for and is never logged, stored with the
art or sent to the browser; error texts go through aifun.redact(). The owner's words are checked against a block list.

Only the mock service (test pictures, no internet) was run here. The Gemini and OpenAI text-to-picture calls follow
their public docs but were NOT tried with a real key.
"""
from __future__ import annotations

import collections
import datetime as dt
import io
import json
import re
import secrets
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

import aifun as A
import backdrops
import chroma
import companions
import photoframes

KINDS = ("background", "frame", "cover", "sticker", "companion")
KIND_LABEL = {"background": "Backgrounds", "frame": "Event frames", "cover": "Magazine covers", "sticker": "Stickers",
              "companion": "Companions"}
MAX_BATCH = 40              # pictures in one go
MAX_PENDING = 48            # pictures waiting for Keep / Discard (RAM)
WORKERS = 3                 # pictures asked for at the same time
PROMPT_MIN, PROMPT_MAX = 10, 400
KEYS = {"green": (0, 255, 0), "blue": (0, 0, 255)}
KEY_WORDS = {"green": "pure bright green (#00FF00)", "blue": "pure bright blue (#0000FF)"}

# (kind, group, name, description, key colour). Names follow the store rule (max 24, letters, digits, spaces).
CATALOG = [
    # ---- backgrounds: studio
    ("background", "Studio", "Soft White Studio", "a clean soft white photo studio wall with gentle light falling from the top left and a soft floor shadow", ""),
    ("background", "Studio", "Warm Cream Studio", "a warm cream and beige studio backdrop with a soft round glow behind the subject", ""),
    ("background", "Studio", "Pastel Pink Studio", "a pastel pink seamless paper studio backdrop with soft even light", ""),
    ("background", "Studio", "Navy Glow Studio", "a deep navy blue studio backdrop with a soft spotlight glow in the middle", ""),
    ("background", "Studio", "Golden Bokeh", "soft out-of-focus warm golden fairy lights, round bokeh circles on a dark warm background", ""),
    ("background", "Studio", "Flower Wall", "a lush wall of pink and white roses and peonies, evenly lit, like a wedding flower wall", ""),
    # ---- backgrounds: scenery
    ("background", "Scenery", "Beach Sunset", "a calm tropical beach at sunset, palm trees at the sides, orange and pink sky over the sea", ""),
    ("background", "Scenery", "Mountain Lake", "a clear mountain lake with pine forest and snowy peaks under a blue sky", ""),
    ("background", "Scenery", "Flower Garden", "a sunny flower garden full of colorful blooms with a soft blurry depth", ""),
    ("background", "Scenery", "Cherry Blossoms", "a path under pink cherry blossom trees in spring, petals in the air", ""),
    ("background", "Scenery", "Starry Night", "a dreamy starry night sky with the milky way over a quiet hill", ""),
    ("background", "Scenery", "Autumn Park", "a park in autumn with golden and red trees and leaves on the path", ""),
    # ---- backgrounds: Filipino places
    ("background", "Filipino places", "Rice Terraces", "the green rice terraces of the Cordillera mountains under a bright morning sky, wide view", ""),
    ("background", "Filipino places", "White Sand Island", "a white sand island beach in the Philippines with clear turquoise water and outrigger bangka boats", ""),
    ("background", "Filipino places", "Intramuros Street", "an old Spanish colonial street with stone walls, capiz shell windows and calesa lamps, daytime", ""),
    ("background", "Filipino places", "Chocolate Hills", "the round Chocolate Hills of Bohol under a clear sky, wide scenic view", ""),
    ("background", "Filipino places", "Manila Bay Sunset", "a golden sunset over Manila Bay with the sea wall and palm trees", ""),
    ("background", "Filipino places", "Nipa Hut Garden", "a bahay kubo nipa hut in a green garden with banana trees and a bamboo fence", ""),
    ("background", "Filipino places", "Jeepney Street", "a colorful parked jeepney on a sunny provincial street with shops, no people", ""),
    # ---- backgrounds: party
    ("background", "Party", "Balloon Party", "a party wall full of pastel balloons and streamers, bright and cheerful", ""),
    ("background", "Party", "Confetti Stage", "a small stage with gold confetti falling and warm spotlights", ""),
    ("background", "Party", "Christmas Parol Night", "a cozy Filipino Christmas night with glowing parol star lanterns and warm string lights", ""),
    ("background", "Party", "Fiesta Banderitas", "a town fiesta street with colorful banderitas flags across the sky, sunny day", ""),
    ("background", "Party", "Disco Lights", "a dance floor with colorful disco lights and a shiny mirror ball", ""),
    # ---- event frames (decorations only at the edges, middle left as the key colour)
    ("frame", "Event frames", "Birthday Balloons", "colorful party balloons, curly ribbons and small confetti in the corners, a cheerful birthday style", "green"),
    ("frame", "Event frames", "Kids Party", "playful cartoon stars, balloons and party hats around the border, bright primary colors", "green"),
    ("frame", "Event frames", "Wedding Roses", "elegant white and blush roses with thin gold lines in the corners, romantic and classy", "green"),
    ("frame", "Event frames", "Debut Gold", "an elegant gold border with sparkling stars, pearls and soft pink roses, for an eighteenth birthday ball", "green"),
    ("frame", "Event frames", "Christmas Parol", "red parol star lanterns, gold stars, red ribbons and white snow along the border", "blue"),
    ("frame", "Event frames", "New Year", "gold fireworks, sparkles and streamers along the top and bottom, festive night style", "green"),
    ("frame", "Event frames", "Graduation", "graduation caps, rolled diplomas with ribbons and gold stars in the corners, navy and gold colors", "green"),
    ("frame", "Event frames", "Fiesta", "colorful banderitas flags along the top and paper flowers in the bottom corners, bright fiesta colors", "green"),
    ("frame", "Event frames", "Baptism", "soft baby blue and white clouds, tiny stars and a white dove in the corners, gentle and sweet", "green"),
    ("frame", "Event frames", "Anniversary", "red and gold hearts with elegant gold swirls in the corners", "green"),
    ("frame", "Event frames", "Valentine", "pink and red hearts and roses along the border, sweet and romantic", "green"),
    ("frame", "Event frames", "Halloween", "cute friendly pumpkins, bats and candy along the border, orange and purple, not scary", "green"),
    ("frame", "Event frames", "Company Party", "a modern clean frame of gold and navy geometric lines and confetti, for a company event", "green"),
    ("frame", "Event frames", "Reunion", "warm vintage polaroid style corners with small flowers and string lights", "green"),
    # ---- magazine covers (portrait; words around the edges, the middle left as the key colour for the customer)
    ("cover", "Magazine covers", "Luxe Fashion", "a luxury fashion monthly. Magazine name 'LUXE' in huge tall black Didone serif capitals across the full width. Cover lines: a big '50' with 'BEST LOOKS', 'STYLE ICON' in bold condensed capitals, 'Beauty secrets' in elegant italic script, 'NEW SEASON' in small capitals. Black, white and gold, very high-end", "green"),
    ("cover", "Magazine covers", "Showbiz Star", "a glossy celebrity weekly. Magazine name 'SIKAT' in huge bold red serif capitals with a thin white outline. Cover lines: 'EXCLUSIVE' in a small yellow box, a big '10' with 'STARS TO WATCH', 'Behind the glam' in italic script, 'STAR OF THE NIGHT' in bold capitals. Red, white and yellow, a thin red bar along the bottom", "green"),
    ("cover", "Magazine covers", "Sports Champion", "a sports magazine. Magazine name 'PANALO' in huge heavy condensed italic white capitals with a black drop shadow. Cover lines: 'CHAMPION' in very big bold capitals, a big '23' with 'WINS IN A ROW', 'Game day' in brush script, 'THE WINNING ISSUE' in small capitals. Orange, white and black, energetic", "green"),
    ("cover", "Magazine covers", "Business Leader", "a premium business magazine. Magazine name 'ASENSO' in huge bold white serif capitals. Cover lines: 'LEADER OF THE YEAR' in bold condensed capitals, a big '100' with 'THE POWER LIST', 'Success stories' in italic script, 'MONEY MOVES' in small capitals. Navy, white and gold, thin gold rules, sharp and serious", "green"),
    ("cover", "Magazine covers", "Travel Escape", "a travel lifestyle magazine. Magazine name 'LAKBAY' in huge elegant white serif capitals with a soft shadow. Cover lines: 'ISLAND ESCAPE' in bold capitals, a big '25' with 'BEACHES TO SEE', 'Where to go next' in italic script, 'THE SUMMER ISSUE' in small capitals. Sky blue, sand and coral accents", "green"),
    ("cover", "Magazine covers", "Wedding Bride", "a bridal magazine. Magazine name 'FOREVER' in huge graceful ivory Didone serif capitals with a gold edge. Cover lines: 'THE WEDDING ISSUE' in bold capitals, a big '101' with 'BRIDAL IDEAS', 'Our love story' in romantic script, 'JUST MARRIED' in small capitals. Ivory, blush pink and gold, classy", "green"),
    ("cover", "Magazine covers", "Debut Glam", "a glamorous magazine for an eighteenth birthday debut. Magazine name 'DALAGA' in huge rose gold Didone serif capitals with sparkle. Cover lines: a big '18' with 'AND FABULOUS', 'The debut issue' in italic script, 'A NIGHT TO REMEMBER' in bold condensed capitals. Rose gold, pink and white", "green"),
    ("cover", "Magazine covers", "Kids Birthday Star", "a fun kids magazine. Magazine name 'BIDA' in huge round bold playful letters in rainbow colours with a white outline. Cover lines: 'BIRTHDAY STAR' in big bold capitals, a big '7' with 'FUN GAMES', 'Party of the year' in bubbly script, 'CAKE TIME' in small capitals. Bright and cheerful, small stars and confetti", "green"),
    ("cover", "Magazine covers", "Pop Music", "a pop music magazine. Magazine name 'HIMIG' in huge bold condensed white capitals with a neon pink glow. Cover lines: 'POP SENSATION' in bold capitals, a big '52' with 'HOTTEST HITS', 'World tour' in neon script, 'NEW SINGLE OUT NOW' in small capitals. Purple, hot pink and electric blue, concert style", "green"),
    ("cover", "Magazine covers", "Kilig Teen", "a sweet teen magazine. Magazine name 'KILIG' in huge rounded pastel pink letters with a white outline and small hearts. Cover lines: 'CRUSH OF THE MONTH' in bold capitals, a big '30' with 'SWEET MOMENTS', 'Best friends forever' in cute script, 'QUIZ INSIDE' in a small box. Pastel pink, lilac and white", "green"),
    ("cover", "Magazine covers", "Christmas Issue", "a Christmas holiday magazine. Magazine name 'NOCHE' in huge red Didone serif capitals with a gold edge and small parol stars. Cover lines: 'THE CHRISTMAS ISSUE' in bold capitals, a big '12' with 'DAYS OF JOY', 'Merry and bright' in italic script, 'FAMILY TIME' in small capitals. Red, gold and white", "blue"),
    ("cover", "Magazine covers", "Gala Night", "a red carpet gala magazine. Magazine name 'GALA' in huge black Didone serif capitals with a silver edge. Cover lines: 'NIGHT OF STARS' in bold condensed capitals, a big '20' with 'BEST DRESSED', 'Awards night' in elegant script, 'THE GLAMOUR ISSUE' in small capitals. Black, silver and champagne, very elegant", "green"),
    # ---- stickers
    ("sticker", "Stickers", "Party Hat", "a striped cone party hat with a pom-pom on top", "green"),
    ("sticker", "Stickers", "Balloon Bunch", "a bunch of three shiny balloons, red, yellow and blue, with curly strings", "green"),
    ("sticker", "Stickers", "Birthday Cake", "a two-layer birthday cake with pink frosting and lit candles", "green"),
    ("sticker", "Stickers", "Gold Crown", "a shiny gold crown with red and blue jewels", "green"),
    ("sticker", "Stickers", "Heart Glasses", "a pair of fun heart-shaped pink sunglasses", "green"),
    ("sticker", "Stickers", "Big Mustache", "a big curly black mustache", "green"),
    ("sticker", "Stickers", "Star Burst", "a bright yellow star with a happy sparkle", "green"),
    ("sticker", "Stickers", "Rainbow Cloud", "a rainbow coming out of two fluffy white clouds", "green"),
    ("sticker", "Stickers", "Parol Star", "a Filipino parol Christmas star lantern in red and gold with tassels", "blue"),
    ("sticker", "Stickers", "Santa Hat", "a red Santa hat with white fur trim", "blue"),
    ("sticker", "Stickers", "Graduation Cap", "a black graduation cap with a gold tassel", "green"),
    ("sticker", "Stickers", "Flower Bouquet", "a bouquet of pink and white flowers tied with a ribbon", "blue"),
    ("sticker", "Stickers", "Wedding Rings", "two gold wedding rings with a small sparkle", "green"),
    ("sticker", "Stickers", "Halo Halo", "a tall glass of Filipino halo-halo dessert with ube ice cream on top", "green"),
    ("sticker", "Stickers", "Lechon", "a cute cartoon Filipino roast pig lechon on a platter", "green"),
    ("sticker", "Stickers", "Love Heart", "a shiny red heart", "green"),
    # ---- companions (cute characters that stand next to the customer)
    ("companion", "Companions", "Puppy", "a cute fluffy brown puppy sitting and smiling", "green"),
    ("companion", "Companions", "Kitten", "a cute orange tabby kitten sitting with big eyes", "green"),
    ("companion", "Companions", "Panda", "a cute chubby panda waving one paw", "green"),
    ("companion", "Companions", "Bunny", "a cute white bunny with long ears holding a carrot", "green"),
    ("companion", "Companions", "Teddy Bear", "a soft brown teddy bear with a red bow tie", "green"),
    ("companion", "Companions", "Unicorn", "a cute white unicorn with a pastel rainbow mane", "green"),
    ("companion", "Companions", "Little Dino", "a cute friendly purple dinosaur smiling", "green"),
    ("companion", "Companions", "Penguin", "a cute penguin wearing a small scarf", "green"),
    ("companion", "Companions", "Tarsier", "a cute Philippine tarsier with huge round eyes hugging a branch", "blue"),
    ("companion", "Companions", "Carabao", "a cute cartoon baby carabao water buffalo smiling", "green"),
    ("companion", "Companions", "Owl", "a cute round brown owl with big eyes", "green"),
    ("companion", "Companions", "Red Fox", "a cute red fox sitting with a fluffy tail", "blue"),
]
STARTER = {"background": 14, "frame": 10, "cover": 6, "sticker": 10, "companion": 6}   # about 46 for a first set

_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f{}\[\]<>\"`|\\]")
# words the owner may not put in a description (adult, gore, weapons, drugs, hate, politics, famous characters)
_UNSAFE = re.compile(
    r"\b(nude|naked|nsfw|sexy|sex|sexual|bikini|lingerie|underwear|topless|seductive|erotic|porn\w*|"
    r"blood\w*|gore|gory|corpse|kill\w*|murder\w*|suicide|torture|wound\w*|injur\w*|"
    r"gun|guns|rifle|pistol|shotgun|bullet\w*|bomb\w*|grenade|explosive|terror\w*|knife|knives|machete|"
    r"drug\w*|cocaine|shabu|marijuana|weed|cigarette\w*|vape|drunk|"
    r"nazi|swastika|kkk|isis|president|senator|mayor|politician|political|election|"
    r"spider-?man|batman|superman|iron ?man|hulk|captain america|wonder woman|avengers?|marvel|dc comics|"
    r"disney|mickey|minnie|elsa|pikachu|pokemon|naruto|goku|barbie|hello kitty|sponge ?bob|shrek|"
    r"harry potter|star wars|darth|yoda|jollibee|darna|logo|logos|watermark)\b", re.I)


class ArtError(Exception):
    """The picture could not be made or cleaned. The message is safe to show and never contains the key."""


def item_key(kind: str, name: str) -> str:
    return f"{kind}:{name}"


def catalog(saved: dict | None = None) -> list[dict]:
    """The idea list with the owner's edited descriptions (settings "art_prompts")."""
    saved = saved or {}
    return [{"kind": k, "group": g, "name": n, "prompt": saved.get(item_key(k, n), p), "default": p,
             "key": key or "", "edited": item_key(k, n) in saved} for k, g, n, p, key in CATALOG]


def _find(kind: str, name: str):
    return next((c for c in CATALOG if c[0] == kind and c[2] == name), None)


def check_prompt(text) -> str:
    if not isinstance(text, str):
        raise ValueError("the description must be text")
    text = " ".join(text.split())
    if not PROMPT_MIN <= len(text) <= PROMPT_MAX:
        raise ValueError(f"a description needs {PROMPT_MIN} to {PROMPT_MAX} letters")
    if _BAD_CHARS.search(text) or any(ord(c) > 0x17F for c in text):
        raise ValueError("use plain letters, digits and simple punctuation only")
    m = _UNSAFE.search(text)
    if m:
        raise ValueError(f"\"{m.group(0)}\" is not allowed (keep it family-friendly, no weapons, politics, "
                         "logos or famous characters)")
    return text


def check_prompts(v) -> dict:
    """Settings "art_prompts": {"kind:name": description}. Only ideas from the list; the default text is not stored."""
    if not isinstance(v, dict) or len(v) > len(CATALOG):
        raise ValueError("art_prompts: a list of descriptions")
    out = {}
    for k, text in v.items():
        kind, _, name = str(k).partition(":")
        item = _find(kind, name)
        if item is None:
            raise ValueError(f"art_prompts: unknown idea {str(k)[:40]!r}")
        text = check_prompt(text)
        if text != item[3]:
            out[item_key(kind, name)] = text
    return out


def full_prompt(kind: str, desc: str, key: str = "") -> str:
    """The words sent to the AI: the owner's description plus fixed technical and safety words."""
    desc = check_prompt(desc)
    rules = ("No text, no letters, no numbers, no logos, no watermark, no signature, no famous characters. "
             "Family-friendly. One picture only.")
    if kind == "background":
        return (f"A photo booth backdrop picture, landscape 4:3: {desc}. No people and no animals in the picture. "
                "Leave the middle calm and a little soft so a person standing in front of it stands out. "
                f"Bright, clean, high quality, realistic photo style. {rules}")
    k = KEY_WORDS.get(key or "green", KEY_WORDS["green"])
    colour = (key or "green")
    if kind == "cover":
        return (f"A premium glossy magazine cover design that is laid over a photo, portrait 3:4, in the style of a "
                f"real newsstand fashion and lifestyle magazine with professional print typography. Design: {desc}. "
                "Lay it out like a real cover: the magazine name is one huge masthead in the top fifth that runs almost "
                "edge to edge, with a tiny issue line that reads 'SPECIAL EDITION' just under it. The cover lines are "
                "stacked down the left and right edges in mixed sizes and styles, as in the design: a very big bold "
                "number, bold condensed capitals, an elegant italic script line and small capitals, some with a thin "
                "colour rule or a small colour box behind them. A small barcode box sits in a bottom corner. Spell "
                "every word exactly as written and add no other words. Leave the middle of the cover empty for the "
                "cover person, who is added later: from about one fifth to four fifths of the width, and from just "
                f"under the magazine name to near the bottom, it is one flat {k} colour with no shading, no pattern, "
                f"no texture and no shadow, and every other empty space is that same flat colour too. Do not use any "
                f"{colour} colour in the design. No people, no faces, no bodies, no photos. No real magazine names, no "
                "real brands, no watermark, no signature, no famous characters. Family-friendly. One picture only.")
    if kind == "frame":
        return (f"A decorative photo frame overlay for a photo booth, landscape 4:3. Decorations: {desc}. "
                "Put the decorations ONLY along the outer edges and corners, about the outer sixth of each side. "
                f"Everything else, the whole middle and every empty space, is one flat {k} colour with no shading, "
                f"no pattern, no texture and no shadow. Do not use any {colour} colour in the decorations. "
                f"No people and no faces. Crisp clean illustration. {rules}")
    what = "One cute sticker" if kind == "sticker" else "One cute friendly character, whole body, facing forward"
    return (f"{what} in the middle of the picture: {desc}. Bold clean cartoon style with a thick white outline "
            f"around it. The background is one flat {k} colour with no shadow, no gradient and no texture, and "
            f"there is empty space around the art on every side. Do not use any {colour} colour in the art. "
            f"Nothing else in the picture. {rules}")


# ---------------------------------------------------------------- prices
def price_each(s: dict, models: list | None = None) -> float | None:
    """Estimated pesos for one picture with the saved AI settings, or the owner's own amount (art_php_each).
    None = no estimate known: the owner types an amount first."""
    if float(s.get("art_php_each") or 0) > 0:
        return round(float(s["art_php_each"]), 2)
    prov = s["aifun_provider"]
    if prov == "mock":
        return 0.0
    if prov == "openai":
        model = A.pick_openai_model(s["aifun_model"], models or [])
        return A.openai_price_php(model, s.get("art_quality", s["aifun_quality"]), s["aifun_usd_php"])
    model = A.effective_model("gemini", s["aifun_model"])
    return A.gemini_price_php(model, "1K", s["aifun_usd_php"])


# ---------------------------------------------------------------- talking to the service (no photo, words only)
ASPECT = {"background": "4:3", "frame": "4:3", "cover": "3:4", "sticker": "1:1", "companion": "3:4"}
OPENAI_SIZE = {"background": "1536x1024", "frame": "1536x1024", "cover": "1024x1536", "sticker": "1024x1024",
               "companion": "1024x1536"}
COVER_SIZE = (960, 1280)    # saved magazine covers (3:4 portrait, the shape of the Magazine cover layout)


def call_gemini_words(prompt: str, key: str, model: str, timeout: float, base_url: str, aspect: str) -> bytes:
    hints = {400: "the request was refused (check the model name)", 401: "the API key was refused",
             403: "the API key has no access or billing is off", 404: "model not found",
             429: "quota used up", 503: "the service is busy"}
    headers = {"x-goog-api-key": key, "content-type": "application/json"}
    base = base_url.rstrip("/")
    img = {"aspectRatio": aspect}
    if not model.startswith("gemini-2.5"):
        img["imageSize"] = "1K"
    parts = [{"text": prompt}]
    tries = [
        (f"{base}/v1/models/{model}:generateContent",
         {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"responseFormat": {"image": img}}}),
        (f"{base}/v1beta/models/{model}:generateContent",
         {"contents": [{"role": "user", "parts": parts}],
          "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": img}}),
    ]
    data = None
    for i, (url, body) in enumerate(tries):
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers=headers)
        try:
            data = A._http(req, timeout, hints)
            break
        except A.AiFunError as e:
            code = getattr(e, "code", None)
            if code == 429:
                raise ArtError(A.QUOTA_MSG) from None
            if code not in (400, 404) or i == len(tries) - 1:
                raise ArtError(str(e)) from None
    found = A.find_image_b64(data)
    if not found:
        raise ArtError(A._blocked_reason(data).replace("this photo", "these words"))
    return A._b64(found)


def call_openai_words(prompt: str, key: str, model: str, timeout: float, base_url: str, quality: str, size: str) -> bytes:
    body = json.dumps({"model": model, "prompt": prompt, "size": size, "quality": quality, "n": 1}).encode("utf-8")
    req = urllib.request.Request(base_url.rstrip("/") + "/v1/images/generations", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "content-type": "application/json"})
    try:
        data = A._http(req, timeout, {400: "the request was refused (the words may have been refused by the safety check)",
                                      401: "the API key was refused", 402: "no credit left",
                                      403: "the API key has no access", 404: "model or address not found",
                                      429: "too many requests"})
    except A.AiFunError as e:
        raise ArtError(str(A._openai_plain(e, model))) from None
    found = A.find_image_b64(data)
    if not found:
        raise ArtError("the service answered but sent no picture")
    return A._b64(found)


def _font(px: int):
    try:
        return ImageFont.truetype(str(Path(__file__).resolve().parent / "fonts" / "DejaVuSansMono-Bold.ttf"), px)
    except OSError:
        return ImageFont.load_default()


def call_mock(kind: str, name: str, key: str = "green", seed: int = 0) -> bytes:
    """Offline stand-in (tests, demo): a simple TEST picture the way a real service answers, key colour included
    (slightly noisy, like a compressed AI picture), so the clean-up and the review run for real."""
    rnd = np.random.default_rng(seed or abs(hash(name)) % 10_000)
    w, h = {"background": (1536, 1024), "frame": (1536, 1024), "cover": (1024, 1536), "sticker": (1024, 1024),
            "companion": (1024, 1536)}[kind]
    hue = [(236, 96, 150), (250, 190, 60), (90, 150, 240), (240, 120, 70), (150, 100, 220)][int(rnd.integers(5))]
    if kind == "background":
        y = np.linspace(0, 1, h)[:, None, None]
        top, bot = np.array(hue, float), np.array((250, 240, 225), float)
        arr = (top * (1 - y) + bot * y) * np.ones((1, w, 1))
        im = Image.fromarray(arr.astype(np.uint8), "RGB")
        d = ImageDraw.Draw(im)
        for _ in range(14):
            x0, y0, r = int(rnd.integers(w)), int(rnd.integers(h)), int(rnd.integers(30, 120))
            d.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=tuple(int(c) for c in rnd.integers(120, 255, 3)))
        d.text((w // 2, h // 2), f"TEST ART: {name}"[:40], fill=(40, 40, 40), font=_font(48), anchor="mm")
    else:
        kc = KEYS.get(key or "green", KEYS["green"])
        im = Image.new("RGB", (w, h), kc)
        d = ImageDraw.Draw(im)
        if kind == "frame":
            band = int(h * 0.12)
            for i in range(0, w, 70):
                for yy in (band // 2, h - band // 2):
                    d.ellipse([i + 6, yy - 26, i + 58, yy + 26], fill=hue, outline=(255, 255, 255), width=4)
            for j in range(band, h - band, 70):
                for xx in (band // 2, w - band // 2):
                    d.rectangle([xx - 22, j + 8, xx + 22, j + 52], fill=(250, 210, 80), outline=(255, 255, 255), width=4)
            d.text((w // 2, h - band - 40), "TEST", fill=(250, 210, 80), font=_font(40), anchor="mm")
        elif kind == "cover":                 # huge masthead, issue line, mixed cover lines at the sides, barcode
            red = (170, 24, 44)                         # fixed: never close to either key colour
            d.text((w // 2, int(h * 0.10)), "TEST", fill=red, font=_font(300), anchor="mm")
            d.text((w // 2, int(h * 0.195)), "SPECIAL EDITION", fill=(30, 30, 30), font=_font(28), anchor="mm")
            d.text((int(w * 0.03), int(h * 0.33)), "50", fill=red, font=_font(150), anchor="lm",
                   stroke_width=4, stroke_fill=(255, 255, 255))
            for i, (line, size) in enumerate((("BEST", 44), ("LOOKS", 44), ("Style", 40), ("TIPS", 30))):
                y = int(h * (0.42 + 0.08 * i))
                d.text((int(w * 0.03), y), line, fill=(255, 255, 255), font=_font(size), anchor="lm",
                       stroke_width=3, stroke_fill=(30, 30, 30))
                d.text((int(w * 0.97), y + 50), line, fill=(255, 255, 255), font=_font(size), anchor="rm",
                       stroke_width=3, stroke_fill=(30, 30, 30))
            d.rectangle([0, int(h * 0.965), w, h], fill=red)
            d.rectangle([int(w * 0.80), int(h * 0.86), int(w * 0.96), int(h * 0.95)], fill=(255, 255, 255))
            for i in range(24):
                x = int(w * 0.81) + i * 6
                d.rectangle([x, int(h * 0.87), x + (2 if i % 3 else 4), int(h * 0.93)], fill=(0, 0, 0))
        elif kind == "sticker":
            cx, cy, r = w // 2, h // 2, int(w * 0.3)
            pts = []
            for i in range(10):
                ang = -np.pi / 2 + i * np.pi / 5
                rr = r if i % 2 == 0 else r * 0.45
                pts.append((cx + rr * np.cos(ang), cy + rr * np.sin(ang)))
            d.polygon(pts, fill=(255, 255, 255))
            d.polygon([(cx + (x - cx) * 0.9, cy + (y - cy) * 0.9) for x, y in pts], fill=hue)
            d.text((cx, cy), "TEST", fill=(40, 40, 40), font=_font(56), anchor="mm")
        else:
            cx = w // 2
            d.ellipse([cx - 230, int(h * .42), cx + 230, int(h * .86)], fill=(255, 255, 255))
            d.ellipse([cx - 215, int(h * .43), cx + 215, int(h * .85)], fill=hue)
            d.ellipse([cx - 190, int(h * .14), cx + 190, int(h * .46)], fill=(255, 255, 255))
            d.ellipse([cx - 178, int(h * .15), cx + 178, int(h * .45)], fill=hue)
            for ex in (-70, 70):
                d.ellipse([cx + ex - 26, int(h * .26), cx + ex + 26, int(h * .30)], fill=(30, 30, 30))
            d.text((cx, int(h * .64)), "TEST", fill=(40, 40, 40), font=_font(56), anchor="mm")
        noise = rnd.integers(-7, 8, (h, w, 3))
        im = Image.fromarray(np.clip(np.asarray(im, np.int16) + noise, 0, 255).astype(np.uint8), "RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def load_any(data: bytes) -> Image.Image:
    """Bytes from the service -> picture (RGBA kept when the service sent real transparency)."""
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > 40_000_000:
            raise ArtError("the picture in the reply is too large")
        im.load()
    except ArtError:
        raise
    except Exception:      # noqa: BLE001
        raise ArtError("the reply was not a picture") from None
    im = ImageOps.exif_transpose(im)
    return im.convert("RGBA") if ("A" in im.getbands() or im.mode == "P") else im.convert("RGB")


# ---------------------------------------------------------------- clean-up
def key_out(img: Image.Image, key: str = "green") -> Image.Image:
    """Make the flat key colour see-through with the booth's green-screen cut. A picture that already has real
    transparency is used as it is."""
    if img.mode == "RGBA" and companions.has_real_alpha(img):
        return img
    rgb = img.convert("RGB")
    arr = np.asarray(rgb, dtype=np.float32)
    h, w = arr.shape[:2]
    t = max(2, min(h, w) // 100)
    ring = np.concatenate([arr[:t].reshape(-1, 3), arr[-t:].reshape(-1, 3), arr[:, :t].reshape(-1, 3), arr[:, -t:].reshape(-1, 3)])
    want = 1 if key != "blue" else 2
    s = chroma.strength(ring[None], want)[0]
    keyed = ring[s > chroma.MIN_STRENGTH]
    if len(keyed) < 0.5 * len(ring):
        raise ArtError(f"the AI did not keep a plain {key or 'green'} background, so it cannot be made see-through. "
                       "Discard it and make it again")
    color = tuple(int(round(v)) for v in np.median(keyed, axis=0))
    if chroma.channel(color) != want or chroma.key_strength(color) < chroma.MIN_STRENGTH:
        raise ArtError("the background colour is too weak to remove. Discard it and make it again")
    ratio = chroma.strength(keyed[None], want)[0] / chroma.key_strength(color)
    hi = max(0.1, min(0.9, float(np.percentile(ratio, 2)) * 0.8))
    p = chroma.Params(color, max(10, min(90, int(round((1 - hi) * 100)))), 12, 100)
    src, a = chroma.cut(rgb, p)
    out = src.convert("RGBA")
    out.putalpha(a)
    return out


def finish(kind: str, img: Image.Image, key: str = "") -> tuple[bytes, str]:
    """The picture as it will be saved (bytes, file type). Raises ArtError when it is not usable."""
    if kind == "background":
        im = ImageOps.fit(img.convert("RGB"), (1280, 960), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90)
        return buf.getvalue(), "jpg"
    cut = key_out(img, key or "green")
    if kind in ("frame", "cover"):
        W, H = COVER_SIZE if kind == "cover" else (1280, 960)
        cut = cut.resize((W, H), Image.LANCZOS)          # stretched, never cropped: the booth stretches frames too
        for k in (1.0, 0.8, 0.625):
            im = cut if k == 1.0 else cut.resize((round(W * k), round(H * k)), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "PNG", optimize=True)
            if len(buf.getvalue()) <= photoframes.MAX_BYTES:
                break
        raw = buf.getvalue()
        try:
            photoframes.check_png(raw)
        except ValueError:
            what = "cover" if kind == "cover" else "frame"
            raise ArtError(f"the AI covered the middle of the {what}, so it would hide the photo. Discard it and "
                           "make it again") from None
        return raw, "png"
    a = np.asarray(cut.getchannel("A"))
    share = float((a > 128).mean())
    if share < 0.03:
        raise ArtError("almost nothing was left after the background was removed. Discard it and make it again")
    if share > 0.92:
        raise ArtError("the background could not be removed. Discard it and make it again")
    box = Image.fromarray(np.where(a > 16, 255, 0).astype(np.uint8)).getbbox()
    if box:
        pad = int(max(cut.size) * 0.03)
        cut = cut.crop((max(0, box[0] - pad), max(0, box[1] - pad), min(cut.width, box[2] + pad), min(cut.height, box[3] + pad)))
    cut.thumbnail((companions.W * 2, companions.H * 2), Image.LANCZOS)
    buf = io.BytesIO()
    cut.save(buf, "PNG", optimize=True)
    return buf.getvalue(), "png"


def thumb_png(raw: bytes, side: int = 240) -> bytes:
    im = Image.open(io.BytesIO(raw))
    im.load()
    im.thumbnail((side, side), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- the maker (one batch at a time, results in RAM)
class Maker:
    """Owns the waiting pictures. stores = {"background": backdrops.Store, "frame": photoframes.Store,
    "sticker"/"companion": companions.Store}. settings_fn() gives the saved settings; key_fn(provider) the API key."""

    def __init__(self, stores: dict, settings_fn, key_fn, base_url_fn=lambda: None, models_fn=lambda: [],
                 log=None, sync: bool = False):
        self.stores, self.settings_fn, self.key_fn = stores, settings_fn, key_fn
        self.base_url_fn, self.models_fn, self.log, self.sync = base_url_fn, models_fn, log, sync
        self.lock = threading.Lock()
        self.pending: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
        self.failed: list[dict] = []
        self.queue: list[dict] = []
        self.running = 0
        self.total = 0
        self.done = 0
        self.spent = 0.0
        self.stopped = False
        self.batch_id = ""

    # -- state for the admin screen
    def status(self) -> dict:
        with self.lock:
            waiting = [{"id": k, "kind": v["kind"], "name": v["name"], "seconds": v["seconds"]} for k, v in self.pending.items()]
            return {"busy": bool(self.queue) or self.running > 0, "total": self.total, "done": self.done,
                    "queued": len(self.queue), "waiting": waiting, "failed": list(self.failed[-12:]),
                    "spent_php": round(self.spent, 2), "max_batch": MAX_BATCH, "max_pending": MAX_PENDING}

    def thumb(self, pid: str) -> bytes:
        with self.lock:
            item = self.pending.get(pid)
        if item is None:
            raise LookupError("no such picture")
        return item["thumb"]

    # -- start a batch
    def start(self, items: list, quality: str = "") -> dict:
        s = self.settings_fn()
        prov = s["aifun_provider"]
        if prov != "mock" and not self.key_fn(prov):
            raise ValueError("Save the API key in AI Photo Fun first")
        if not isinstance(items, list) or not items:
            raise ValueError("Pick at least one idea")
        if len(items) > MAX_BATCH:
            raise ValueError(f"At most {MAX_BATCH} pictures in one go")
        jobs = []
        for it in items:
            if not isinstance(it, dict):
                raise ValueError("bad idea")
            kind, name = str(it.get("kind", "")), str(it.get("name", ""))
            found = _find(kind, name)
            if found is None:
                raise ValueError(f"unknown idea {name[:30]!r}")
            jobs.append({"kind": kind, "name": name, "desc": check_prompt(it.get("prompt", found[3])), "key": found[4]})
        if quality and quality not in A.QUALITIES:
            raise ValueError("quality: low, medium or high")
        with self.lock:
            if self.queue or self.running:
                raise ValueError("Pictures are still being made. Wait for them, or press Stop")
            if len(self.pending) + len(jobs) > MAX_PENDING:
                raise ValueError(f"Keep or discard the {len(self.pending)} pictures that are waiting first "
                                 f"(at most {MAX_PENDING} can wait)")
            self.queue = jobs
            self.total, self.done, self.failed, self.stopped = len(jobs), 0, [], False
            self.batch_id = secrets.token_hex(4)
        each = price_each(s, self.models_fn()) or 0.0
        q = quality or s["aifun_quality"]
        if self.sync:
            while self._one(s, q, each):
                pass
        else:
            for _ in range(min(WORKERS, len(jobs))):
                with self.lock:
                    self.running += 1
                threading.Thread(target=self._worker, args=(s, q, each), daemon=True).start()
        return self.status()

    def stop(self) -> dict:
        with self.lock:
            self.stopped = True
            self.total -= len(self.queue)
            self.queue = []
        return self.status()

    def _worker(self, s, q, each):
        try:
            while self._one(s, q, each):
                pass
        finally:
            with self.lock:
                self.running -= 1

    def _one(self, s: dict, quality: str, each: float) -> bool:
        with self.lock:
            if not self.queue:
                return False
            job = self.queue.pop(0)
        t0 = time.monotonic()
        err, item, billed = "", None, False
        try:
            item = self.make(job, s, quality)
            billed = True
        except ArtError as e:
            err = A.redact(str(e))[:300]
            billed = bool(getattr(e, "billed", False))
        except Exception as e:      # noqa: BLE001 - one bad picture never stops the rest
            err = f"unexpected problem ({type(e).__name__})"
        secs = round(time.monotonic() - t0, 1)
        with self.lock:
            self.done += 1
            if billed and s["aifun_provider"] != "mock":
                self.spent += each                       # a picture came back, so it was billed (estimate)
            if item is not None:
                pid = secrets.token_hex(6)
                self.pending[pid] = {**item, "kind": job["kind"], "name": job["name"], "seconds": secs}
            if err:
                self.failed.append({"kind": job["kind"], "name": job["name"], "error": err})
        if self.log is not None:
            try:
                self.log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ok": not err, "seconds": secs,
                                     "error": err[:200], "picks": f"art maker ({job['kind']})", "photo": "none (words only)"})
            except Exception:      # noqa: BLE001
                pass
        return True

    def make(self, job: dict, s: dict, quality: str) -> dict:
        """Ask the service for one picture and clean it. Returns {"raw", "ext", "thumb"}."""
        kind, key = job["kind"], job["key"]
        prompt = full_prompt(kind, job["desc"], key)
        prov = s["aifun_provider"]
        timeout = float(s["aifun_timeout"])
        if prov == "mock":
            data = call_mock(kind, job["name"], key)
        elif prov == "openai":
            k = self.key_fn("openai")
            if not k:
                raise ArtError("no API key saved")
            model = A.pick_openai_model(s["aifun_model"], self.models_fn())
            with A.spending("art", "openai", A.effective_model("openai", model)):
                data = call_openai_words(prompt, k, model, timeout, self.base_url_fn() or A.PROVIDER_URL["openai"],
                                         quality if quality in A.QUALITIES else "medium", OPENAI_SIZE[kind])
        elif prov == "gemini":
            k = self.key_fn("gemini")
            if not k:
                raise ArtError("no API key saved")
            model = A.effective_model("gemini", s["aifun_model"])
            with A.spending("art", "gemini", model):
                data = call_gemini_words(prompt, k, model, timeout, self.base_url_fn() or A.PROVIDER_URL["gemini"],
                                         ASPECT[kind])
        else:
            raise ArtError("unknown AI service")
        try:
            img = load_any(data)
            img.thumbnail((2048, 2048), Image.LANCZOS)
            raw, ext = finish(kind, img, key)
        except ArtError as e:
            e.billed = True                              # the service made (and billed) a picture we could not use
            raise
        return {"raw": raw, "ext": ext, "thumb": thumb_png(raw)}

    # -- review
    def _free_name(self, store, name: str) -> str:
        have = {n.casefold() for n in store.names()}
        if name.casefold() not in have:
            return name
        for i in range(2, 100):
            cand = f"{name[:20]} {i}"
            if cand.casefold() not in have:
                return cand
        raise ValueError("too many pictures with this name, type another name")

    def keep(self, pid: str, name: str = "") -> dict:
        with self.lock:
            item = self.pending.get(str(pid))
        if item is None:
            raise LookupError("no such picture (it was already kept or discarded)")
        store = self.stores["sticker" if item["kind"] == "companion" else item["kind"]]
        name = " ".join(str(name or item["name"]).split())
        if not backdrops.NAME_RE.match(name):
            raise ValueError("name: letters, numbers and spaces only (max 24)")
        if not name or name == item["name"]:
            name = self._free_name(store, item["name"])
        store.add(name, item["raw"])                  # the same checks as a Browse import
        with self.lock:
            self.pending.pop(str(pid), None)
        return {"kept": name, "kind": item["kind"]}

    def discard(self, pid: str) -> dict:
        with self.lock:
            if str(pid) == "all":
                self.pending.clear()
            else:
                self.pending.pop(str(pid), None)
        return self.status()

    def wipe(self) -> None:
        """Forget everything waiting (e.g. the owner logged out)."""
        with self.lock:
            self.pending.clear()
            self.queue = []
            self.failed = []
