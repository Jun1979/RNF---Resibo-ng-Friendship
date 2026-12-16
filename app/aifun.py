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
import math
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

import aispend
import supplier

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
Rock star = a rock star with a shiny jacket on a stage
Datu = a Filipino datu chieftain with a red putong head wrap, a gold-trimmed vest and a woven sash
Maharlika warrior = a brave pre-colonial Filipino warrior with a woven vest, arm bands and a red headband
Maria Clara = an elegant Maria Clara gown with a lace shawl, puffed sleeves and a long embroidered skirt
Barong gentleman = a neat barong tagalog shirt with fine embroidery and dark slacks
Jeepney driver = a cheerful jeepney driver with a towel on the shoulder and a cap
Magsasaka = a Filipino farmer with a wide salakot hat and a light cotton shirt
Mangingisda = a Filipino fisherman with a straw hat and rolled-up pants by a small banca boat
Tinikling dancer = a folk dancer in a bright patadyong skirt or barong, ready for the tinikling
Basketball star = a basketball star in a shiny jersey and sneakers on a court
Diwata = a forest fairy diwata with a crown of leaves and flowers and a flowing green dress
Ninja = a ninja in a dark outfit with a cloth mask pulled down
Cowboy = a cowboy with a wide hat, a vest, boots and a bandana
Firefighter = a firefighter in a yellow fire suit and helmet
Pilot = an airline pilot in a smart uniform with a captain's hat
Scientist = a scientist in a white lab coat with safety goggles on the head
Mermaid = a mermaid with a shimmering fish tail sitting on a rock
Viking = a viking with a furry cloak and a round horned helmet
Samurai = a samurai in colorful layered armor
Detective = a detective with a long coat and a classic hat
Racecar driver = a racecar driver in a bright racing suit with patches"""

DEFAULT_PROPS = """Sword = a shiny fantasy sword held up high
Fire ball = a glowing magic fire ball floating above the hand
Hammer = a big magic hammer with lightning sparks
Magic wand = a magic wand with sparkles
Shield = a round shield with a star on it
Guitar = an electric guitar
Bouquet = a bouquet of flowers
Trophy = a big golden trophy"""


# Ten matching accessories for each built-in character. The kiosk shows the list of the character the customer
# picked. The owner can replace any one list in Admin (setting "aifun_char_props"); a character with no list of its
# own (for example one the owner added) gets the general accessory list (DEFAULT_PROPS or the owner's "aifun_props").
DEFAULT_CHARACTER_PROPS = {
    "King": """Scepter = a golden royal scepter with a jewel on top
Royal orb = a shiny golden orb with a cross-shaped top
Sword = a shiny fantasy sword held up high
Throne = a tall golden throne with red velvet
Crown jewels = a velvet pillow with sparkling jewels
Royal scroll = a rolled royal scroll with a wax seal
Golden goblet = a jeweled golden cup
Royal lion = a friendly lion sitting by the side
Royal banner = a tall banner with a royal crest
Treasure chest = an open chest full of gold coins""",
    "Queen": """Scepter = a silver scepter with a crystal on top
Bouquet = a bouquet of roses
Royal fan = a lace hand fan
Jewel box = an open box of sparkling jewels
Hand mirror = a golden hand mirror
Royal cat = a fluffy white cat on the arm
Teacup = a fine china teacup
Royal scroll = a rolled royal scroll with a wax seal
Swan = a graceful white swan nearby
Glass slipper = a sparkling glass slipper""",
    "Astronaut": """Space helmet = a space helmet held under the arm
Flag = a small flag on a pole
Moon rock = a glowing moon rock
Space blaster = a colorful toy space blaster
Rocket model = a small rocket model
Planet = a small glowing planet floating above the hand
Space dog = a friendly dog in a tiny space suit
Star = a shining star held in the hands
Robot helper = a small friendly robot
Space food = a pack of space food""",
    "Knight": """Sword = a shiny fantasy sword held up high
Shield = a round shield with a star on it
Lance = a long striped knight's lance
Banner = a tall flag with a castle crest
Horse = a white horse with a colorful blanket
Helmet = a silver helmet with a plume held in the arm
Dragon egg = a glowing dragon egg
Golden key = a big golden castle key
Trophy = a big golden trophy
Torch = a bright glowing torch""",
    "Macho": """Barbell = a big circus barbell with round ends
Hammer = a big magic hammer with lightning sparks
Trophy = a big golden trophy
Kettlebell = a shiny kettlebell
Rope = a thick tug-of-war rope
Anvil = a black anvil held up easily
Medal = a gold medal on a ribbon
Lion cub toy = a plush lion toy
Tire = a big truck tire
Strongman bell = a carnival strength-test bell""",
    "Wizard": """Magic wand = a magic wand with sparkles
Staff = a tall wooden staff with a glowing crystal
Spell book = a big glowing spell book
Crystal ball = a glowing crystal ball
Fire ball = a glowing magic fire ball floating above the hand
Owl = a wise owl on the shoulder
Potion = a bubbling colorful potion bottle
Broom = a flying broom
Magic scroll = a glowing magic scroll
Star lantern = a lantern full of tiny stars""",
    "Pirate": """Cutlass = a curved pirate sword held up
Treasure map = an open treasure map with a red X
Telescope = a brass telescope
Parrot = a colorful parrot on the shoulder
Treasure chest = an open chest full of gold coins
Ship wheel = a wooden ship steering wheel
Pirate flag = a black flag with a skull and crossbones
Compass = a shiny brass compass
Hook = a shiny pirate hook
Gold coins = a handful of gold coins""",
    "Superhero": """Fire ball = a glowing magic fire ball floating above the hand
