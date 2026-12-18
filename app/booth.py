"""Booth session logic: one customer at a time, photo kept in RAM only.

States: idle -> people -> shoot -> review -> printing -> done -> idle
`shoot` means the live preview + countdown is running on the screen; the
server only takes the picture when the UI calls capture().

Privacy: the customer photo lives in `self.photo` (RAM). It is dropped when
the session ends, after idle_seconds without touch, or DONE_WIPE seconds after
printing. Never written to disk. The optional colour copy is a separate
opt-in (copy_share.CopyStore, also RAM only).
"""
from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import io
import json
import math
import os
import random
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camera as camera_mod  # noqa: E402
import companions as companions_mod  # noqa: E402
import robot as robot_mod  # noqa: E402
import coin as coin_mod  # noqa: E402
import calendar_art  # noqa: E402
import copy_share  # noqa: E402
import event as event_mod  # noqa: E402
import humor as H  # noqa: E402
import backdrops as backdrops_mod  # noqa: E402
import printer as printer_mod  # noqa: E402
import qr as qr_mod  # noqa: E402
import receipt as R  # noqa: E402
import segment as segment_mod  # noqa: E402
import blend as blend_mod  # noqa: E402
import chroma as chroma_mod  # noqa: E402
import photoframes as photoframes_mod  # noqa: E402
import vision as vision_mod  # noqa: E402
import aifun as aifun_mod  # noqa: E402
import aispend  # noqa: E402
import aiwallet  # noqa: E402
import ailook  # noqa: E402
import supplier as supplier_mod  # noqa: E402
import onlinelook  # noqa: E402
import enhance as enhance_mod  # noqa: E402
import facefind  # noqa: E402
import masterpiece as mp_mod  # noqa: E402
import qrpay as qrpay_mod  # noqa: E402
import videoshare  # noqa: E402
import storage as storage_mod  # noqa: E402

DONE_WIPE = 120
PAID_SHOW = 4                   # QR payment: "Paid!" stays this many seconds, then the turn starts by itself
EXPIRED_SHOW = 20               # QR payment: the "code expired" screen goes back to the start screen after this
MAKING_MAX = 40                 # QR payment: a QR code that is still being made after this long is given up
MAX_ZOOM = 3.0                  # review screen: how far the customer can zoom a picture in
AI_STATES = ("ai_look", "ai_idea", "ai_scene", "ai_char", "ai_prop", "ai_consent", "ai_wait", "ai_fail")
AI_FAIL_IDLE = 120          # the "AI did not work" screen waits at least this long for the customer to choose
VIDEO_STATES = ("video", "video_save")
ACTIVE_STATES = ("mode", "template", "calkind", "calpick", "people", "shoot", "review", "look_wait") + AI_STATES + VIDEO_STATES   # coin credit is given back if the turn ends here
VIDEO_SAVE_MAX = videoshare.CONVERT_TIMEOUT + 30    # a video still being saved after this long goes back to the record screen
# Calendar booth types: tile id on the first screen -> calendar kind (see calendar_art). Inside a turn the booth runs
# as an "event" (photo strip) turn with a calendar template, so taking, retaking and reviewing pictures is the same code.
CAL_MODES = {"cal_month": "month", "cal_twelve": "twelve", "cal_year": "year"}
CAL_WORDS = {"month": "calendar page", "twelve": "twelve calendar pages", "year": "calendar"}
# Masterpiece Me: first-screen tile id. Like a calendar, the turn runs as a one-photo "event" turn whose template is
# the painting's shape; the photo is the painting with the customer's face in it (see masterpiece.py).
MP_MODE = "masterpiece"
MP_MISSES = 2                   # snaps with no face found before the booth places the face by itself (middle of the photo)
AI_NEXT = {"ai_scene": ("scene", "ai_char"), "ai_char": ("character", "ai_prop"), "ai_prop": ("prop", "ai_consent")}
AI_BACK = {"ai_char": "ai_scene", "ai_prop": "ai_char", "ai_consent": "ai_prop"}


def aifun_template(img) -> dict:
    """The one universal frame of AI Photo Fun: the Souvenir (polaroid) look, shaped like the picture that came back."""
    ratio = min(1.34, max(0.75, img.height / img.width)) if img is not None else 1.0
    return {"id": "aifun", "name": "AI Photo Fun", "frames": 1, "cols": 1, "ratio": round(ratio, 3), "style": "polaroid"}


def view_box(w: int, h: int, aspect: float, view) -> tuple[int, int, int, int]:
    """Pixel box (left, top, right, bottom) of the part of a w x h picture that is kept.
    `aspect` is the shape of the kept part (width / height); view = (zoom, ox, oy): zoom 1 = the largest such part, ox / oy
    = where it sits in the room left over (0 = left / top edge, 1 = right / bottom edge, like ImageOps.fit's centering)."""
    z, ox, oy = view
    fa = w / h
    if fa >= aspect:
        h0, w0 = 1.0, aspect / fa
    else:
        w0, h0 = 1.0, fa / aspect
    w0, h0 = w0 / z, h0 / z
    x0, y0 = ox * (1 - w0), oy * (1 - h0)
    return (round(x0 * w), round(y0 * h), min(w, round((x0 + w0) * w)), min(h, round((y0 + h0) * h)))


def crop_view(img: Image.Image, aspect: float, view) -> Image.Image:
    return img.crop(view_box(img.width, img.height, aspect, view))


def _jpeg(img, quality: int = 92) -> bytes:
    """A saved copy: full size, re-encoded (no EXIF / camera data)."""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


class HumorError(Exception):
    """The humor pool could not be loaded (a line is invalid)."""


def ailook_items_any(s, magazine) -> bool:
    import ailook
    return bool(ailook.items(s, magazine))


class BoothError(ValueError):
    """Message is safe to show on the touch screen."""


