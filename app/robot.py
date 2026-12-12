"""Robot face greeter (idle screen) and the robot buddy for solo photos.

Works fully offline. While the booth waits for a customer, the robot looks at the booth's own webcam picture
as a tiny grey picture (80 x 60) kept only in memory, to see movement in front of the booth. Nothing is saved,
printed or sent anywhere, and no face is recognised: it only notices that something moved and where.

Owner settings (Admin > Camera > Robot greeter): robot_idle, robot_buddy, robot_sensitivity, robot_theme,
robot_lines (greetings), robot_buddy_lines (what the buddy says during the countdown).
"""
from __future__ import annotations

import random
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

ART_DIR = Path(__file__).resolve().parent / "robot_art"
POSES = ("wave", "cheer", "heart")
THEMES = ("blue", "teal", "pink", "gold")
# Robot look on the screen: 1 "head" = round robot head with antenna and visor; 2 "face" = face only (glowing eyes
# and mouth on a dark screen, no head), like the shop PC robot.
STYLES = ("head", "face")
MAX_LINES = 40
LINE_MIN, LINE_MAX = 2, 90

# What the robot says when someone walks up (one picked at random, never the same twice in a row).
BUILTIN_GREET = [
    "Hi! Ready ka na for your photo?",
    "Uy, hello! Picture tayo?",
    "Welcome! Tap the screen para magsimula.",
    "Hello po! Free ang saya dito, try mo.",
    "Ang ganda ng smile mo. Picture na!",
    "Hi there! May resibo ka pa after the photo.",
    "Tara, picture! Tap mo lang ako.",
    "Oy, may bisita! Smile ka na diyan.",
    "Hello, friend! One tap lang, may souvenir ka na.",
    "Pa-picture naman tayo, please?",
    "Hi! Kasama mo ba ang barkada mo? Picture na kayo!",
    "Welcome sa booth! I promise, walang bayad ang saya.",
    "Hello! Gusto mo ng resibo ng friendship?",
    "Uy, ikaw pala! Tap the screen, let's go!",
    "Beep boop! That means hello sa robot language.",
    "Hi! Picture muna bago umalis, ha?",
]
# Added to the greetings when the robot buddy is on (solo customers may bring the robot along).
BUILTIN_GREET_BUDDY = [
    "Mag-isa ka? I can join your photo!",
    "Solo ka today? Sama ako sa picture mo!",
]
# Said when the person walks away without starting.
BUILTIN_BYE = [
    "Bye! Balik ka ha.",
    "Sige, ingat! Picture next time?",
    "Babye! Nandito lang ako.",
    "See you! Smile pa rin, ha.",
]
# What the buddy says during the countdown of a solo photo with the robot.
BUILTIN_BUDDY = [
    "Ready ka na? Smile tayo!",
    "Ako sa gilid, ikaw ang bida!",
    "Wow, bagay tayo sa picture!",
    "Say cheese! Ako rin, cheese!",
    "Best friends na tayo after this.",
    "Pose ka na, I'm ready!",
    "Ngiti lang, ako na bahala sa iba.",
    "Picture perfect tayo dito!",
]
# A receipt item for a solo photo taken with the robot buddy.
BUDDY_ITEMS = ["Robot na kasama", "Beep-boop na kaibigan", "Robot buddy (libre)", "Kasamang robot"]


def check_lines(v, name: str) -> str:
    """Validate the owner's lines (one per line). Returns the cleaned text; raises ValueError with the bad line."""
    if not isinstance(v, str):
        raise ValueError(f"{name}: must be text")
    if len(v) > 5000:
        raise ValueError(f"{name}: too long")
    lines = [" ".join(x.split()) for x in v.replace("\r", "").split("\n")]
    lines = [x for x in lines if x]
    if len(lines) > MAX_LINES:
        raise ValueError(f"{name}: at most {MAX_LINES} lines")
    for x in lines:
        if any(ord(c) < 32 for c in x):
            raise ValueError(f"{name}: control characters are not allowed")
        if not LINE_MIN <= len(x) <= LINE_MAX:
            raise ValueError(f"{name}: each line {LINE_MIN} to {LINE_MAX} letters (this one is {len(x)}: {x[:40]!r})")
    return "\n".join(lines)


def lines_of(text: str, builtin: list) -> list:
    got = [x for x in (text or "").split("\n") if x.strip()]
    return got or list(builtin)


def greet_lines(s: dict) -> list:
    own = [x for x in (s.get("robot_lines") or "").split("\n") if x.strip()]
    if own:
        return own
    return BUILTIN_GREET + (BUILTIN_GREET_BUDDY if s.get("robot_buddy") else [])


def buddy_lines(s: dict) -> list:
    return lines_of(s.get("robot_buddy_lines", ""), BUILTIN_BUDDY)