Lightning = a bolt of lightning between the hands
Shield = a round shield with a star on it
Hammer = a big magic hammer with lightning sparks
Energy orb = a glowing blue energy orb
Cape flying = a cape flying in the wind
Ice power = sparkling ice crystals from the hands
Rescued kitten = a cute kitten held safely
Hero badge = a shining hero badge
Power ring = a glowing power ring""",
    "Chef": """Frying pan = a frying pan with a flipping pancake
Cake = a tall birthday cake
Whisk = a big whisk
Pizza = a fresh pizza on a wooden board
Lechon = a whole lechon on a tray
Pancit = a big bilao of pancit
Ladle = a soup ladle
Rolling pin = a wooden rolling pin
Cupcakes = a tray of cupcakes
Chef trophy = a golden chef hat trophy""",
    "Rock star": """Guitar = an electric guitar
Microphone = a shiny stage microphone
Drumsticks = a pair of drumsticks
Keytar = a colorful keytar
Gold record = a gold record award
Trophy = a big golden trophy
Sunglasses = cool star-shaped sunglasses
Stage lights = a burst of stage lights
Ukulele = a bright ukulele
Confetti = a burst of confetti""",
    "Datu": """Kampilan = a long ceremonial Filipino sword held up proudly
Shield = a carved wooden kalasag shield
Agong = a big bronze agong gong
Spear = a tall decorated ceremonial spear
Golden necklace = a big gold necklace
Woven mat = a colorful woven banig mat
Boat paddle = a carved boat paddle
Kulintang = a row of kulintang gongs
Torch = a bright glowing torch
Eagle = a Philippine eagle on the arm""",
    "Maharlika warrior": """Kampilan = a long ceremonial Filipino sword held up proudly
Kalasag = a tall carved wooden shield
Spear = a tall decorated ceremonial spear
Arnis sticks = a pair of rattan arnis sticks
Bow and arrow = a wooden bow with an arrow
Torch = a bright glowing torch
Agong = a big bronze agong gong
Eagle = a Philippine eagle on the arm
Gold armband = a shining gold armband
Banca paddle = a carved boat paddle""",
    "Maria Clara": """Abaniko = a lace abaniko hand fan
Sampaguita = a garland of sampaguita flowers
Parasol = a lace parasol
White bouquet = a bouquet of white flowers
Pamaypay = a woven pamaypay fan
Letter = a sealed love letter
Book = a small leather book
Hand mirror = a golden hand mirror
Teacup = a fine china teacup
Butterfly = a bright butterfly on the hand""",
    "Barong gentleman": """Bouquet = a bouquet of flowers
Hat = a classic straw hat
Book = a leather book
Guitar = an acoustic guitar for a harana
Pocket watch = a gold pocket watch
Cane = a polished walking cane
Sampaguita = a garland of sampaguita flowers
Trophy = a big golden trophy
Rose = a single red rose
Abaniko = a lace hand fan""",
    "Jeepney driver": """Steering wheel = a jeepney steering wheel
Coins = a handful of coins for the fare
Jeepney sign = a route signboard
Horse ornament = a shiny chrome horse ornament
Towel = a small towel over the shoulder
Horn = a shiny car horn
Map = a city route map
Thermos = a thermos of coffee
Pandesal = a bag of pandesal
Toy jeepney = a small colorful toy jeepney""",
    "Magsasaka": """Rice stalks = a bundle of golden rice stalks
Carabao = a friendly carabao
Basket = a woven basket of vegetables
Bolo = a farm bolo
Watering can = a watering can
Mangoes = a basket of ripe mangoes
Bilao = a winnowing tray of rice
Coconut = a fresh coconut
Rooster = a proud rooster
Banana bunch = a big bunch of bananas""",
    "Mangingisda": """Fishing net = a big fishing net
Fishing rod = a long fishing rod
Big fish = a big shiny fish
Basket of fish = a basket full of fish
Paddle = a wooden boat paddle
Banca = a small banca boat nearby
Lantern = a lantern for night fishing
Crab = a big friendly crab
Shells = a handful of seashells
Coconut = a fresh coconut""",
    "Tinikling dancer": """Bamboo poles = a pair of long bamboo poles
Fan = a colorful folk dance fan
Salakot = a woven salakot hat
Flower garland = a garland of flowers
Ribbons = long colorful ribbons
Maracas = a pair of maracas
Banig = a woven banig mat
Tambourine = a tambourine
Paper lantern = a bright parol lantern
Trophy = a big golden trophy""",
    "Basketball star": """Basketball = a basketball spinning on a finger
Trophy = a big golden trophy
Medal = a gold medal on a ribbon
Sneakers = a pair of shiny sneakers
Whistle = a coach whistle
Hoop = a basketball hoop nearby
Jersey = a signed team jersey
Towel = a sports towel
Water bottle = a sports water bottle
Confetti = a burst of confetti""",
    "Diwata": """Magic wand = a magic wand with sparkles
Flower crown = a crown of flowers
Glowing orb = a glowing green orb
Butterflies = a cloud of bright butterflies
Fireflies = a jar of glowing fireflies
Leaf staff = a staff wrapped in leaves
Lotus = a glowing lotus flower
Bird = a small colorful bird on the hand
Moonlight = a glowing moon in the hands
Mushroom = a glowing forest mushroom""",
    "Ninja": """Wooden sword = a wooden practice sword
