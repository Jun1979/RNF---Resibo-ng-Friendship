"""Online looks inside the booth (photo strip and magazine cover): the turn logic that sits on top of ailook.py.

Booth inherits OnlineLook. Only the photo-strip booth type (event) uses it; the Friendship Receipt, AI Photo Fun and
Video Guestbook are unchanged.

A turn is online only when the owner picked Online, the way to pay is set up (own key, or credit server address and
booth code), today's online-look limit is not used up and the AI host answers. Otherwise the turn is an ordinary
offline turn with the booth's own backgrounds, frames and covers, so a booth with no internet never stops.

Online turn: no background, frame or cover is laid on the photos and no stickers are offered (the AI redraws the whole
picture). The customer picks a look, takes the photos, then waits on the "look_wait" screen while the AI makes one
picture per photo (all at the same time). If any picture fails, the whole strip gets the offline look and the customer
may try the AI again while tries are left. Photos and AI pictures stay in RAM only, like every other photo.
"""
from __future__ import annotations

import collections
import concurrent.futures
import datetime as dt
import threading
import time

import ailook
import aifun as aifun_mod
import supplier as supplier_mod
import event as event_mod
import vision as vision_mod

LOOK_GIVE_UP_EXTRA = 25         # seconds past the AI timeout before the booth stops waiting (credit server + slack)
FALLBACK_MSG = "The AI picture did not work this time, so the booth's own look is used."
NO_TRIES_MSG = "No more AI tries for this strip."


# AI looks cost one paid AI picture per photo but the customer pays once, so they are only for layouts with this many photos.
ONLINE_MAX_FRAMES = 1