class Counters:
    """Receipt number + lifetime totals, persisted atomically."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.d = {"next_number": 1, "prints": 0, "copies": 0, "vision_ok": 0, "vision_fail": 0, "aifun_ok": 0, "aifun_fail": 0, "videos": 0}
        try:
            raw = json.loads(self.path.read_text())
            for k in self.d:
                if isinstance(raw.get(k), int) and raw[k] >= 0:
                    self.d[k] = raw[k]
        except (OSError, ValueError, AttributeError):
            pass
        self.d["next_number"] = max(1, self.d["next_number"])

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)

    def take_number(self) -> int:
        with self.lock:
            n = self.d["next_number"]
            self.d["next_number"] = n % 9999 + 1
            self._save()
            return n

    def bump(self, key: str):
        with self.lock:
            self.d[key] += 1
            self._save()

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.d)


class Booth(onlinelook.OnlineLook):
    def __init__(self, data_dir, settings, humor_store, *, copy_store=None, video_store=None,
                 clock=time.monotonic, rng=None, camera_opener=camera_mod.open_camera,
                 sync_print=False, key_backup_dir=None):
        self.dir = Path(data_dir)
        self.settings = settings
        self.humor = humor_store
        self.clock = clock
        self.rng = rng or random.Random()
        self.sync_print = sync_print          # tests: run the print job inline
        self.lock = threading.RLock()
        self.counters = Counters(self.dir / "counters.json")
        self.companions = companions_mod.Store(self.dir / "companions")
        self.backgrounds = backdrops_mod.Store(self.dir / "backgrounds")
        self.segmenter = segment_mod.Segmenter()
        self.pframes = photoframes_mod.Store(self.dir / "photoframes")
        self.covers = photoframes_mod.Store(self.dir / "covers")      # magazine covers (Art maker or imported PNGs)
        self.masterpieces = mp_mod.Gallery(self.dir / "masterpieces")  # Masterpiece Me paintings (built-in + owner's)
        self.faces = facefind.default()
        self.picker = H.Picker(self.dir / "history.json")
        self.copy = copy_store or copy_share.CopyStore()
        self.videos = video_store or videoshare.VideoStore()     # Video Guestbook: the guest's video, RAM only
        # Owner's choice (Admin > Storage, OFF by default): a copy of each served turn on this PC's own drive
        self.saver = storage_mod.Saver(settings.get, program_dir=Path(__file__).resolve().parent.parent,
                                       sync=sync_print, note=lambda kind, text: self._note(kind, text))
        self.video_error = ""                                    # last Video Guestbook problem, owner only
        self.video_note = ""                                     # how the last video was saved (converted or as recorded)
        self.preview = camera_mod.Preview(settings.get()["camera"]["source"], camera_opener)
        self.preview.keep_on = bool(settings.get()["camera_keep_on"])
        self.preview.orientation = settings.get()["camera_orientation"]
        self.preview.set_black_seconds(settings.get()["camera_black_seconds"], settings.get()["camera_auto_fix"])
        self.coin = coin_mod.FakeCoin()
        self.printer = printer_mod.SimPrinter()
        self.error = ""
        self.paid = 0
        self.last_error_detail = ""
        self.hw_errors = {"coin": "", "printer": ""}
        self.vision_key = vision_mod.KeyStore(self.dir / "vision_key.json", key_backup_dir)
        self.vision_limit = vision_mod.DailyLimit(self.dir / "vision_usage.json")
        self.vision_meter = vision_mod.Meter(self.dir / "vision_meter.json")
        self.vision_base_url = None      # tests point this at a local fake server
        self.vision_log = collections.deque(maxlen=20)   # recent online checks (time, ok, seconds, lines, error); memory only
        self.net_probe = self._tcp_probe               # tests replace this; (host) -> bool
        self._net = {"ok": None, "t": 0.0, "busy": False}
        self.vision_tokens = [0, 0]                    # online-check tokens used since the booth started (in, out)
        self.aifun_key = aifun_mod.KeyStore(self.dir / "aifun_key.json", key_backup_dir)
        self.aifun_limit = vision_mod.DailyLimit(self.dir / "aifun_usage.json")
        self.aifun_base_url = None                     # tests point this at a local fake server
        self.ai_spend = aispend.Spend(self.dir / "ai_spend.json")   # real cost of every paid AI call (numbers only)
        aifun_mod.LEDGER = self.ai_spend
        # AI expense balance: prepaid load that every paid AI answer is taken from (set in the super-admin screen)
        self.ai_wallet = aiwallet.Wallet(self.dir / "ai_wallet.json")
        # Supplier-server mode: the booth seller's server holds the AI keys, prices and this booth's load
        self.supplier_token = ailook.TokenStore(self.dir / "supplier_token.json", key_backup_dir)
        self.supplier = supplier_mod.Supplier(lambda: self.settings.get(), self.supplier_token)
        supplier_mod.ACTIVE = self.supplier
        self.aifun_key.remote = self.supplier
        self.vision_key.remote = self.supplier
        settings.overlay = self._supplier_overlay
        self.ai_spend.on_add = lambda e: (None if self.supplier.active()
                                          else self.ai_wallet.charge(e, self.settings.get()["aifun_usd_php"]))
        self.aifun_openai_models = []                  # picture models the saved OpenAI key may use (asked from OpenAI; RAM)
        self.journal = None             # the watchdog's event journal (set by the kiosk app); None in tests
        self.aifun_log = collections.deque(maxlen=20)  # recent AI pictures (time, ok, seconds, picks, error); memory only, no photos
        self.aifun_error = ""                          # last AI Photo Fun problem, owner only
        self._ai_net = {"ok": None, "t": 0.0, "busy": False, "host": ""}
        self.vision_error = ""                         # last online-check problem, shown to the owner only
        self._vision = None
        self.robot = robot_mod.Watcher(clock=clock, rng=self.rng)   # idle screen robot (RAM only, never saves a picture)
        self.robot_tune_until = 0.0                    # the owner's live preview keeps the robot looking while it is open
        # QR Ph (cashless) payment. The secret key is read by the server only; every QR made is in the ledger file.
        self.qr_key = qrpay_mod.KeyStore(self.dir / "qrpay_key.json", key_backup_dir)
        self.qr_base_url = None                        # tests point this at a local fake PayMongo
        self.qr_error = ""                             # last QR payment problem, owner only
        self._qr_net = {"ok": None, "t": 0.0, "busy": False}
        self._pay_job = 0
        self.pay = None
        self.qrpay = qrpay_mod.Manager(self.dir / "qrpay_ledger.json", self._qr_paid,
                                       clock=time.time if clock is time.monotonic else clock, sync=sync_print)
        self._look_init(key_backup_dir)                # photo strip: online AI looks (paid by own key or credits)
        self._reset()
        self.apply_settings()

    # ------------------------------------------------------------------
    def _reset(self):
        self.state = "idle"
        self.people = None
        self.kind = None
        self.photo = None               # PIL RGB, RAM only
        self.mode = "friendship"        # friendship = joke receipt, event = photo strip with several frames
        self.template = None            # event mode: the chosen template (dict)
        self.frames = []                # event mode: one PIL picture per frame (None = not taken yet), RAM only
        self.frames_raw = []            # event mode: the camera picture of each frame, so the background can be changed later
        self.frames_stk = []            # event mode: the stickers placed on each frame
        self.frames_alpha = []          # event mode: person cut-out of each frame (computed when a background is used)
        self.frames_full = []           # event mode: each whole picture (background + stickers) before the customer's zoom / move
        self.frames_view = []           # event mode: (zoom, ox, oy) the customer chose for each frame
        self.photo_full = None          # friendship mode: the whole picture with stickers, before zoom / move
        self.view = (1.0, 0.5, 0.5)     # friendship mode: (zoom, ox, oy)
        self.bg = "none"                # event mode: chosen background id ("none" = the real one)
        self.pframe = "none"            # event mode: the event frame laid on each photo ("none" = no frame)
        self.pay = None                 # QR payment screen: {status, amount, ref, png, test, until, paid_at, ...}
        self.strip_cache = None
        self.cal = None                 # Calendar types: {"kind": month|twelve|year, "month": int, "year": int}
        self.cal_jpg = None             # whole-year calendar: the finished colour picture (JPEG bytes, RAM only)
        self.cal_preview = None         # whole-year calendar: smaller JPEG shown on the kiosk screen (RAM only)
        self.mp = None                  # Masterpiece Me: {"id": painting, "style", "misses", "face": eye/mouth points}
        self.frame_i = 0                # event mode: which frame is being taken now
        self.companion = None           # name of the made-up companion stuck on a solo photo
        self.buddy = False              # a solo customer chose to bring the robot buddy into the photo
        self.buddy_used = False         # the robot buddy is really in the photo (it was not swiped away)
        self.buddy_say = []             # what the buddy says during this turn's countdown (picked once per turn)
        self.sim_png = None             # simulator receipt picture, RAM only, wiped with the photo
        self.printed = None             # (1-bit receipt picture, photo slots) of what was just printed, RAM only
        self.retakes_used = 0
        self._vision = None             # online photo check in progress (RAM only)
        self.ai_pick = {}               # AI Photo Fun: {"scene": {...}, "character": {...}, "prop": {...}}
        self.ai_source = None           # AI Photo Fun: the camera photo sent to the AI (RAM only)
        self.ai_started = None          # when the AI picture was asked for (clock)
        self.ai_gave_up = None          # the AI job the booth stopped waiting for (its late picture is still shown)
        self.ai_error = ""              # message for the customer when the AI picture failed
        self.ai_tries = 0               # AI pictures asked for this turn
        self.ai_dark = 0                # photos this turn that were too dark or blank to send (each one free)
        self.ai_plain = False           # the customer chose to print their own photo after the AI failed
        self._ai_job = getattr(self, "_ai_job", 0) + 1   # an AI answer that comes after the turn ended is ignored
        self.token = None               # colour-copy token (Video Guestbook: the video's link token)
        self.video_since = None         # Video Guestbook: when the upload started being saved (clock)
        self._video_job = getattr(self, "_video_job", 0) + 1   # a video saved after the turn ended is dropped
        if getattr(self, "preview", None) is not None and self.preview.paused:
            self.preview.resume()       # the camera was lent to the video recorder: take it back
        self.copy_at = None             # when the copy link was made (the phone window starts here)
        self.last_touch = self.clock()
        self.done_at = None
        self.last_print_ok = False
        self._job = getattr(self, "_job", 0) + 1    # a print job that finishes after the session ended (or was released) is ignored
        self.printing_since = None
        self._look_reset()

    @staticmethod
    def _fail(msg: str) -> "BoothError":
        return BoothError(msg)

    def _touch(self):
        self.last_touch = self.clock()

    # -- settings -------------------------------------------------------
    def apply_settings(self):
        s = self.settings.get()
        self.preview.set_source(s["camera"]["source"])
        self.preview.keep_on = bool(s["camera_keep_on"])
        self.preview.orientation = s["camera_orientation"]
        self.preview.set_black_seconds(s["camera_black_seconds"], s["camera_auto_fix"])
        self.copy.set_limits(s["copy_ttl_minutes"], s["copy_max_downloads"])
        self.videos.set_limits(s["copy_max_downloads"])
        self.copy.filters_on = bool(s["copy_filters"])
        self.printer = printer_mod.make_printer(s["printer"])
        old = self.coin
        c = s["coin"]
        if c["enabled"]:
            same = (isinstance(old, coin_mod.CoinAcceptor) and old.device == c["device"]
                    and old.baud == c["baud"])
            if not same:
                try:
                    new = coin_mod.CoinAcceptor(c["device"], c["baud"]).start()
                    self.hw_errors["coin"] = ""
                    keep = old.refund_all()
                    old.stop()
                    new.give_back(keep)
                    self.coin = new
                except coin_mod.CoinError as e:
                    self.hw_errors["coin"] = str(e)
        else:
            if isinstance(old, coin_mod.CoinAcceptor):
                keep = old.refund_all()
                old.stop()
                self.coin = coin_mod.FakeCoin()
                self.coin.give_back(keep)

    def privacy_paragraphs(self, s=None) -> list:
        """The notice shown after Tap to start: the owner's text, or a built-in one that matches what this booth really does."""
        s = s or self.settings.get()
        if s["privacy_text"]:
            return s["privacy_text"].split("\n")
        saved = self.saver.active_modes(s)
        out = ["What we collect: one photo of you, taken when you press Snap. The live camera view is not recorded.",
               "How it is used: it is printed on your receipt. Nothing is collected before you tap Start.",
               self.saved_paragraph(s) if saved else
               "Saved? No. This booth does not keep your photo. It is wiped when your turn ends."]
        if s["copy_enabled"]:
            out.append(f"Digital copy: only if you choose it, your photo is kept for {s['copy_seconds']} seconds so you can pick a filter and download it with the QR code, then it is deleted.")
        if self.ai_online(s):
            label = vision_mod.PROVIDER_LABEL.get(s["vision_provider"], "an AI service")
            out.append(f"Receipt jokes: your photo is sent over the internet to {label} so it can write jokes about it. "
                       f"The service handles it under its own terms.")
        else:
            look_line = self.look_privacy(s)
            out.append("Friendship Receipt: your photo stays on this booth and is not sent over the internet." if look_line
                       else "Your photo stays on this booth. It is not sent over the internet.")
            if self._vision_ready(s):
                out.append("The online jokes are off right now because there is no internet, so your receipt uses the booth's own jokes.")
        look_line = self.look_privacy(s)
        if look_line:
            out.append(look_line)
        if self.aifun_visible(s) and self.aifun_online(s):
            label = aifun_mod.PROVIDER_LABEL.get(s["aifun_provider"], "an AI service")
            out.append(f"AI Photo Fun: only if you choose it, your photo is sent over the internet to {label} to make the AI picture. "
                       "The service handles it under its own terms.")
        if s["video_enabled"]:
            out.append(f"Video Guestbook: only if you choose it. The camera and microphone record only after you tap Start recording, "
                       f"for up to {s['video_seconds']} seconds, and no receipt is printed. Your video stays in this booth's memory "
                       f"for {s['video_qr_seconds']} seconds so you can save it with the QR code, then it is deleted"
                       + (" from the screen; the booth's saved copy is explained above. " if "video" in saved else ". ")
                       + "It is not sent over the internet.")
        if s["robot_idle"]:
            out.append("The robot on the start screen uses the camera only to notice movement in front of the booth. "
                       "Nothing is recorded, saved or sent.")
        out.append("Children should ask a parent or guardian before using the booth.")
        return out

    # Words that start a line meant for one booth type only. The built-in notice uses them, and an owner's own
    # notice can use them too: a line that starts with another type's words is left out for this customer.
    PRIVACY_LEADS = {"friendship": ("friendship receipt", "receipt jokes"), "event": ("photo strip", "masterpiece me"),
                     "aifun": ("ai photo fun",), "video": ("video guestbook",)}

    def privacy_for(self, mode, s=None) -> list:
        """The notice for the booth type the customer picked: only what that type collects and where it goes,
        so it stays short. The owner's own text is filtered by the words each line starts with."""
        s = s or self.settings.get()
        cal = CAL_MODES.get(mode) or ("any" if mode == "calendar" else None)
        mp = mode == MP_MODE
        if cal or mp:
            mode = "event"                 # a calendar / painting turn is a photo strip turn: same wiping, same filters on the owner's text
        if mode not in self.PRIVACY_LEADS:
            return self.privacy_paragraphs(s)
        if s["privacy_text"]:
            others = {w for m, ws in self.PRIVACY_LEADS.items() if m != mode for w in ws}
            mine = set(self.PRIVACY_LEADS[mode])
            out = []
            for line in s["privacy_text"].split("\n"):
                lead = line.split(":", 1)[0].strip().casefold() if ":" in line else ""
                if lead in others and lead not in mine:
                    continue
                out.append(line)
            return out or self.privacy_paragraphs(s)
        names = {"friendship": "Friendship Receipt photo and receipt", "event": "photo strip",
                 "aifun": "AI picture", "video": "video"}
        if cal:
            names = {**names, "event": "calendar photos"}
        if mp:
            names = {**names, "event": "Masterpiece Me picture"}
        saved = (f"Saved? Yes. This booth keeps a copy of your {names[mode]} on its own computer {self.keep_words(s)}. "
                 "It is not uploaded to the internet.") if mode in self.saver.active_modes(s) else ""
        copy = (f"Digital copy: only if you choose it, your photo is kept for {s['copy_seconds']} seconds so you can "
                "pick a filter and download it with the QR code, then it is deleted.") if s["copy_enabled"] else ""
        out = []
        if mode == "video":
            out.append(f"Video Guestbook: the camera and microphone record only after you tap Start recording, "
                       f"for up to {s['video_seconds']} seconds, and no receipt is printed. Your video stays in this "
                       f"booth's memory for {s['video_qr_seconds']} seconds so you can save it with the QR code, then it "
                       "is deleted from the screen. It is not sent over the internet.")
            out.append(saved or "Saved? No. This booth does not keep your video after your turn.")
        elif mode == "event":
            out.append(("What we collect: the photo(s) for your calendar, taken when the booth counts down. " if cal else
                        "What we collect: one photo of you, taken when the booth counts down. " if mp else
                        "What we collect: the photos for your strip, taken when the booth counts down. ")
                       + "The live camera view is not recorded. Nothing is collected before you tap Start.")
            out.append({"month": "How it is used: your photo is printed on your calendar page, and the same page in color "
                                 "is made for your phone if you scan the QR code.",
                        "twelve": "How it is used: your twelve photos are printed one for each month, and the calendar in "
                                  "color is made for your phone if you scan the QR code.",
                        "year": "How it is used: your photo is made into one big colored calendar for your phone. "
                                "Nothing is printed.",
                        "any": "How it is used: your photo is made into a calendar. The 1 month type is "
                               "printed, and a color copy is made for your phone if you scan the QR code. The whole year "
                               "calendar is only on your phone, nothing is printed."}.get(cal, "How it is used: your photos are printed on your photo strip.")
                       if not mp else "How it is used: the booth finds your face in the photo and puts it into a famous "
                                      "old painting, which is printed.")
            out.append(saved or "Saved? No. This booth does not keep your photos. They are wiped when your turn ends.")
            if copy:
                out.append(copy)
            out.append("Calendar: your photos stay on this booth and are not sent over the internet." if cal else
                       "Masterpiece Me: your photo stays on this booth and is not sent over the internet." if mp else
                       self.look_privacy(s) or "Photo strip: your photos stay on this booth and are not sent over the internet.")
        elif mode == "aifun":
            label = aifun_mod.PROVIDER_LABEL.get(s["aifun_provider"], "an AI service")
            out.append("What we collect: one photo of you, taken when you press Snap. The live camera view is not recorded.")
            out.append(f"AI Photo Fun: your photo is sent over the internet to {label} to make your AI picture, which is "
                       "printed or shown as a QR code. The service handles it under its own terms.")
            out.append(saved or "Saved? No. This booth does not keep your photo or the AI picture. Both are wiped when your turn ends.")
            if copy:
                out.append(copy)
        else:
            out.append("What we collect: one photo of you, taken when you press Snap. The live camera view is not recorded.")
            out.append("How it is used: it is printed on your receipt. Nothing is collected before you tap Start.")
            out.append(saved or "Saved? No. This booth does not keep your photo. It is wiped when your turn ends.")
            if copy:
                out.append(copy)
            if self.ai_online(s):
                label = vision_mod.PROVIDER_LABEL.get(s["vision_provider"], "an AI service")
                out.append(f"Receipt jokes: your photo is sent over the internet to {label} so it can write jokes about it. "
                           f"The service handles it under its own terms.")
            else:
                out.append("Friendship Receipt: your photo stays on this booth and is not sent over the internet."
                           + (" The online jokes are off right now, so your receipt uses the booth's own jokes."
                              if self._vision_ready(s) else ""))
        if s["robot_idle"]:
            out.append("The robot on the start screen uses the camera only to notice movement. Nothing is recorded, saved or sent.")
        out.append("Children should ask a parent or guardian before using the booth.")
        return out

    def saved_paragraph(self, s=None) -> str:
        """The "Saved?" line of the notice when the owner keeps copies on the booth's own drive."""
        s = s or self.settings.get()
        names = {"friendship": "Friendship Receipt photo and receipt", "event": "photo strip",
                 "aifun": "AI picture", "video": "video"}
        kept = [names[m] for m in self.saver.active_modes(s)]
        what = kept[0] if len(kept) == 1 else ", ".join(kept[:-1]) + " and " + kept[-1]
        return (f"Saved? Yes. This booth keeps a copy of your {what} on its own computer {self.keep_words(s)}. "
                "It is not uploaded to the internet.")

    @staticmethod
    def keep_words(s) -> str:
        d = s["save_keep_days"]
        if d == 0:
            return "until the space set aside for it is full (then the oldest copies are deleted)"
        return f"for up to {d} day{'s' if d != 1 else ''}, then it is deleted"

    def save_line(self, mode, s=None) -> str:
        """Short line for the photo screens: "" when this booth type is not saved."""
        s = s or self.settings.get()
        if mode not in self.saver.active_modes(s):
            return ""
        d = s["save_keep_days"]
        return "A copy is kept on this booth" + (f" for up to {d} day{'s' if d != 1 else ''}." if d else ".")

    def ai_consent_paragraphs(self, s=None) -> list:
        """Shown right before the AI Photo Fun photo is taken: the owner's text, or the built-in one."""
        s = s or self.settings.get()
        if s["aifun_consent_text"]:
            return s["aifun_consent_text"].split("\n")
        label = aifun_mod.PROVIDER_LABEL.get(s["aifun_provider"], "an AI service")
        out = [f"Your photo will be sent over the internet to {label} to turn it into your AI picture.",
               (f"This booth keeps a copy of the AI picture on its own computer {self.keep_words(s)}. "
                "Your camera photo is wiped when your turn ends." if "aifun" in self.saver.active_modes(s) else
                "This booth does not save your photo or the AI picture. Both are wiped when your turn ends."),
               "The AI service may keep the photo for a while under its own rules.",
               "Children need a parent or guardian to agree before they continue."]
        if s["aifun_provider"] == "mock":
            out[0] = "Test mode: your photo stays on this booth (no internet). A test picture is made here."
            del out[2]
        return out

    # -- booth types the customer can pick --------------------------------
    def modes(self, s=None) -> list:
        """Booth types offered on the first screen, in order."""
        s = s or self.settings.get()
        out = {"friendship": ["friendship"], "event": ["event"], "both": ["friendship", "event"]}.get(s["edition"], ["friendship"])
        if self.aifun_visible(s):
            out = out + ["aifun"]
        if s["video_enabled"]:
            out = out + ["video"]
        if self.cal_kinds(s):
            out = out + ["calendar"]            # ONE Calendar tile; the three types are offered after it is picked
        if self.mp_visible(s):
            out = out + [MP_MODE]
        return out

    def mp_visible(self, s=None) -> bool:
        """Masterpiece Me is on and at least one painting is ready (face points set, not switched off)."""
        s = s or self.settings.get()
        return bool(s["mp_on"]) and bool(self.masterpieces.ready(s["mp_off"]))

    @staticmethod
    def cal_kinds(s) -> list:
        """Calendar types the owner turned on, in order. The whole-year one is only delivered as a digital copy, so it needs that switch."""
        return [mid for mid, kind in CAL_MODES.items()
                if kind != "twelve"                      # the 12-poses type was retired: only 1 month and Whole year are offered
                and s[f"cal_{kind}_on"] and (kind != "year" or s["copy_enabled"])]

    @staticmethod
    def price_for(mode, s) -> int:
        """Price of one turn of this booth type. Video Guestbook may have its own price (or be free)."""
        if mode == "video" and s["video_price"] >= 0:
            return int(s["video_price"])
        if mode in CAL_MODES and s[f"cal_{CAL_MODES[mode]}_price"] >= 0:
            return int(s[f"cal_{CAL_MODES[mode]}_price"])
        if mode == MP_MODE and s["mp_price"] >= 0:
            return int(s["mp_price"])
        if mode == "calendar":                  # the tile starts at the cheapest type that is on; the pick adjusts the price
            kinds = Booth.cal_kinds(s)
            return min((Booth.price_for(m, s) for m in kinds), default=int(s["price_pesos"]))
        return int(s["price_pesos"])

    def _mode_ok(self, mode, s):
        if isinstance(mode, str) and mode in CAL_MODES and mode in self.cal_kinds(s):
            return mode                         # a single calendar type by name (the kiosk goes through the Calendar tile)
        return mode if isinstance(mode, str) and mode in self.modes(s) else None

    def _supplier_overlay(self, d: dict) -> None:
        """In supplier mode the server decides which AI service and model make pictures and check photos."""
        sup = self.supplier
        if not (d.get("supplier_on") and d.get("supplier_url") and sup.tokens.has()):
            return
        d["online_pay"] = "own_key"                  # the credits relay is not used when the supplier server is
        c = sup.choices()
        ip, im = c.get("image_provider"), c.get("image_model")
        if ip in ("gemini", "openai"):
            d["aifun_provider"] = ip
            if isinstance(im, str):
                d["aifun_model"] = im
        vp, vm = c.get("vision_provider"), c.get("vision_model")
        if vp in ("anthropic", "openai", "deepseek"):
            d["vision_provider"] = vp
            if isinstance(vm, str):
                d["vision_model"] = vm

    def ai_load_ok(self, pictures: bool = True) -> bool:
        """False when the AI expense balance is used up and the booth must stop asking the AI."""
        if self.supplier.active():
            return not self.supplier.blocked(pictures)
        return not self.ai_wallet.blocked()

    def wallet_public(self) -> dict:
        return self.supplier.public() if self.supplier.active() else self.ai_wallet.public()

    def aifun_ready(self, s=None) -> bool:
        s = s or self.settings.get()
        if not s["aifun_enabled"]:
            return False
        if s["aifun_provider"] != "mock" and not self.ai_load_ok():
            return False                               # the AI load is used up: the tile hides / greys out
        if s["aifun_daily_limit"] and self.aifun_limit.today() >= s["aifun_daily_limit"]:
            return False                               # all of today's AI pictures are used: the tile hides / greys out
        return s["aifun_provider"] == "mock" or self.aifun_key.has_key(s["aifun_provider"])

    def aifun_online(self, s=None) -> bool:
        """AI Photo Fun is on, has a key AND the AI service can be reached (checked in the background every 20 s)."""
        s = s or self.settings.get()
        if not self.aifun_ready(s):
            return False
        if s["aifun_provider"] == "mock" or self.aifun_base_url:
            return True
        if self.supplier.active():
            return not self.supplier.error           # only the supplier server needs to be reachable
        host = aifun_mod.HOSTS.get(s["aifun_provider"], "")
        n = self._ai_net
        if n["host"] != host:
            n.update(ok=None, t=0.0, host=host)
        if not n["busy"] and time.monotonic() - n["t"] > 20:
            n["busy"] = True

            def run():
                try:
                    n["ok"] = bool(self.net_probe(host))
                except Exception:      # noqa: BLE001
                    n["ok"] = False
                n["t"], n["busy"] = time.monotonic(), False
            threading.Thread(target=run, daemon=True).start()
        return bool(n["ok"])

    def aifun_visible(self, s=None) -> bool:
        """The AI Photo Fun tile shows: turned on, and either reachable now or the owner wants a "not available" tile."""
        s = s or self.settings.get()
        if not s["aifun_enabled"]:
            return False
        return s["aifun_offline"] == "message" or self.aifun_online(s)

    def look(self) -> R.Look:
        return R.Look.from_settings(self.settings.get())

    def brand(self) -> R.Brand:
        s = self.settings.get()
        return R.Brand(self.settings.get_logo(), s["promo_text"], s["promo_url"])

    # -- public state ---------------------------------------------------
    def public_state(self) -> dict:
        s = self.settings.get()
        with self.lock:
            cs = self.coin.state()
            coin_err = cs["error"] or self.hw_errors["coin"]
            out = {
                "state": self.state,
                "people": self.people,
                "kind": self.kind,
                "has_photo": self.photo is not None,
                "sim_receipt": self.sim_png is not None,
                "retakes_left": 0 if (self.mode == "event" and self.online) else max(0, s["retakes"] - self.retakes_used),
                "countdown": s["countdown"],
                "snap_mode": s["snap_mode"],
                "stickers_on": s["stickers_enabled"],
                "sticker_max": s["sticker_max"],
                "privacy_on": bool(s["privacy_notice"]),
                "privacy": self.privacy_paragraphs(s) if s["privacy_notice"] else [],
                "privacy_by_mode": {m: self.privacy_for(m, s) for m in self.modes(s)} if s["privacy_notice"] else {},
                "camera_error": self.preview.error,
                "camera_fixing": self.preview.fixing,
                "rotate": s["rotate"],
                "mirror": s["mirror"],
                "business": s["business_name"],
                "require_coin": s["require_coin"],
                "price": s["price_pesos"],
                "credit": cs["credit"],
                "coin_error": coin_err if s["require_coin"] else "",
                "copy_enabled": s["copy_enabled"],
                "copy_ready": self.token is not None and (self.videos.exists(self.token) if self.mode == "video"
                                                          else self.copy.exists(self.token)),
                "ttl_minutes": s["copy_ttl_minutes"],
                "copy_left": (max(0, int(self._copy_window(s) - (self.clock() - self.copy_at)))
                              if self.token and self.copy_at is not None else None),
                "copy_seconds": s["copy_seconds"],
                "copy_filters": bool(s["copy_filters"]),
                "ssid": s["hotspot_ssid"],
                "copy_wifi": bool(s["copy_wifi_qr"]),
                "copy_opts": [k for k, on in (("photo", s["copy_photo"]), ("gif", s["copy_gif"]),
                                              ("receipt", s["copy_receipt"]), ("receipt_gif", s["copy_receipt_gif"])) if on],
                "error": self.error,
                "idle_seconds": s["idle_seconds"],
                "last_print_ok": self.last_print_ok,
                "smart_roast": self.ai_online(s),
                "save_line": self.save_line(self.mode, s),
                "edition": s["edition"],
                "mode": self.mode,
                "event_name": s["event_name"],
                "templates": ([{"id": t["id"], "name": t["name"], "frames": t["frames"]}
                               for t in event_mod.available(self.templates_off(s))]
                              if self.state == "template" else []),
                "template": (self.template or {}).get("id"),
                "frames_total": len(self.frames),
                "frames_done": sum(1 for f in self.frames if f is not None),
                "frame_i": self.frame_i,
                "frame_ready": [f is not None for f in self.frames],
                "view": list(self.view),
                "max_zoom": MAX_ZOOM,
                "accessories": bool(s["accessories_enabled"]),
                "modes": self.modes(s),
                "aifun_online": self.aifun_online(s),
                "robot_idle": bool(s["robot_idle"]),
                "robot_theme": s["robot_theme"],
                "robot_style": s["robot_style"],
                "robot_buddy": self.buddy_offered(s),
                "buddy": self.buddy,
                "buddy_lines": list(self.buddy_say) if self.buddy and self.state == "shoot" else [],
            }
            if self.mode == "aifun":
                opts = aifun_mod.options(s, self._ai_character())
                out["stickers_on"] = False
                out["smart_roast"] = False
                out["ai"] = {
                    "options": {**{k: [o["label"] for o in v] for k, v in opts.items()},
                                "look": [lk["label"] for lk in aifun_mod.looks(s)]},
                    "pick": {k: v["label"] for k, v in self.ai_pick.items()},
                    "pick_name": aifun_mod.pick_name(self.ai_pick) if self.ai_pick else "",
                    "how": s["aifun_pick"],
                    "own_idea": bool(s["aifun_own_idea"]),
                    "idea_max": aifun_mod.IDEA_MAX,
                    "consent": self.ai_consent_paragraphs(s) if self.state == "ai_consent" else [],
                    "error": self.ai_error,
                    "waited": int(self.clock() - self.ai_started) if self.ai_started is not None and self.state == "ai_wait" else 0,
                    "timeout": s["aifun_timeout"],
                    "tries_left": max(0, 1 + s["retakes"] - self.ai_tries),
                    "plain": self.ai_plain,
                    "dark": self.ai_dark,
                    "copy": bool(s["copy_enabled"]),
                }
            if self.mode == "event":
                out["sticker_max"] = 0                 # event: nothing floats by itself, the customer adds what they want
                out["frame_aspect"] = round(event_mod.frame_aspect(self.template, self.frame_i), 4) if self.template else 0
                out["frame_aspects"] = ([round(event_mod.frame_aspect(self.template, i), 4) for i in range(len(self.frames))]
                                        if self.template else [])
                out["frame_views"] = [list(v) for v in self.frames_view]
                out["bg_on"] = self.bg_enabled(s)
                out["bg"] = self.bg
                out["pf_on"] = self.pf_enabled(s)
                out["magazine"] = self.is_magazine()
                out["pf"] = self.pframe
                out["smart_roast"] = False
                out["online_look"] = self.look_public(s)
                if self.look_active():                 # the AI redraws the whole picture: nothing is laid on the photos
                    out["bg_on"] = out["pf_on"] = out["stickers_on"] = False
                out["copy_gif"] = True                 # the digital copy of a strip is a colour GIF of its photos
            if self.mp:
                out["bg_on"] = out["pf_on"] = out["stickers_on"] = False
                out["frame_aspect"] = 0                 # the whole camera picture is used (the face is found in it)
                out["copy_gif"] = False                # one picture: the phone copy is the painting itself
                try:
                    painting = self.masterpieces.get(self.mp["id"])
                    title, line = painting.plaque()
                except KeyError:
                    title, line = "", ""
                out["mp"] = {"id": self.mp["id"], "title": title, "line": line, "misses": self.mp["misses"],
                             "pick": bool(s["mp_pick"]),
                             "paintings": self.mp_paintings(s) if self.state == "review" and s["mp_pick"] else []}
            if self.cal:
                now = dt.date.today()
                out["cal"] = {"kind": self.cal["kind"], "month": self.cal["month"], "year": self.cal["year"],
                              "month_name": calendar_art.MONTHS[self.cal["month"] - 1],
                              "years": [now.year - 1, now.year + 3], "ready": self.cal_preview is not None,
                              "print": self.cal["kind"] != "year", "design": self.cal.get("design"),
                              "designs": calendar_art.design_list() if self.state == "review" else []}
            if self.mode == "video":
                out["stickers_on"] = False
                out["smart_roast"] = False
                out["video"] = {"seconds": s["video_seconds"], "prompt": s["video_prompt"],
                                "qr_seconds": s["video_qr_seconds"], "max_bytes": videoshare.max_bytes(s["video_seconds"]),
                                "saving": self.state == "video_save",
                                "camera": self.preview.name or ""}     # the booth camera's name, so the screen picks the same one
            if self.state == "calkind":
                out["cal_kinds"] = [{"id": m, "kind": CAL_MODES[m], "price": (self.price_for(m, s) if s["require_coin"] else 0)}
                                    for m in self.cal_kinds(s)]
            out["can_start"] = (not s["require_coin"]) or cs["credit"] >= s["price_pesos"]
            qr_on = self.qr_ready(s) and self.qr_online(s)
            out["qr_on"] = qr_on
            out["can_pay_qr"] = bool(qr_on and not out["can_start"] and self.state == "idle")
            # each booth type can have its own price (Video Guestbook): what each tile costs and whether it can start
            out["prices"] = {m: (self.price_for(m, s) if s["require_coin"] else 0) for m in out["modes"]}
            out["mode_can"] = {m: (not s["require_coin"]) or cs["credit"] >= out["prices"][m] for m in out["modes"]}
            out["mode_qr"] = {m: bool(qr_on and not out["mode_can"][m] and self.state == "idle") for m in out["modes"]}
            if self.state == "pay" and self.pay:
                p = self.pay
                out["pay"] = {"status": p["status"], "amount": p["amount"], "price": p.get("price", s["price_pesos"]),
                              "credit": cs["credit"], "test": p["test"], "has_qr": p["png"] is not None,
                              "left": (max(0, int(p["until"] - self.clock())) if p["until"] is not None else None),
                              "offline": bool(p["status"] == "waiting" and self.qrpay.last_error),
                              "ref_end": (p["ref"] or "")[-6:]}
            return out

    # -- customer actions -----------------------------------------------
    def start(self, mode=None):
        """Tap to start (or a tile on the first screen; `mode` = the booth type picked there, which sets the price)."""
        s = self.settings.get()
        with self.lock:
            if self.state != "idle":
                raise BoothError("Booth is busy")
            price = self.price_for(self._mode_ok(mode, s), s)
            if s["require_coin"] and price > 0:
                if (self.hw_errors["coin"] or self.coin.state()["error"]) and not self.qr_ready(s):
                    raise BoothError("Coin slot is not working. Please tell the owner.")
                if not self.coin.take(price):
                    raise BoothError(f"Insert P{price} first" + (" or pay by QR" if self.qr_ready(s) else ""))
                self.paid = price
            else:
                self.paid = 0
            self._reset()
            modes = self.modes(s)
            if len(modes) > 1:
                self.mode, self.state = "friendship", "mode"
            elif modes[0] == MP_MODE:
                self._begin_masterpiece(s)
            else:
                self.mode = modes[0]
                self.state = {"event": "template", "aifun": self._ai_first(s)}.get(self.mode, "people")
            self.error = ""
            self._touch()

    def set_mode(self, mode):
        """More than one booth type: the customer chose Friendship Receipt, Photo Strip or AI Photo Fun."""
        s = self.settings.get()
        with self.lock:
            if self.state != "mode":
                raise BoothError("Not now")
            if self._mode_ok(mode, s) is None:
                raise BoothError("Pick one")
            if mode == "aifun" and not self.aifun_online(s):
                raise BoothError("AI Photo Fun is not available right now. Please pick another one.")
            if s["require_coin"]:
                # booth types can cost different amounts: take the difference from the credit, or give it back
                price, paid = self.price_for(mode, s), int(getattr(self, "paid", 0) or 0)
                if price > paid:
                    if not self.coin.take(price - paid):
                        raise BoothError(f"This one is P{price}. Insert P{price - paid} more, or pick another one.")
                elif price < paid:
                    self.coin.give_back(paid - price)
                self.paid = price
            if mode == "calendar":
                self.mode, self.state = "friendship", "calkind"
                self.error = ""
                self._touch()
                return
            if mode in CAL_MODES:
                self._begin_calendar(CAL_MODES[mode])
                self._touch()
                return
            if mode == MP_MODE:
                self._begin_masterpiece(s)
                self._touch()
                return
            self.mode = mode
            self.state = {"event": "template", "aifun": self._ai_first(s), "video": "video"}.get(mode, "people")
            if mode == "video":
                self.preview.pause()        # the touch screen records the video; one program at a time can hold the webcam
                self.error = ""
            self._touch()

    # -- Calendar types --------------------------------------------------------
    def set_calendar_kind(self, kind):
        """The customer tapped the Calendar tile and now picks one of the three types (1 month, 12 months, whole year)."""
        s = self.settings.get()
        with self.lock:
            if self.state != "calkind":
                raise BoothError("Not now")
            if kind not in self.cal_kinds(s):
                raise BoothError("Pick one")
            if s["require_coin"]:                 # the types can cost different amounts: take the difference, or give it back
                price, paid = self.price_for(kind, s), int(getattr(self, "paid", 0) or 0)
                if price > paid:
                    if not self.coin.take(price - paid):
                        raise BoothError(f"This one is P{price}. Insert P{price - paid} more, or pick another one.")
                elif price < paid:
                    self.coin.give_back(paid - price)
                self.paid = price
            self._begin_calendar(CAL_MODES[kind])
            self._touch()

    def _begin_calendar(self, kind):
        """Caller holds the lock. The customer picked a Calendar tile: ask which month / year, then take the photo(s)."""
        today = dt.date.today()
        self.mode = "event"
        self.cal = {"kind": kind, "month": today.month, "year": today.year,
                    "design": self.rng.choice(calendar_art.DESIGN_IDS)}      # a random look; the customer can change it after the snap
        self.state = "calpick"
        self.error = ""

    def set_calendar(self, month=None, year=None):
        """The customer chose the month (one-month type) and the year. Sets up the photo frames and starts shooting."""
        s = self.settings.get()
        today = dt.date.today()
        with self.lock:
            if self.state != "calpick" or not self.cal:
                raise BoothError("Not now")
            kind = self.cal["kind"]
            month = self.cal["month"] if month is None else month
            year = self.cal["year"] if year is None else year
            if kind != "month":
                month = 1                                  # twelve / year pages always run January to December
            try:
                calendar_art.check_period(year, month)
            except ValueError:
                raise BoothError("Pick a month and a year") from None
            if not today.year - 1 <= year <= today.year + 3:
                raise BoothError("Pick a year from %d to %d" % (today.year - 1, today.year + 3))
            tpl = event_mod.calendar_template(kind, year, month)
            n = tpl["frames"]
            self.cal = {"kind": kind, "month": month, "year": year, "design": self.cal.get("design") or calendar_art.DEFAULT_DESIGN}
            self.template = tpl
            self.frames = [None] * n
            self.frames_raw = [None] * n
            self.frames_stk = [None] * n
            self.frames_alpha = [None] * n
            self.frames_full = [None] * n
            self.frames_view = [(1.0, 0.5, event_mod.FIT_CENTER_Y)] * n
            self.bg = self._start_bg(s)
            self.pframe = self._start_frame(s, tpl)
            self._look_reset()                             # a calendar is never redrawn by the online AI looks
            self.frames_ai = [None] * n
            self.frame_i = 0
            self.state = "shoot"
            self._touch()

    def set_calendar_design(self, design):
        """Review screen: the customer picked another look for the colour calendar (phone copy / whole-year page)."""
        with self.lock:
            if not self.cal or self.state != "review":
                raise BoothError("Not now")
            if design not in calendar_art.DESIGNS:
                raise BoothError("That design is not available")
            self.cal["design"] = design
            self._touch()

    def cal_review_jpeg(self):
        """A colour preview of the calendar page as it will look, drawn from the first photo (review screen only)."""
        with self.lock:
            if not self.cal or self.state != "review" or not self.frames or self.frames[0] is None:
                return None
            photo, cal = self.frames[0].copy(), dict(self.cal)
        name = ""
        if cal["kind"] == "year":
            page = calendar_art.render_year_page(photo, cal["year"], size=(700, 1081), name=name, design=cal["design"])
        else:
            page = calendar_art.render_month_page(photo, cal["year"], cal["month"], size=(600, 800), name=name, design=cal["design"])
        return calendar_art.preview_jpeg(page, 800)

    def cal_preview_jpeg(self):
        with self.lock:
            return self.cal_preview if self.state in ("done", "printing") else None

    # -- Masterpiece Me ------------------------------------------------------
    def _mp_template(self, pid):
        """The one-frame template of a painting: its own shape, and its plaque lines."""
        p = self.masterpieces.get(pid)
        w, h = self.masterpieces.load(pid).size
        title, line = p.plaque()
        return event_mod.masterpiece_template(h / w, title, line)

    def _begin_masterpiece(self, s, pid=None):
        """Caller holds the lock. A random painting (the customer can change it after the snap), then the photo."""
        ready = [p.id for p in self.masterpieces.ready(s["mp_off"])]
        if not ready:
            raise BoothError("Masterpiece Me has no paintings right now. Please pick another one.")
        pid = pid if pid in ready else self.rng.choice(ready)
        tpl = self._mp_template(pid)
        self.mode = "event"
        self.mp = {"id": pid, "style": s["mp_style"], "misses": 0, "face": None}
        self.template = tpl
        self.frames = [None]
        self.frames_raw = [None]
        self.frames_stk = [None]
        self.frames_alpha = [None]
        self.frames_full = [None]
        self.frames_view = [(1.0, 0.5, event_mod.FIT_CENTER_Y)]
        self.bg = "none"
        self.pframe = "none"
        self._look_reset()                             # a painting is never redrawn by the online AI looks
        self.frames_ai = [None]
        self.frame_i = 0
        self.state = "shoot"
        self.error = ""

    @staticmethod
    def _mp_guess(photo) -> dict:
        """Where a face usually is when someone stands in front of the booth: a little above the middle."""
        w, h = photo.size
        gap = 0.11 * min(w, h * 4 / 3)
        cx, ey = w / 2, h * 0.42
        return {"eye_l": (cx - gap / 2, ey), "eye_r": (cx + gap / 2, ey), "mouth": (cx, ey + gap * 1.05)}

    def _mp_compose(self, s=None):
        """Caller holds the lock. Paint the kept face into the chosen painting (frame 0)."""
        pid, raw, face = self.mp["id"], self.frames_raw[0], self.mp["face"]
        painting = self.masterpieces.load(pid)
        pts = self.masterpieces.points_px(pid, painting.size)
        self.frames_full[0] = mp_mod.compose(painting, pts, raw, face, self.mp["style"])
        self.frames_view[0] = (1.0, 0.5, event_mod.FIT_CENTER_Y)
        self.frames[0] = self._view(0, s)
        self.strip_cache = None

    def _capture_masterpiece(self, photo, s):
        """Find the face in the camera photo and put it in the painting. No face: snap again (no retake is used);
        after MP_MISSES tries the booth places the face itself, so a turn is never stuck."""
        face = None
        try:
            f = self.faces.biggest(photo) if self.faces.available() else None
        except Exception:                                  # noqa: BLE001
            f = None
        if f is not None:
            face = {k: getattr(f, k) for k in ("eye_l", "eye_r", "mouth")}
        with self.lock:
            if self.state != "shoot" or not self.mp:
                raise BoothError("Not now")
            if face is None:
                self.mp["misses"] += 1
                if self.mp["misses"] <= MP_MISSES:
                    self.error = ("We could not see your face. Look straight at the camera, come a little closer, "
                                  "and snap again.")
                    self._touch()
                    return
                face = self._mp_guess(photo)
            self.mp["face"] = face
            self.frames_raw[0] = photo
            self.frames_stk[0] = []
            self.frames_alpha[0] = None
            self._mp_compose(s)
            self.state = "review"
            self.error = ""
            self._touch()

    def set_masterpiece(self, pid):
        """Review screen: the customer picked another painting. Their face goes into it at once."""
        s = self.settings.get()
        with self.lock:
            if not self.mp or self.state != "review" or not s["mp_pick"]:
                raise BoothError("Not now")
            if pid not in {p.id for p in self.masterpieces.ready(s["mp_off"])}:
                raise BoothError("That painting is not available")
            if pid == self.mp["id"]:
                return
            old = (self.mp["id"], self.template)
            self.mp["id"] = pid
            try:
                self.template = self._mp_template(pid)
                self._mp_compose(s)
            except (OSError, ValueError, KeyError):
                self.mp["id"], self.template = old
                raise BoothError("That painting could not be used. Please pick another one.") from None
            self._touch()

    def mp_paintings(self, s=None) -> list:
        """Paintings the customer can pick from (title and painter only)."""
        s = s or self.settings.get()
        return [{"id": p.id, "title": p.title, "artist": p.artist} for p in self.masterpieces.ready(s["mp_off"])]

    # -- Video Guestbook ------------------------------------------------------
    def video_upload(self, data: bytes) -> None:
        """The touch screen finished recording and sent the video file. It is checked, kept in RAM behind a long
        random link (converted to a phone-friendly MP4 first when ffmpeg can), and the QR screen comes up."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "video" or self.state != "video":
                raise BoothError("Not now")
            if not isinstance(data, (bytes, bytearray)) or len(data) > videoshare.max_bytes(s["video_seconds"]):
                self.video_problem("the video file was too big")
                raise BoothError("That video was too big. Please record a shorter one.")
            kind = videoshare.sniff(bytes(data[:64]))
            if kind is None:
                self.video_problem("the recorder sent a file that is not a video")
                raise BoothError("The video did not record properly. Please try again.")
            self.state = "video_save"
            self.video_since = self.clock()
            self._video_job += 1
            job = self._video_job
            self._touch()
        data = bytes(data)

        def work():
            out, k, note = videoshare.to_mp4(data, kind, s["video_seconds"])
            self._video_done(job, out, k, note, s)
        if self.sync_print:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def _video_done(self, job, data, kind, note, s):
        with self.lock:
            if job != self._video_job or self.state != "video_save" or self.mode != "video":
                return                              # the guest left, or it took too long: drop it
            try:
                token = self.videos.add(data, kind, s["video_qr_seconds"])
            except ValueError:
                self.state, self.video_since = "video", None
                self.error = "The video did not save. Please record it again."
                self.video_problem("the video could not be kept")
                return
            self.video_note = note
            self.token = token
            self.copy_at = self.done_at = self.clock()
            self.state = "done"
            self.paid = 0                           # the turn is served: nothing to give back now
            self.video_since = None
            self.error = ""
            self.counters.bump("videos")
            self.saver.save("video", [("video", kind, data)])
            self.preview.resume()
            self._touch()

    def video_problem(self, msg) -> None:
        """The touch screen could not use the camera or microphone (or the recording failed). Owner only."""
        msg = " ".join(str(msg or "").split())[:200] or "unknown problem"
        self.video_error = msg
        self._note("video_fail", f"Video Guestbook: {msg}")

    # -- AI Photo Fun -------------------------------------------------------
    @staticmethod
    def _ai_first(s) -> str:
        """The first AI Photo Fun screen: the ready-made looks, or the scene of scene + character + prop."""
        return "ai_scene" if s["aifun_pick"] == "parts" else "ai_look"

    def ai_how(self, how):
        """Two tabs (owner setting "both"): the customer switches between the ready-made looks and mix and match
        (scene, character, prop). Switching starts that way's picks again."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "aifun" or s["aifun_pick"] != "both" \
                    or self.state not in ("ai_look", "ai_idea", "ai_scene", "ai_char", "ai_prop"):
                raise BoothError("Not now")
            if how not in ("looks", "parts"):
                raise BoothError("Pick one")
            self.ai_pick = {}
            self.state = "ai_look" if how == "looks" else "ai_scene"
            self._touch()

    def _ai_after_pick(self, s) -> None:
        self.state = "ai_consent" if s["aifun_consent"] else "shoot"

    def ai_choose(self, index):
        """The customer tapped a ready-made look, or one word on the scene, character or prop screen."""
        s = self.settings.get()
        with self.lock:
            if self.mode == "aifun" and self.state == "ai_look":
                lks = aifun_mod.looks(s)
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(lks):
                    raise BoothError("Pick one")
                self.ai_pick = {"look": dict(lks[index])}
                self._ai_after_pick(s)
                self._touch()
                return
            if self.mode != "aifun" or self.state not in AI_NEXT:
                raise BoothError("Not now")
            kind, nxt = AI_NEXT[self.state]
            opts = aifun_mod.options(s, self._ai_character())[kind]     # accessories match the character picked
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(opts):
                raise BoothError("Pick one")
            self.ai_pick[kind] = dict(opts[index])
            if kind == "character":
                self.ai_pick.pop("prop", None)           # a new character gets a fresh pick from its own accessories
            self.state = nxt if (nxt != "ai_consent" or s["aifun_consent"]) else "shoot"
            self._touch()

    def _ai_character(self):
        """The character the customer picked (its accessories are offered next), or None."""
        c = self.ai_pick.get("character")
        return c.get("label") if isinstance(c, dict) else None

    def ai_idea(self, text=None):
        """Ready-made looks screen: "Type your own idea" opens the keyboard screen (no text). On that screen the
        typed text is checked (family-safe words only) and becomes the pick."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "aifun" or self.state not in ("ai_look", "ai_idea") or not s["aifun_own_idea"]:
                raise BoothError("Not now")
            if text is None:
                self.state = "ai_idea"
                self._touch()
                return
            try:
                idea = aifun_mod.check_idea(text)
            except ValueError as e:
                self._touch()
                raise BoothError(str(e)) from None
            self.ai_pick = {"idea": {"label": aifun_mod.OWN_IDEA_LABEL, "desc": idea}}
            self._ai_after_pick(s)
            self._touch()

    def ai_back(self):
        with self.lock:
            if self.mode != "aifun":
                raise BoothError("Not now")
            if self.state == "ai_idea":
                self.state = "ai_look"
            elif self.state == "ai_consent" and ("look" in self.ai_pick or "idea" in self.ai_pick):
                self.state = "ai_idea" if "idea" in self.ai_pick else "ai_look"
            elif self.state in AI_BACK:
                self.state = AI_BACK[self.state]
            else:
                raise BoothError("Not now")
            self._touch()

    def ai_agree(self):
        with self.lock:
            if self.mode != "aifun" or self.state != "ai_consent":
                raise BoothError("Not now")
            self.state = "shoot"
            self._touch()

    def _start_ai(self, s):
        """Ask the AI for the picture in the background. Caller holds the lock and has set ai_source."""
        if s["aifun_provider"] != "mock" and not self.ai_load_ok():
            self.ai_error = "AI pictures are not available right now."
            self.aifun_error = "the AI load is used up, so no AI picture was asked for"
            self.state = "ai_fail"
            return
        if not self.aifun_online(s):
            self.ai_error = "The AI service cannot be reached right now (no internet)."
            self.aifun_error = "no internet, so no AI picture was asked for"
            self.state = "ai_fail"
            return
        if not self.aifun_limit.take(s["aifun_daily_limit"]):
            self.ai_error = "The booth has made all its AI pictures for today."
            self.aifun_error = "daily limit reached"
            self.state = "ai_fail"
            return
        self.ai_tries += 1
        self.ai_error = ""
        self.ai_started = self.clock()
        self.state = "ai_wait"
        job = self._ai_job
        pick = {k: dict(v) for k, v in self.ai_pick.items()}
        prompt = aifun_mod.prompt_for(pick, s["aifun_style"])
        src = self.ai_source.copy()
        self._ai_sent_size = f"{src.width}x{src.height}"         # shown in the admin log, so the owner can see a photo went
        prov = s["aifun_provider"]
        model = aifun_mod.pick_openai_model(s["aifun_model"], self.aifun_openai_models) if prov == "openai" else s["aifun_model"]
        args = dict(provider=prov, key=self.aifun_key.get(prov) if prov != "mock" else "", model=model,
                    timeout=float(s["aifun_timeout"]), base_url=self.aifun_base_url, quality=s["aifun_quality"], size=s["aifun_gemini_size"],
                    labels=aifun_mod.mock_labels(pick))

        def work():
            try:
                with supplier_mod.part("aifun"):
                    res = aifun_mod.generate(src, prompt, **args)
            except Exception as e:      # noqa: BLE001 - generate never raises, but the customer must never be left waiting
                res = aifun_mod.Result(None, f"unexpected problem ({type(e).__name__})", 0.0)
            self._ai_done(job, res, pick)
        if self.sync_print:
            self._ai_after = work                      # tests run it with run_ai_now() (the lock is held here)
        else:
            threading.Thread(target=work, daemon=True).start()

    def run_ai_now(self):
        """Tests: run the waiting AI job inline."""
        fn, self._ai_after = getattr(self, "_ai_after", None), None
        if fn:
            fn()

    def _note(self, kind: str, text: str):
        journal = getattr(self, "journal", None)
        if journal is not None:
            try:
                journal.add(kind, text)
            except Exception:      # noqa: BLE001 - logging never stops the booth
                pass

    def _ai_done(self, job, res, pick):
        s = self.settings.get()
        late = False
        with self.lock:
            if job == self._ai_job and self.state == "ai_wait":
                current = True
            elif job == self._ai_job and self.state == "ai_fail" and self.ai_gave_up == job and res.image is not None:
                current = late = True                  # the booth stopped waiting, but the customer is still here: show it
            else:
                current = False                        # the turn ended meanwhile (the picture is billed but not shown)
            if current:
                if res.image is not None:
                    self.photo = self.photo_full = res.image
                    self.view = (1.0, 0.5, 0.5)
                    self.ai_plain = False
                    self.state = "review"
                else:
                    slow = "in time" in str(res.error)
                    self.ai_error = (f"The AI took longer than {s['aifun_timeout']} seconds this time." if slow
                                     else "The AI could not make your picture this time.")
                    self.state = "ai_fail"
                self.ai_started = None
                self.ai_gave_up = None
                self._touch()
        err = str(res.error)
        if res.image is not None and not current:
            err = "the picture came after the customer left (billed by the AI service, not shown)"
        elif late:
            err = "the picture came late but the customer was still there, so it was shown"
        try:
            self.aifun_log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ok": res.image is not None and current,
                                       "seconds": res.seconds, "error": err[:200],
                                       "picks": self._ai_log_words(pick),
                                       "photo": getattr(self, "_ai_sent_size", ""),
                                       "cost": aispend.words(getattr(res, "cost", None), s["aifun_usd_php"])})
            self.counters.bump("aifun_ok" if res.image is not None else "aifun_fail")
        except Exception:      # noqa: BLE001 - a full disk must not leave the customer waiting
            pass
        if res.image is None:
            self.aifun_error = err
            self._note("ai_fail", f"AI Photo Fun: no picture ({err[:150]}); the customer saw the Try again screen")
        elif not current or late:
            self.aifun_error = err
            self._note("ai_late", f"AI Photo Fun: {err}")
        else:
            self.aifun_error = ""

    def ai_retry(self):
        """Ask for a new AI picture from the same photo (counts like a retake)."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "aifun" or self.state not in ("review", "ai_fail") or self.ai_source is None:
                raise BoothError("Not now")
            if self.ai_tries >= 1 + s["retakes"]:
                raise BoothError("No more tries")
            self._ai_job += 1
            self.photo = self.photo_full = None
            self._start_ai(s)
            self._touch()

    def ai_plain_photo(self):
        """The AI failed: print the customer's own photo in the same frame instead."""
        with self.lock:
            if self.mode != "aifun" or self.state != "ai_fail" or self.ai_source is None:
                raise BoothError("Not now")
            self.photo = self.photo_full = self.ai_source
            self.view = (1.0, 0.5, 0.5)
            self.ai_plain = True
            self.state = "review"
            self._touch()

    def set_template(self, tid):
        s = self.settings.get()
        with self.lock:
            if self.state != "template":
                raise BoothError("Not now")
            try:
                tpl = event_mod.get(str(tid))
            except KeyError:
                raise BoothError("Pick a layout") from None
            if tpl not in event_mod.available(self.templates_off(s)):
                raise BoothError("That layout is not available")
            self.template = tpl
            self.frames = [None] * tpl["frames"]
            self.frames_raw = [None] * tpl["frames"]
            self.frames_stk = [None] * tpl["frames"]
            self.frames_alpha = [None] * tpl["frames"]
            self.frames_full = [None] * tpl["frames"]
            self.frames_view = [(1.0, 0.5, event_mod.FIT_CENTER_Y)] * tpl["frames"]
            self.bg = self._start_bg(s)
            self.pframe = self._start_frame(s, tpl)
            self._look_begin(s, tpl)                   # online strip: no background / frame / cover, the AI makes the look
            self.frame_i = 0
            self.state = "shoot"
            self._touch()

    def buddy_offered(self, s=None) -> bool:
        """The solo screen offers the robot buddy (friendship photos only)."""
        s = s or self.settings.get()
        return bool(s["robot_buddy"]) and self.mode == "friendship"

    def set_people(self, n=None, kind=None, buddy=False):
        """The customer pressed one of the six buttons (kind), or an old client sent only a number.
        buddy: a solo customer chose to bring the robot buddy (ignored unless the owner turned it on)."""
        with self.lock:
            if self.state != "people":
                raise BoothError("Not now")
            if kind is not None:
                if kind not in H.KIND_PEOPLE:
                    raise BoothError("Pick who is in the photo")
                n = H.KIND_PEOPLE[kind]
            elif isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 20:
                raise BoothError("Pick how many")
            self.people = n
            self.kind = kind
            self.buddy = bool(buddy is True and kind == "solo" and self.buddy_offered())
            self.buddy_used = False
            if self.buddy:
                pool = robot_mod.buddy_lines(self.settings.get())
                self.buddy_say = self.rng.sample(pool, min(4, len(pool)))
            self.state = "shoot"
            self._touch()

    def capture(self, stickers=None):
        """stickers: what the customer left on the preview: [{id, cx, cy, h}] (fractions of the photo)."""
        s = self.settings.get()
        with self.lock:
            if self.state != "shoot":
                raise BoothError("Not now")
        try:
            frame = self.preview.frame()
        except camera_mod.CameraError:
            with self.lock:
                self.error = "Camera problem. Please tell the owner."
            raise BoothError(self.error) from None
        if self.mode != "aifun" and s["camera_auto_fix"] and camera_mod.is_dead_black(frame):
            # a webcam that sends black would print a black photo: restart it and let the customer snap again
            self.preview.restart("the photo came out black")
            with self.lock:
                self.error = "The camera picture was black. The camera is restarting, please snap again in a few seconds."
            raise BoothError(self.error)
        flip_out = bool(s["mirror_output"])
        if flip_out:
            frame = ImageOps.mirror(frame)
        flipped = flip_out != bool(s["mirror"])      # the customer placed stickers on the live view; the photo may face the other way
        if self.mode == "event":
            src = frame.convert("RGB")
            with self.lock:
                if self.state != "shoot":
                    raise BoothError("Not now")
                online = self.look_active()
                if online and not self._look_capture_check(src, s):
                    return                             # black / blank photo: not kept, the customer snaps again
            src = self._enhanced(src, s)
            if self.mp:
                return self._capture_masterpiece(src, s)
            placed, _names = self._placed_stickers(stickers, s, flipped) if not online else ([], [])
            return self._capture_frame(src, placed)
        if self.mode == "aifun":
            src = frame.convert("RGB")
            why = aifun_mod.dark_reason(src, s["aifun_min_brightness"], s["aifun_min_detail"])
            with self.lock:
                if self.state != "shoot":
                    raise BoothError("Not now")
                if why:
                    # A black or blank camera photo makes the AI invent people. Do not send it (nothing is paid,
                    # no try is used): stay on the photo screen and let the customer snap again.
                    self.ai_dark += 1
                    self.error = ("The camera did not catch you. Let's take the photo again: face the light and stand "
                                  "in front of the camera." if self.ai_dark < 3 else
                                  "The camera is still not giving a picture. Please tell the owner.")
                    self.aifun_log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ok": False, "seconds": 0,
                                               "error": f"camera photo {why}: AI not asked, nothing charged, customer asked to retake",
                                               "picks": self._ai_log_words(self.ai_pick),
                                               "photo": f"{src.width}x{src.height}"})
                    self.aifun_error = f"camera photo {why}, so no AI picture was asked for"
                    self._touch()
                    journal = self.journal
                else:
                    journal = None
            if why:
                if journal is not None:
                    try:
                        journal.add("camera_dark", f"AI Photo Fun: camera photo {why}; not sent, customer asked to retake")
                    except Exception:      # noqa: BLE001 - logging never stops the booth
                        pass
                return
            src = self._enhanced(src, s)
            with self.lock:
                if self.state != "shoot":
                    raise BoothError("Not now")
                self.ai_dark = 0
                self.ai_source = src
                self.photo = self.photo_full = None
                self._ai_job += 1
                self._start_ai(s)
                self.error = ""
                self._touch()
            return
        photo = self._enhanced(frame.convert("RGB"), s)
        placed, names = self._placed_stickers(stickers, s, flipped)
        if placed:
            photo = companions_mod.composite_many(photo, placed, blend_mod.Look.from_settings(s))
        with self.lock:
            self.photo = self.photo_full = photo
            self.view = (1.0, 0.5, 0.5)
            self.companion = ", ".join(dict.fromkeys(names)) or None
            self.buddy_used = bool(self.buddy and "Robot buddy" in names)
            self.state = "review"
            self.error = ""
            self._touch()
            people = self.people
        self._start_vision(photo, people, s)

    @staticmethod
    def _enhanced(photo, s):
        """The webcam photo made sharper, cleaner and better lit (owner setting, on by default), before any
        background, sticker, frame, cover or AI picture is made from it."""
        if not s.get("photo_enhance", True):
            return photo
        return enhance_mod.webcam(photo, s.get("photo_enhance_strength", 70) / 100)

    def _placed_stickers(self, stickers, s, flipped):
        """What the customer left on the preview -> ([(art, cx, cy, h)], [companion names]). Bad entries are skipped."""
        placed, names = [], []
        buddy = self.buddy and self.mode == "friendship"      # the robot buddy may be placed even when stickers are off
        if not ((s["stickers_enabled"] or buddy) and isinstance(stickers, list)):
            return placed, names
        allowed = ({i for i, _ in companions_mod.enabled_items(self.companions, s["companion_builtin"], s["sticker_off"],
                                                               s["accessories_enabled"])} if s["stickers_enabled"] else set())
        if buddy:
            allowed |= {"r:" + p for p in robot_mod.POSES}
        robots = 0
        for st in stickers[:12 if self.mode == "event" else 7]:
            try:
                sid, cx, cy, hf = str(st["id"]), float(st["cx"]), float(st["cy"]), float(st["h"])
                if sid not in allowed or not all(map(math.isfinite, (cx, cy, hf))) or not (0 <= cx <= 1 and 0 <= cy <= 1):
                    continue
                rot = float(st.get("r", 0) or 0)
                rot = rot % 360 if math.isfinite(rot) else 0.0
                if sid.startswith("r:"):
                    robots += 1
                    if robots > 1:                          # one robot buddy per photo
                        continue
                    art = robot_mod.buddy_art(sid[2:])
                else:
                    art = companions_mod.art_for(sid, self.companions)
                placed.append((art, (1 - cx) if flipped else cx, cy, min(0.9, max(0.04, hf)),
                               (-rot if flipped else rot) % 360))
                if sid.startswith("r:"):
                    names.append("Robot buddy")
                elif not sid.startswith("a:") and not (sid.startswith("o:") and sid[2:] in s["sticker_dress"]):   # hats and mustaches are not "company"
                    names.append(sid.partition(":")[2])
            except (KeyError, TypeError, ValueError, LookupError, OSError):
                continue
        return placed, names

    # -- event backgrounds and frames ------------------------------------
    def bg_enabled(self, s=None) -> bool:
        s = s or self.settings.get()
        if not s["event_bg"] or self.mp:
            return False
        return s["event_cut"] == "green" or self.segmenter.available()

    def bg_items(self, s=None) -> list:
        s = s or self.settings.get()
        return backdrops_mod.items(self.backgrounds, s["event_bg_off"])

    def _start_bg(self, s) -> str:
        """The background a new strip starts with: the owner's pick, if it can be used."""
        want = s["event_bg_default"]
        if want != "none" and self.bg_enabled(s) and want in {i for i, _ in self.bg_items(s)}:
            return want
        return "none"

    def templates_off(self, s=None) -> list:
        """Layouts the customer does not see: the owner's list, plus the Magazine cover layout while no cover is on."""
        s = s or self.settings.get()
        off = list(s["event_templates_off"])
        if not photoframes_mod.cover_items(self.covers, s["event_cover_off"]) and not (
                self.look_usable(s) and ailook_items_any(s, magazine=True)):
            off.append(event_mod.MAGAZINE)
        return off

    def is_magazine(self, tpl=None) -> bool:
        tpl = tpl if tpl is not None else self.template
        return bool(tpl) and tpl.get("style") == "magazine"

    def pf_store(self, tpl=None):
        """Where the overlay of this layout comes from: the magazine covers, or the event frames."""
        return self.covers if self.is_magazine(tpl) else self.pframes

    def pf_items(self, s=None, tpl=None) -> list:
        """What the customer may lay over the photos: the covers on a magazine layout, the event frames elsewhere."""
        s = s or self.settings.get()
        if self.is_magazine(tpl):
            return photoframes_mod.cover_items(self.covers, s["event_cover_off"])
        return photoframes_mod.items(self.pframes, s["event_frame_off"], s["event_frame_text"])

    def pf_allowed(self, tpl=None) -> bool:
        """Sticker sheets are cut round / rounded, so a frame would be cut off: no frames there."""
        tpl = tpl if tpl is not None else self.template
        return bool(tpl) and tpl.get("style") != "sticker"

    def pf_enabled(self, s=None) -> bool:
        """The customer may change the frame of this strip (only when there is a frame to pick besides "No frame").
        A magazine layout always lets the customer change the cover when there are two or more."""
        s = s or self.settings.get()
        if self.mp:                                    # a painting has its own gallery frame
            return False
        if self.is_magazine():
            return len(self.pf_items(s)) > 1
        return bool(s["event_frame_pick"]) and self.pf_allowed() and len(self.pf_items(s)) > 1

    def _start_frame(self, s, tpl) -> str:
        if self.is_magazine(tpl):                                     # a cover picked at random; the customer may change it
            covers = [i for i, _ in self.pf_items(s, tpl)]
            return self.rng.choice(covers) if covers else "none"
        want = s["event_frame"]
        if want != "none" and self.pf_allowed(tpl):
            ids = {i for i, _ in photoframes_mod.items(self.pframes, (), s["event_frame_text"])}   # used even if hidden from the picker
            if want in ids:
                return want
        return "none"

    def _framed(self, img, s=None):
        """A cropped photo with the event frame on top."""
        if self.pframe == "none":
            return img
        s = s or self.settings.get()
        return photoframes_mod.apply(img, self.pframe, self.pf_store(), s["event_frame_text"])

    def _view(self, i, s=None):
        """Frame i as it goes on the strip: the customer's zoom / move, then the event frame.
        A magazine cover in the studio look also gets the person's head in front of the magazine name."""
        aspect, view = event_mod.frame_aspect(self.template, i), self.frames_view[i]
        crop = crop_view(self.frames_full[i], aspect, view)
        out = self._framed(crop, s)
        cut = self.frames_alpha[i] if i < len(self.frames_alpha) else None
        if cut is not None and self.cover_studio(s) is not None:
            try:
                out = photoframes_mod.head_over(out, crop, crop_view(cut[1], aspect, view))
            except (OSError, ValueError):
                pass
        return out

    def studio_possible(self, s=None) -> bool:
        """The booth can cut the person out: the offline model, or the green screen."""
        s = s or self.settings.get()
        return s["event_cut"] == "green" or self.segmenter.available()

    def cover_studio(self, s=None):
        """The plain backdrop colour of the magazine "studio" look for the current cover, or None when it is not used
        (not a magazine layout, the owner switched it off, the customer picked a background, or no person cut-out)."""
        s = s or self.settings.get()
        if not (self.is_magazine() and s["event_cover_studio"] and self.bg == "none" and self.pframe != "none"):
            return None
        if not self.studio_possible(s):
            return None
        try:
            return photoframes_mod.studio_colour_for(self.pframe, self.covers)
        except (LookupError, OSError, ValueError):
            return None

    def _cutout(self, img, s=None, live=False):
        """(picture to use, person alpha) by the owner's method: the offline model, or the green screen.
        The photo gets the owner's cut quality (default "clean": sharper edge, no halo); the live preview always uses
        the quick cut so it stays smooth."""
        s = s or self.settings.get()
        if s["event_cut"] == "green":
            return chroma_mod.cut(img, chroma_mod.Params.from_settings(s))
        return img, self.segmenter.alpha(img, "quick" if live else s["cut_quality"])

    @staticmethod
    def _look(s, live=False):
        """How naturally the cut-out is blended (admin settings blend_*). The live preview skips the edge clean-up
        (the slowest step) so it stays smooth; the photo gets everything."""
        look = blend_mod.Look.from_settings(s)
        return dataclasses.replace(look, clean=False) if live else look

    def _apply_bg(self, photo, cut, bg_id=None, s=None, live=False):
        """The person from `photo` on the chosen background. cut = (picture, alpha) from _cutout."""
        bg_id = bg_id or self.bg
        if bg_id == "none" or cut is None:
            return photo
        s = s or self.settings.get()
        src, alpha = cut
        if bg_id == "blur":
            back = photo.filter(ImageFilter.GaussianBlur(max(6, photo.width / 40)))
        else:
            back = backdrops_mod.render(bg_id, photo.size, self.backgrounds)
        return segment_mod.composite(src, alpha, back, self._look(s, live))

    def _render_frame(self, i):
        """Frame i = camera picture + background + stickers (+ the event frame). Caller holds the lock."""
        s = self.settings.get()
        raw = self.frames_raw[i]
        cut = self.frames_alpha[i]
        studio = self.cover_studio()
        if (self.bg != "none" or studio is not None) and cut is None:
            try:
                cut = self.frames_alpha[i] = self._cutout(raw, s)
            except Exception:                              # noqa: BLE001
                if self.bg != "none":
                    raise
                studio = None                              # the studio look is a nicety: never lose the photo over it
        if self.bg == "none" and studio is not None and cut is not None:
            photo = segment_mod.composite(cut[0], cut[1], Image.new("RGB", raw.size, studio), self._look(s))
        else:
            photo = self._apply_bg(raw, cut, s=s)
        placed = self.frames_stk[i] or []
        full = companions_mod.composite_many(photo, placed, blend_mod.Look.from_settings(s)) if placed else photo
        self.frames_full[i] = full
        return self._view(i)

    def set_background(self, bg_id):
        """Event mode: the customer picked a background. Photos already taken are redone with it."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "event" or self.state not in ("shoot", "review") or not self.bg_enabled(s) or self.look_active():
                raise BoothError("Not now")
            if str(bg_id) not in {i for i, _ in self.bg_items(s)}:
                raise BoothError("That background is not available")
            self.bg = str(bg_id)
            for i, raw in enumerate(self.frames_raw):
                if raw is not None:
                    self.frames[i] = self._render_frame(i)
            self.strip_cache = None
            self._touch()

    def set_photo_frame(self, fid):
        """Event mode: the customer picked an event frame. Photos already taken get it at once."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "event" or self.state not in ("shoot", "review") or not self.pf_enabled(s) or self.look_active():
                raise BoothError("Not now")
            if str(fid) not in {i for i, _ in self.pf_items(s)}:
                raise BoothError("That frame is not available")
            self.pframe = str(fid)
            for i, full in enumerate(self.frames_full):
                if full is not None:     # a magazine cover may bring its own backdrop colour: redo the whole picture
                    self.frames[i] = self._render_frame(i) if self.is_magazine() else self._view(i, s)
            self.strip_cache = None
            self._touch()

    def reframe(self, z, ox, oy, index=None):
        """Review screen: the customer zoomed or moved the picture. friendship = the one photo; event = frame `index`.
        Stickers move with the picture because they are already part of the whole picture."""
        try:
            z, ox, oy = float(z), float(ox), float(oy)
        except (TypeError, ValueError):
            raise BoothError("Bad picture position") from None
        if not all(map(math.isfinite, (z, ox, oy))):
            raise BoothError("Bad picture position")
        view = (min(MAX_ZOOM, max(1.0, z)), min(1.0, max(0.0, ox)), min(1.0, max(0.0, oy)))
        with self.lock:
            if self.state != "review" or self.mp:      # a painting is shown whole
                raise BoothError("Not now")
            if self.mode == "event":
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(self.frames) \
                        or self.frames_full[index] is None:
                    raise BoothError("Pick a photo")
                self.frames_view[index] = view
                self.frames[index] = self._view(index)
                self.strip_cache = None
            else:
                if self.photo_full is None:
                    raise BoothError("Not now")
                self.view = view
                full = self.photo_full
                self.photo = crop_view(full, full.width / full.height, view)
            self._touch()

    def full_image(self, index=None):
        """The whole picture the zoom / move screen works on."""
        with self.lock:
            if self.mode == "event":
                ok = index is not None and 0 <= index < len(self.frames_full) and self.frames_full[index] is not None
                return self.frames_full[index].copy() if ok else None
            return self.photo_full.copy() if self.photo_full is not None else None

    def live_frame(self, img):
        """The live preview as the customer sees it: with the chosen background (event type only)."""
        bg = self.bg
        if self.mode != "event" or self.state != "shoot":
            return img
        try:
            if bg == "none":
                studio = self.cover_studio()                # magazine cover: the person on the cover's backdrop colour
                if studio is None:
                    return img
                s = self.settings.get()
                src, alpha = self._cutout(img, s, live=True)
                return segment_mod.composite(src, alpha, Image.new("RGB", img.size, studio), self._look(s, live=True))
            s = self.settings.get()
            return self._apply_bg(img, self._cutout(img, s, live=True), bg, s, live=True)
        except Exception:                                  # noqa: BLE001
            return img                                     # a bad background never blanks the camera

    def _capture_frame(self, photo, placed=()):
        """Event mode: keep this picture in its frame, then go on to the next empty frame (or the review)."""
        with self.lock:
            if self.state != "shoot" or not self.frames:
                raise BoothError("Not now")
            i = self.frame_i
            self.frames_raw[i] = photo
            self.frames_view[i] = (1.0, 0.5, event_mod.FIT_CENTER_Y)
            self.frames_stk[i] = list(placed)
            self.frames_alpha[i] = None
            self._look_retake(i)
            self.frames[i] = self._render_frame(i)
            self.strip_cache = None
            nxt = next((j for j, f in enumerate(self.frames) if f is None), None)
            if nxt is None:
                if not self._look_after_frames(self.settings.get()):
                    self.state = "review"
            else:
                self.frame_i = nxt
            self.error = ""
            self._touch()

    HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com", "deepseek": "api.deepseek.com"}

    @staticmethod
    def _tcp_probe(host: str) -> bool:
        try:
            socket.create_connection((host, 443), timeout=1.5).close()
            return True
        except OSError:
            return False

    def ai_online(self, s=None) -> bool:
        """Smart roast is on, has a key AND the AI service can be reached right now. The internet check runs in the
        background (every 20 s) so screens never wait for it."""
        s = s or self.settings.get()
        if not self._vision_ready(s):
            return False
        if s["vision_provider"] == "mock" or self.vision_base_url:       # test or local stand-in: no internet involved
            return True
        if self.supplier.active():
            return not self.supplier.error
        host = self.HOSTS.get(s["vision_provider"], "")
        n = self._net
        if not n["busy"] and time.monotonic() - n["t"] > 20:
            n["busy"] = True

            def run():
                try:
                    n["ok"] = bool(self.net_probe(host))
                except Exception:      # noqa: BLE001
                    n["ok"] = False
                n["t"], n["busy"] = time.monotonic(), False
            threading.Thread(target=run, daemon=True).start()
        return bool(n["ok"])

    def _vision_ready(self, s) -> bool:
        if s["vision_provider"] == "mock":
            return bool(s.get("smart_roast"))
        return bool(s.get("smart_roast")) and self.vision_key.has_key(s["vision_provider"]) and self.ai_load_ok(False)

    def _start_vision(self, photo, people, s):
        """Begin the online photo check while the customer looks at the review screen."""
        handle = None
        if self._vision_ready(s) and not self.ai_online(s):
            self.vision_error = "no internet, so the online jokes were skipped"
            self.vision_log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ok": False, "seconds": 0.0,
                                        "lines": [], "error": self.vision_error, "tin": 0, "tout": 0})
            self.counters.bump("vision_fail")
        elif self._vision_ready(s) and self.vision_limit.take(s["vision_daily_limit"]):
            handle = {"done": threading.Event(), "result": None, "t0": time.monotonic()}
            args = dict(people=people, provider=s["vision_provider"], key=self.vision_key.get(s["vision_provider"]),
                        model=s["vision_model"], timeout=float(s["vision_timeout"]),
                        base_url=self.vision_base_url, prompt=s["vision_prompt"])
            tile = photo.copy()

            def work():
                with supplier_mod.part("roast"):
                    handle["result"] = vision_mod.analyze(tile, **args)
                handle["done"].set()
            threading.Thread(target=work, daemon=True).start()
        elif s.get("smart_roast") and self._vision_ready(s):
            self.vision_error = "daily limit reached"
        elif s.get("smart_roast") and s["vision_provider"] != "mock" and not self.ai_load_ok():
            self.vision_error = "the AI load is used up, so the normal jokes were printed"
        with self.lock:
            self._vision = handle

    def _vision_lines(self, vision, s) -> list:
        """Lines for this receipt. Waits only for what is left of the timeout, never raises."""
        if not vision:
            return []
        left = float(s["vision_timeout"]) - (time.monotonic() - vision["t0"])
        if not vision["done"].wait(max(0.0, left)):
            self.vision_error = "the online answer was too slow"
            self.counters.bump("vision_fail")
            self._log_vision(False, vision, [], self.vision_error)
            return []
        res = vision["result"]
        self.vision_error = res.error if not res.lines else getattr(res, "note", "")
        self.counters.bump("vision_ok" if res.lines else "vision_fail")
        cost = self.note_tokens(res)
        self._log_vision(bool(res.lines), vision, list(res.lines), res.error or ("" if res.lines else "nothing came back"), res, cost)
        return list(res.lines)

    @staticmethod
    def _mark(lines, s):
        return [("* " + t) for t in lines] if s.get("vision_mark") else list(lines)

    def note_tokens(self, res) -> dict | None:
        """Count one Smart roast answer in the Real AI cost history and the AI expense balance (priced with the
        supplier's prices in the super-admin screen, since Smart roast uses text models). Returns the cost entry, or None."""
        self.vision_tokens[0] += res.tokens_in
        self.vision_tokens[1] += res.tokens_out
        provider = self.settings.get()["vision_provider"]
        self.vision_meter.add(provider, res.tokens_in, res.tokens_out)
        if provider == "mock" or (res.tokens_in <= 0 and res.tokens_out <= 0):
            return None
        try:
            pin, pout = self.vision_meter.d["prices"].get(provider, [0.0, 0.0])
            usd = (res.tokens_in * float(pin) + res.tokens_out * float(pout)) / 1_000_000
            return self.ai_spend.add(what="roast", provider=provider, model=res.model or provider,
                                     usage={"in_text": res.tokens_in, "out_text": res.tokens_out}, picture=False, usd=usd)
        except Exception:       # noqa: BLE001 - a cost note must never stop a receipt
            return None

    def _log_vision(self, ok, vision, lines, error, res=None, cost=None):
        """Owner-only record of the last online checks (kept in memory; no photo is kept)."""
        self.vision_log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ok": bool(ok),
                                    "seconds": round(time.monotonic() - vision["t0"], 1),
                                    "lines": [str(x) for x in lines][:3], "error": str(error or "")[:200],
                                    "tin": getattr(res, "tokens_in", 0), "tout": getattr(res, "tokens_out", 0),
                                    "php": self._cost_php(cost)})

    def _cost_php(self, entry):
        if not entry or entry.get("usd") is None:
            return None
        return round(entry["usd"] * float(self.settings.get()["aifun_usd_php"]), 2)

    def retake(self, index=None):
        """Go back to the live preview (counted when the next photo is taken). Event mode: retake one frame."""
        s = self.settings.get()
        with self.lock:
            if self.mode == "aifun":            # a new photo for a new AI picture: counts against the same tries
                if self.state not in ("review", "ai_fail"):
                    raise BoothError("Not now")
                if self.ai_tries >= 1 + s["retakes"]:
                    raise BoothError("No more tries")
                self._ai_job += 1
                self.ai_source = None
                self.photo = self.photo_full = None
                self.ai_plain = False
                self.state = "shoot"
                self._touch()
                return
            if self.state != "review":
                raise BoothError("Not now")
            if self.retakes_used >= s["retakes"]:
                raise BoothError("No more retakes")
            if self.mode == "event" and self.online:
                raise BoothError("Online AI pictures cost money, so they cannot be retaken.")
            if self.mode == "event":
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(self.frames):
                    raise BoothError("Pick a photo to retake")
                self.frames[index] = self.frames_raw[index] = self.frames_stk[index] = self.frames_alpha[index] = None
                self.frames_full[index] = None
                self._look_retake(index)
                self.frame_i = index
                self.strip_cache = None
                self.state = "shoot"
                self.retakes_used += 1
                self._touch()
                return
            self.photo = self.photo_full = None
            self.companion = None
            self._vision = None
            self.state = "shoot"
            self.retakes_used += 1
            self._touch()

    def print(self):
        with self.lock:
            if self.cal and self.cal["kind"] == "year" and self.state == "review" and self.frames and self.frames[0] is not None:
                # whole-year calendar: nothing is printed. The colour page is made (a few seconds) and shown, then the QR.
                self.state = "printing"
                self.printing_since = self.clock()
                job = self._job
                self.error = ""
                self._touch()
                photo, cal = self.frames[0].copy(), dict(self.cal)
                year_job = True
            else:
                year_job = False
        if year_job:
            if self.sync_print:
                self._year_job(photo, cal, job)
            else:
                threading.Thread(target=self._year_job, args=(photo, cal, job), daemon=True).start()
            return
        with self.lock:
            if self.mode == "event" and self.state == "review" and self.frames and all(f is not None for f in self.frames):
                self.state = "printing"
                self.printing_since = self.clock()
                job = self._job
                self.error = ""
                self._touch()
                strip = (self.template, [f.copy() for f in self.frames])
                photo = strip[1][0]
                people = companion = kind = vision = None
                save = ("event", False)
            elif self.mode == "aifun" and self.state == "review" and self.photo is not None:
                self.state = "printing"
                self.printing_since = self.clock()
                job = self._job
                self.error = ""
                self._touch()
                pic = self.photo.copy()
                strip = (aifun_template(pic), [pic], self._ai_tagline())
                photo = pic
                people = companion = kind = vision = None
                save = ("aifun", self.ai_plain)
            elif self.state != "review" or self.photo is None:
                raise BoothError("Not now")
            else:
                strip = None
        if strip is not None:
            if self.sync_print:
                self._print_job(photo, people, companion, vision, kind, strip=strip, job=job, save=save)
            else:
                threading.Thread(target=self._print_job, args=(photo, people, companion, vision, kind, strip),
                                 kwargs={"job": job, "save": save}, daemon=True).start()
            return
        with self.lock:
            if self.state != "review" or self.photo is None:
                raise BoothError("Not now")
            self.state = "printing"
            self.printing_since = self.clock()
            job = self._job
            self.error = ""
            self._touch()
            photo, people, companion, kind = self.photo.copy(), self.people, self.companion, self.kind
            vision = self._vision
            buddy = self.buddy_used
        if self.sync_print:
            self._print_job(photo, people, companion, vision, kind, job=job, buddy=buddy)
        else:
            threading.Thread(target=self._print_job, args=(photo, people, companion, vision, kind),
                             kwargs={"job": job, "buddy": buddy}, daemon=True).start()

    def _print_job(self, photo, people, companion=None, vision=None, kind=None, strip=None, job=None, buddy=False,
                   save=("friendship", False)):
        s = self.settings.get()
        ok = False
        try:
            if strip is not None:
                tpl, photos = strip[0], strip[1]
                tagline = strip[2] if len(strip) > 2 else s["event_tagline"]
                self.counters.take_number()
                slots: list = []
                if tpl.get("cal_kind") == "twelve":
                    # twelve calendar pages, January to December, one print each. The first page is the one the
                    # simulator shows and the one kept for the "printed" record; the screen's watchdog is told the
                    # printer is still working after each page.
                    when = dt.datetime.now()
                    img = None
                    for i in range(12):
                        page_slots: list = []
                        page = event_mod.render_strip({**tpl, "cal_month": i + 1}, [photos[i]], when,
                                                      name=s["event_name"] or s["business_name"], tagline=tagline,
                                                      footer=s["event_footer"], width=s["paper_width"], look=self.look(),
                                                      brand=self.brand(), slots=page_slots)
                        if getattr(self.printer, "wants_image", False):
                            self.printer.send_image(copy_share.color_receipt(page, page_slots, [photos[i]], scale=2))
                        else:
                            printer_mod.print_image(self.printer, page, s["paper_width"], s["printer"]["cut"])
                        with self.lock:
                            if job is None or job == self._job:
                                self.printing_since = self.clock()
                        if img is None:
                            img, slots = page, page_slots
                    printed_all = True
                else:
                    img = event_mod.render_strip(tpl, photos, dt.datetime.now(), name=s["event_name"] or s["business_name"],
                                                 tagline=tagline, footer=s["event_footer"],
                                                 width=s["paper_width"], look=self.look(), brand=self.brand(), slots=slots)
                    printed_all = False
            else:
                printed_all = False
                try:
                    pool = H.load_pool(custom=self.humor, theme=s["theme"] or None)
                except ValueError as e:      # a bad humor line is not a printer problem
                    raise HumorError(str(e)) from None
                now = dt.datetime.now()
                r = R.make_receipt(pool, self.rng, number=self.counters.take_number(),
                                   when=now, people=people, picker=self.picker,
                                   lead_items=(([self.rng.choice(robot_mod.BUDDY_ITEMS)] if buddy else [])
                                               + self._mark(self._vision_lines(vision, s), s))[:3], kind=kind)
                if s["business_name"] and s["header_mode"] in ("auto", "business"):
                    r = dataclasses.replace(r, store=s["business_name"])
                slots = []
                img = R.render(r, photo, s["layout"], s["paper_width"], self.brand(), look=self.look(),
                               companion=companion if s["print_sticker_names"] else None, slots=slots)
            if printed_all:
                pass                                    # the twelve calendar pages were already printed above
            elif getattr(self.printer, "wants_image", False):
                # Photo printer: the receipt look in full colour, twice the size so the text stays sharp.
                pics = list(strip[1]) if strip is not None else [photo]
                self.printer.send_image(copy_share.color_receipt(img, slots, pics, scale=2))
            else:
                printer_mod.print_image(self.printer, img, s["paper_width"], s["printer"]["cut"])
            if s["printer"]["kind"] == "sim":       # no paper: show the receipt on screen instead
                buf = io.BytesIO()
                img.convert("1").save(buf, "PNG")
                with self.lock:
                    if job is None or job == self._job:
                        self.sim_png = buf.getvalue()
            self.counters.bump("prints")
            with self.lock:
                if job is None or job == self._job:
                    self.printed = (img.copy(), slots)
            ok = True
            self._save_turn(save[0], img, slots, list(strip[1]) if strip is not None else [photo], plain=save[1])
        except HumorError as e:
            msg = "Receipt text problem. Please tell the owner."
            detail = str(e)
        except (printer_mod.PrinterError, ValueError, OSError) as e:
            msg = "Printer problem. Please tell the owner."
            detail = str(e)
        except Exception as e:      # noqa: BLE001 - never leave the screen stuck on "printing"
            msg = "Something went wrong. Please tell the owner."
            detail = repr(e)
        with self.lock:
            if job is not None and job != self._job:
                return                          # the watchdog released the screen, or a new customer is here: do not touch it
            self.printing_since = None
            if ok:
                self.state = "done"
                self.ai_source = None                  # AI Photo Fun: no more tries after printing, drop the camera photo
                self.last_print_ok = True
                self.done_at = self.clock()
            else:
                self.error = msg
                self.last_error_detail = detail
                if getattr(self, "paid", 0):
                    self.coin.give_back(self.paid)       # customer was not served: credit back
                    self.paid = 0
                self.state = "review"                     # photo kept so they can try again
            self._touch()

    def _year_job(self, photo, cal, job):
        """Whole-year calendar: draw the big colour page, keep it (RAM only) for the screen and the phone copy."""
        s = self.settings.get()
        msg = detail = ""
        try:
            page = calendar_art.render_year_page(photo, cal["year"], name=s["event_name"] or s["business_name"], design=cal.get("design", "classic"))
            full = calendar_art.jpeg_bytes(page, copy_share.CAL_MAX_BYTES)
            small = calendar_art.preview_jpeg(page)
        except Exception as e:      # noqa: BLE001 - never leave the screen stuck on "printing"
            full = small = None
            msg, detail = "Something went wrong. Please tell the owner.", repr(e)
        with self.lock:
            if job is not None and job != self._job:
                return                          # the customer left, or the watchdog released the screen
            self.printing_since = None
            if full is not None:
                self.cal_jpg, self.cal_preview = full, small
                self.state = "done"
                self.last_print_ok = True
                self.done_at = self.clock()
                self.counters.bump("prints")
            else:
                self.error = msg
                self.last_error_detail = detail
                if getattr(self, "paid", 0):
                    self.coin.give_back(self.paid)
                    self.paid = 0
                self.state = "review"
            self._touch()

    def _cal_copy_bytes(self, cal, frames, s) -> bytes:
        """The colour calendar for the phone: the made page (year) or drawn now from the photos (month, twelve)."""
        name = s["event_name"] or s["business_name"]
        if cal["kind"] == "year":
            if self.cal_jpg:
                return self.cal_jpg
            page = calendar_art.render_year_page(frames[0], cal["year"], name=name, design=cal.get("design", "classic"))
        elif cal["kind"] == "month":
            page = calendar_art.render_month_page(frames[0], cal["year"], cal["month"], name=name, design=cal.get("design", "classic"))
        else:
            page = calendar_art.render_sheet(frames, cal["year"], name=name, design=cal.get("design", "classic"))
        return calendar_art.jpeg_bytes(page, copy_share.CAL_MAX_BYTES)

    def _save_turn(self, mode, printed, slots, pics, plain=False) -> None:
        """Owner's choice: keep this served turn on the PC's drive (Admin > Storage). The pictures are encoded in the
        saver's own thread; nothing happens when saving is off or this booth type has 0%."""
        if mode not in self.saver.active_modes():
            return
        pics = [p.copy() for p in pics if p is not None]
        if not pics:
            return
        files = []
        if mode == "friendship":
            files.append(("photo", "jpg", lambda: _jpeg(pics[0])))
            if printed is not None:
                files.append(("receipt", "jpg", lambda: copy_share.receipt_jpeg(printed, slots, pics)))
        elif mode == "event":
            if printed is not None:
                files.append(("strip", "jpg", lambda: copy_share.receipt_jpeg(printed, slots, pics)))
            if len(pics) >= 2:
                files.append(("gif", "gif", lambda: copy_share.make_gif(pics)))
            files.extend((f"photo{i + 1}", "jpg", (lambda p=p: _jpeg(p))) for i, p in enumerate(pics))
        elif mode == "aifun":
            files.append(("photo" if plain else "ai", "jpg", lambda: _jpeg(pics[0])))
            if printed is not None:
                files.append(("print", "jpg", lambda: copy_share.receipt_jpeg(printed, slots, pics)))
        self.saver.save(mode, files)

    def unstick_printing(self, max_seconds: float) -> bool:
        """Watchdog: the screen has said "printing" for too long (the printer never answered).
        Put the customer back on the review screen with the usual printer error. Returns True if it did."""
        with self.lock:
            if self.state != "printing" or self.printing_since is None:
                return False
            if self.clock() - self.printing_since < max_seconds:
                return False
            self._job += 1                      # whatever the stuck job does later is ignored
            self.printing_since = None
            self.error = "Printer problem. Please tell the owner."
            self.last_error_detail = "the printer did not answer in time (watchdog released the screen)"
            if getattr(self, "paid", 0):
                self.coin.give_back(self.paid)
                self.paid = 0
            self.state = "review"
            self._touch()
            return True

    @staticmethod
    def _ai_log_words(pick) -> str:
        """The pick in the owner's log (memory only). A typed idea is shown so the owner can see what was asked."""
        if "idea" in pick:
            return ("Own idea: " + pick["idea"]["desc"])[:80]
        return aifun_mod.pick_name(pick)

    def _ai_tagline(self) -> str:
        """Printed under the AI picture: the look's name, or e.g. "Astronaut with a Hammer, Outer space".
        A typed idea is never printed (only "AI Photo Fun")."""
        p = self.ai_pick
        if not self.ai_plain and "look" in p:
            return p["look"]["label"][:60]
        if self.ai_plain or not all(k in p for k in ("scene", "character", "prop")):
            return "AI Photo Fun"
        return f'{p["character"]["label"]} with {p["prop"]["label"]}, {p["scene"]["label"]}'[:60]

    def make_copy(self) -> str:
        """Customer opted in: build the soft-colour copy; returns the link token."""
        s = self.settings.get()
        with self.lock:
            if not s["copy_enabled"]:
                raise BoothError("Digital copy is off")
            if self.mode == "aifun" and self.state == "review" and self.photo is not None:
                # AI Photo Fun: "scan the QR" instead of (or before) printing. The turn is served, so no refund.
                self._save_turn("aifun", None, None, [self.photo.copy()], plain=self.ai_plain)
                self.state = "done"
                self.done_at = self.clock()
                self.paid = 0
                self.ai_source = None
            event = self.mode == "event"
            if self.state != "done" or (self.photo is None and not (event and any(self.frames))):
                raise BoothError("Not now")
            if self.token and self.copy.exists(self.token):
                return self.token
            photo = self.photo.copy() if self.photo is not None else None
            frames = [f.copy() for f in self.frames if f is not None] if event else []
            printed = self.printed
            cal = dict(self.cal) if self.cal else None
            want = (s["copy_photo"], s["copy_gif"], s["copy_receipt"], s["copy_receipt_gif"])
        pics = frames or ([photo] if photo is not None else [])
        multi = len(pics) >= 2
        main = pics[0]
        files: dict = {}
        if cal:
            # Calendar types: the colour calendar is the copy (plus the plain photo for month / twelve if the owner offers it)
            files["cal"] = self._cal_copy_bytes(cal, frames, s)
            if want[0] and cal["kind"] != "year":
                files["jpeg"] = copy_share.soften(main)
            token = self.copy.add(**files)
            self.copy.set_window(token, s["copy_seconds"])
            with self.lock:
                self.token = token
                self.copy_at = self.clock()
                self.counters.bump("copies")
                self._touch()
            return token
        if want[0]:
            files["jpeg"] = copy_share.soften(main)
        if want[1] and multi:
            files["gif"] = copy_share.make_gif(pics)
        if printed is not None:
            if want[2]:
                files["rjpg"] = copy_share.receipt_jpeg(printed[0], printed[1], pics)
            if want[3] and multi:
                files["rgif"] = copy_share.receipt_gif(printed[0], printed[1], pics)
        if not files:
            raise BoothError("Nothing to share: turn on a copy type in the Digital copy tab")
        token = self.copy.add(**files)
        self.copy.set_window(token, s["copy_seconds"])
        with self.lock:
            self.token = token
            self.copy_at = self.clock()
            self.counters.bump("copies")
            self._touch()
        return token

    def _copy_window(self, s) -> int:
        """Seconds the phone link and the QR screen last for this turn."""
        return s["video_qr_seconds"] if self.mode == "video" else s["copy_seconds"]

    def copy_url(self) -> str | None:
        s = self.settings.get()
        if not self.token:
            return None
        if self.mode == "video":
            return f"http://{s['hotspot_ip']}:{s['copy_port']}/v/{self.token}" if self.videos.exists(self.token) else None
        if not self.copy.exists(self.token):
            return None
        return f"http://{s['hotspot_ip']}:{s['copy_port']}/c/{self.token}"

    def frame_image(self, i: int):
        with self.lock:
            if self.mode != "event" or not (0 <= i < len(self.frames)) or self.frames[i] is None:
                return None
            return self.frames[i].copy()

    def sim_receipt_png(self):
        with self.lock:
            return self.sim_png

    def wifi_text(self) -> str:
        s = self.settings.get()
        if s["hotspot_password"]:
            return qr_mod.wifi_payload(s["hotspot_ssid"], s["hotspot_password"], "WPA")
        return qr_mod.wifi_payload(s["hotspot_ssid"], "", "nopass")

    def end(self):
        """Customer finished (or walked away): wipe everything about them."""
        with self.lock:
            if self.token:
                self.copy.revoke(self.token)
                self.videos.revoke(self.token)
            if self.pay and self.pay.get("ref"):
                self.qrpay.cancel(self.pay["ref"])      # still watched until it expires: a late payment becomes credit
            # coin paid but never printed: refund as credit
            if self.state in ACTIVE_STATES and getattr(self, "paid", 0):
                self.coin.give_back(self.paid)
            self.paid = 0
            self._reset()

    def tick(self):
        """Called about once a second by the server. The AI waiting screen never ends the turn by itself."""
        s = self.settings.get()
        gave_up = False
        with self.lock:
            now = self.clock()
            if self.state == "pay":
                self._pay_tick(s, now)
            elif self.state == "look_wait":
                self._look_tick(s, now)                 # gives up after the AI timeout: the booth's own look is used
            elif self.state == "ai_wait":
                if self.ai_started is not None and now - self.ai_started > s["aifun_timeout"] + 10:
                    self.ai_gave_up = self._ai_job      # a late picture is still shown if the customer is on this screen
                    self.ai_started = None
                    self.ai_error = f"The AI took longer than {s['aifun_timeout']} seconds this time."
                    self.aifun_error = "no answer in time (booth gave up waiting)"
                    self.state = "ai_fail"
                    self._touch()
                    gave_up = True
            elif self.state == "video_save":
                if self.video_since is not None and now - self.video_since > VIDEO_SAVE_MAX:
                    self._video_job += 1            # the late result is dropped
                    self.state, self.video_since = "video", None
                    self.error = "Saving the video took too long. Please record it again."
                    self.video_error = "saving the video took too long"
                    self._touch()
            elif self.state in ACTIVE_STATES and now - self.last_touch > (
                    max(s["idle_seconds"], AI_FAIL_IDLE) if self.state == "ai_fail" else s["idle_seconds"]):
                self.end()
            elif self.state == "done" and self.token and self.copy_at is not None and \
                    now - self.copy_at > self._copy_window(s):
                self.end()                              # the phone window is over: clear the photo, free the kiosk
            elif self.state == "done" and self.done_at is not None and \
                    now - self.done_at > DONE_WIPE:
                self.end()
            elif self.state == "done" and self.photo is not None and not s["copy_enabled"]:
                self.photo = self.photo_full = None                      # no copy wanted: drop photo right away
                self.ai_source = None
            elif self.state == "done" and self.mode == "event" and any(self.frames) and not s["copy_enabled"]:
                self.frames, self.frames_raw, self.frames_stk, self.frames_alpha = [], [], [], []   # no copy wanted: wipe the pictures at once
                self.frames_full, self.frames_view, self.frames_ai = [], [], []
                self.strip_cache = None
        if gave_up:
            self._note("ai_fail", f"AI Photo Fun: no answer within {s['aifun_timeout']} s; the customer saw the Try again screen")
        try:
            self.qrpay.check_due(self._qr_gateway)     # unpaid QR codes are watched even when QR payment was turned off
        except Exception:      # noqa: BLE001 - the payment check never stops the booth
            pass
        self.preview.reap()
        self.preview.tick()                   # a camera that went black or stopped is restarted by itself
        try:
            self.saver.maybe_clean()          # saved files past their keep-for days (every few minutes, only when saving is on)
        except Exception:      # noqa: BLE001 - saving never stops the booth
            pass
        self.ai_online()                      # keeps the internet check fresh for the screens

    # -- QR Ph (cashless) payment ---------------------------------------------
    def qr_ready(self, s=None) -> bool:
        """QR payment is turned on, customers must pay, and the chosen service is set up."""
        s = s or self.settings.get()
        if not (s["qr_enabled"] and s["require_coin"]):
            return False
        return s["qr_provider"] == "simulate" or self.qr_key.has_key()

    def qr_online(self, s=None) -> bool:
        """The QR service can be reached (checked in the background every 20 s, so screens never wait)."""
        s = s or self.settings.get()
        if not self.qr_ready(s):
            return False
        if s["qr_provider"] == "simulate" or self.qr_base_url:
            return True
        n = self._qr_net
        if not n["busy"] and time.monotonic() - n["t"] > 20:
            n["busy"] = True

            def run():
                try:
                    n["ok"] = bool(self.net_probe(qrpay_mod.HOST))
                except Exception:      # noqa: BLE001
                    n["ok"] = False
                n["t"], n["busy"] = time.monotonic(), False
            threading.Thread(target=run, daemon=True).start()
        return bool(n["ok"])

    def _qr_gateway(self, service=None):
        service = service or self.settings.get()["qr_provider"]
        if service == "simulate":
            return self.qrpay.sim
        if service == "paymongo" and self.qr_key.has_key():
            return qrpay_mod.PayMongo(self.qr_key.get(), self.qr_base_url)
        return None

    def pay_qr(self, mode=None):
        """The customer tapped Start (or a tile) without enough credit: make a QR code for the rest of the price."""
        s = self.settings.get()
        with self.lock:
            if self.state != "idle":
                raise BoothError("Booth is busy")
            if not self.qr_ready(s):
                raise BoothError("QR payment is off")
            mode = self._mode_ok(mode, s)
            price = self.price_for(mode, s)
            amount = price - self.coin.state()["credit"]
            if amount <= 0:
                raise BoothError("You have enough credit. Tap Start.")
            if not self.qr_online(s):
                raise BoothError("QR payment is not available right now. Please use coins or tell the owner.")
            gw = self._qr_gateway()
            if gw is None:
                raise BoothError("QR payment is not set up. Please tell the owner.")
            self._reset()
            self.state = "pay"
            self._pay_job += 1
            job = self._pay_job
            self.pay = {"status": "making", "amount": amount, "ref": None, "png": None, "test": False,
                        "until": None, "paid_at": None, "since": self.clock(), "mode": mode, "price": price}
            self.error = ""
            self._touch()
        try:                                           # made without the booth lock: PayMongo can take a few seconds
            ch = self.qrpay.create(gw, amount, "Photo booth turn", s["qr_expiry_seconds"])
        except qrpay_mod.PayError as e:
            self.qr_error = str(e)
            self._note("qr_fail", f"QR payment: the QR code could not be made ({str(e)[:150]})")
            with self.lock:
                if self.state == "pay" and job == self._pay_job:
                    self._reset()
            raise BoothError("The QR code could not be made right now. Please use coins or try again.") from None
        with self.lock:
            if self.state != "pay" or job != self._pay_job or not self.pay:
                return                                 # the customer left while it was being made: it is still watched
            self.qr_error = ""
            self.pay.update(status="waiting", ref=ch.ref, png=ch.png, test=ch.test, until=self.clock() + ch.expiry)
            self.qrpay.focus = ch.ref
            self._touch()

    def _qr_paid(self, ref, pesos):
        """The ledger says this QR code was paid (called once per payment): it becomes booth credit."""
        here = False
        with self.lock:
            self.coin.give_back(int(pesos))
            if self.state == "pay" and self.pay and self.pay.get("ref") == ref and self.pay["status"] in ("waiting", "expired"):
                self.pay["status"] = "paid"
                self.pay["paid_at"] = self.clock()
                self._touch()
                here = True
        self._note("qr_paid", f"QR payment of P{pesos} received" + ("" if here else
                   " after the customer left the QR screen; it was added as booth credit (tap Start to use it)"))

    def _pay_tick(self, s, now):
        """Caller holds the lock and the booth is on the QR screen."""
        p = self.pay
        if not p:
            self._reset()
            return
        if p["status"] == "making":
            if now - p["since"] > MAKING_MAX:
                self._reset()
            return
        if p["status"] == "waiting":
            if self.coin.state()["credit"] >= p.get("price", s["price_pesos"]):     # coins went in meanwhile
                p["status"], p["paid_at"] = "paid", now
            elif p["ref"] and self.qrpay.status_of(p["ref"]) in ("expired", "check"):
                p["status"], p["expired_at"] = "expired", now
            elif p["until"] is not None and now > p["until"]:
                p["status"], p["expired_at"] = "expired", now
                self.qrpay.check_due(self._qr_gateway, force=p["ref"])  # one more look: it may have just been paid
        elif p["status"] == "paid":
            if now - p["paid_at"] >= PAID_SHOW:
                try:
                    self.pay_continue()
                except BoothError:
                    self._reset()                       # the credit stays on the booth; the start screen shows it
        elif p["status"] == "expired" and now - p.get("expired_at", now) > EXPIRED_SHOW:
            self.end()

    def pay_continue(self):
        """Paid: start the turn with the credit (the same way as coins)."""
        with self.lock:
            if self.state != "pay" or not self.pay or self.pay["status"] != "paid":
                raise BoothError("Not now")
            self.qrpay.cancel(self.pay.get("ref"))
            mode = self.pay.get("mode")
            self.pay = None
            self.state = "idle"
            self.start(mode)

    def pay_cancel(self):
        """Back to the start screen. The code is still watched until it expires; a late payment becomes credit."""
        with self.lock:
            if self.state != "pay":
                raise BoothError("Not now")
            self.end()

    def pay_png(self):
        with self.lock:
            return self.pay["png"] if self.state == "pay" and self.pay else None

    def qr_simulate_paid(self) -> int:
        """Owner's test button: the QR on the screen (or the newest unpaid test code) is marked paid.
        Refused for a LIVE PayMongo code."""
        with self.lock:
            ref = self.pay.get("ref") if self.state == "pay" and self.pay else None
        if not ref:
            refs = self.qrpay.pending_refs()
            ref = refs[-1] if refs else None
        if not ref:
            raise ValueError("There is no unpaid QR code. Tap Start on the booth screen first, so it shows a QR code.")
        try:
            return self.qrpay.simulate_paid(ref)
        except qrpay_mod.PayError as e:
            raise ValueError(str(e)) from None

    # -- idle screen robot ------------------------------------------------
    def robot_wanted(self, s=None) -> bool:
        """The robot looks at the camera: idle screen with the robot on, or the owner's live preview is open."""
        s = s or self.settings.get()
        return (bool(s["robot_idle"]) and self.state == "idle") or self.clock() < self.robot_tune_until

    def robot_step(self, sensitivity=None) -> dict:
        """One look for the idle robot (the server calls this about 5 times a second). Uses the same camera
        picture as the live view; a black or missing picture is simply skipped, so the camera's own
        black-screen restart keeps working."""
        s = self.settings.get()
        img = None
        if self.robot_wanted(s):
            try:
                fr = self.preview.frame()
                if not camera_mod.is_dead_black(fr):
                    img = fr
            except camera_mod.CameraError:
                img = None
        sens = s["robot_sensitivity"] if sensitivity is None else sensitivity
        return self.robot.step(img, sens, robot_mod.greet_lines(s))

    def robot_public(self) -> dict:
        s = self.settings.get()
        out = self.robot.public()
        out["on"] = bool(s["robot_idle"])
        return out

    def idle_ping(self):
        """UI activity during a session (e.g. countdown running)."""
        with self.lock:
            self._touch()

    def close(self):
        self.preview.close()
        try:
            self.coin.stop()
        except Exception:      # noqa: BLE001
            pass