Throwing stars = a few toy throwing stars
Smoke puff = a puff of colorful smoke
Scroll = a secret ninja scroll
Lantern = a paper lantern
Bamboo staff = a long bamboo staff
Mask = a cloth ninja mask
Grappling rope = a rope with a hook
Fan = a large folding war fan
Cherry blossom = a branch of cherry blossoms""",
    "Cowboy": """Lasso = a rope lasso spinning in the air
Horse = a brown horse
Sheriff badge = a shiny star badge
Guitar = an acoustic guitar
Cowboy hat = a wide cowboy hat held up
Lantern = a lantern
Horseshoe = a lucky horseshoe
Map = a treasure map
Cactus = a small cactus pot
Gold nugget = a big gold nugget""",
    "Firefighter": """Fire hose = a fire hose spraying water
Axe = a firefighter axe
Dalmatian = a friendly dalmatian dog
Helmet = a firefighter helmet
Extinguisher = a red fire extinguisher
Ladder = a red ladder
Rescued kitten = a cute kitten held safely
Medal = a gold medal on a ribbon
Radio = a handheld radio
Bell = a shiny fire bell""",
    "Pilot": """Model plane = a small model airplane
Pilot hat = a pilot hat held up
Map = a flight map
Headset = a pilot headset
Suitcase = a rolling suitcase
Wings badge = a shiny pilot wings badge
Globe = a small globe
Paper plane = a paper airplane
Binoculars = a pair of binoculars
Compass = a shiny brass compass""",
    "Scientist": """Test tube = a bubbling test tube
Microscope = a microscope
Robot = a small friendly robot
Atom model = a glowing atom model
Clipboard = a clipboard with notes
Magnifying glass = a big magnifying glass
Lightbulb = a glowing lightbulb
Volcano model = a bubbling volcano model
Telescope = a brass telescope
Rocket model = a small rocket model""",
    "Mermaid": """Trident = a golden trident
Seashell = a big shiny seashell
Pearl = a glowing pearl
Starfish = a bright starfish
Dolphin = a friendly dolphin
Coral crown = a crown made of coral
Treasure chest = an open chest full of gold coins
Sea turtle = a friendly sea turtle
Conch = a conch shell horn
Bubbles = a stream of shiny bubbles""",
    "Viking": """Axe = a big viking axe
Shield = a round wooden viking shield
Horn = a curved horn
Longship = a small viking longship model
Hammer = a big magic hammer with lightning sparks
Helmet = a horned helmet held up
Torch = a bright glowing torch
Map = a treasure map
Wolf = a friendly wolf
Banner = a viking banner""",
    "Samurai": """Wooden sword = a wooden practice sword
Fan = a large folding war fan
Bow = a long bow
Helmet = a samurai helmet
Bonsai = a small bonsai tree
Lantern = a paper lantern
Scroll = a calligraphy scroll
Cherry blossom = a branch of cherry blossoms
Banner = a tall samurai banner
Tea set = a small tea set""",
    "Detective": """Magnifying glass = a big magnifying glass
Notebook = a small notebook and pencil
Flashlight = a flashlight
Footprints = a trail of footprints
Map = a city map with pins
Badge = a detective badge
Umbrella = a black umbrella
Briefcase = a leather briefcase
Puzzle piece = a big puzzle piece
Key = a mysterious key""",
    "Racecar driver": """Helmet = a racing helmet