class OnlineLook:
    """Mixed into Booth. Needs: settings, lock, clock, rng, dir, template, frames*, bg, pframe, state, mode, journal."""

    # -- set up (called from Booth.__init__) ------------------------------
    def _look_init(self, key_backup_dir):
        self.look_token = ailook.TokenStore(self.dir / "credit_token.json", key_backup_dir)
        self.look_limit = vision_mod.DailyLimit(self.dir / "look_usage.json")
        self.relay_url_test = None                     # tests point this at a local fake credit server (http allowed)
        self.look_log = collections.deque(maxlen=20)   # recent online-look pictures (time, ok, seconds, look, error); no photos
        self.look_owner_error = ""                     # last online-look problem, owner only
        self.look_credits = None                       # credits left, last told by the credit server
        self._look_net = {"ok": None, "t": 0.0, "busy": False, "host": ""}

    def _look_reset(self):
        self.online = False             # this turn uses the AI looks
        self.look_id = ""               # the look the customer picked ("l:<name>")
        self.frames_ai = []             # one AI picture per frame (None = not made), RAM only
        self.look_started = None        # when the AI pictures were asked for (clock)
        self.look_error = ""            # message for the customer when the AI failed (the offline look is used)
        self.look_tries = 0             # AI rounds asked for this turn
        self.look_fallback = False      # the AI failed: this strip now uses the booth's own look
        self.look_dark = 0              # online photos this turn that were too dark or blank to send
        self._look_job = getattr(self, "_look_job", 0) + 1     # an AI answer that comes after the turn ended is ignored

    # -- can this turn be online? -----------------------------------------
    def look_pay_ready(self, s=None) -> bool:
        """Online is picked and the way to pay is set up (no internet check)."""
        s = s or self.settings.get()
        if s["picture_mode"] != "online":
            return False
        if s["online_pay"] == "credits":
            return bool((self.relay_url_test or s["relay_url"]) and self.look_token.has())
        if s["aifun_provider"] == "mock":
            return True
        return self.aifun_key.has_key(s["aifun_provider"]) and self.ai_load_ok()

    def look_limit_ok(self, s=None, need: int = 1) -> bool:
        s = s or self.settings.get()
        lim = s["look_daily_limit"]
        return not lim or self.look_limit.today() + need <= lim

    def look_host(self, s=None) -> str:
        s = s or self.settings.get()
        if s["online_pay"] == "credits":
            return ailook.relay_host(s["relay_url"])
        return aifun_mod.HOSTS.get(s["aifun_provider"], "")

    def look_reachable(self, s=None) -> bool:
        """The AI host answers (checked in the background every 20 s; screens never wait for it)."""
        s = s or self.settings.get()
        if s["online_pay"] == "credits":
            if self.relay_url_test:
                return True
        elif s["aifun_provider"] == "mock" or self.aifun_base_url:
            return True
        elif self.supplier.active():
            return not self.supplier.error          # only the supplier server needs to be reachable
        host = self.look_host(s)
        if not host:
            return False
        n = self._look_net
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

    def look_usable(self, s=None) -> bool:
        s = s or self.settings.get()
        return self.look_pay_ready(s) and self.look_limit_ok(s) and self.look_reachable(s)

    def look_why_offline(self, s=None) -> str:
        """Owner's words: why turns are offline right now ('' when online works)."""
        s = s or self.settings.get()
        if s["picture_mode"] != "online":
            return "Offline is picked: the booth's own backgrounds, frames and covers are used."
        if not self.look_pay_ready(s):
            if s["online_pay"] == "credits":
                return "Online is picked, but the credit server address or this booth's code is missing. Ask your booth supplier."
            if self.aifun_key.has_key(s["aifun_provider"]) and not self.ai_load_ok():
                return "The AI load is used up, so the booth's own look is used. Ask your booth supplier to add load."
            return "Online is picked, but there is no API key for the AI service (Admin > AI Photo Fun)."
        if not self.look_limit_ok(s):
            return "Today's online pictures are used up, so the booth's own look is used until tomorrow."
        if not self.look_reachable(s):
            return "The AI cannot be reached right now (no internet?), so the booth's own look is used."
        return ""

    # -- the customer's turn ----------------------------------------------
    def _look_begin(self, s, tpl):
        """set_template: decide once whether this strip is online. Caller holds the lock."""
        self._look_reset()
        self.frames_ai = [None] * tpl["frames"]
        if s["picture_mode"] == "online" and tpl["frames"] > ONLINE_MAX_FRAMES:
            # A strip with several photos is one payment but one paid AI picture per photo, so it would lose money:
            # the AI looks are only for single-photo layouts. Several photos always use the booth's own look.
            self._note("look_offline", "Online look not used: this layout has several photos (AI looks are for single-photo layouts).")
        elif self.look_usable(s):
            self.online = True
            self.bg = "none"
            self.pframe = "none"
            self.look_id = ailook.start_look(s, self.is_magazine(tpl), self.rng)
            if not self.look_id:                       # every look switched off: offline turn
                self.online = False
        elif s["picture_mode"] == "online":
            self._note("look_offline", f"Online look not used for this strip: {self.look_why_offline(s)}")

    def look_active(self) -> bool:
        """The AI looks are in use for this strip right now (not fallen back to the offline look)."""
        return self.mode == "event" and self.online and not self.look_fallback

    def look_items(self, s=None) -> list:
        s = s or self.settings.get()
        return ailook.items(s, self.is_magazine())

    def set_look(self, look_id):
        """The customer picked a look. On the review screen the AI makes the pictures again (uses a try)."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "event" or not self.online or self.state not in ("shoot", "review"):
                raise self._fail("Not now")
            look_id = str(look_id)
            if look_id not in {lk["id"] for lk in self.look_items(s)}:
                raise self._fail("That look is not available")
            if self.state == "review":
                if self.look_tries >= 1 + s["retakes"]:
                    raise self._fail(NO_TRIES_MSG)
                self.look_id = look_id
                self._look_go_online()
                self._start_looks(s, list(range(len(self.frames))), count_try=True)
            else:
                self.look_id = look_id
            self._touch()

    def look_retry(self):
        """The AI failed and the strip shows the offline look: try the AI again with the same look."""
        s = self.settings.get()
        with self.lock:
            if self.mode != "event" or not self.online or not self.look_fallback or self.state != "review":
                raise self._fail("Not now")
            if self.look_tries >= 1 + s["retakes"]:
                raise self._fail(NO_TRIES_MSG)
            self._look_go_online()
            self._start_looks(s, list(range(len(self.frames))), count_try=True)
            self._touch()

    def _look_go_online(self):
        """Back from the offline look to the AI look: no background, frame or cover on the photos. Caller holds the lock."""
        self.look_fallback = False
        self.look_error = ""
        self.bg = "none"
        self.pframe = "none"
        self.frames_ai = [None] * len(self.frames)

    def _look_capture_check(self, src, s) -> bool:
        """Online strip: a black or blank camera photo is not kept (the AI would invent people). True = keep it."""
        if not self.look_active():
            return True
        why = aifun_mod.dark_reason(src, s["aifun_min_brightness"], s["aifun_min_detail"])
        if not why:
            self.look_dark = 0
            return True
        self.look_dark += 1
        self.error = ("The camera did not catch you. Let's take the photo again: face the light and stand in front of "
                      "the camera." if self.look_dark < 3 else "The camera is still not giving a picture. Please tell the owner.")
        self.look_owner_error = f"camera photo {why}, so it was not kept for the AI"
        self._touch()
        return False

    def _look_after_frames(self, s):
        """All photos are taken. Caller holds the lock. True = the AI was asked (state look_wait)."""
        if not self.look_active():
            return False
        todo = [i for i, f in enumerate(self.frames_ai) if f is None]
        if not todo:
            return False
        first = self.look_tries == 0
        self._start_looks(s, todo, count_try=first)
        return self.state == "look_wait"

    def _start_looks(self, s, idx, count_try):
        """Ask the AI for the pictures of frames `idx`. Caller holds the lock. On any problem the strip gets the
        offline look and the review screen comes up."""
        if not self.look_reachable(s) or not self.look_pay_ready(s):
            self._look_fallback_now(s, "the AI cannot be reached or is not set up, so the offline look was used")
            return
        if not self.look_limit_ok(s, len(idx)):
            self._look_fallback_now(s, "today's online-look limit is reached, so the offline look was used")
            return
        for _ in idx:
            self.look_limit.take(s["look_daily_limit"])
        if count_try:
            self.look_tries += 1
        look = ailook.BY_ID.get(self.look_id) or self.look_items(s)[0]
        self.look_id = look["id"]
        self.look_error = ""
        self.look_started = self.clock()
        self.state = "look_wait"
        self._look_job += 1
        job = self._look_job
        jobs = []
        for i in idx:
            aspect = event_mod.frame_aspect(self.template, i)
            jobs.append((i, self.frames_raw[i].copy(), ailook.build_prompt(look, s, None, aspect), aspect))
        pay = s["online_pay"]
        prov = s["aifun_provider"]
        model = (aifun_mod.pick_openai_model(s["aifun_model"], self.aifun_openai_models) if prov == "openai"
                 else s["aifun_model"])
        args = dict(kind=look["kind"], pay=pay, timeout=float(s["aifun_timeout"]), provider=prov,
                    key=self.aifun_key.get(prov) if pay == "own_key" and prov != "mock" else "",
                    model=model, quality=s["aifun_quality"], size=s["aifun_gemini_size"], base_url=self.aifun_base_url,
                    relay_url=self.relay_url_test or s["relay_url"],
                    token=self.look_token.get() if pay == "credits" else "", label=look["name"])

        def one(j):
            i, src, prompt, aspect = j
            with supplier_mod.part("look"):
                return i, ailook.make(src, prompt, aspect=aspect, **args)

        def work():
            results = {}
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(ailook.WORKERS, len(jobs))) as ex:
                    for i, res in ex.map(one, jobs):
                        results[i] = res
            except Exception as e:      # noqa: BLE001 - make never raises, but the customer must never be left waiting
                for i, *_ in jobs:
                    results.setdefault(i, ailook.Result(None, f"unexpected problem ({type(e).__name__})"))
            self._looks_done(job, results, look)
        if self.sync_print:
            self._look_after = work                    # tests run it with run_looks_now()
        else:
            threading.Thread(target=work, daemon=True).start()

    def run_looks_now(self):
        """Tests: run the waiting online-look job inline."""
        fn, self._look_after = getattr(self, "_look_after", None), None
        if fn:
            fn()

    def _looks_done(self, job, results, look):
        s = self.settings.get()
        ok = bool(results) and all(r.image is not None for r in results.values())
        with self.lock:
            current = job == self._look_job and self.state == "look_wait"
            if current:
                self.look_started = None
                if ok:
                    for i, r in results.items():
                        self.frames_ai[i] = r.image
                        self.frames_full[i] = r.image
                        self.frames_alpha[i] = None
                        self.frames_view[i] = (1.0, 0.5, 0.5)     # the AI picture already has the frame's shape: show all of it
                        self.frames[i] = self._view(i)
                    self.strip_cache = None
                    self.state = "review"
                else:
                    self._look_fallback_now(s, "")
                self._touch()
            for r in results.values():
                if r.credits is not None:
                    self.look_credits = r.credits
        errs = sorted({str(r.error) for r in results.values() if r.error})
        err = "; ".join(errs)[:200]
        if ok and not current:
            err = "the pictures came after the customer left or the booth stopped waiting (billed, not shown)"
        try:
            for i, r in sorted(results.items()):
                self.look_log.appendleft({"at": dt.datetime.now().strftime("%d %b %H:%M:%S"),
                                          "ok": r.image is not None and current and ok, "seconds": r.seconds,
                                          "look": look["name"], "photo": i + 1, "error": str(r.error)[:200]})
            self.counters.bump("look_ok" if ok else "look_fail")
        except Exception:      # noqa: BLE001 - a full disk must not leave the customer waiting
            pass
        if not ok:
            self.look_owner_error = err or "no picture"
            self._note("look_fail", f"Online look: no picture ({self.look_owner_error[:150]}); the booth's own look was used")
        elif not current:
            self.look_owner_error = err
            self._note("look_late", f"Online look: {err}")
        else:
            self.look_owner_error = ""

    def _look_fallback_now(self, s, why):
        """The AI did not work: the whole strip gets the booth's own look (the owner's default background and frame,
        a random cover on the magazine layout). Caller holds the lock."""
        self.look_fallback = True
        self.look_started = None
        self.look_error = FALLBACK_MSG
        self.frames_ai = [None] * len(self.frames)
        self.bg = self._start_bg(s)
        self.pframe = self._start_frame(s, self.template)
        for i, raw in enumerate(self.frames_raw):
            if raw is None:
                continue
            self.frames_view[i] = (1.0, 0.5, event_mod.FIT_CENTER_Y)
            self.frames_alpha[i] = None
            try:
                self.frames[i] = self._render_frame(i)
            except Exception:      # noqa: BLE001 - a background that cannot be made never loses the photo
                self.bg = "none"
                self.frames_alpha[i] = None
                self.frames[i] = self._render_frame(i)
        self.strip_cache = None
        self.state = "review" if all(f is not None for f in self.frames) else "shoot"
        if why:
            self.look_owner_error = why
            self._note("look_offline", f"Online look: {why}")

    def _look_retake(self, index):
        """Retake one photo of an online strip: its AI picture is made again after the new photo. Caller holds the lock."""
        if index < len(self.frames_ai):
            self.frames_ai[index] = None

    def _look_tick(self, s, now) -> bool:
        """look_wait screen: give up after the AI timeout and use the offline look. True = gave up."""
        if self.look_started is None or now - self.look_started <= s["aifun_timeout"] + LOOK_GIVE_UP_EXTRA:
            return False
        self._look_job += 1                            # a late answer is ignored (it is still billed)
        self._look_fallback_now(s, f"no answer within {s['aifun_timeout']} s, so the offline look was used")
        self._touch()
        return True

    def look_public(self, s) -> dict:
        lk = ailook.BY_ID.get(self.look_id)
        return {"on": self.look_active(), "online": self.online, "look": self.look_id,
                "look_name": lk["name"] if lk else "", "error": self.look_error, "fallback": self.look_fallback,
                "tries_left": max(0, 1 + s["retakes"] - self.look_tries),
                "waited": int(self.clock() - self.look_started) if self.look_started is not None and self.state == "look_wait" else 0,
                "timeout": s["aifun_timeout"],
                "count": len(self.look_items(s)) if self.online else 0}

    def look_privacy(self, s) -> str:
        if s["picture_mode"] != "online" or not self.look_usable(s):
            return ""
        if s["online_pay"] == "credits":
            where = "the booth's online picture service, which asks an AI service to make the pictures"
        else:
            where = aifun_mod.PROVIDER_LABEL.get(s["aifun_provider"], "an AI service")
        return (f"Photo strip: your photos are sent over the internet to {where} so the AI can make the pictures. "
                "They are not kept on this booth after your turn, and the service handles them under its own terms.")

    def look_info(self, s) -> dict:
        """Owner's view (Admin > Online / Offline). Never holds a key or the booth code."""
        return {"usable": self.look_usable(s), "why": self.look_why_offline(s), "today": self.look_limit.today(),
                "pay_ready": self.look_pay_ready(s), "has_token": self.look_token.has(),
                "token_end": self.look_token.ends_with(), "credits": self.look_credits,
                "error": self.look_owner_error, "log": list(self.look_log),
                "price": ailook.price_text(s, 1), "price4": ailook.price_text(s, 4),
                "provider": aifun_mod.PROVIDER_LABEL.get(s["aifun_provider"], s["aifun_provider"]),
                "has_key": s["aifun_provider"] == "mock" or self.aifun_key.has_key(s["aifun_provider"]),
                "looks": [{"id": lk["id"], "name": lk["name"], "group": lk["group"], "kind": lk["kind"],
                           "desc": ailook.desc_of(lk, s), "builtin": lk["desc"],
                           "edited": lk["name"] in (s["look_prompts"] or {}), "off": lk["name"] in (s["look_off"] or [])}
                          for lk in ailook.LOOKS],
                "groups": ailook.GROUPS}