_ART: dict = {}
_ART_LOCK = threading.Lock()


def buddy_art(pose: str) -> Image.Image:
    """The robot buddy picture (RGBA, see-through background). Raises LookupError for an unknown pose."""
    if pose not in POSES:
        raise LookupError(pose)
    with _ART_LOCK:
        if pose not in _ART:
            with Image.open(ART_DIR / f"buddy_{pose}.png") as im:
                _ART[pose] = im.convert("RGBA")
        return _ART[pose].copy()


def sensitivity_limits(sens: int) -> tuple[float, float]:
    """Sensitivity 1-100 -> (grey difference that counts as a change, share of the picture that must change)."""
    k = (max(1, min(100, int(sens))) - 1) / 99.0          # 0 = least sensitive, 1 = most
    return 34.0 - 24.0 * k, 0.09 * (1 - k) + 0.006 * k


class Watcher:
    """Notices movement in front of the booth from small grey pictures. Feed it with step(picture, sensitivity).

    present:  someone is there (needs the change for 2 looks in a row; gone after LEAVE_S seconds without it).
    x, y:     where the movement is, -1..1 as the customer sees the screen (x is mirrored: the camera faces them).
    near:     0..1, how much of the picture changed (closer people fill more of it).
    seq:      goes up each time the robot should say something new (line holds the words).
    mood:     sleep | calm | greet | bye
    A person who stands perfectly still for STILL_S seconds becomes part of the background (the robot calms down;
    tapping the screen still starts). The background is relearned when nothing moves for a long time.
    """

    W, H = 80, 60
    LEAVE_S = 3.0
    STILL_S = 20.0
    GREET_AGAIN_S = 12.0         # a person who stays gets a new line every 12 s (at most 3 lines per visit)
    BYE_S = 4.0
    SLEEP_S = 90.0               # nobody for this long: the robot dozes
    COOLDOWN_S = 6.0             # someone who comes back right away is not greeted again at once

    def __init__(self, clock=time.monotonic, rng=None):
        self.clock = clock
        self.rng = rng or random.Random()
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with getattr(self, "lock", threading.Lock()):
            self.bg = None
            self.prev = None
            self.hits = 0
            self.present = False
            self.x = self.y = 0.0
            self.near = 0.0
            self.level = 0.0
            self.need = 0.0
            self.mask = None
            self.since = None               # when the current visitor arrived
            self.last_seen = None           # last look with movement
            self.last_move = None           # last look where the picture moved between two looks
            self.left_at = None
            self.greets = 0
            self.seq = 0
            self.line = ""
            self.mood = "calm"
            self.last_line = ""
            self.last_any = self.clock()    # last time anybody was there (for sleep)
            self.forced_until = None
            self.quiet_until = None         # after a customer's turn the robot does not greet the same person again
            self.absorbed = False           # the visitor stood still so long they became background
            self.paused = False             # a customer's turn is on (set by pause, cleared by the next look)
            self.quiet_s = 20.0

    # -- picture handling ---------------------------------------------------
    @classmethod
    def small(cls, img: Image.Image) -> np.ndarray:
        g = np.asarray(img.convert("L").resize((cls.W, cls.H), Image.BILINEAR), dtype=np.float32)
        # 3 x 3 box blur: webcam noise must not count as movement
        p = np.pad(g, 1, mode="edge")
        g = sum(p[dy:dy + cls.H, dx:dx + cls.W] for dy in range(3) for dx in range(3)) / 9.0
        return g - float(g.mean())            # the webcam's own brightness changes (auto exposure) do not count

    def step(self, img: Image.Image | None, sensitivity: int, lines: list, bye_lines=BUILTIN_BYE) -> dict:
        """One look at the camera picture (None = no picture this time). Returns public()."""
        now = self.clock()
        with self.lock:
            if img is not None:
                if self.paused:
                    self.paused = False
                    self.quiet_until = now + self.quiet_s
                self._look(self.small(img), sensitivity, now)
            self._update(now, lines, bye_lines)
            return self._public(now)

    def _look(self, a: np.ndarray, sens: int, now: float):
        thr, area = sensitivity_limits(sens)
        self.need = area
        if self.bg is None or self.bg.shape != a.shape:
            self.bg, self.prev, self.last_move = a.copy(), a.copy(), now
            self.level = 0.0
            self.mask = np.zeros(a.shape, bool)
            return
        if self.prev is None or self.prev.shape != a.shape:
            self.prev, self.last_move = a.copy(), now
        diff = np.abs(a - self.bg)
        mask = diff > thr
        level = float(mask.mean())
        moving = float((np.abs(a - self.prev) > thr).mean()) > area * 0.25
        self.prev = a
        if moving:
            self.last_move = now
        # background: quiet parts follow the picture quickly, changed parts very slowly (a visitor stays visible)
        self.bg = np.where(mask, self.bg * 0.995 + a * 0.005, self.bg * 0.85 + a * 0.15)
        if level > area and self.last_move is not None and now - self.last_move > self.STILL_S:
            self.bg = a.copy()                # nothing moved for a long time: that is the empty scene now
            mask = np.zeros(a.shape, bool)
            level = 0.0
            self.absorbed = True              # no "bye": nobody walked away, the robot just stops staring
            self.last_seen = None
        self.mask, self.level = mask, level
        if level > area:
            ys, xs = np.nonzero(mask)
            cx = float(xs.mean()) / (self.W - 1) * 2 - 1
            cy = float(ys.mean()) / (self.H - 1) * 2 - 1
            self.x = round(-cx, 3)            # mirrored: the robot looks toward the person, as they see the screen
            self.y = round(cy, 3)
            self.near = round(min(1.0, level / max(area * 6, 0.12)), 3)
            self.hits += 1
            if self.hits >= 2:
                self.last_seen = now
        else:
            self.hits = 0

    def _say(self, lines: list, mood: str):
        pool = [x for x in lines if x != self.last_line] or list(lines)
        if not pool:
            return
        self.line = self.rng.choice(pool)
        self.last_line = self.line
        self.seq += 1
        self.mood = mood

    def _update(self, now: float, lines: list, bye_lines: list):
        forced = self.forced_until is not None and now < self.forced_until
        seen = forced or (self.last_seen is not None and now - self.last_seen < self.LEAVE_S)
        if seen and not self.present:
            self.present = True
            self.since = now
            self.greets = 0
            back_soon = ((self.left_at is not None and now - self.left_at < self.COOLDOWN_S)
                         or (self.quiet_until is not None and now < self.quiet_until))
            if not back_soon:
                self.greets = 1
                self._say(lines, "greet")
            else:
                self.mood = "greet"
        elif seen and self.present:
            if self.greets < 3 and now - self.since > self.GREET_AGAIN_S * max(1, self.greets):
                self.greets += 1
                self._say(lines, "greet")
        elif not seen and self.present:
            self.present = False
            self.left_at = now
            self.since = None
            if self.greets and not self.absorbed:
                self._say(bye_lines, "bye")
            else:
                self.mood = "calm"
            self.absorbed = False
        elif not seen and self.mood == "bye" and self.left_at is not None and now - self.left_at > self.BYE_S:
            self.mood = "calm"
        if forced:
            self.x, self.y, self.near = 0.0, 0.0, 0.6
        if self.present:
            self.last_any = now
        elif self.mood in ("calm", "sleep"):
            self.mood = "sleep" if now - self.last_any > self.SLEEP_S else "calm"

    def _public(self, now: float) -> dict:
        return {"seen": self.present, "x": self.x if self.present else 0.0, "y": self.y if self.present else 0.0,
                "near": self.near if self.present else 0.0, "mood": self.mood, "seq": self.seq, "line": self.line,
                "since": round(now - self.since, 1) if self.since is not None else 0.0}

    def public(self) -> dict:
        with self.lock:
            return self._public(self.clock())

    def pause(self, quiet_s: float = 20.0):
        """A customer's turn started: stop looking. When the idle screen comes back, whoever is still standing
        there is looked at, but not greeted again for quiet_s seconds."""
        with self.lock:
            now = self.clock()
            self.present = False
            self.since = None
            self.hits = 0
            self.last_seen = None
            self.forced_until = None
            self.mood = "calm"
            self.line = ""
            self.quiet_s = quiet_s            # counted from the first look after the turn
            self.paused = True
            self.last_any = now
            self.prev = None                  # the stillness clock starts again when the robot looks again

    def force(self, seconds: float = 6.0):
        """Maintenance: act as if someone walked up (test greeting)."""
        with self.lock:
            self.forced_until = self.clock() + seconds

    def relearn(self):
        """Maintenance: forget the background; the next picture is the empty scene."""
        with self.lock:
            self.bg = None
            self.hits = 0
            self.last_seen = None

    def overlay(self, img: Image.Image, side: int = 320) -> Image.Image:
        """The owner's live preview: the camera picture with the changed parts in red."""
        pic = img.convert("RGB")
        pic.thumbnail((side, side), Image.BILINEAR)
        with self.lock:
            mask = None if self.mask is None else self.mask.copy()
        if mask is None or not mask.any():
            return pic
        m = Image.fromarray((mask * 150).astype(np.uint8), "L").resize(pic.size, Image.NEAREST)
        red = Image.new("RGB", pic.size, (235, 40, 60))
        return Image.composite(red, pic, m)

    def stats(self) -> dict:
        with self.lock:
            return {"level": round(self.level * 100, 2), "need": round(self.need * 100, 2), "seen": self.present}