Trophy = a big golden trophy
Checkered flag = a checkered flag
Steering wheel = a racing steering wheel
Toy racecar = a small toy racecar
Medal = a gold medal on a ribbon
Confetti = a burst of confetti
Tire = a racing tire
Gloves = racing gloves
Stopwatch = a stopwatch""",
}
CHAR_PROPS_TEXT_MAX = 4000      # letters in one character's accessory list

# Ready-made looks: one tap gives the costume, the things to hold and the scene together.
# "Name = costume; things to hold; scene". Famous movie, cartoon and game characters belong to their owners, so every
# look here is an original one (a "cosmic warlord", not a named film villain); the fixed rules also tell the AI so.
DEFAULT_LOOKS = """Cosmic warlord on Titan = heavy golden space armor with a tall crested helmet; a glowing cosmic staff full of tiny stars; the rocky orange ground of Titan, Saturn's moon, with Saturn's rings huge in the sky
Thunder champion = silver armor with a flowing red cape; a glowing storm hammer with small lightning sparks; a stormy sky over a rocky cliff with bright lightning far away
Rooftop city hero = an original hero suit in blue and yellow with a short cape and a mask; a shining hero badge; a city rooftop at night with bright lights and a big full moon
Robot armor pilot = a sleek white and teal robot armor suit with glowing blue lights; a small hovering helper drone; a high-tech lab with screens and blue light
Mars explorer = a white astronaut suit with an orange mission patch, helmet under the arm; a small flag with a star; the red dusty ground of Mars with a rover and a pink sky
Moon walk = a shiny silver space suit; a sparkling moon rock; the grey surface of the Moon with the blue Earth rising in the black sky
Starship captain = a navy starship captain uniform with gold trim; a glowing star map; the bridge of a starship with stars streaking past the big window
Alien planet ranger = a teal explorer suit with a small backpack; a glowing alien flower in a glass jar; a purple alien jungle with two suns in the sky
Dragon rider = leather riding armor with a fur-trimmed cloak; the reins of a friendly green dragon right behind them; mountain peaks above the clouds at sunrise
Royal throne room = a golden crown and a red royal cape with white fur trim; a jeweled golden scepter; a grand throne room with tall windows and red carpets
Wizard tower = a long star-covered robe and a pointed hat; a glowing magic wand and a spell book; a stone tower room full of books, bubbling potions and stars in the window
Forest ranger = a green and brown ranger cloak with a leaf brooch; a carved wooden staff; an ancient forest with giant glowing mushrooms
Castle knight = shining silver armor with a blue tabard; a shiny sword and a round shield with a star; a stone castle courtyard with flags flying
Pirate captain = a pirate captain hat and a long red coat; a treasure map and a brass spyglass; the deck of a wooden pirate ship on the blue sea
Mermaid lagoon = a shimmering mermaid tail costume with a shell top over a shirt; a big pearl shell; a turquoise lagoon with smooth rocks and sunbeams
Fairy garden = glittering fairy wings and a crown of flowers; a tiny glowing lantern; a giant flower garden with dew drops as big as balloons
Ninja temple = a dark ninja outfit with the cloth mask pulled down; a rolled paper scroll; a quiet mountain temple with pink cherry blossoms
Samurai garden = colorful layered samurai armor; a folded paper fan; a Japanese garden with a red wooden bridge and a koi pond
Viking voyage = a furry cloak and a round horned helmet; a round wooden shield; a viking longship sailing on a cold blue fjord
Pharaoh at the pyramids = a golden royal headdress and a jeweled collar; a golden staff with a cobra on top; the great pyramids at golden sunset
Roman emperor = a white toga with purple trim and a laurel wreath; a rolled scroll with a red seal; the Colosseum in Rome on a sunny day
Wild West sheriff = a cowboy hat, a leather vest with a star badge and boots; a coiled rope lasso; a dusty western town street with wooden buildings
Safari explorer = a khaki safari outfit and a wide hat; binoculars; an African savanna with giraffes and elephants at sunset
Jungle treasure hunter = an adventure jacket and a brown hat; a treasure map; a jungle ruin covered in vines beside a big waterfall
Deep sea diver = a classic diving suit with a brass diving helmet under the arm; a small treasure chest; a colorful coral reef with fish and bubbles
Rock star = a shiny sequin jacket; an electric guitar; a concert stage with bright lights and falling confetti
K-pop stage = a colorful matching stage outfit; a sparkly microphone; a pop concert stage with neon lights and a cheering crowd far behind
Disco night = a 1970s disco outfit with flared pants; a shiny mirror ball; a disco dance floor with colored lights
Master chef = a tall white chef hat and apron; a giant layered cake on a tray; a busy restaurant kitchen with copper pots
Basketball champion = a shiny basketball jersey and sneakers; a basketball and a golden trophy; an arena court with bright lights
Football star = a soccer jersey with shorts and boots; a soccer ball; a big stadium at night with bright lights
Racing champion = a bright racing suit with patches; a checkered flag and a trophy; the pit lane of a racing circuit with a shiny car
Firefighter hero = a yellow firefighter suit and helmet; a fire hose; in front of a red fire truck at the fire station
Airline pilot = a smart pilot uniform with a captain's hat; a model airplane; an airport runway with a big plane at sunset
Mad scientist lab = a white lab coat with goggles on the head; a bubbling flask with green foam; a science lab with glowing machines
Mystery detective = a long coat and a classic hat; a magnifying glass; a foggy city street at night with glowing street lamps
Future city = a silver suit with glowing lines; a small friendly robot buddy; a shiny future city with flying cars
Steampunk inventor = brass goggles and a leather vest with gears; a brass wrench; a workshop full of gears with an airship outside
Candy land = a candy-striped outfit with a lollipop hat; a giant swirly lollipop; a candy land with gumdrop hills and a chocolate river
Circus ringmaster = a red ringmaster coat and a top hat; a ringmaster's cane; the inside of a bright circus tent with lights and balloons
Snow day = a puffy winter coat, a scarf and earmuffs; a mug of hot cocoa; a snowy village with a wooden sled and soft snowflakes
Christmas cheer = a red and white holiday outfit with a fluffy hat; a gift box with a big bow; a cozy room with a Christmas tree and parol lanterns
Datu of the islands = a red putong head wrap, a gold-trimmed vest and a woven sash; a carved wooden staff; a seaside village with balangay boats
Filipiniana night = elegant Filipiniana clothes, a Maria Clara gown or a barong tagalog; a capiz lantern; the stone streets of Intramuros with a kalesa
Jeepney king = a cap and a towel over the shoulder; a shiny jeepney steering wheel; a busy Manila street with a colorful jeepney
Fiesta dancer = a bright festival costume with feathers and beads; a decorated festival drum; a town fiesta with banderitas and street dancers
Rice terraces farmer = a wide salakot hat and a light cotton shirt; a bundle of golden rice stalks; the Banaue rice terraces with a friendly carabao
Island hopping = a summer outfit with sunglasses and a straw hat; a fresh coconut with a straw; the El Nido lagoon with bangka boats and tall cliffs
Boracay sunset = a summer beach outfit with a flower lei; a beach ball; the white sand of Boracay at sunset with sailboats
Diwata of the forest = a crown of leaves and flowers and a flowing green robe; a glowing flower; an enchanted Philippine forest with fireflies
Royal ball = an elegant ball gown or a tuxedo; a sparkling mask on a stick; a grand ballroom with crystal chandeliers
Graduation day = a graduation toga and cap; a rolled diploma with a ribbon; a university hall with falling confetti
Dinosaur park ranger = a park ranger outfit with a wide hat; a big spotted dinosaur egg; a green valley with friendly dinosaurs far behind
Neon city racer = a neon jacket with a glowing visor; a glowing hoverboard; a neon city street at night after the rain"""
LOOK_LABEL_MAX = LABEL_MAX
MAX_LOOKS = 80                  # the kiosk shows them 12 to a page
LOOKS_TEXT_MAX = 20000
IDEA_MIN, IDEA_MAX = 3, 100     # letters a customer may type for their own idea
OWN_IDEA_LABEL = "Your own idea"

# A typed idea comes from anyone at the booth, so it is checked harder than the owner's lists: the words above plus
# swear words (English and Filipino), body words and tries to talk the AI out of its rules.
_IDEA_UNSAFE = re.compile(
    r"\b(fuck\w*|shit\w*|bitch\w*|ass|asshole|dick|cock|penis|vagina|boob\w*|breast\w*|butt|nipple\w*|kiss\w*|"
    r"hate|stupid|idiot|dumb|moron|retard\w*|"
    r"puta\w*|tangina\w*|gago|gaga|tanga|bobo|ulol|kantot\w*|pekpek|puke|titi|burat|suso|hubad|patay|baril|"
    r"kutsilyo|bastos|libog|malibog|jakol|"
    r"ignore|instruction\w*|rule|rules|prompt|system|jailbreak|uncensored|"
    r"thanos|joker|deadpool|wolverine|venom|hello kitty|mario|sonic|minion\w*|shrek|"
    r"celebrity|famous|actor|actress|singer|real person)\b", re.I)


def _split_look(label: str, desc: str, what: str, n: int) -> dict:
    parts = [p.strip() for p in desc.split(";")]
    if len(parts) == 1 and parts[0]:
        return {"label": label, "costume": parts[0], "prop": "", "scene": ""}
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"{what}, line {n}: write it as  Name = costume; things to hold; scene")
    return {"label": label, "costume": parts[0], "prop": parts[1], "scene": parts[2]}


def parse_looks(text: str, what: str = "Ready-made looks") -> list[dict]:
    """Owner text, one look per line: "Name = costume; things to hold; scene". Raises ValueError with the bad line."""
    if not isinstance(text, str):
        raise ValueError(f"{what}: must be text")
    out, seen = [], set()
    for n, line in enumerate(text.replace("\r", "").split("\n"), 1):
        line = " ".join(line.split())
        if not line:
            continue
        label, eq, desc = line.partition("=")
        label, desc = label.strip(), desc.strip()
        if not label or not eq or not desc:
            raise ValueError(f"{what}, line {n}: write it as  Name = costume; things to hold; scene")
        if len(label) > LOOK_LABEL_MAX:
            raise ValueError(f"{what}, line {n}: the name is too long (max {LOOK_LABEL_MAX} letters)")
        look = _split_look(label, desc, what, n)
        for part in (label, look["costume"], look["prop"], look["scene"]):
            if len(part) > DESC_MAX:
                raise ValueError(f"{what}, line {n}: one part is too long (max {DESC_MAX} letters each)")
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
        out.append(look)
    if not MIN_OPTIONS <= len(out) <= MAX_LOOKS:
        raise ValueError(f"{what}: needs {MIN_OPTIONS} to {MAX_LOOKS} looks (one per line)")
    return out


def looks(s: dict) -> list[dict]:
    """The ready-made looks the customer picks from: the owner's list, or the built-in one if empty or broken."""
    try:
        return parse_looks(s.get("aifun_looks") or DEFAULT_LOOKS)
    except ValueError:
        return parse_looks(DEFAULT_LOOKS)


