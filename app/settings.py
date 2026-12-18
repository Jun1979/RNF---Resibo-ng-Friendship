"""Booth settings, logo and admin PIN (all stored under the data folder).

Nothing here is committed to git: data/ is ignored. The PIN is stored only as
a salted PBKDF2 hash. Settings are validated on every change, so a typo in the
admin screen can never produce a setting the booth cannot start with.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

import camera as camera_mod  # noqa: E402
import robot as robot_mod  # noqa: E402
import storage as storage_mod  # noqa: E402

PHOTO_SIZES = {"small": 0.62, "medium": 0.8, "large": 1.0}
PRINTER_KINDS = ("sim", "device", "tcp", "winspool", "winpage", "photo")
HEADER_MODES = ("auto", "business", "random")
BAUDS = (9600, 19200, 38400, 57600, 115200)
LOGO_MAX = (360, 140)
LOGO_MAX_BYTES = 2_000_000

_DEVICE_RE = re.compile(r"^/dev/(usb/lp\d{1,2}|ttyUSB\d{1,2}|ttyACM\d{1,2}|rfcomm\d{1,2})$")
_CAMERA_RE = re.compile(r"^(fake|gphoto:auto|index:[0-9]|dev:/dev/video\d{1,2})$")
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,60}[A-Za-z0-9])?$")

AIFUN_PICKS = ("both", "looks", "parts")
OLD_AIFUN_TIMEOUT = 60       # the earlier built-in AI wait; a saved 60 is read as the new built-in value
DEFAULTS: dict = {
    "business_name": "",
    "header_mode": "auto",        # auto = business name if set, else random pool name
    "promo_text": "",
    "promo_url": "",
    "edition": "friendship",      # friendship = joke receipt only, event = photo-strip templates only, both = customer picks
    "event_name": "",             # printed on event strips (empty = no title)
    "event_tagline": "",          # small line under the title (empty = the template's own wording)
    "event_footer": "",           # thank-you line at the bottom of the strip
    "event_templates_off": [],    # template ids the owner switched off
    "event_bg": True,             # Event type: the customer may change the background (person cut-out)
    "event_bg_off": [],           # background names the owner switched off
    "event_bg_default": "none",   # background each new strip starts with ("none" = the real one, "g:White", "o:<own>")
    "event_cut": "ai",            # how the person is cut out: "ai" (offline model, any wall) or "green" (green screen cloth)
    "chroma_color": [40, 170, 70],  # green screen: the cloth colour (set by Calibrate)
    "chroma_tolerance": 50,       # green screen: 5-95, more = removes darker parts of the cloth too
    "chroma_softness": 30,        # green screen: 0-100, width of the soft edge
    "chroma_spill": 60,           # green screen: 0-100, how much green glow is taken off hair and shoulders
    "cut_quality": "clean",       # cut-out program: "clean" (second close look + edge snapping, no halo) or "quick" (old, faster)
    "blend_colour": 50,           # 0-100: the person / stickers take on the new background's light and colour cast
    "blend_wrap": 50,             # 0-100: a little of the background's light over the edges (light wrap)
    "blend_shadow": 40,           # 0-100: soft shadow behind the person on plain backgrounds, contact shadow under stickers
    "sticker_look": "blend",      # stickers on the photo: "blend" (no outline, photo's light) or "outline" (white sticker outline)
    "event_frame": "none",        # event frame laid on each photo ("none", "g:Birthday", "o:<own>")
    "event_frame_pick": True,     # the customer may change the frame
    "event_frame_off": [],        # frame names the owner switched off
    "event_cover_studio": True,   # magazine cover: person on a plain colour that suits the cover, head in front of the name
    "event_cover_off": [],        # magazine cover names the owner switched off (Magazine cover layout)
    "event_frame_text": "",       # words on the built-in frames (empty = each frame's own words)
    "print_sticker_names": False,   # print a "Featuring: ..." line with the sticker names under the photo
    "accessories_enabled": True,  # old: there are no built-in dress-up drawings any more (kept so saved settings load)
    "layout": "short",
    "photo_size": "medium",       # photo width between the margins: small / medium / large
    "receipt_margin": 40,         # blank dots at each side of the receipt (8-96)
    "receipt_face": "dejavu",     # dejavu / liberation
    "sticker_cut_line": True,     # sticker sheet templates: dotted cut line around each sticker
    "title_font": "mono",         # business name / event title: mono (receipt font) or a script font (decor.TITLE_FONTS)
    "receipt_scale": 100,         # fine size, percent (70..150)
    "receipt_font": "small",      # small / normal / large
    "stickers_enabled": True,     # floating stickers the customer can place on the live preview
    "sticker_max": 3,             # how many stickers float at the start (1-6)
    "sticker_dress": [],          # names of the owner's own stickers that belong in the "Dress up" group (hats, glasses ...)
    "sticker_off": [],            # names of stickers the owner switched off
    "snap_mode": "tap",           # tap = customer taps SNAP (time to place stickers), auto = countdown starts by itself
    "companion_builtin": True,    # old: there are no built-in drawings any more (kept so saved settings load)
    "win_fullscreen": False,      # Windows test copy: open the booth full screen (kiosk)
    "win_autostart": False,       # Windows test copy: start the booth when Windows starts
    "watchdog_enabled": True,     # self-check, restart when stuck, release a stuck "printing" screen (Admin: Security)
    "smart_roast": False,         # online photo jokes (needs an API key in the admin screen); OFF by default
    "vision_provider": "anthropic",
    "vision_model": "claude-haiku-5-5",
    "vision_timeout": 8,          # seconds the receipt waits for the online answer before printing without it
    "vision_daily_limit": 300,    # most online checks per day (0 = no limit)
    "vision_prompt": "",          # owner's own style text for the online check; empty = the built-in text (safety rules are always added)
    "vision_mark": False,         # testing aid: print "*" before each smart-roast item so the owner can see which ones are online
    "aifun_enabled": False,       # AI Photo Fun: third booth type (online image AI); OFF by default, needs an API key
    "aifun_offline": "hide",      # when the AI cannot be reached: hide = no tile, message = tile shows "not available right now"
    "aifun_provider": "gemini",   # gemini / openai / mock (mock = test picture made on the booth, no internet)
    "aifun_model": "",            # empty = the service's default model
    "aifun_quality": "medium",    # OpenAI only: low / medium / high (higher costs more)
    "aifun_gemini_size": "1K",    # Gemini 3.1 Flash Image only: "512" (0.5K, cheaper) or "1K"
    "aifun_usd_php": 64.065,
    "aifun_min_brightness": 20,   # a camera photo darker than this (0-255) is not sent to the AI: retake instead
    "aifun_min_detail": 6,        # a camera photo flatter than this (one colour, 0-60) is not sent to the AI: retake      # pesos per US dollar, only for the price shown in Admin
    "aifun_timeout": 120,         # seconds the customer waits for the picture before the booth gives up (newer OpenAI models need over a minute)
    "aifun_daily_limit": 100,     # most AI pictures per day (0 = no limit); tries count too
    "aifun_scenes": "",           # one per line "Label = description"; empty = the built-in list
    "aifun_characters": "",
    "aifun_props": "",
    "aifun_char_props": {},       # {character name: its own accessory lines}; a character not here uses the built-in list
    "aifun_pick": "both",         # how the customer picks: both = two tabs (ready-made looks first, then mix and match);
                                  # looks = only one tap on a ready-made look; parts = only scene, character, prop
    "aifun_pick_v": 2,            # 2 = saved after the "both" choice came; an older saved "looks" becomes "both"
    "aifun_looks": "",            # ready-made looks, one per line "Name = costume; things to hold; scene"; empty = built-in
    "aifun_own_idea": True,       # customers may also type their own idea (checked against a family-safe word list)
    "aifun_style": "",            # owner's style words for the picture; empty = built-in (safety rules are always added)
    "picture_mode": "offline",    # photo strip / magazine cover: offline = the booth's own backgrounds, frames, covers; online = the AI makes the picture
    "online_pay": "own_key",      # online pictures paid by: own_key = the client's own API key (Admin > AI Photo Fun), credits = credits bought from the booth seller
    "relay_url": "",              # credits only: the booth seller's credit server (https). The booth code is in its own key file
    "supplier_on": False,         # use the booth seller's server for every AI call (keys, prices and load live there)
    "supplier_url": "",           # that server (https). The booth code is in its own key file, never here
    "look_prompts": {},           # online looks: the owner's edited descriptions {look name: text}; a look not here uses the built-in text
    "look_off": [],               # online looks switched off (names)
    "look_default": "",           # the look a new strip starts with (empty = first look, random cover on the magazine layout)
    "look_daily_limit": 300,      # most online-look pictures per day (0 = no limit); after it the booth uses the offline look
    "art_prompts": {},            # Art maker (hidden screen): the owner's edited descriptions {"kind:name": text}
    "art_php_each": 0,            # Art maker: pesos per picture to show before spending (0 = the estimate for the saved model)
    "aifun_consent": True,        # ask the customer to agree before the photo that goes online is taken
    "aifun_consent_text": "",     # owner's own consent text (one paragraph per line); empty = built-in
    "photo_brightness": 20,       # -50..50 (20 and -10 tested on the real printer: dark webcams print too dark otherwise)
    "photo_contrast": -10,        # -50..50
    "photo_local": 100,           # 0..100 local contrast (0 = off)
    "photo_sharpen": 70,          # 0..100
    "photo_lift": True,           # auto-brighten dark photos
    "photo_dither": "floyd",      # floyd / atkinson / ordered / threshold
    "item_one_line": False,       # off: long joke items wrap to 2-3 lines (on = shrink to one line)
    "paper_width": 576,           # 576 = 80 mm paper, 384 = 58 mm paper
    "theme": "",
    "privacy_notice": True,       # show "what this booth collects" after Tap to start; the customer must agree to continue
    "privacy_text": "",           # owner's own notice (one paragraph per line); empty = the built-in text
    "camera_auto_fix": True,      # restart the webcam by itself when its picture goes black or stops (no Detect + Save needed)
    "camera_black_seconds": 4,    # seconds of a black, flat picture before the webcam is restarted (2-60)
    "photo_enhance": True,        # make every webcam photo sharper, cleaner and better lit before it is used (on the PC)
    "photo_enhance_strength": 70, # how strong (10-100)
    "camera_keep_on": True,
    "camera_orientation": "none", # turn the camera picture: none, rot180 (upside down), flipv, rot90, rot270       # keep the webcam open all the time (more stable on Windows; uses a little more power)
    "robot_idle": False,          # idle screen: robot face that looks at people walking by and greets them (webcam, offline)
    "robot_buddy": False,         # solo customers may bring the robot buddy into their photo
    "robot_sensitivity": 50,      # 1-100: how small a movement wakes the robot (higher = notices more)
    "robot_theme": "blue",        # robot face colour: blue, teal, pink, gold
    "robot_style": "head",        # robot look: "head" (1, robot head) or "face" (2, face only on a dark screen)
    "robot_lines": "",            # owner's greetings, one per line; empty = the built-in lines
    "robot_buddy_lines": "",      # what the buddy says during the countdown, one per line; empty = built-in
    "mirror": True,               # the live view is mirrored (like a selfie)
    "mirror_output": False,       # the photo itself (review screen, print, digital copy) is mirrored too
    "countdown": 3,
    "rotate": 0,                  # screen rotation in the browser: 0, 90, 180, 270
    "retakes": 1,
    "idle_seconds": 45,
    "require_coin": False,
    "price_pesos": 10,
    "qr_enabled": False,          # cashless: after Start the customer can pay by scanning a QR Ph code (GCash, Maya, bank apps)
    "qr_provider": "simulate",    # simulate = test mode, no account, nothing is charged; paymongo = real PayMongo QR Ph
    "qr_expiry_seconds": 180,     # how long one QR code stays payable (60 to 900 seconds)
    "copy_enabled": False,
    "copy_photo": True,           # share page offers: colored photo
    "copy_gif": True,             # ... animated GIF of the pictures (2 or more)
    "copy_receipt": True,         # ... the full receipt look in color
    "copy_receipt_gif": True,     # ... the full receipt look as an animated GIF (2 or more pictures)
    "copy_wifi_qr": True,         # show the "join Wi-Fi" QR first; off = one QR only (phone is already on the same network)
    "copy_ttl_minutes": 10,
    "copy_max_downloads": 5,
    "copy_seconds": 60,           # how long the customer has on the phone page (the kiosk then clears the photo and resets)
    "copy_filters": True,         # preset colour filters on the phone page
    "video_enabled": False,       # Video Guestbook: a session type with no receipt, the guest records a short video greeting
    "video_price": -1,            # -1 = same as the photo price, 0 = free, otherwise its own price in pesos
    "cal_month_on": False,        # Calendar types (first screen tiles): one month, printed on the POS printer + colour backup copy
    "cal_twelve_on": False,       # ... twelve months, twelve poses, twelve prints (usually priced higher)
    "cal_year_on": False,         # ... the whole year on one big page, one pose, colour copy only (no print)
    "cal_month_price": -1,        # -1 = same as the photo price, 0 = free, otherwise its own price in pesos
    "cal_twelve_price": -1,
    "cal_year_price": -1,
    "mp_on": False,               # Masterpiece Me tile: the customer's face put into a famous old painting
    "mp_price": -1,               # -1 = same as the photo price, 0 = free, otherwise its own price in pesos
    "mp_style": "blend",          # blend = the face is painted into the picture; cutout = the funny cut-out eyes and mouth
    "mp_pick": True,              # the customer can change the painting on the review screen
    "mp_off": [],                 # painting ids the owner switched off
    "video_seconds": 20,          # longest recording; the guest can tap Done to stop sooner
    "video_qr_seconds": 120,      # how long the QR screen (and the phone link) stays up after the video
    "video_prompt": "",           # short line on the record screen; empty = built-in
    "save_enabled": False,        # keep a copy of each turn's pictures / video on this PC's drive (Admin > Storage); OFF by default
    "save_folder": "",            # where (picked with Browse); empty = Pictures/RNF Booth Saves of this PC's user
    "save_limits": dict(storage_mod.DEFAULT_LIMITS),   # % of the drive for each booth type (0 = do not save that type)
    "save_keep_days": 7,          # delete saved files after this many days (0 = never; then only the % limit removes old ones)
    "hotspot_ssid": "RNF-Booth",
    "hotspot_password": "",
    "hotspot_ip": "10.42.0.1",
    "copy_port": 8080,
    "printer": {"kind": "sim", "device": "", "host": "", "port": 9100, "cut": True},
    "camera": {"source": "fake"},
    "coin": {"enabled": False, "device": "", "baud": 9600},
}


def _text(v, name: str, maxlen: int, allow_empty=True) -> str:
    if not isinstance(v, str):
        raise ValueError(f"{name}: must be text")
    v = " ".join(v.split())
    if any(ord(c) < 32 for c in v):
        raise ValueError(f"{name}: control characters not allowed")
    if len(v) > maxlen:
        raise ValueError(f"{name}: too long (max {maxlen})")
    if not v and not allow_empty:
        raise ValueError(f"{name}: required")
    return v


def _int(v, name: str, lo: int, hi: int) -> int:
    if isinstance(v, bool):
        raise ValueError(f"{name}: must be a number")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: must be a whole number") from None
    if not lo <= n <= hi:
        raise ValueError(f"{name}: must be between {lo} and {hi}")
    return n


def _bool(v, name: str) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"{name}: must be on or off")
    return v


def _ipv4(v, name: str) -> str:
    parts = str(v).split(".")
    if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255
                                  and str(int(p)) == p for p in parts):
        raise ValueError(f"{name}: not a valid IPv4 address")
    return str(v)


def validate_patch(patch: dict, themes: tuple = ()) -> dict:
    """Validate a (partial) settings change; returns the cleaned partial dict."""
    if not isinstance(patch, dict):
        raise ValueError("settings must be an object")
    out: dict = {}
    for key, v in patch.items():
        if key not in DEFAULTS:
            raise ValueError(f"unknown setting {key!r}")
        if key == "business_name":
            out[key] = _text(v, key, 32)
        elif key == "header_mode":
            if v not in HEADER_MODES:
                raise ValueError(f"header_mode: one of {HEADER_MODES}")
            out[key] = v
        elif key == "promo_text":
            out[key] = _text(v, key, 48)
        elif key == "promo_url":
            v = _text(v, key, 120)
            if v and not re.match(r"^https?://[^\s]+$", v):
                raise ValueError("promo_url: must start with http:// or https://")
            out[key] = v
        elif key == "layout":
            if v not in ("short", "full"):
                raise ValueError("layout: short or full")
            out[key] = v
        elif key == "sticker_max":
            out[key] = _int(v, key, 0, 6)   # 0 = no sticker at the start; customers add their own with + Sticker
        elif key == "snap_mode":
            if v not in ("tap", "auto"):
                raise ValueError("snap_mode: tap or auto")
            out[key] = v
        elif key == "edition":
            if v not in ("friendship", "event", "both"):
                raise ValueError("edition: friendship, event or both")
            out[key] = v
        elif key in ("event_name", "event_tagline", "event_footer"):
            if not isinstance(v, str) or len(v) > 40 or any(ord(c) < 32 for c in v):
                raise ValueError(f"{key}: up to 40 letters")
            out[key] = v.strip()
        elif key == "event_templates_off":
            if not isinstance(v, list) or len(v) > 30 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("event_templates_off: a list of template ids")
            out[key] = sorted(set(v))
        elif key == "event_bg_off":
            if not isinstance(v, list) or len(v) > 60 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("event_bg_off: a list of background names")
            out[key] = sorted(set(v))
        elif key == "event_frame_off":
            if not isinstance(v, list) or len(v) > 80 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("event_frame_off: a list of frame names")
            out[key] = sorted(set(v))
        elif key == "event_cover_off":
            if not isinstance(v, list) or len(v) > 80 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("event_cover_off: a list of cover names")
            out[key] = sorted(set(v))
        elif key in ("event_bg_default", "event_frame"):
            if not isinstance(v, str) or not (v == "none" or v == "blur" and key == "event_bg_default"
                                              or re.match(r"^[go]:[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$", v)):
                raise ValueError(f"{key}: none or a picked id")
            out[key] = v
        elif key == "event_cut":
            if v not in ("ai", "green"):
                raise ValueError("event_cut: ai or green")
            out[key] = v
        elif key == "chroma_color":
            if not isinstance(v, list) or len(v) != 3 or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 255 for x in v):
                raise ValueError("chroma_color: three numbers 0-255")
            import chroma
            if not chroma.usable(v):
                raise ValueError("chroma_color: that is not a green or blue screen colour")
            out[key] = list(v)
        elif key == "chroma_tolerance":
            out[key] = _int(v, key, 5, 95)
        elif key in ("chroma_softness", "chroma_spill", "blend_colour", "blend_wrap", "blend_shadow"):
            out[key] = _int(v, key, 0, 100)
        elif key == "cut_quality":
            if v not in ("clean", "quick"):
                raise ValueError("cut_quality: clean or quick")
            out[key] = v
        elif key == "sticker_look":
            if v not in ("blend", "outline"):
                raise ValueError("sticker_look: blend or outline")
            out[key] = v
        elif key == "event_frame_text":
            if not isinstance(v, str) or len(v) > 32 or any(ord(c) < 32 for c in v):
                raise ValueError("event_frame_text: up to 32 letters")
            out[key] = " ".join(v.split())
        elif key == "sticker_dress":
            if not isinstance(v, list) or len(v) > 80 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("sticker_dress: a list of sticker names")
            out[key] = sorted(set(v))
        elif key == "sticker_off":
            if not isinstance(v, list) or len(v) > 60 or not all(isinstance(x, str) and 0 < len(x) <= 24 for x in v):
                raise ValueError("sticker_off: a list of sticker names")
            out[key] = sorted(set(v))
        elif key == "receipt_margin":
            out[key] = _int(v, key, 8, 96)
        elif key == "receipt_face":
            if v not in ("dejavu", "liberation"):
                raise ValueError("receipt_face: dejavu or liberation")
            out[key] = v
        elif key == "sticker_cut_line":
            out[key] = _bool(v, key)
        elif key == "title_font":
            import decor
            if v not in decor.TITLE_FONTS:
                raise ValueError("title_font: " + ", ".join(decor.TITLE_FONTS))
            out[key] = v
        elif key == "receipt_scale":
            out[key] = _int(v, key, 70, 150)
        elif key == "receipt_font":
            if v not in ("small", "normal", "large"):
                raise ValueError("receipt_font: small, normal or large")
            out[key] = v
        elif key in ("stickers_enabled", "companion_builtin", "accessories_enabled", "print_sticker_names", "event_bg", "event_frame_pick", "event_cover_studio", "win_fullscreen", "win_autostart", "watchdog_enabled"):
            out[key] = _bool(v, key)
        elif key == "item_one_line":
            out[key] = _bool(v, key)
        elif key in ("smart_roast", "vision_mark", "photo_lift"):
            out[key] = _bool(v, key)
        elif key in ("photo_brightness", "photo_contrast"):
            out[key] = _int(v, key, -50, 50)
        elif key in ("photo_local", "photo_sharpen"):
            out[key] = _int(v, key, 0, 100)
        elif key == "photo_dither":
            if v not in ("floyd", "atkinson", "ordered", "threshold"):
                raise ValueError("photo_dither: floyd, atkinson, ordered or threshold")
            out[key] = v
        elif key == "vision_provider":
            if v not in ("anthropic", "openai", "deepseek", "mock"):
                raise ValueError("vision_provider: anthropic, openai or deepseek")
            out[key] = v
        elif key == "vision_model":
            out[key] = _text(v, key, 60, allow_empty=True)       # empty = the provider's default model
            if out[key] and not re.fullmatch(r"[A-Za-z0-9._:\-]+", out[key]):
                raise ValueError("vision_model: letters, digits and . _ : - only")
        elif key in ("aifun_enabled", "aifun_consent", "aifun_own_idea"):
            out[key] = _bool(v, key)
        elif key == "aifun_offline":
            if v not in ("hide", "message"):
                raise ValueError("aifun_offline: hide or message")
            out[key] = v
        elif key == "aifun_provider":
            if v not in ("gemini", "openai", "mock"):
                raise ValueError("aifun_provider: gemini, openai or mock")
            out[key] = v
        elif key == "aifun_model":
            out[key] = _text(v, key, 60)
            if out[key] and not re.fullmatch(r"[A-Za-z0-9._:\-]+", out[key]):
                raise ValueError("aifun_model: letters, digits and . _ : - only")
        elif key == "aifun_quality":
            if v not in ("low", "medium", "high"):
                raise ValueError("aifun_quality: low, medium or high")
            out[key] = v
        elif key == "aifun_gemini_size":
            if v not in ("512", "1K"):
                raise ValueError("aifun_gemini_size: 512 or 1K")
            out[key] = v
        elif key == "aifun_usd_php":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1 <= float(v) <= 1000:
                raise ValueError("aifun_usd_php: a number from 1 to 1000")
            out[key] = round(float(v), 4)
        elif key == "aifun_min_brightness":
            out[key] = _int(v, key, 0, 120)
        elif key == "aifun_min_detail":
            out[key] = _int(v, key, 0, 60)
        elif key == "aifun_timeout":
            out[key] = _int(v, key, 15, 300)
        elif key == "aifun_daily_limit":
            out[key] = _int(v, key, 0, 100000)
        elif key in ("aifun_scenes", "aifun_characters", "aifun_props"):
            import aifun
            if not isinstance(v, str) or len(v) > 8000:
                raise ValueError(f"{key}: too long")
            text = "\n".join(" ".join(x.split()) for x in v.replace("\r", "").split("\n") if x.strip())
            if text:
                aifun.parse_options(text, {"aifun_scenes": "Scenes", "aifun_characters": "Characters",
                                           "aifun_props": "Props"}[key])     # raises ValueError with the bad line
            out[key] = text
        elif key == "aifun_pick":
            if v not in AIFUN_PICKS:
                raise ValueError("aifun_pick: both, looks or parts")
            out[key] = v
        elif key == "aifun_pick_v":
            if v != 2:
                raise ValueError("aifun_pick_v: 2")
            out[key] = v
        elif key == "aifun_looks":
            import aifun
            if not isinstance(v, str) or len(v) > aifun.LOOKS_TEXT_MAX:
                raise ValueError(f"{key}: too long")
            text = "\n".join(" ".join(x.split()) for x in v.replace("\r", "").split("\n") if x.strip())
            if text:
                aifun.parse_looks(text)             # raises ValueError with the bad line
            out[key] = text
        elif key == "aifun_char_props":
            import aifun
            out[key] = aifun.check_char_props(v)          # raises ValueError with the bad line
        elif key == "picture_mode":
            if v not in ("offline", "online"):
                raise ValueError("picture_mode: offline or online")
            out[key] = v
        elif key == "online_pay":
            if v not in ("own_key", "credits"):
                raise ValueError("online_pay: own_key or credits")
            out[key] = v
        elif key == "supplier_on":
            if not isinstance(v, bool):
                raise ValueError("supplier_on: true or false")
            out[key] = v
        elif key == "supplier_url":
            import supplier
            out[key] = supplier.check_url(v)
        elif key == "relay_url":
            import ailook
            out[key] = ailook.check_url(v)
        elif key == "look_prompts":
            import ailook
            out[key] = ailook.check_prompts(v)
        elif key == "look_off":
            import ailook
            out[key] = ailook.check_off(v)
        elif key == "look_default":
            import ailook
            out[key] = ailook.check_default(v)
        elif key == "look_daily_limit":
            out[key] = _int(v, key, 0, 100000)
        elif key == "art_prompts":
            import artmaker
            out[key] = artmaker.check_prompts(v)
        elif key == "art_php_each":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= float(v) <= 500:
                raise ValueError("art_php_each: pesos from 0 to 500 (0 = the estimate)")
            out[key] = round(float(v), 2)
        elif key == "aifun_style":
            import aifun
            out[key] = aifun.check_style(v)
        elif key == "aifun_consent_text":
            if not isinstance(v, str):
                raise ValueError("aifun_consent_text: must be text")
            paras = [" ".join(p.split()) for p in v.replace("\r", "").split("\n")]
            v2 = "\n".join(p for p in paras if p)
            if any(ord(c) < 32 and c != "\n" for c in v2) or len(v2) > 1200:
                raise ValueError("aifun_consent_text: up to 1200 letters, no control characters")
            out[key] = v2
        elif key == "privacy_notice":
            out[key] = _bool(v, key)
        elif key == "privacy_text":
            if not isinstance(v, str):
                raise ValueError("privacy_text: must be text")
            paras = [" ".join(p.split()) for p in v.replace("\r", "").split("\n")]
            v2 = "\n".join(p for p in paras if p)
            if any(ord(c) < 32 and c != "\n" for c in v2):
                raise ValueError("privacy_text: control characters not allowed")
            if len(v2) > 1500:
                raise ValueError("privacy_text: too long (max 1500)")
            out[key] = v2
        elif key == "vision_prompt":
            out[key] = _text(v, key, 1500)
        elif key == "vision_timeout":
            out[key] = _int(v, key, 3, 20)
        elif key == "vision_daily_limit":
            out[key] = _int(v, key, 0, 100000)
        elif key == "photo_size":
            if v not in PHOTO_SIZES:
                raise ValueError("photo_size: small, medium or large")
            out[key] = v
        elif key == "paper_width":
            if v not in (384, 576):
                raise ValueError("paper_width: 384 (58 mm) or 576 (80 mm)")
            out[key] = v
        elif key == "theme":
            if v and v not in themes:
                raise ValueError(f"theme: one of {list(themes)} or empty")
            out[key] = v
        elif key in ("robot_idle", "robot_buddy"):
            out[key] = _bool(v, key)
        elif key == "robot_sensitivity":
            out[key] = _int(v, key, 1, 100)
        elif key == "robot_theme":
            if v not in robot_mod.THEMES:
                raise ValueError(f"robot_theme: one of {list(robot_mod.THEMES)}")
            out[key] = v
        elif key == "robot_style":
            if v not in robot_mod.STYLES:
                raise ValueError(f"robot_style: one of {list(robot_mod.STYLES)}")
            out[key] = v
        elif key in ("robot_lines", "robot_buddy_lines"):
            out[key] = robot_mod.check_lines(v, key)
        elif key == "camera_orientation":
            if not isinstance(v, str) or v not in camera_mod.ORIENTATIONS:
                raise ValueError(f"camera_orientation: one of {list(camera_mod.ORIENTATIONS)}")
            out[key] = v
        elif key == "camera_black_seconds":
            out[key] = _int(v, key, 2, 60)
        elif key == "photo_enhance_strength":
            out[key] = _int(v, key, 10, 100)
        elif key in ("mirror", "mirror_output", "camera_keep_on", "camera_auto_fix", "photo_enhance", "require_coin", "copy_enabled",
                     "copy_photo", "copy_gif", "copy_receipt", "copy_receipt_gif", "copy_wifi_qr"):
            out[key] = _bool(v, key)
        elif key == "rotate":
            if isinstance(v, bool) or v not in (0, 90, 180, 270):
                raise ValueError("rotate: 0, 90, 180 or 270")
            out[key] = int(v)
        elif key == "countdown":
            out[key] = _int(v, key, 0, 10)        # 0 = take the photo at once
        elif key == "retakes":
            out[key] = _int(v, key, 0, 3)
        elif key == "idle_seconds":
            out[key] = _int(v, key, 15, 300)
        elif key == "price_pesos":
            out[key] = _int(v, key, 1, 1000)
        elif key == "qr_enabled":
            out[key] = _bool(v, key)
        elif key == "qr_provider":
            if v not in ("simulate", "paymongo"):
                raise ValueError("qr_provider: simulate or paymongo")
            out[key] = v
        elif key == "qr_expiry_seconds":
            out[key] = _int(v, key, 60, 900)
        elif key == "copy_ttl_minutes":
            out[key] = _int(v, key, 3, 30)
        elif key == "copy_seconds":
            out[key] = _int(v, key, 20, 300)
        elif key == "copy_filters":
            out[key] = _bool(v, key)
        elif key == "video_enabled":
            out[key] = _bool(v, key)
        elif key in ("cal_month_on", "cal_twelve_on", "cal_year_on"):
            out[key] = _bool(v, key)
        elif key in ("mp_on", "mp_pick"):
            out[key] = _bool(v, key)
        elif key == "mp_style":
            if v not in ("blend", "cutout"):
                raise ValueError("mp_style: blend or cutout")
            out[key] = v
        elif key == "mp_off":
            if not isinstance(v, list) or len(v) > 200 or not all(isinstance(x, str) and re.match(r"^[a-z0-9][a-z0-9-]{0,39}$", x) for x in v):
                raise ValueError("mp_off: a list of painting ids")
            out[key] = sorted(set(v))
        elif key in ("video_price", "cal_month_price", "cal_twelve_price", "cal_year_price", "mp_price"):
            out[key] = _int(v, key, -1, 1000)     # -1 = same as the photo price, 0 = free
        elif key == "video_seconds":
            out[key] = _int(v, key, 5, 60)
        elif key == "video_qr_seconds":
            out[key] = _int(v, key, 30, 600)
        elif key == "video_prompt":
            out[key] = _text(v, key, 120)
        elif key == "save_enabled":
            out[key] = _bool(v, key)
        elif key == "save_folder":
            if not isinstance(v, str) or len(v) > 400:      # not _text(): folder names may hold double spaces
                raise ValueError("save_folder: pick the folder with Browse")
            out[key] = storage_mod.validate_folder_text(v)
        elif key == "save_limits":
            out[key] = storage_mod.validate_limits(v)
        elif key == "save_keep_days":
            out[key] = _int(v, key, 0, storage_mod.KEEP_MAX_DAYS)
        elif key == "copy_max_downloads":
            out[key] = _int(v, key, 1, 20)
        elif key == "hotspot_ssid":
            out[key] = _text(v, key, 32, allow_empty=False)
        elif key == "hotspot_password":
            v = _text(v, key, 63)
            if v and (len(v) < 8 or not all(32 <= ord(c) < 127 for c in v) or v != v.strip()):
                raise ValueError("hotspot_password: 8-63 plain characters (no accents/emoji, "
                                 "no space at the ends), or empty")
            out[key] = v
        elif key == "hotspot_ip":
            out[key] = _ipv4(v, key)
        elif key == "copy_port":
            out[key] = _int(v, key, 1024, 65535)
        elif key == "printer":
            out[key] = _printer(v)
        elif key == "camera":
            if not isinstance(v, dict) or not _CAMERA_RE.match(str(v.get("source", ""))):
                raise ValueError("camera: choose test pattern or a detected webcam")
            out[key] = {"source": v["source"]}
        elif key == "coin":
            out[key] = _coin(v)
    return out


def _printer(v) -> dict:
    if not isinstance(v, dict):
        raise ValueError("printer: must be an object")
    kind = v.get("kind", "sim")
    if kind not in PRINTER_KINDS:
        raise ValueError(f"printer.kind: one of {PRINTER_KINDS}")
    dev = _text(v.get("device", ""), "printer.device", 80)
    host = _text(v.get("host", ""), "printer.host", 62)
    if kind == "device" and not _DEVICE_RE.match(dev):
        raise ValueError("printer.device: pick a detected printer from the list")
    if kind in ("winspool", "winpage", "photo") and (not dev or not dev.isprintable() or dev != dev.strip()):
        raise ValueError("printer.device: pick a Windows printer from the list")
    if kind == "tcp" and not _HOST_RE.match(host):
        raise ValueError("printer.host: enter the printer's IP address")
    paper = v.get("paper", "4x6")
    if paper not in ("4x6", "5x7", "6x8"):
        raise ValueError("printer.paper: 4x6, 5x7 or 6x8")
    return {"kind": kind, "device": dev if kind in ("device", "winspool", "winpage", "photo") else "",
            "paper": paper, "twin": _bool(v.get("twin", True), "printer.twin"),
            "host": host if kind == "tcp" else "",
            "port": _int(v.get("port", 9100), "printer.port", 1, 65535),
            "cut": _bool(v.get("cut", True), "printer.cut")}


def _coin(v) -> dict:
    if not isinstance(v, dict):
        raise ValueError("coin: must be an object")
    enabled = _bool(v.get("enabled", False), "coin.enabled")
    dev = _text(v.get("device", ""), "coin.device", 40)
    if enabled and not _DEVICE_RE.match(dev):
        raise ValueError("coin.device: pick the coin module from the list")
    baud = _int(v.get("baud", 9600), "coin.baud", 1, 10**6)
    if baud not in BAUDS:
        raise ValueError(f"coin.baud: one of {BAUDS}")
    return {"enabled": enabled, "device": dev if enabled else "", "baud": baud}


def _merge(base: dict, patch: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in patch.items():
        out[k] = v
    return out


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


LOCK = Path(__file__).resolve().parent.parent / "edition.lock"


def locked_edition(path: Path | None = None) -> str | None:
    """friendship / event / both when this copy was installed as a single-type package (file edition.lock next to
    run_windows.bat), else None. The package builder (tools/make_package.py) writes it."""
    try:
        v = (path or LOCK).read_text(encoding="utf-8").strip().lower()
    except OSError:
        return None
    return v if v in ("friendship", "event", "both") else None


class Settings:
    """Settings file + logo, thread-safe."""

    def __init__(self, data_dir: str | os.PathLike, themes: tuple = ()):
        self.dir = Path(data_dir)
        self.path = self.dir / "settings.json"
        self.logo_path = self.dir / "logo.png"
        self.themes = tuple(themes)
        self.lock = threading.RLock()
        self.overlay = None          # optional fn(dict) applied to every get() (supplier mode)
        self.license_edition = None  # optional fn() -> friendship/event/both from a valid license key, else None
        self.data = self._load()

    def _load(self) -> dict:
        data = json.loads(json.dumps(DEFAULTS))
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                # keep every valid value, drop only the bad ones
                for k, v in (raw.items() if isinstance(raw, dict) else []):
                    try:
                        data.update(validate_patch({k: v}, self.themes))
                    except ValueError:
                        pass
                if isinstance(raw, dict) and raw.get("aifun_pick") == "looks" and raw.get("aifun_pick_v") != 2:
                    data["aifun_pick"] = "both"         # saved before the two tabs came: show the mix-and-match tab too
                if isinstance(raw, dict) and raw.get("aifun_timeout") == OLD_AIFUN_TIMEOUT:
                    data["aifun_timeout"] = DEFAULTS["aifun_timeout"]   # 60 was the old built-in wait: too short for newer models
            except (ValueError, OSError):
                try:
                    self.path.replace(self.path.with_suffix(".corrupt"))
                except OSError:
                    pass
        return data

    def edition_lock(self) -> tuple[str | None, str | None]:
        """(edition, "license" | "installer") when the booth type is fixed, else (None, None).
        A valid license key decides first (it is signed); then the installer's edition.lock."""
        if self.license_edition is not None:
            try:
                ed = self.license_edition()
            except Exception:      # noqa: BLE001 - settings must always load
                ed = None
            if ed in ("friendship", "event", "both"):
                return ed, "license"
        lock = locked_edition()
        return (lock, "installer") if lock else (None, None)

    def get(self) -> dict:
        with self.lock:
            d = json.loads(json.dumps(self.data))
        lock = self.edition_lock()[0]
        if lock:
            d["edition"] = lock          # a unit installed as "Friendship only" etc. cannot be switched from the screen
        if self.overlay is not None:
            try:
                self.overlay(d)          # supplier mode: the server decides the AI service and model
            except Exception:      # noqa: BLE001 - settings must always load
                pass
        return d

    def update(self, patch: dict) -> dict:
        with self.lock:
            clean = validate_patch(patch, self.themes)
            new = _merge(self.data, clean)
            _atomic_write(self.path, json.dumps(new, indent=2).encode())
            self.data = new
            return self.get()

    # -- logo ---------------------------------------------------------------
    def set_logo(self, raw: bytes) -> None:
        if len(raw) > LOGO_MAX_BYTES:
            raise ValueError("logo file is too big (max 2 MB)")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:
            raise ValueError("that file is not a picture") from None
        if img.width * img.height > 25_000_000:
            raise ValueError("logo picture is too large")
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            bg = Image.new("RGBA", img.size, "white")
            bg.alpha_composite(img)
            img = bg
        img = img.convert("L")
        img.thumbnail(LOGO_MAX, Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        with self.lock:
            _atomic_write(self.logo_path, buf.getvalue())

    def get_logo(self) -> Image.Image | None:
        with self.lock:
            if not self.logo_path.is_file():
                return None
            try:
                img = Image.open(self.logo_path)
                img.load()
                return img.convert("L")
            except Exception:
                return None

    def clear_logo(self) -> None:
        with self.lock:
            try:
                self.logo_path.unlink()
            except FileNotFoundError:
                pass


class Auth:
    """Admin PIN (salted PBKDF2) with attempt lockout and short-lived tokens."""

    MIN_LEN, MAX_LEN = 6, 12
    LOCK_AFTER, LOCK_SECONDS, TOKEN_IDLE = 5, 60, 30 * 60

    def __init__(self, data_dir: str | os.PathLike, iterations: int = 200_000,
                 clock=time.monotonic, filename: str = "auth.json"):
        self.path = Path(data_dir) / filename
        self.iterations = iterations
        self.clock = clock
        self.lock = threading.Lock()
        self.fails = 0
        self.locked_until = 0.0
        self.tokens: dict[str, float] = {}

    def has_pin(self) -> bool:
        return self.path.is_file()

    def _hash(self, pin: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)

    def set_pin(self, pin: str) -> None:
        if not (isinstance(pin, str) and pin.isdigit()
                and self.MIN_LEN <= len(pin) <= self.MAX_LEN):
            raise ValueError(f"PIN must be {self.MIN_LEN}-{self.MAX_LEN} digits")
        if len(set(pin)) == 1:
            raise ValueError("PIN is too easy to guess (all the same digit)")
        salt = secrets.token_bytes(16)
        rec = {"salt": salt.hex(), "iterations": self.iterations,
               "hash": self._hash(pin, salt, self.iterations).hex()}
        with self.lock:
            _atomic_write(self.path, json.dumps(rec).encode())
            self.tokens.clear()     # changing the PIN signs everyone out

    def matches(self, pin) -> bool:
        """True when `pin` is this PIN. Not counted as a try: only for checking that a second PIN differs."""
        try:
            rec = json.loads(self.path.read_text())
            return hmac.compare_digest(self._hash(str(pin), bytes.fromhex(rec["salt"]), int(rec["iterations"])).hex(),
                                       rec["hash"])
        except (OSError, ValueError, KeyError):
            return False

    def login(self, pin: str) -> str:
        """Return a session token or raise ValueError (with wait time if locked)."""
        with self.lock:
            now = self.clock()
            if now < self.locked_until:
                raise ValueError(
                    f"too many wrong PINs; wait {int(self.locked_until - now) + 1} s")
            try:
                rec = json.loads(self.path.read_text())
                good = hmac.compare_digest(
                    self._hash(str(pin), bytes.fromhex(rec["salt"]),
                               int(rec["iterations"])).hex(), rec["hash"])
            except (OSError, ValueError, KeyError):
                raise ValueError("no PIN set yet") from None
            if not good:
                self.fails += 1
                if self.fails >= self.LOCK_AFTER:
                    self.fails, self.locked_until = 0, now + self.LOCK_SECONDS
                raise ValueError("wrong PIN")
            self.fails = 0
            token = secrets.token_urlsafe(24)
            self.tokens[token] = now + self.TOKEN_IDLE
            return token

    def check(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            now = self.clock()
            for t in [t for t, exp in self.tokens.items() if exp < now]:
                del self.tokens[t]
            if token in self.tokens:
                self.tokens[token] = now + self.TOKEN_IDLE
                return True
            return False

    def logout(self, token: str | None) -> None:
        with self.lock:
            self.tokens.pop(token or "", None)