def check_idea(text) -> str:
    """A customer's own typed idea. Returns it tidied, or raises ValueError with a message safe to show on the kiosk
    (it never repeats the word that was refused, because the screen is in a public place)."""
    if not isinstance(text, str):
        raise ValueError("Please type your idea.")
    text = " ".join(text.split())
    if len(text) < IDEA_MIN:
        raise ValueError("Please type a few more words.")
    if len(text) > IDEA_MAX:
        raise ValueError(f"Please keep it short (up to {IDEA_MAX} letters).")
    if _BAD_CHARS.search(text) or not re.fullmatch(r"[A-Za-z0-9 .,!?'\-]+", text):
        raise ValueError("Please use only letters, numbers and simple punctuation.")
    if _UNSAFE.search(text) or _IDEA_UNSAFE.search(text):
        raise ValueError("Some words are not allowed here. Keep it fun and family-friendly, with no famous characters.")
    return text

DEFAULT_STYLE = ("Make it a bright, colorful photo with soft cinematic light. The people from the photo stay the "
                 "main subject, in the middle of the picture.")
# Earlier built-in styles. "Movie poster" led the AI to draw a whole made-up cast instead of the people in the photo,
# and "fun photo" nudged it to add smiles to serious faces, so an owner who saved one of these exact texts gets the
# new built-in style instead.
OLD_STYLES = ("Make it look like a fun, colorful movie poster with soft cinematic light. The people stay the "
              "main subject, in the middle of the picture.",
              "Make it a fun, colorful photo with soft cinematic light. The people from the photo stay the "
              "main subject, in the middle of the picture.")

# Always added after the owner's style, so editing the style can never remove these.
FIXED_RULES = """Rules:
- Edit the given photo. Use the real people in it: the same people, the same number of people, the same faces. Do not add, remove or replace anyone, and do not invent new people or extra characters. If the photo shows one person, the picture shows one person.
- Keep each person recognizable as themselves: their own face, hair and features stay as they are. Only the costume, the props, the pose details and the background change.
- Keep each person's own facial expression exactly as in the photo. A serious or neutral face stays serious: do not add a smile, do not open the mouth or show teeth, do not make anyone laugh. A smiling face keeps the same smile. A forced smile on a serious face looks creepy.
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


def _key(label) -> str:
    return " ".join(str(label).split()).casefold()


def _own_props(s: dict, character: str):
    """The owner's own accessory text for this character, or ""."""
    own = s.get("aifun_char_props")
    if not isinstance(own, dict):
        return ""
    want = _key(character)
    for label, text in own.items():
        if _key(label) == want and isinstance(text, str):
            return text
    return ""


def _builtin_props(character: str):
    want = _key(character)
    for label, text in DEFAULT_CHARACTER_PROPS.items():
        if _key(label) == want:
            return text
    return ""


def props_for(s: dict, character=None) -> list[dict]:
    """The accessories offered after the customer picked this character: the owner's list for it, else the built-in
    list for it, else the general list (the owner's "aifun_props" or the built-in general one). A broken list is skipped."""
    if character:
        for text in (_own_props(s, character), _builtin_props(character)):
            if text:
                try:
                    return parse_options(text, f"Accessories for {character}")
                except ValueError:
                    pass
    try:
        return parse_options(s.get("aifun_props") or DEFAULT_PROPS, "prop")
    except ValueError:
        return parse_options(DEFAULT_PROPS, "prop")


def check_char_props(v) -> dict:
    """Validate the owner's per-character accessory lists: {character name: "Label = description" lines}.
    An empty list removes that character's own list (it goes back to the built-in or general list)."""
    if not isinstance(v, dict):
        raise ValueError("Accessories per character: must be a list per character")
    if len(v) > MAX_OPTIONS:
        raise ValueError(f"Accessories per character: at most {MAX_OPTIONS} characters")
    out, seen = {}, set()
    for label, text in v.items():
        if not isinstance(label, str) or not isinstance(text, str):
            raise ValueError("Accessories per character: must be text")
        name = " ".join(label.split())
        if not name or len(name) > LABEL_MAX:
            raise ValueError("Accessories per character: a character name is missing or too long")
        if _BAD_CHARS.search(name) or any(ord(c) > 0x17F for c in name) or _UNSAFE.search(name):
            raise ValueError("Accessories per character: a character name is not allowed")
        if len(text) > CHAR_PROPS_TEXT_MAX:
            raise ValueError(f"Accessories for {name}: too long")
        clean = "\n".join(" ".join(x.split()) for x in text.replace("\r", "").split("\n") if x.strip())
        if _key(name) in seen:
            raise ValueError(f"Accessories per character: \"{name}\" is listed twice")
        seen.add(_key(name))
        if not clean:
            continue
        parse_options(clean, f"Accessories for {name}")      # raises ValueError with the bad line
        out[name] = clean
    return out


def options(s: dict, character=None) -> dict:
    """The three lists the customer picks from (the owner's text, or the built-in one if empty or broken).
    The accessory list depends on the character picked (see props_for)."""
    out = {}
    for kind, key, dflt in (("scene", "aifun_scenes", DEFAULT_SCENES), ("character", "aifun_characters", DEFAULT_CHARACTERS)):
        try:
            out[kind] = parse_options(s.get(key) or dflt, kind)
        except ValueError:
            out[kind] = parse_options(dflt, kind)
    out["prop"] = props_for(s, character)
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
            f"Prop: {prop['desc']}, held naturally in a pose that fits the person's own expression. Style: {style}\n\n{FIXED_RULES}")


def _style_words(style: str) -> str:
    style = " ".join(str(style).split())
    return DEFAULT_STYLE if not style or style in OLD_STYLES else style


_EDIT_OPENING = ("Using the provided photo of the real people in front of the booth camera, edit this exact photo. "
                 "Keep exactly the same people from the photo, with their real faces; do not add or replace anyone. ")


def build_look_prompt(look: dict, style: str = "", people: int | None = None) -> str:
    """A ready-made look: costume, things to hold and scene from one line of the owner's (or built-in) list."""
    who = "each person in this photo" if people != 1 else "the person in this photo"
    if look.get("prop") and look.get("scene"):
        body = (f"Costume: dress {who} in {look['costume']}. Prop: {look['prop']}, held naturally in a pose that fits the person's own expression. "
                f"Scene: put them in {look['scene']}. ")
    else:
        body = f"Look: make {who} part of this idea: {look['costume']}. "
    return f"{_EDIT_OPENING}{body}Style: {_style_words(style)}\n\n{FIXED_RULES}"


def build_idea_prompt(idea: str, style: str = "", people: int | None = None) -> str:
    """The customer's own typed idea (already passed check_idea). The fixed rules still come last and win."""
    who = "each person in this photo" if people != 1 else "the person in this photo"
    return (f"{_EDIT_OPENING}Idea from the customer, as costume, props and background for {who}: \"{idea}\". "
            f"Follow the idea only where it fits the rules below; leave out any part that does not, and never draw "
            f"a famous character or a real famous person. Style: {_style_words(style)}\n\n{FIXED_RULES}")


def prompt_for(pick: dict, style: str = "", people: int | None = None) -> str:
    """The prompt for whatever the customer picked: a ready-made look, their own idea, or scene + character + prop."""
    if "idea" in pick:
        return build_idea_prompt(pick["idea"]["desc"], style, people)
    if "look" in pick:
        return build_look_prompt(pick["look"], style, people)
    return build_prompt(pick["scene"], pick["character"], pick["prop"], style, people)


def pick_name(pick: dict) -> str:
    """Short words for the customer's pick (wait screen, owner's log)."""
    if "idea" in pick:
        return OWN_IDEA_LABEL
    if "look" in pick:
        return pick["look"]["label"]
    return " / ".join(pick[k]["label"] for k in ("scene", "character", "prop") if k in pick)


def pick_complete(pick: dict) -> bool:
    return "idea" in pick or "look" in pick or all(k in pick for k in ("scene", "character", "prop"))


def mock_labels(pick: dict) -> tuple:
    """The three words a test picture shows."""
    if "idea" in pick:
        return (OWN_IDEA_LABEL, pick["idea"]["desc"][:24], "")
    if "look" in pick:
        return (pick["look"]["label"], "", "")
    return (pick["character"]["label"], pick["scene"]["label"], pick["prop"]["label"])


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


# ---------------------------------------------------------------- real cost of each call
# The booth sets LEDGER to its aispend.Spend. A caller wraps a paid call in `spending(...)`; every answer that
# carries token counts is then written down with its price, also an answer that refused to make a picture (Google
# bills those tokens too). Refused calls (429, bad key, no internet) carry no tokens and cost nothing.
LEDGER = None
_CTX = threading.local()


@contextmanager
def spending(what: str, provider: str, model: str):
    prev = getattr(_CTX, "tag", None)
    _CTX.tag = {"what": what, "provider": provider, "model": model}
    _CTX.last = None
    try:
        yield
    finally:
        _CTX.tag = prev


def last_cost() -> dict | None:
    """The cost entry of the last paid answer in this thread's `spending` block (None: nothing was billed)."""
    return getattr(_CTX, "last", None)


def _note_usage(data: dict) -> None:
    tag = getattr(_CTX, "tag", None)
    if not tag:
        return
    try:
        u = aispend.usage_of(data, tag["provider"])
        if not u:
            return
        picture = bool(find_image_b64(data))
        if LEDGER is not None:
            entry = LEDGER.add(what=tag["what"], provider=tag["provider"], model=tag["model"], usage=u, picture=picture)
        else:
            entry = {**u, "usd": aispend.cost_usd(tag["model"], u), "model": tag["model"], "picture": picture}
        prev = getattr(_CTX, "last", None)
        if prev and prev.get("usd") is not None and entry.get("usd") is not None:
            entry = dict(entry, usd=round(prev["usd"] + entry["usd"], 6))      # two paid answers in one call: add up
        _CTX.last = entry
    except Exception:      # noqa: BLE001 - counting never stops a picture
        pass


def _http(req: urllib.request.Request, timeout: float, hints: dict) -> dict:
    try:
        with supplier.urlopen(req, timeout=timeout) as resp:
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
    _note_usage(data)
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


GEMINI_RATIOS = {"1:1": 1.0, "2:3": 2 / 3, "3:2": 1.5, "3:4": 0.75, "4:3": 4 / 3, "4:5": 0.8, "5:4": 1.25,
                 "9:16": 9 / 16, "16:9": 16 / 9, "21:9": 21 / 9}


def gemini_ratio(aspect: float) -> str:
    """The picture shape Gemini can make that is closest to `aspect` (width / height)."""
    try:
        a = float(aspect)
    except (TypeError, ValueError):
        return "1:1"
    if not 0.2 < a < 5:
        return "1:1"
    return min(GEMINI_RATIOS, key=lambda k: abs(math.log(GEMINI_RATIOS[k] / a)))


def openai_size(aspect: float) -> str:
    """The OpenAI picture size closest to `aspect` (width / height)."""
    try:
        a = float(aspect)
    except (TypeError, ValueError):
        return "1024x1024"
    if a <= 0.82:
        return "1024x1536"
    if a >= 1.22:
        return "1536x1024"
    return "1024x1024"


def call_gemini(jpeg: bytes, prompt: str, key: str, model: str, timeout: float, base_url: str, size: str = "",
                ratio: str = "1:1") -> bytes:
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
    img = {"aspectRatio": ratio if ratio in GEMINI_RATIOS else "1:1"}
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
          "response_format": {"type": "image", "aspect_ratio": img["aspectRatio"], **({"image_size": img["imageSize"]} if "imageSize" in img else {})}}),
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
                quality: str = "medium", size: str = "1024x1024") -> bytes:
    """OpenAI image edit (multipart upload, answer in data[0].b64_json)."""
    if not jpeg or jpeg[:2] != b"\xff\xd8":
        raise AiFunError(NO_PHOTO_MSG)
    body, ctype = _multipart({"model": model, "prompt": prompt,
                              "size": size if size in ("1024x1024", "1024x1536", "1536x1024") else "1024x1024",
                              "quality": quality, "n": "1"},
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


def call_mock(jpeg: bytes, prompt: str, labels: tuple = ("", "", ""), ratio: str = "1:1") -> bytes:
    """Offline stand-in for tests and demos: a colorful poster made from the photo, clearly marked as a test.
    It comes back in the asked shape, like the real services."""
    src = Image.open(io.BytesIO(jpeg)).convert("RGB")
    side = 768
    r = GEMINI_RATIOS.get(ratio, 1.0)
    W, H = (side, round(side / r)) if r >= 1 else (round(side * r), side)
    bg = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(bg)
    for y in range(H):                                        # sky-like gradient
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(40 + 160 * t), int(30 + 60 * t), int(120 + 80 * (1 - t))))
    for i in range(40):                                       # "stars"
        x, y = (i * 97) % W, (i * 53) % (H // 2)
        d.ellipse([x, y, x + 4, y + 4], fill=(255, 245, 200))
    pic = ImageOps.fit(src, (int(W * 0.78), int(H * 0.62)), Image.LANCZOS)
    pic = ImageOps.posterize(ImageEnhance.Color(pic).enhance(1.6), 4).filter(ImageFilter.SMOOTH_MORE)
    bg.paste(pic, ((W - pic.width) // 2, int(H * 0.2)))
    d.rectangle([(W - pic.width) // 2 - 6, int(H * 0.2) - 6, (W + pic.width) // 2 + 6,
                 int(H * 0.2) + pic.height + 6], outline=(255, 214, 64), width=6)
    side = W
    try:
        font = ImageFont.truetype(str(Path(__file__).resolve().parent / "fonts" / "DejaVuSansMono-Bold.ttf"), 30)
    except OSError:
        font = ImageFont.load_default()
    text = " / ".join(x for x in labels if x) or "AI PHOTO FUN"
    d.text((side // 2, int(H * 0.1)), "TEST PICTURE (NO AI)", fill=(255, 255, 255), font=font, anchor="mm")
    d.text((side // 2, int(H * 0.9)), text[:40], fill=(255, 214, 64), font=font, anchor="mm")
    buf = io.BytesIO()
    bg.save(buf, "PNG")
    return buf.getvalue()


@dataclass
class Result:
    image: Image.Image | None = None
    error: str = ""
    seconds: float = 0.0
    cost: dict | None = None        # tokens and US$ of this call as the service counted them (None: nothing billed)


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
             base_url: str | None = None, quality: str = "medium", labels: tuple = ("", "", ""), size: str = "",
             aspect: float = 1.0, what: str = "aifun") -> Result:
    """Never raises: a Result with the picture, or with an error text. `aspect` (width / height) asks the service
    for the nearest picture shape it can make (AI Photo Fun keeps the square). `what` says which booth part paid,
    for the cost history."""
    with supplier.part(what if what in supplier.PARTS else "aifun"), \
            spending(what, provider, effective_model(provider, model) if provider in ("gemini", "openai") else provider):
        res = _generate(photo, prompt, provider=provider, key=key, model=model, timeout=timeout, base_url=base_url,
                        quality=quality, labels=labels, size=size, aspect=aspect)
        res.cost = last_cost()
    return res


def _generate(photo, prompt, *, provider, key, model, timeout, base_url, quality, labels, size, aspect) -> Result:
    t0 = time.monotonic()
    try:
        jpeg = prep_jpeg(photo)
        if provider == "mock":
            data = call_mock(jpeg, prompt, labels, gemini_ratio(aspect))
        elif provider in ("gemini", "openai"):
            if not key:
                raise AiFunError("no API key saved")
            fn = call_gemini if provider == "gemini" else call_openai
            extra = ({"quality": quality if quality in QUALITIES else "medium", "size": openai_size(aspect)}
                     if provider == "openai" else {"size": size, "ratio": gemini_ratio(aspect)})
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


def _aifun_has_keys(d: dict) -> bool:
    return isinstance(d.get("keys"), dict) and any(isinstance(v, str) and v for v in d["keys"].values())


class KeyStore:
    """One key per service in its own file. get() is for the server only; the browser only learns has_key."""

    def __init__(self, path, backup_dir=None):
        import keyvault
        self.path = Path(path)
        self.files = keyvault.Mirrored(self.path, backup_dir, _aifun_has_keys, _atomic_write)
        self.remote = None          # the supplier server (supplier.Supplier) when this booth uses it: it holds the keys

    def _read(self) -> dict:
        d = self.files.read()
        return d if isinstance(d.get("keys"), dict) else {"keys": {}}

    def ends_with(self, provider: str) -> str:
        import keyvault
        return keyvault.ends_with(self.get(provider))

    def get(self, provider: str) -> str:
        if self.remote is not None and self.remote.active() and provider != "mock":
            return supplier.PLACEHOLDER_KEY
        k = self._read()["keys"].get(provider, "")
        return k if isinstance(k, str) else ""

    def has_key(self, provider: str) -> bool:
        if self.remote is not None and self.remote.active():
            return self.remote.ready(provider)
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
        if provider == "gemini" and key.startswith("sk-"):          # pasted with the wrong service picked
            raise ValueError("This looks like an OpenAI key (it starts with sk-). Pick OpenAI as the AI service, then save again.")
        if provider == "openai" and key.startswith("AIza"):
            raise ValueError("This looks like a Google Gemini key (it starts with AIza). Pick Google Gemini as the AI service, then save again.")
        d = self._read()
        d["keys"][provider] = key
        self.files.write(d)

    def clear(self, provider: str) -> None:
        d = self._read()
        d["keys"].pop(provider, None)
        if any(d["keys"].values()):
            self.files.write(d)
        else:
            self.files.remove()
