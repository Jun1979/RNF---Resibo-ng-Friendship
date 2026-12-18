"""RNF kiosk server (runs on the booth itself).

Serves the touch UI and the JSON API on 127.0.0.1 only. The optional colour-copy
page is a SEPARATE server (copy_share.py) bound to the booth Wi-Fi address.

Safety:
  * kiosk server listens on 127.0.0.1; Host header must be localhost
  * every POST needs  X-RNF: 1  (blocks forms posted from other web pages)
  * everything under /api/admin needs a session token (header X-RNF-Token)
    obtained with the admin PIN; 5 wrong PINs lock logins for 60 s
  * text from the admin is validated; browser output is built with textContent
  * admin settings never pass user text to a shell; the only subprocess is one
    fixed command to apply Wi-Fi hotspot settings

Run:  python3 app/kiosk.py --data /var/lib/rnf
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import artmaker  # noqa: E402
import booth as booth_mod  # noqa: E402
import camera as camera_mod  # noqa: E402
import backdrops as backdrops_mod  # noqa: E402
import chroma as chroma_mod  # noqa: E402
import blend as blend_mod  # noqa: E402
import segment as segment_mod  # noqa: E402
import photoframes as photoframes_mod  # noqa: E402
import companions as companions_mod  # noqa: E402
import copy_share  # noqa: E402
import humor as H  # noqa: E402
import humor_api  # noqa: E402
import licensing  # noqa: E402
import printer as printer_mod  # noqa: E402
import watchdog as wd  # noqa: E402
import winfirewall  # noqa: E402
import winstartup  # noqa: E402
import qr as qr_mod  # noqa: E402
import qrpay as qrpay_mod  # noqa: E402
import keyvault  # noqa: E402
import robot as robot_mod  # noqa: E402
import videoshare  # noqa: E402
import settings as settings_mod  # noqa: E402
import storage as storage_mod  # noqa: E402
from settings import Auth, Settings, validate_patch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"
STUDIO_TEST = (182, 22, 34)       # the red of many magazine covers: the blending test in Admin uses it
ASSETS = {"/assets/DMSans-var.woff2": ("DMSans-var.woff2", "font/woff2")}   # offline font for both pages
DEFAULT_PORT = 8765
MAX_BODY = 1_000_000
MAX_LOGO_BODY = 3_300_000
MAX_PAINTING_BODY = 11_000_000      # a painting file (8 MB) sent as base64 text
HOTSPOT_CMD = ["sudo", "-n", "/usr/local/sbin/rnf-hotspot-apply"]

CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")


def themes_list() -> tuple:
    d = H.HUMOR_DIR / "themes"
    return tuple(sorted(p.stem for p in d.glob("*.txt"))) if d.is_dir() else ()


def lan_ips() -> list[str]:
    """This computer's IPv4 addresses (for the colored-copy link on a normal Wi-Fi/LAN)."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:                                            # the address used to reach the outside world
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.0.2.1", 9))            # no packet is sent
            found.add(sk.getsockname()[0])
    except OSError:
        pass
    def rank(ip: str):                  # home/office Wi-Fi first; VPN-style 100.64/10 (Tailscale) last
        a, b = (int(x) for x in ip.split(".")[:2])
        home = ip.startswith("192.168.") or a == 10 or (a == 172 and 16 <= b <= 31)
        vpn = a == 100 and 64 <= b <= 127
        return (0 if home else 2 if vpn else 1, ip)
    return sorted((ip for ip in found if not ip.startswith("127.")), key=rank)


def run_hotspot_apply() -> str:
    """Ask the root helper to apply data/settings.json hotspot values. Fixed command."""
    if sys.platform != "linux":
        raise ValueError("the Wi-Fi hotspot helper only exists on the Linux booth; "
                         "on Windows, connect the phone to the same Wi-Fi as this PC")
    try:
        r = subprocess.run(HOTSPOT_CMD, capture_output=True, text=True, timeout=40)
    except FileNotFoundError:
        raise ValueError("hotspot helper is not installed on this machine") from None
    except subprocess.TimeoutExpired:
        raise ValueError("hotspot helper took too long") from None
    if r.returncode != 0:
        raise ValueError("hotspot helper failed: " + (r.stderr.strip()[:120] or "see system log"))
    return "Hotspot updated"


class CopyRunner(threading.Thread):
    """Keeps the share server bound to (hotspot_ip, copy_port) while the digital copy or the Video Guestbook is on."""

    def __init__(self, settings: Settings, store: copy_share.CopyStore, bind_host=None, videos=None):
        super().__init__(daemon=True)
        self.settings, self.store, self.videos = settings, store, videos
        self.bind_host = bind_host          # tests force 127.0.0.1
        self.stop_flag = threading.Event()
        self.srv = None
        self.key = None
        self.bound_port = None
        self.error = ""

    def run(self):
        while not self.stop_flag.is_set():
            self.step()
            self.stop_flag.wait(2.0)
        self._close()

    def step(self):
        s = self.settings.get()
        on = s["copy_enabled"] or (s["video_enabled"] and self.videos is not None)
        want = (self.bind_host or s["hotspot_ip"], s["copy_port"]) if on else None
        if want == self.key and (self.srv is not None or want is None):
            return
        self._close()
        self.key = want
        if want is None:
            return
        try:
            self.srv = copy_share.create_copy_server(self.store, *want, videos=self.videos)
            self.bound_port = self.srv.server_address[1]
            threading.Thread(target=self.srv.serve_forever, daemon=True).start()
            self.error = ""
        except OSError as e:
            self.srv, self.error = None, f"cannot start share server on {want[0]}:{want[1]}: {e.strerror}"
            self.key = None                 # retry on next loop (hotspot may not be up yet)

    def _close(self):
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()
            self.srv = None


def code_stamp() -> tuple:
    """Cheap fingerprint of the files the running booth was loaded from."""
    out = []
    for folder, pattern in (("app", "*.py"), ("ui", "*.html"), ("content/humor", "*.txt")):
        for f in sorted((ROOT / folder).glob(pattern)):
            try:
                st = f.stat()
                out.append((f.name, st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    return tuple(out)


class App:
    def __init__(self, data_dir, *, sync_print=False, camera_opener=camera_mod.open_camera,
                 pin_iterations=200_000, start_copy=True, copy_bind_host=None,
                 hotspot_apply=run_hotspot_apply, key_backup_dir=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._code_stamp0 = code_stamp()
        self.settings = Settings(self.data_dir, themes_list())
        self.settings.license_edition = lambda: licensing.edition_from(licensing.current(self.data_dir))
        self.auth = Auth(self.data_dir, iterations=pin_iterations)
        # second PIN for the supplier's hidden screen (AI cost, AI load, maintenance). Only asked after the admin login.
        self.super_auth = Auth(self.data_dir, iterations=pin_iterations, filename="super_auth.json")
        self.humor_store = H.CustomStore(self.data_dir / "humor_custom.json")
        self.copy_store = copy_share.CopyStore()
        self.video_store = videoshare.VideoStore()
        self.booth = booth_mod.Booth(self.data_dir, self.settings, self.humor_store,
                                     copy_store=self.copy_store, video_store=self.video_store, camera_opener=camera_opener,
                                     sync_print=sync_print, key_backup_dir=key_backup_dir)
        self.humor = humor_api.Api(self.humor_store, self.booth.brand, look_provider=self.booth.look)
        self.hotspot_apply = hotspot_apply
        self.stop = threading.Event()
        self.t0 = time.monotonic()
        self.journal = wd.Journal(self.data_dir)
        self.booth.journal = self.journal   # the booth notes black camera photos there (AI Photo Fun)
        self.booth.preview.on_event = self.journal.add      # camera problems and self-repairs go to the Watchdog list
        self.monitor = None                 # the watchdog thread; main() starts it (tests do not)
        self.ui_seen = None                 # ("kiosk" | "admin", when): who on the screen last spoke to the booth
        self.exit_fn = os._exit             # tests replace this
        self.robot_tune_sens = 50           # sensitivity on the owner's slider while the live preview is open
        b = self.booth
        self.art = artmaker.Maker({"background": b.backgrounds, "frame": b.pframes, "cover": b.covers, "sticker": b.companions},
                                  self.settings.get, lambda prov: b.aifun_key.get(prov),
                                  base_url_fn=lambda: b.aifun_base_url, models_fn=lambda: list(b.aifun_openai_models),
                                  log=b.aifun_log, sync=sync_print)
        self.copy_runner = CopyRunner(self.settings, self.copy_store, copy_bind_host, videos=self.video_store)
        self.firewall = winfirewall.Firewall(self.data_dir)   # Windows: phones must get through to the share port
        if start_copy:
            self.copy_runner.start()
        threading.Thread(target=self._ticker, daemon=True).start()
        threading.Thread(target=self._robot_loop, daemon=True).start()

    def _ticker(self):
        while not self.stop.wait(1.0):
            try:
                self.booth.tick()
            except Exception:      # noqa: BLE001
                pass

    def _robot_loop(self):
        """The idle robot looks about 5 times a second, only while it is wanted (idle screen with the robot on,
        or the owner's live preview). Otherwise this thread only sleeps."""
        was = False
        while not self.stop.wait(0.2):
            try:
                b = self.booth
                busy = b.state != "idle"
                if busy and not was:
                    b.robot.pause()                     # a customer's turn started
                was = busy
                if b.robot_wanted():
                    b.robot_step(self.robot_tune_sens if b.clock() < b.robot_tune_until else None)
                else:
                    b.robot.step(None, 50, robot_mod.greet_lines(self.settings.get()))
            except Exception:      # noqa: BLE001 - the robot never stops the booth
                pass

    def close(self):
        self.stop.set()
        self.copy_runner.stop_flag.set()
        self.copy_runner._close()
        self.booth.close()

    # -- customer -------------------------------------------------------
    def note_ui(self, kind: str) -> None:
        self.ui_seen = (kind, time.monotonic())

    def health(self, timeout: float = 2.0) -> dict:
        """Answer for /api/health (the watchdog's self-check). Fails if the booth's main lock is stuck."""
        got = self.booth.lock.acquire(timeout=timeout)
        if got:
            self.booth.lock.release()
        return {"ok": got, "up": int(time.monotonic() - self.t0)}

    def watchdog_info(self) -> dict:
        midnight = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        bad = ("hung", "crash", "crash_loop", "print_unstuck", "screen_restart", "screen_restart_failed", "watchdog_error",
               "camera_dark", "camera_problem", "camera_lost", "qr_fail")
        return {"supervised": wd.supervised(),
                "running": bool(self.monitor and self.monitor.is_alive()),
                "up_seconds": int(time.monotonic() - self.t0),
                "starts_today": self.journal.count_since(("start",), midnight),
                "problems_today": self.journal.count_since(bad, midnight),
                "events": self.journal.recent(10)}

    def kiosk_state(self) -> dict:
        self.note_ui("kiosk")
        st = self.booth.public_state()
        url = self.booth.copy_url()
        st["copy_url"] = url is not None
        return st

    def stickers_list(self) -> dict:
        s = self.settings.get()
        items = companions_mod.enabled_items(self.booth.companions, s["companion_builtin"], s["sticker_off"], s["accessories_enabled"])
        dress = set(s["sticker_dress"])
        return {"enabled": bool(s["stickers_enabled"] and items), "max": s["sticker_max"],
                "items": [{"id": i, "name": n, "acc": i.startswith("a:") or (i.startswith("o:") and n in dress),
                           "h": companions_mod.default_h(i) if not (i.startswith("o:") and n in dress) else 0.28} for i, n in items]}

    def sticker_png(self, item_id: str) -> bytes:
        s = self.settings.get()
        if item_id.startswith("r:"):
            if not s["robot_buddy"]:
                raise LookupError("no such sticker")
            art = robot_mod.buddy_art(item_id[2:])
            art.thumbnail((260, 330), Image.LANCZOS)
            buf = io.BytesIO()
            art.save(buf, "PNG")
            return buf.getvalue()
        ok = {i for i, _ in companions_mod.enabled_items(self.booth.companions, s["companion_builtin"], s["sticker_off"], s["accessories_enabled"])}
        if item_id not in ok:
            raise LookupError("no such sticker")
        art = companions_mod.art_for(item_id, self.booth.companions)
        art.thumbnail((240, 360), Image.LANCZOS)
        buf = io.BytesIO()
        art.save(buf, "PNG")
        return buf.getvalue()

    def qr_png(self, which: str) -> bytes:
        if which == "url":
            text = self.booth.copy_url()
        elif which == "wifi":
            text = self.booth.wifi_text() if (self.booth.copy_url() and self.settings.get()["copy_wifi_qr"]) else None
        else:
            text = None
        if not text:
            raise LookupError("no qr")
        img = qr_mod.qr_image(text, scale=8, border=3, ecc="M")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def template_png(self, tid: str) -> bytes:
        """Small picture of an event template for the selector screen (cached; no customer data).
        The Magazine cover layout shows the first cover on a sample person (redrawn when the covers change)."""
        import event as E
        cache = self.__dict__.setdefault("_tpl_png", {})
        tpl = E.get(tid)                          # KeyError -> 404
        photo, key = None, tid
        if tpl["style"] == "magazine":
            b = self.booth
            covers = photoframes_mod.cover_items(b.covers, self.settings.get()["event_cover_off"])
            if covers:
                cid = covers[0][0]
                try:
                    stamp = (b.covers.dir / (covers[0][1] + ".png")).stat().st_mtime_ns
                except OSError:
                    stamp = 0
                key = (tid, cid, stamp)
                if key not in cache:
                    photo = photoframes_mod.thumb(cid, b.covers, (300, 400))
        if key not in cache:
            buf = io.BytesIO()
            E.thumbnail(tpl, 384, photo).save(buf, "PNG")
            cache[key] = buf.getvalue()
        return cache[key]

    def backgrounds_list(self) -> dict:
        s = self.settings.get()
        b = self.booth
        items = [{"id": i, "name": n, "group": backdrops_mod.group_of(i)} for i, n in b.bg_items(s)]
        order = [g for g in [backdrops_mod.OWN_GROUP] + list(backdrops_mod.GROUPS) if any(it["group"] == g for it in items)]
        return {"enabled": b.bg_enabled(s), "current": b.bg, "items": items, "groups": order}

    def background_png(self, bg_id: str, admin: bool = False) -> bytes:
        b = self.booth
        if bg_id not in {i for i, _ in (backdrops_mod.items(b.backgrounds) if admin else b.bg_items())}:
            raise LookupError("no such background")
        buf = io.BytesIO()
        backdrops_mod.thumb(bg_id, b.backgrounds, (240, 180)).save(buf, "PNG")
        return buf.getvalue()

    def masterpiece_jpeg(self, pid: str, admin: bool = False) -> bytes:
        """Small picture of a painting (no customer data in it). The kiosk only gets paintings that are offered."""
        b = self.booth
        s = self.settings.get()
        ids = {p.id for p in (b.masterpieces.all() if admin else b.masterpieces.ready(s["mp_off"]))}
        if pid not in ids:
            raise LookupError("no such painting")
        return b.masterpieces.thumb_jpeg(pid, 560 if admin else 240)

    def looks_list(self) -> dict:
        """Online strip: the AI looks the customer may pick for this layout (no customer data in it)."""
        import ailook
        s = self.settings.get()
        b = self.booth
        items = [{"id": lk["id"], "name": lk["name"], "group": lk["group"]} for lk in b.look_items(s)] if b.online else []
        order = [g for g in ailook.GROUPS if any(it["group"] == g for it in items)]
        return {"enabled": b.look_active() or (b.online and b.state == "review"), "current": b.look_id,
                "items": items, "groups": order, "magazine": b.is_magazine()}

    def look_png(self, look_id: str, admin: bool = False) -> bytes:
        import ailook
        lk = ailook.BY_ID.get(look_id)
        if lk is None or (not admin and lk["name"] in (self.settings.get()["look_off"] or [])):
            raise LookupError("no such look")
        cache = self.__dict__.setdefault("_look_thumbs", {})
        if look_id not in cache:
            cache[look_id] = ailook.thumb_png(lk, (180, 240) if lk["kind"] == "cover" else (240, 180))
        return cache[look_id]

    def frames_list(self) -> dict:
        s = self.settings.get()
        b = self.booth
        items = [{"id": i, "name": n, "group": photoframes_mod.group_of(i) if i != "none" else "Plain"} for i, n in b.pf_items(s)]
        order = [g for g in (photoframes_mod.COVER_GROUP, photoframes_mod.OWN_GROUP, "Plain") if any(it["group"] == g for it in items)]
        return {"enabled": b.pf_enabled(s), "current": b.pframe, "items": items, "groups": order,
                "magazine": b.is_magazine()}

    def frame_png(self, fid: str, admin: bool = False) -> bytes:
        """Picker thumbnail of an event frame ("o:" / "g:") or a magazine cover ("m:", portrait)."""
        b = self.booth
        s = self.settings.get()
        if fid.startswith("m:"):
            ok = photoframes_mod.cover_items(b.covers, ()) if admin else (b.pf_items(s) if b.is_magazine() else [])
            if fid not in {i for i, _ in ok}:
                raise LookupError("no such cover")
            buf = io.BytesIO()
            photoframes_mod.thumb(fid, b.covers, (180, 240)).save(buf, "PNG")
            return buf.getvalue()
        if fid not in {i for i, _ in (photoframes_mod.items(b.pframes, (), s["event_frame_text"]) if admin
                                      else [] if b.is_magazine() else b.pf_items(s))}:
            raise LookupError("no such frame")
        buf = io.BytesIO()
        photoframes_mod.thumb(fid, b.pframes, (240, 180), s["event_frame_text"]).save(buf, "PNG")
        return buf.getvalue()

    def frame_live_png(self, fid: str, aspect: str) -> bytes:
        """The frame alone (see-through PNG) in the shape of the photo being taken, laid over the live camera."""
        b = self.booth
        s = self.settings.get()
        if fid != b.pframe or fid == "none":
            raise LookupError("no such frame")
        try:
            a = float(aspect)
        except ValueError:
            raise LookupError("bad shape") from None
        if not 0.3 <= a <= 3.5:
            raise LookupError("bad shape")
        w, h = (720, max(8, int(720 / a))) if a >= 1 else (max(8, int(720 * a)), 720)
        over = photoframes_mod.render(fid, (w, h), b.pf_store(), s["event_frame_text"])
        buf = io.BytesIO()
        over.save(buf, "PNG")
        return buf.getvalue()

    def kiosk_post(self, name: str, body: dict) -> dict:
        b = self.booth
        if name == "start":
            b.start(body.get("mode"))
        elif name == "mode":
            b.set_mode(body.get("mode"))
        elif name == "template":
            b.set_template(body.get("id"))
        elif name == "calkind":
            b.set_calendar_kind(body.get("kind"))
        elif name == "caldesign":
            b.set_calendar_design(body.get("design"))
        elif name == "masterpiece":
            b.set_masterpiece(body.get("id"))
        elif name == "calendar":
            b.set_calendar(body.get("month"), body.get("year"))
        elif name == "people":
            b.set_people(body.get("n"), body.get("kind"), body.get("buddy") is True)
        elif name == "capture":
            b.capture(body.get("stickers"))
        elif name == "retake":
            b.retake(body.get("index"))
        elif name == "background":
            b.set_background(body.get("id"))
        elif name == "pframe":
            b.set_photo_frame(body.get("id"))
        elif name == "look":
            b.set_look(body.get("id"))
        elif name == "look_retry":
            b.look_retry()
        elif name == "reframe":
            b.reframe(body.get("z"), body.get("ox"), body.get("oy"), body.get("index"))
        elif name == "print":
            b.print()
        elif name == "copy":
            b.make_copy()
        elif name == "ai_pick":
            b.ai_choose(body.get("i"))
        elif name == "ai_idea":
            b.ai_idea(body.get("text"))
        elif name == "ai_how":
            b.ai_how(body.get("how"))
        elif name == "ai_back":
            b.ai_back()
        elif name == "ai_agree":
            b.ai_agree()
        elif name == "ai_retry":
            b.ai_retry()
        elif name == "ai_plain":
            b.ai_plain_photo()
        elif name == "pay_qr":
            b.pay_qr(body.get("mode"))
        elif name == "video_problem":
            b.video_problem(body.get("msg"))
        elif name == "pay_continue":
            b.pay_continue()
        elif name == "pay_cancel":
            b.pay_cancel()
        elif name == "end":
            b.end()
        elif name == "ping":
            b.idle_ping()
        else:
            raise LookupError(name)
        return self.kiosk_state()

    # -- admin ----------------------------------------------------------
    def restart_needed(self) -> bool:
        """True when program or text files changed on disk after this booth started
        (an update was pulled while the old booth is still running)."""
        return code_stamp() != self._code_stamp0

    def admin_status(self, token) -> dict:
        return {"has_pin": self.auth.has_pin(), "logged_in": self.auth.check(token),
                "restart_needed": self.restart_needed()}

    def _cameras(self, rescan: bool = False) -> list:
        lst = camera_mod.list_cameras(rescan=rescan, busy=self.booth.preview.cam is not None)
        cur = self.settings.get()["camera"]["source"]
        if cur.startswith("index:") and not any(c["source"] == cur for c in lst):
            lst = lst + [{"source": cur, "label": f"Webcam {int(cur[6:]) + 1}"}]     # in use, so not probed again
        if cur.startswith("gphoto:") and not any(c["source"] == cur for c in lst):
            lst = lst + [{"source": cur, "label": "Camera with gphoto2"}]
        return lst

    def admin_robot_preview(self, body: dict) -> dict:
        """Owner's live preview of the walk-up detection with the slider's sensitivity (not saved).
        Shows the camera picture with the parts that count as movement in red."""
        sens = validate_patch({"robot_sensitivity": body.get("sensitivity", self.settings.get()["robot_sensitivity"])})["robot_sensitivity"]
        b = self.booth
        self.robot_tune_sens = sens
        b.robot_tune_until = b.clock() + 4.0           # the robot keeps looking while the preview asks
        try:
            fr = b.preview.frame()
        except camera_mod.CameraError as e:
            return {"ok": False, "error": str(e) or "no camera picture", **b.robot.stats(), "robot": b.robot.public()}
        pic = b.robot.overlay(fr, 320)
        buf = io.BytesIO()
        pic.save(buf, "JPEG", quality=70)
        return {"ok": True, "jpg_b64": base64.b64encode(buf.getvalue()).decode(), **b.robot.stats(), "robot": b.robot.public()}

    def admin_robot_relearn(self, body: dict) -> dict:
        """Forget the empty scene; the next camera picture becomes the new empty scene."""
        self.booth.robot.relearn()
        return {"ok": True}

    def admin_robot_test(self, body: dict) -> dict:
        """Make the robot greet as if someone walked up (to check the face and the lines)."""
        self.booth.robot.force(6.0)
        return {"ok": True}

    def admin_camera_rescan(self, body: dict) -> dict:
        """Release the camera, look for webcams again, and reopen on the next preview."""
        self.booth.preview.close()
        camera_mod.list_cameras(rescan=True)
        return self.admin_state()

    def license_view(self) -> dict:
        st = licensing.current(self.data_dir)
        st["has_file"] = os.path.exists(licensing.path(self.data_dir))
        return st

    def _license_do(self, fn) -> dict:
        try:
            fn()
        except licensing.LicenseError as e:
            raise ValueError(str(e)) from None
        return self.admin_state()

    def admin_license_activate(self, body: dict) -> dict:
        """Activate a license key on this booth (needs the internet once)."""
        key = body.get("key") if isinstance(body.get("key"), str) else ""
        return self._license_do(lambda: licensing.activate(self.data_dir, key[:80]))

    def admin_license_refresh(self, body: dict) -> dict:
        """Ask the license server again, for example after the term was renewed."""
        return self._license_do(lambda: licensing.refresh(self.data_dir))

    def admin_license_remove(self, body: dict) -> dict:
        """Remove the license from this booth. The same key can be activated here again."""
        return self._license_do(lambda: licensing.remove(self.data_dir))

    def admin_state(self) -> dict:
        s = self.settings.get()
        return {
            "settings": s,
            "edition_locked": self.settings.edition_lock()[0],
            "edition_locked_by": self.settings.edition_lock()[1],
            "license": self.license_view(),
            "themes": list(themes_list()),
            "has_logo": self.settings.get_logo() is not None,
            "companions": {"own": self.booth.companions.names(), "builtin": [], "accessories": []},
            "backgrounds": {"available": self.booth.segmenter.available(), "own": self.booth.backgrounds.names(),
                            "builtin": list(backdrops_mod.BUILTIN),
                            "groups": {g: list(v) for g, v in backdrops_mod.GROUPS.items()}},
            "pframes": {"own": self.booth.pframes.names(), "builtin": list(photoframes_mod.BUILTIN),
                        "captions": {}},
            "covers": {"own": self.booth.covers.names(), "max": photoframes_mod.MAX_OWN},
            "masterpieces": {"all": [p.public() for p in self.booth.masterpieces.all()],
                             "finder": self.booth.faces.available(), "max": __import__("masterpiece").MAX_OWN},
            "counters": self.booth.counters.snapshot(),
            "coin": {"credit": self.booth.coin.state()["credit"],
                     "total_pesos": self.booth.coin.total_pesos,
                     "error": self.booth.hw_errors["coin"] or self.booth.coin.state()["error"]},
            "devices": {"printers": printer_mod.list_devices(),
                        "serial": printer_mod.list_serial_devices(),
                        "cameras": self._cameras(),
                        "winprinters": printer_mod.list_windows_printers(),
                        "photoprinters": printer_mod.list_windows_printers() or printer_mod.list_cups_printers()},
            "event_templates": [{"id": t["id"], "name": t["name"], "frames": t["frames"]} for t in __import__("event").TEMPLATES],
            "platform": sys.platform,
            "watchdog": self.watchdog_info(),
            "lan_ips": lan_ips(),
            "copy_server": {"error": self.copy_runner.error},
            "firewall": self.firewall.status(s["copy_port"]),
            "video": {"ffmpeg": bool(videoshare.ffmpeg_path()), "ram_temp": bool(videoshare.ram_dir()),
                      "convert": videoshare.can_convert(), "last_error": self.booth.video_error,
                      "last_note": self.booth.video_note, "waiting": self.video_store.count(),
                      "made": self.booth.counters.snapshot().get("videos", 0)},
            "camera_error": self.booth.preview.error, "camera_note": self.booth.preview.note, "camera_black_restarts": self.booth.preview.black_restarts,
            "camera_fixing": self.booth.preview.fixing, "camera_fixes": self.booth.preview.fixes,
            "robot": {"greet": robot_mod.BUILTIN_GREET, "greet_buddy": robot_mod.BUILTIN_GREET_BUDDY,
                      "buddy": robot_mod.BUILTIN_BUDDY, "themes": list(robot_mod.THEMES), "styles": list(robot_mod.STYLES),
                      "max_lines": robot_mod.MAX_LINES, "max_len": robot_mod.LINE_MAX},
            "vision": {"has_key": self.booth.vision_key.has_key(self.settings.get()["vision_provider"]),
                       "has_keys": {p: self.booth.vision_key.has_key(p) for p in ("anthropic", "openai", "deepseek")},
                       "key_ends": {p: self.booth.vision_key.ends_with(p) for p in ("anthropic", "openai", "deepseek")},
                       "key_backup": self.booth.vision_key.files.copy is not None,
                       "providers": [[p, __import__("vision").PROVIDER_LABEL[p], __import__("vision").PROVIDER_MODEL[p]]
                                     for p in ("anthropic", "openai", "deepseek")],
                       "calls_today": self.booth.vision_limit.today(),
                       "last_error": self.booth.vision_error,
                       "log": [{k: v for k, v in e.items() if k != "php"} for e in self.booth.vision_log],
                       "tokens_in": self.booth.vision_tokens[0], "tokens_out": self.booth.vision_tokens[1],
                       "default_prompt": __import__("vision").DEFAULT_STYLE},
            "wallet": self.booth.wallet_public(),
            "supplier": self._supplier_info(s),
            "privacy_default": self.booth.privacy_paragraphs({**self.settings.get(), "privacy_text": ""}),
            "privacy_by_mode": {m: self.booth.privacy_for(m, s) for m in self.booth.modes(s)},
            "aifun": self._aifun_info(s),
            "online": self.booth.look_info(s),
            "qrpay": self._qr_info(s),
            "storage": self._storage_info(s),
        }

    def _storage_info(self, s) -> dict:
        try:
            return self.booth.saver.status(s)
        except Exception as e:      # noqa: BLE001 - a broken drive must never break the admin screen
            return {"error": f"The booth could not read the storage: {e}"}

    def _qr_info(self, s) -> dict:
        b = self.booth
        return {"has_key": b.qr_key.has_key(), "key_ends": b.qr_key.ends_with(), "key_test": b.qr_key.is_test(),
                "key_backup": b.qr_key.files.copy is not None,
                "ready": b.qr_ready(s), "online": b.qr_online(s), "last_error": b.qr_error or b.qrpay.last_error,
                "recent": b.qrpay.recent(15), "totals": b.qrpay.totals(),
                "can_simulate": any(e["test"] and e["status"] == "pending" for e in b.qrpay.recent(50)),
                "showing": b.state == "pay"}

    def _aifun_info(self, s) -> dict:
        import aifun as A
        b = self.booth
        return {"has_keys": {p: b.aifun_key.has_key(p) for p in ("gemini", "openai")},
                "key_ends": {p: b.aifun_key.ends_with(p) for p in ("gemini", "openai")},
                "key_backup": b.aifun_key.files.copy is not None,
                "providers": [[p, A.PROVIDER_LABEL[p], A.PROVIDER_MODEL[p]] for p in A.PROVIDERS],
                "online": b.aifun_online(s), "showing": b.aifun_visible(s),
                "calls_today": b.aifun_limit.today(), "last_error": b.aifun_error,
                "log": [{k: v for k, v in e.items() if k != "cost"} for e in b.aifun_log],
                "counts": {"ok": b.counters.snapshot().get("aifun_ok", 0), "fail": b.counters.snapshot().get("aifun_fail", 0)},
                "defaults": {"scenes": A.DEFAULT_SCENES, "characters": A.DEFAULT_CHARACTERS, "props": A.DEFAULT_PROPS,
                             "looks": A.DEFAULT_LOOKS,
                             "char_props": dict(A.DEFAULT_CHARACTER_PROPS),
                             "style": A.DEFAULT_STYLE, "rules": A.FIXED_RULES},
                "consent_default": b.ai_consent_paragraphs({**s, "aifun_consent_text": ""}),
                "gemini_models": [{"id": m["id"], "label": m["label"], "sizes": list(m["sizes"]),
                                   "php": {z: A.gemini_price_php(m["id"], z, s["aifun_usd_php"]) for z in m["sizes"]}}
                                  for m in A.GEMINI_MODELS],
                "openai_models": [{"id": m["id"], "label": m["label"],
                                   "php": {q: A.openai_price_php(m["id"], q, s["aifun_usd_php"]) for q in A.QUALITIES}}
                                  for m in A.OPENAI_MODELS],
                "openai_retired": list(A.OPENAI_RETIRED),
                "openai_usable": list(b.aifun_openai_models),
                "openai_using": A.pick_openai_model(s["aifun_model"], b.aifun_openai_models)}

    def _supplier_info(self, s) -> dict:
        """For the Supplier server tab: what is set and what the server last said. Never the booth code."""
        b = self.booth
        sup = b.supplier
        return {"on": bool(s.get("supplier_on")), "url": s.get("supplier_url", ""), "has_token": b.supplier_token.has(),
                "token_end": b.supplier_token.ends_with(), "active": sup.active(), "error": sup.error,
                "choices": sup.choices(), "ready": dict((sup.cfg or {}).get("providers_ready") or {}),
                "wallet": sup.public() if sup.wallet is not None else None}

    def admin_supplier_token(self, body: dict) -> dict:
        """Save (or remove, with empty text) this booth's code for the supplier server. The code is never sent back."""
        self.booth.supplier_token.set(body.get("token", ""))
        self.booth.supplier.forget()
        return self.admin_state()

    def admin_supplier_check(self, body: dict) -> dict:
        """Free check: asks the server for this booth's config (balance and the AI choices). No AI call is made."""
        sup = self.booth.supplier
        try:
            sup.fetch_config()
        except __import__("supplier").SupplierError as e:
            raise ValueError(str(e)) from None
        return self._supplier_info(self.settings.get())

    def admin_settings(self, body: dict) -> dict:
        # the exchange rate sets what the AI load is charged: only the supplier's screen changes it
        body = {k: v for k, v in body.items() if k not in SUPER_ONLY_SETTINGS}
        qprov = body.get("qr_provider", self.settings.get()["qr_provider"])
        if body.get("qr_enabled") is True:
            if qprov == "paymongo" and not self.booth.qr_key.has_key():
                raise ValueError("Save the PayMongo secret key first, then turn QR payment on")
            body = {**body, "require_coin": True}       # QR payment only shows when customers must pay
        prov = body.get("vision_provider", self.settings.get()["vision_provider"])
        if body.get("smart_roast") is True and prov != "mock" and not self.booth.vision_key.has_key(prov):
            raise ValueError("Save the API key for the chosen service first, then turn Smart roast on")
        aprov = body.get("aifun_provider", self.settings.get()["aifun_provider"])
        if body.get("aifun_enabled") is True and aprov != "mock" and not self.booth.aifun_key.has_key(aprov):
            raise ValueError("Save the API key for the chosen AI service first, then turn AI Photo Fun on")
        cur = self.settings.get()
        prog = self.booth.saver.program_dir
        if body.get("save_folder"):
            body = {**body, "save_folder": storage_mod.check_folder(str(body["save_folder"]), prog)}
        if body.get("save_enabled") is True:
            folder = body.get("save_folder", cur["save_folder"])
            # turning saving on: the folder must be usable now (the default one is made if needed)
            storage_mod.check_folder(folder or str(storage_mod.default_folder()), prog, create=not folder)
        self.settings.update(body)
        self.booth.apply_settings()
        if any(k in body for k in ("save_limits", "save_keep_days", "save_enabled")) and self.settings.get()["save_enabled"]:
            threading.Thread(target=self._storage_clean, daemon=True).start()   # a lowered limit or fewer days applies now
        if "win_autostart" in body and sys.platform == "win32":
            winstartup.apply(self.settings.get()["win_autostart"])
        self.firewall.on_settings(body, self.settings.get())    # a new share port gets its firewall rule (Windows)
        return self.admin_state()

    def _storage_clean(self) -> None:
        try:
            self.booth.saver.clean()
        except Exception:      # noqa: BLE001
            pass

    def admin_storage_folders(self, body: dict) -> dict:
        """Folder chooser for Admin > Storage: the sub-folders of one folder (names only), never a typed path."""
        path = body.get("path")
        if path is not None and not isinstance(path, str):
            raise ValueError("pick a folder from the list")
        return storage_mod.list_folder(path or str(self.booth.saver.folder().parent), self.booth.saver.program_dir)

    def admin_storage_newfolder(self, body: dict) -> dict:
        """Make (or open) the "RNF Booth Saves" folder inside the folder shown in the chooser."""
        path = body.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("open a folder first")
        made = storage_mod.make_new_folder(path, self.booth.saver.program_dir)
        return storage_mod.list_folder(made, self.booth.saver.program_dir)

    def admin_storage_clean(self, body: dict) -> dict:
        """Delete saved files past their keep-for days (and over a lowered limit) now, then show the numbers again."""
        self.booth.saver.clean()
        return self.admin_state()

    def admin_storage_status(self, body: dict) -> dict:
        return {"storage": self._storage_info(self.settings.get())}

    def _firewall_needed(self) -> None:
        if not self.firewall.applies():
            raise ValueError("Windows Firewall is only on the Windows booth; the Linux booth needs nothing here")

    def admin_firewall_check(self, body: dict) -> dict:
        """Read the Windows Firewall rules again (no admin rights needed)."""
        self._firewall_needed()
        port = self.settings.get()["copy_port"]
        c = self.firewall.check(port)
        if c["known"]:
            msg = (f"Phones can reach the share port (TCP {port})" if c["open"] else
                   f"Windows Firewall blocks the share port (TCP {port})")
        else:
            msg = "Could not read the firewall rules: " + c["error"]
        self.firewall._save(message=msg)
        return {"message": msg, "firewall": self.firewall.status(port)}

    def admin_firewall_fix(self, body: dict) -> dict:
        """Allow the share port in Windows Firewall now. Windows shows its Yes/No prompt on this screen."""
        self._firewall_needed()
        port = self.settings.get()["copy_port"]
        msg = self.firewall.ensure(port, auto=False)
        return {"message": msg, "firewall": self.firewall.status(port)}

    def admin_logo(self, body: dict) -> dict:
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        self.settings.set_logo(raw)
        return self.admin_state()

    def admin_companion_add(self, body: dict) -> dict:
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        first = not self.booth.companions.names()
        self.booth.companions.add(str(body.get("name", "")), raw)
        if first:                     # the owner brought their own art: use only that (can be switched back on)
            self.settings.update({"companion_builtin": False})
            self.booth.apply_settings()
        return self.admin_state()

    def admin_background_add(self, body: dict) -> dict:
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        self.booth.backgrounds.add(str(body.get("name", "")), raw)
        return self.admin_state()

    def admin_pframe_add(self, body: dict) -> dict:
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        self.booth.pframes.add(str(body.get("name", "")), raw)
        return self.admin_state()

    def admin_pframe_remove(self, body: dict) -> dict:
        self.booth.pframes.remove(str(body.get("name", "")))
        return self.admin_state()

    def admin_cover_add(self, body: dict) -> dict:
        """The owner's own magazine cover: a portrait PNG with a see-through middle (same checks as a frame)."""
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        self.booth.covers.add(str(body.get("name", "")), raw)
        return self.admin_state()

    def admin_cover_remove(self, body: dict) -> dict:
        self.booth.covers.remove(str(body.get("name", "")))
        return self.admin_state()

    def admin_chroma_calibrate(self, body: dict) -> dict:
        """Look at the EMPTY green cloth now and return its colour and a tolerance (not saved: the owner presses Save)."""
        try:
            frame = self.booth.preview.frame()
        except camera_mod.CameraError as e:
            raise ValueError(str(e)) from None
        try:
            return chroma_mod.calibrate(frame)
        except chroma_mod.CalibrationError as e:
            raise ValueError(str(e)) from None

    def admin_chroma_preview(self, q: dict) -> bytes:
        """The camera picture keyed with the values on the admin screen (not saved yet), on a checkerboard or a background."""
        def num(k, lo, hi, dflt):
            try:
                v = int(q.get(k, [str(dflt)])[0])
            except ValueError:
                return dflt
            return min(hi, max(lo, v))
        s = self.settings.get()
        try:
            color = [int(x) for x in q.get("c", [""])[0].split(",")]
        except ValueError:
            color = []
        if not chroma_mod.usable(color):
            color = s["chroma_color"]
        p = chroma_mod.Params(tuple(color), num("t", 5, 95, s["chroma_tolerance"]), num("s", 0, 100, s["chroma_softness"]),
                              num("p", 0, 100, s["chroma_spill"]))
        try:
            frame = self.booth.preview.frame().convert("RGB")
        except camera_mod.CameraError as e:
            raise ValueError(str(e)) from None
        frame.thumbnail((640, 480))
        bg_id = q.get("bg", ["none"])[0]
        if bg_id.startswith(("g:", "o:")):
            try:
                back = backdrops_mod.render(bg_id, frame.size, self.booth.backgrounds)
            except (LookupError, OSError):
                back = chroma_mod.checker(frame.size)
        else:
            back = chroma_mod.checker(frame.size)
        src, a = chroma_mod.cut(frame, p)
        import segment as segment_mod
        return camera_mod.to_jpeg(segment_mod.composite(src, a, back), 82, 640)

    def admin_blend_preview(self, q: dict) -> bytes:
        """Blending test with the values on the admin screen (not saved yet): the camera picture cut out and put on a
        red studio colour or a background. Left = the old plain cut-and-paste, right = with these settings."""
        def num(k, dflt):
            try:
                v = int(q.get(k, [str(dflt)])[0])
            except ValueError:
                return dflt
            return min(100, max(0, v))
        s = dict(self.settings.get())
        s.update({"blend_colour": num("c", s["blend_colour"]), "blend_wrap": num("w", s["blend_wrap"]),
                  "blend_shadow": num("s", s["blend_shadow"])})
        quality = q.get("q", [s["cut_quality"]])[0]
        s["cut_quality"] = quality if quality in segment_mod.QUALITIES else s["cut_quality"]
        if s["event_cut"] != "green" and not self.booth.segmenter.available():
            raise ValueError("the cut-out program is not available on this PC")
        try:
            frame = self.booth.preview.frame().convert("RGB")
        except camera_mod.CameraError as e:
            raise ValueError(str(e)) from None
        frame.thumbnail((800, 600))
        bg_id = q.get("bg", ["studio"])[0]
        back = Image.new("RGB", frame.size, STUDIO_TEST)
        if bg_id.startswith(("g:", "o:")):
            try:
                back = backdrops_mod.render(bg_id, frame.size, self.booth.backgrounds)
            except (LookupError, OSError):
                pass
        if s["event_cut"] == "green":
            src, a = chroma_mod.cut(frame, chroma_mod.Params.from_settings(s))
            old_a = a
        else:
            src = frame
            old_a = self.booth.segmenter.alpha(frame, "quick")
            a = self.booth.segmenter.alpha(frame, s["cut_quality"])
        before = segment_mod.composite(src, old_a, back)
        after = segment_mod.composite(src, a, back, blend_mod.Look.from_settings(s))
        both = Image.new("RGB", (frame.width * 2 + 8, frame.height), (255, 255, 255))
        both.paste(before, (0, 0))
        both.paste(after, (frame.width + 8, 0))
        return camera_mod.to_jpeg(both, 85, both.width)

    def admin_mp_add(self, body: dict) -> dict:
        """The owner adds a painting. Its face points are found by themselves when they can be."""
        try:
            raw = base64.b64decode(str(body.get("data_b64", "")), validate=True)
        except Exception:      # noqa: BLE001
            raise ValueError("could not read the file") from None
        b = self.booth
        added = b.masterpieces.add(raw, str(body.get("title", "")), str(body.get("artist", "")), str(body.get("year", "")),
                                   finder=b.faces if b.faces.available() else None)
        return {**self.admin_state(), "added": added}

    def admin_mp_points(self, body: dict) -> dict:
        """The owner tapped where the painting's eyes and mouth are."""
        try:
            self.booth.masterpieces.set_points(str(body.get("id", "")), body.get("points"))
        except KeyError:
            raise ValueError("no such painting") from None
        return self.admin_state()

    def admin_mp_remove(self, body: dict) -> dict:
        self.booth.masterpieces.remove(str(body.get("id", "")))
        return self.admin_state()

    def admin_background_remove(self, body: dict) -> dict:
        self.booth.backgrounds.remove(str(body.get("name", "")))
        return self.admin_state()

    def admin_companion_remove(self, body: dict) -> dict:
        self.booth.companions.remove(str(body.get("name", "")))
        return self.admin_state()

    def admin_logo_clear(self, body: dict) -> dict:
        self.settings.clear_logo()
        return self.admin_state()

    def admin_logo_png(self) -> bytes:
        lg = self.settings.get_logo()
        if lg is None:
            raise LookupError("no logo")
        buf = io.BytesIO()
        lg.save(buf, "PNG")
        return buf.getvalue()

    def admin_printer_test(self, body: dict) -> dict:
        s = self.settings.get()
        try:
            printer_mod.print_image(self.booth.printer, printer_mod.test_page(s["paper_width"]),
                                    s["paper_width"], s["printer"]["cut"])
        except printer_mod.PrinterError as e:
            raise ValueError(str(e)) from None
        return {"ok": True}

    def admin_receipt_test(self, body: dict) -> dict:
        """Print a sample receipt with the demo picture (no customer photo)."""
        s = self.settings.get()
        import random
        import datetime as dt
        import receipt as R
        pool = H.load_pool(custom=self.humor_store, theme=s["theme"] or None)
        r = R.make_receipt(pool, random.Random(), number=0, when=dt.datetime.now(), people=2)
        img = R.render(r, R.demo_photo(), s["layout"], s["paper_width"], self.booth.brand(),
                       look=self.booth.look())
        try:
            printer_mod.print_image(self.booth.printer, img, s["paper_width"], s["printer"]["cut"])
        except printer_mod.PrinterError as e:
            raise ValueError(str(e)) from None
        return {"ok": True}

    def admin_camera_snapshot(self) -> bytes:
        try:
            return camera_mod.to_jpeg(self.booth.preview.frame(), 80, 800)
        except camera_mod.CameraError as e:
            raise ValueError(str(e)) from None

    def admin_coin_simulate(self, body: dict) -> dict:
        v = body.get("pesos")
        if isinstance(v, bool) or v not in (1, 5, 10, 20):
            raise ValueError("pesos must be 1, 5, 10 or 20")
        self.booth.coin.add(v)
        return self.admin_state()

    def admin_vision_key(self, body: dict) -> dict:
        """Save (or with an empty key, remove) the online-analysis key. The key is never sent back."""
        prov = body.get("provider") or self.settings.get()["vision_provider"]
        self.booth.vision_key.set(body.get("key", ""), prov)
        if prov == self.settings.get()["vision_provider"] and not self.booth.vision_key.has_key(prov):
            self.settings.update({"smart_roast": False})
        return self.admin_state()

    # -- supplier's hidden screen (second PIN) ------------------------------
    def super_status(self, token) -> dict:
        return {"has_pin": self.super_auth.has_pin(), "ok": self.super_auth.check(token)}

    def super_setpin(self, body: dict, token) -> dict:
        """First time: make the supplier PIN. Later: change it (the current one is needed)."""
        new = body.get("new")
        if self.super_auth.has_pin():
            if not self.super_auth.check(token):
                raise ValueError("supplier PIN needed")
            try:
                self.super_auth.login(str(body.get("old", "")))
            except ValueError:
                raise ValueError("current supplier PIN is wrong") from None
        if self.auth.matches(new):
            raise ValueError("Use a different PIN from the admin PIN")
        self.super_auth.set_pin(new)
        return {"token": self.super_auth.login(new)}

    def super_cost(self, body: dict) -> dict:
        """Real AI cost, the AI load, Smart roast prices and the exchange rate."""
        s = self.settings.get()
        m = self.booth.vision_meter.snapshot(s["vision_provider"])
        return {"spend": self.booth.ai_spend.summary(s["aifun_usd_php"]), "wallet": self.booth.ai_wallet.snapshot(),
                "usd_php": s["aifun_usd_php"], "prices": m["prices"], "tokens": m["tokens"],
                "providers": [[p, __import__("vision").PROVIDER_LABEL[p]] for p in ("anthropic", "openai", "deepseek")]}

    def super_wallet(self, body: dict) -> dict:
        """Add load, correct the balance, or change the price multiplier / stop-when-empty / on."""
        w = self.booth.ai_wallet
        if "load_php" in body:
            w.load(body["load_php"])
        if "set_php" in body:
            w.set_balance(body["set_php"])
        if any(k in body for k in ("markup", "stop_when_empty", "on")):
            w.set_options(body.get("markup"), body.get("stop_when_empty"), body.get("on"))
        return self.super_cost({})

    def super_prices(self, body: dict) -> dict:
        """Exchange rate (pesos per US dollar) and the Smart roast prices per million tokens."""
        if "usd_php" in body:
            x = body["usd_php"]
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not 1 <= x <= 1000:
                raise ValueError("Exchange rate must be between 1 and 1000 pesos per US dollar")
            self.settings.update({"aifun_usd_php": float(x)})
            self.booth.vision_meter.set_rates(usd_php=float(x))
        if "prices" in body:
            self.booth.vision_meter.set_rates(prices=body["prices"])
        return self.super_cost({})

    def super_spend_clear(self, body: dict) -> dict:
        """Start the cost history again (for example after checking it against the Google bill). The load stays."""
        self.booth.ai_spend.clear()
        return self.super_cost({})

    def admin_vision_test(self, body: dict) -> dict:
        """Try the online check on the built-in sample picture (no customer photo involved)."""
        import receipt as R
        import vision as V
        s = self.settings.get()
        if s["vision_provider"] != "mock" and not self.booth.vision_key.has_key(s["vision_provider"]):
            raise ValueError("Save the API key for the chosen service first")
        if s["vision_provider"] != "mock" and not self.booth.ai_load_ok():
            raise ValueError("The AI load is used up. Ask your booth supplier to add load.")
        if not self.booth.vision_limit.take(s["vision_daily_limit"]):
            raise ValueError("Daily limit reached")
        with __import__("supplier").part("test"):
            res = V.analyze(R.demo_photo(), people=2, provider=s["vision_provider"],
                            key=self.booth.vision_key.get(s["vision_provider"]), model=s["vision_model"],
                            timeout=float(s["vision_timeout"]) + 4, base_url=self.booth.vision_base_url,
                            prompt=s["vision_prompt"])
        self.booth.vision_error = res.error if not res.lines else res.note
        self.booth.note_tokens(res)
        return {"lines": res.lines, "error": res.error, "tokens_in": res.tokens_in, "tokens_out": res.tokens_out,
                "model": res.model, "note": res.note}

    def admin_vision_models(self, body: dict) -> dict:
        """Ask OpenAI which chat models the saved Smart roast key may use (free; no picture is sent)."""
        import vision as V
        prov = body.get("provider") or self.settings.get()["vision_provider"]
        if prov != "openai":
            raise ValueError("This check is for GPT (OpenAI) only")
        key = self.booth.vision_key.get("openai")
        if not key:
            raise ValueError("Save the OpenAI key first")
        try:
            found = V.list_openai_chat_models(key, timeout=20.0, base_url=self.booth.vision_base_url)
        except V.VisionError as e:
            raise ValueError("OpenAI did not answer the check: " + str(e)) from None
        return {"models": found, "default": V.PROVIDER_MODEL["openai"],
                "using": V.effective_model("openai", self.settings.get()["vision_model"])}

    def admin_aifun_key(self, body: dict) -> dict:
        """Save (or with an empty key, remove) the AI Photo Fun key. The key is never sent back."""
        prov = body.get("provider") or self.settings.get()["aifun_provider"]
        if prov not in ("gemini", "openai"):
            raise ValueError("pick Google Gemini or OpenAI")
        key = str(body.get("key", "")).strip()
        if key:
            self.booth.aifun_key.set(key, prov)
            if prov == "openai":
                self.booth.aifun_openai_models = []    # a new key may see other models: ask again
        else:
            self.booth.aifun_key.clear(prov)
            if prov == self.settings.get()["aifun_provider"]:
                self.settings.update({"aifun_enabled": False})
        return self.admin_state()

    # -- Online / Offline pictures (photo strip) ------------------------------
    def admin_credit_token(self, body: dict) -> dict:
        """Save (or with an empty code, remove) this booth's code for the credit server. Never sent back."""
        self.booth.look_token.set(str(body.get("token", "")))
        self.booth.look_credits = None
        return self.admin_state()

    def admin_credit_balance(self, body: dict) -> dict:
        """Ask the credit server how many credits this booth has left (no picture, nothing charged)."""
        import ailook
        s = self.settings.get()
        url = self.booth.relay_url_test or s["relay_url"]
        try:
            got = ailook.relay_balance(url, self.booth.look_token.get())
        except ailook.LookError as e:
            raise ValueError(str(e)) from None
        self.booth.look_credits = got["credits"]
        return {"credits": got["credits"], "booth": got["booth"]}

    def admin_look_test(self, body: dict) -> dict:
        """Make one online-look picture with the settings as saved (live camera, else the built-in sample).
        Costs one picture (own key) or one credit."""
        import ailook
        s = self.settings.get()
        b = self.booth
        lk = ailook.BY_ID.get(str(body.get("id", "")))
        if lk is None:
            raise ValueError("Pick a look first")
        if not b.look_pay_ready({**s, "picture_mode": "online"}):
            raise ValueError("Set up how the online pictures are paid first (API key, or credit server and booth code)")
        if not b.look_limit_ok(s):
            raise ValueError("Today's online-look limit is reached")
        photo, source = self._aifun_dark_check(self._aifun_sample(), s)
        b.look_limit.take(s["look_daily_limit"])
        aspect = 0.8 if lk["kind"] == "cover" else 1.0
        prompt = ailook.build_prompt(lk, s, None, aspect)
        prov = s["aifun_provider"]
        model = A_pick_model(s, b)
        res = ailook.make(photo, prompt, kind=lk["kind"], aspect=aspect, pay=s["online_pay"], timeout=float(s["aifun_timeout"]),
                          provider=prov, key=b.aifun_key.get(prov) if s["online_pay"] == "own_key" and prov != "mock" else "",
                          model=model, quality=s["aifun_quality"], size=s["aifun_gemini_size"], base_url=b.aifun_base_url,
                          relay_url=b.relay_url_test or s["relay_url"],
                          token=b.look_token.get() if s["online_pay"] == "credits" else "", label=lk["name"])
        if res.credits is not None:
            b.look_credits = res.credits
        b.look_owner_error = res.error
        b.look_log.appendleft({"at": __import__("datetime").datetime.now().strftime("%d %b %H:%M:%S"),
                               "ok": res.image is not None, "seconds": res.seconds, "look": "owner test: " + lk["name"],
                               "photo": 0, "error": str(res.error)[:200]})
        out = {"error": res.error, "seconds": res.seconds, "prompt": prompt, "source": source,
               "sent_b64": self._aifun_thumb(photo, 320), "credits": res.credits}
        if res.image is not None:
            out["png_b64"] = self._aifun_thumb(res.image)
        return out

    def _aifun_sample(self):
        """Owner tests: the live camera if it gives a picture (stand in front of it), else the built-in sample."""
        import receipt as R
        try:
            return self.booth.preview.frame(), "camera"
        except camera_mod.CameraError:
            return R.demo_photo(), "sample"

    @staticmethod
    def _aifun_dark_check(got, s):
        """Owner tests: a black camera photo is refused before anything is billed."""
        import aifun as A
        photo, source = got
        why = A.dark_reason(photo, s["aifun_min_brightness"], s["aifun_min_detail"])
        if why:
            raise ValueError(f"The camera photo is {why}, so nothing was sent. Stand in front of the camera with good light and try again.")
        return photo, source

    def _aifun_one(self, photo, prompt, pick, s, model, size=""):
        import aifun as A
        prov = s["aifun_provider"]
        res = A.generate(photo, prompt, provider=prov, key=self.booth.aifun_key.get(prov) if prov != "mock" else "",
                         model=model, timeout=float(s["aifun_timeout"]), base_url=self.booth.aifun_base_url,
                         quality=s["aifun_quality"], size=size,
                         labels=self._aifun_test_labels(pick, model, prov), what="test")
        self.booth.counters.bump("aifun_ok" if res.image is not None else "aifun_fail")
        self.booth.aifun_log.appendleft({"at": __import__("datetime").datetime.now().strftime("%d %b %H:%M:%S"),
                                         "ok": res.image is not None, "seconds": res.seconds, "error": str(res.error)[:200],
                                         "picks": "owner test" + (f" ({model})" if model else ""),
                                         "photo": f"{photo.width}x{photo.height}",
                                         "cost": __import__("aispend").words(res.cost, s["aifun_usd_php"])})
        out = {"error": res.error, "seconds": res.seconds}
        if res.image is not None:
            out["png_b64"] = self._aifun_thumb(res.image)
        return out

    @staticmethod
    def _aifun_test_pick(s) -> dict:
        """The owner's test uses the first ready-made look, or the first scene, character and prop."""
        import aifun as A
        if s["aifun_pick"] != "parts":
            return {"look": A.looks(s)[0]}
        return {k: v[0] for k, v in A.options(s).items()}

    @staticmethod
    def _aifun_test_labels(pick, model, prov) -> tuple:
        import aifun as A
        labels = list(A.mock_labels(pick))
        if prov == "mock" and A.gemini_model(model):
            labels[2] = A.gemini_model(model)["label"]        # the compare shows which model each test picture stands for
        return tuple(labels)

    @staticmethod
    def _aifun_thumb(img, side=480):
        pic = img.copy()
        pic.thumbnail((side, side))
        buf = io.BytesIO()
        pic.convert("RGB").save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()

    def _aifun_ready_for_test(self, s, n: int):
        prov = s["aifun_provider"]
        if prov != "mock" and not self.booth.aifun_key.has_key(prov):
            raise ValueError("Save the API key for the chosen AI service first")
        if prov != "mock" and not self.booth.ai_load_ok():
            raise ValueError("The AI load is used up. Ask your booth supplier to add load.")
        lim = s["aifun_daily_limit"]
        if lim and self.booth.aifun_limit.today() + n > lim:
            raise ValueError("Daily limit reached")
        for _ in range(n):
            self.booth.aifun_limit.take(lim)

    # -- Art maker (hidden screen) ----------------------------------------
    def admin_art_state(self, body: dict) -> dict:
        """Everything the Art maker screen needs. The key itself never leaves the booth: only whether one is saved."""
        import aifun as A
        s = self.settings.get()
        prov = s["aifun_provider"]
        b = self.booth
        if prov == "openai" and b.aifun_key.has_key("openai") and not b.aifun_openai_models:
            try:
                self.admin_aifun_models({})            # free: which models this key may use
            except ValueError:
                pass
        model = (A.pick_openai_model(s["aifun_model"], b.aifun_openai_models) if prov == "openai"
                 else A.effective_model(prov, s["aifun_model"]))
        return {"ideas": artmaker.catalog(s["art_prompts"]), "kinds": artmaker.KIND_LABEL, "starter": artmaker.STARTER,
                "provider": prov, "provider_label": A.PROVIDER_LABEL.get(prov, prov), "model": model,
                "has_key": prov == "mock" or b.aifun_key.has_key(prov), "quality": s["aifun_quality"],
                "qualities": list(A.QUALITIES), "php_each": artmaker.price_each(s, b.aifun_openai_models),
                "php_each_set": s["art_php_each"], "usd_php": s["aifun_usd_php"],
                "status": self.art.status()}

    def admin_art_start(self, body: dict) -> dict:
        """Make the picked pictures. Needs confirm: true (the owner saw the cost and pressed the button)."""
        if body.get("confirm") is not True:
            raise ValueError("Press the confirm button after checking the cost")
        items = body.get("items")
        if isinstance(items, list):            # remember the owner's edited descriptions for next time
            saved = dict(self.settings.get()["art_prompts"])
            for it in items:
                if isinstance(it, dict) and isinstance(it.get("prompt"), str):
                    saved[artmaker.item_key(str(it.get("kind", "")), str(it.get("name", "")))] = it["prompt"]
            self.settings.update({"art_prompts": saved})
        return self.art.start(items, str(body.get("quality", "") or ""))

    def admin_art_status(self, body: dict) -> dict:
        return self.art.status()

    def admin_art_keep(self, body: dict) -> dict:
        kept = self.art.keep(str(body.get("id", "")), str(body.get("name", "") or ""))
        return {**self.art.status(), "kept": kept}

    def admin_art_discard(self, body: dict) -> dict:
        return self.art.discard(str(body.get("id", "")))

    def admin_art_stop(self, body: dict) -> dict:
        return self.art.stop()

    def admin_art_reset(self, body: dict) -> dict:
        """Put one idea's description back to the built-in text."""
        saved = dict(self.settings.get()["art_prompts"])
        saved.pop(artmaker.item_key(str(body.get("kind", "")), str(body.get("name", ""))), None)
        self.settings.update({"art_prompts": saved})
        return self.admin_art_state({})

    def admin_aifun_models(self, body: dict) -> dict:
        """Ask OpenAI which picture models the saved key may use (free; no picture is made)."""
        import aifun as A
        s = self.settings.get()
        key = self.booth.aifun_key.get("openai")
        if not key:
            raise ValueError("Save the OpenAI API key first")
        try:
            found = A.list_openai_image_models(key, timeout=min(30.0, float(s["aifun_timeout"])), base_url=self.booth.aifun_base_url)
        except A.AiFunError as e:
            self.booth.aifun_error = str(e)
            raise ValueError(str(e)) from None
        self.booth.aifun_openai_models = found
        if not found:
            msg = ("This OpenAI key can use no picture model. On platform.openai.com check that the key's project allows "
                   "image models, that the organization is verified (Settings, Organization, General) and that there is credit.")
            self.booth.aifun_error = msg
            raise ValueError(msg)
        return self.admin_state()

    def admin_aifun_test(self, body: dict) -> dict:
        """Make one AI picture with the settings as saved (live camera, else the built-in sample picture)."""
        import aifun as A
        s = self.settings.get()
        photo, source = self._aifun_dark_check(self._aifun_sample(), s)
        model = s["aifun_model"]
        if s["aifun_provider"] == "openai":
            self.admin_aifun_models({})                # what this key may use, before anything is billed
            usable = self.booth.aifun_openai_models
            if model and model not in usable and model not in A.OPENAI_RETIRED:
                raise ValueError(f"This OpenAI key cannot use \"{model[:60]}\". It can use: " + ", ".join(usable) + ". Pick one of these.")
            model = A.pick_openai_model(model, usable)
        self._aifun_ready_for_test(s, 1)
        pick = self._aifun_test_pick(s)
        prompt = A.prompt_for(pick, s["aifun_style"])
        out = self._aifun_one(photo, prompt, pick, s, model, s["aifun_gemini_size"])
        out["model"] = model
        self.booth.aifun_error = out["error"]
        out.update(prompt=prompt, source=source, sent_b64=self._aifun_thumb(photo, 320))   # the photo that went to the AI
        return out

    def admin_aifun_compare(self, body: dict) -> dict:
        """The same photo and picks through each Gemini picture model at once, to judge quality, time and price.
        Each picture is billed to the key (3 pictures)."""
        import aifun as A
        s = self.settings.get()
        if s["aifun_provider"] not in ("gemini", "mock"):
            raise ValueError("Pick Google Gemini as the AI service first")
        photo, source = self._aifun_dark_check(self._aifun_sample(), s)
        self._aifun_ready_for_test(s, len(A.GEMINI_MODELS))
        pick = self._aifun_test_pick(s)
        prompt = A.prompt_for(pick, s["aifun_style"])
        results: list = [None] * len(A.GEMINI_MODELS)

        def one(i, m):
            size = A.gemini_size(m["id"], s["aifun_gemini_size"])
            r = self._aifun_one(photo.copy(), prompt, pick, s, m["id"], size)
            r.update(model=m["id"], label=m["label"], size=A.SIZE_LABEL[size])
            results[i] = r
        threads = [threading.Thread(target=one, args=(i, m), daemon=True) for i, m in enumerate(A.GEMINI_MODELS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(float(s["aifun_timeout"]) * 3 + 30)
        results = [r or {"error": "no answer in time", "seconds": 0, "model": m["id"], "label": m["label"]}
                   for r, m in zip(results, A.GEMINI_MODELS)]
        errs = [r["error"] for r in results if r.get("error")]
        self.booth.aifun_error = errs[0] if errs else ""
        return {"results": results, "prompt": prompt, "source": source, "test_mode": s["aifun_provider"] == "mock",
                "sent_b64": self._aifun_thumb(photo, 320)}

    def admin_photo_preview(self, body: dict) -> dict:
        """The photo as it will print with the values on screen (not saved). Uses the live camera, else the sample picture."""
        import receipt as R
        keys = ("photo_brightness", "photo_contrast", "photo_local", "photo_sharpen", "photo_lift", "photo_dither")
        vals = validate_patch({k: body[k] for k in keys if k in body})
        merged = {**self.settings.get(), **vals}
        try:
            photo, source = self.booth.preview.frame(), "camera"
        except camera_mod.CameraError:
            photo, source = R.demo_photo(), "sample"
        w = 400
        tile = R.prepare_photo(photo, w, R.tile_height(photo, w), R.PhotoTune.from_settings(merged))
        buf = io.BytesIO()
        tile.save(buf, "PNG")
        return {"png_b64": base64.b64encode(buf.getvalue()).decode(), "source": source}

    def admin_qr_key(self, body: dict) -> dict:
        """Save (or with an empty key, remove) the PayMongo secret key. The key is never sent back."""
        key = body.get("key", "")
        if not isinstance(key, str):
            raise ValueError("key must be text")
        if key.strip():
            self.booth.qr_key.set(key)
        else:
            self.booth.qr_key.clear()
            if self.settings.get()["qr_provider"] == "paymongo":
                self.settings.update({"qr_enabled": False})
        return self.admin_state()

    def admin_qr_check(self, body: dict) -> dict:
        """Ask PayMongo whether it accepts the saved key. Makes no QR code and charges nothing."""
        b = self.booth
        if not b.qr_key.has_key():
            raise ValueError("Save the PayMongo secret key first")
        ok, msg = qrpay_mod.PayMongo(b.qr_key.get(), b.qr_base_url).check()
        b.qr_error = "" if ok else msg
        return {"ok": ok, "message": msg, "test": b.qr_key.is_test()}

    def admin_qr_simulate(self, body: dict) -> dict:
        """Hidden screen test button: mark the test QR code on the booth screen as paid (never a live code)."""
        pesos = self.booth.qr_simulate_paid()
        out = self.admin_state()
        out["message"] = f"Marked as paid: P{pesos}. The booth screen shows Paid and goes on." if pesos else "That code was already paid."
        return out

    def admin_coin_refund(self, body: dict) -> dict:
        self.booth.coin.refund_all()
        return self.admin_state()

    def _exit_now(self, code: int) -> None:
        try:
            self.close()                    # give coin credit back, release the camera
        except Exception:      # noqa: BLE001
            pass
        self.exit_fn(code)

    def admin_restart(self, body: dict) -> dict:
        if not wd.supervised():
            raise ValueError("This booth was not started by a supervisor, so it cannot restart itself. Close it and open it again.")
        if self.booth.state != "idle":
            raise ValueError("A customer is using the booth. Try again when the screen shows Tap to start.")
        self.journal.add("restart_asked", "the owner pressed Restart in Admin")
        t = threading.Timer(1.0, self._exit_now, args=(wd.EXIT_ASKED,))
        t.daemon = True
        t.start()
        return {"message": "Restarting. The booth screen comes back in a few seconds."}

    def admin_hotspot(self, body: dict) -> dict:
        return {"message": self.hotspot_apply()}

    def admin_setpin(self, body: dict, token) -> dict:
        new = body.get("new")
        if self.auth.has_pin():
            old = body.get("old")
            if not self.auth.check(token):
                raise PermissionError("login first")
            try:
                self.auth.login(str(old))            # must know the current PIN to change it
            except ValueError:
                raise ValueError("current PIN is wrong") from None
        self.auth.set_pin(new)
        return {"token": self.auth.login(new)}

    def admin_counters_reset(self, body: dict) -> dict:
        n = body.get("next_number")
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 9999:
            raise ValueError("number must be 1-9999")
        c = self.booth.counters
        with c.lock:
            c.d["next_number"] = n
            c._save()
        return self.admin_state()


def A_pick_model(s, booth) -> str:
    """The model for the own-key AI service as the booth would use it."""
    import aifun as A
    if s["aifun_provider"] == "openai":
        return A.pick_openai_model(s["aifun_model"], booth.aifun_openai_models)
    return s["aifun_model"]


ADMIN_POST = {
    "license/activate": "admin_license_activate", "license/refresh": "admin_license_refresh",
    "license/remove": "admin_license_remove",
    "settings": "admin_settings", "logo": "admin_logo", "logo/clear": "admin_logo_clear",
    "companion/add": "admin_companion_add", "companion/remove": "admin_companion_remove",
    "background/add": "admin_background_add", "background/remove": "admin_background_remove",
    "mp/add": "admin_mp_add", "mp/points": "admin_mp_points", "mp/remove": "admin_mp_remove",
    "pframe/add": "admin_pframe_add", "pframe/remove": "admin_pframe_remove",
    "cover/add": "admin_cover_add", "cover/remove": "admin_cover_remove", "chroma/calibrate": "admin_chroma_calibrate",
    "printer/test": "admin_printer_test", "printer/receipt": "admin_receipt_test",
    "coin/simulate": "admin_coin_simulate", "coin/refund": "admin_coin_refund",
    "qr/key": "admin_qr_key", "qr/check": "admin_qr_check", "qr/simulate": "admin_qr_simulate",
    "hotspot/apply": "admin_hotspot", "counters": "admin_counters_reset", "restart": "admin_restart",
    "photo/preview": "admin_photo_preview", "camera/rescan": "admin_camera_rescan", "vision/key": "admin_vision_key", "vision/test": "admin_vision_test", "vision/models": "admin_vision_models",
    "aifun/key": "admin_aifun_key", "aifun/test": "admin_aifun_test", "aifun/compare": "admin_aifun_compare",
    "aifun/models": "admin_aifun_models",
    "credit/token": "admin_credit_token", "supplier/token": "admin_supplier_token", "supplier/check": "admin_supplier_check", "credit/balance": "admin_credit_balance", "look/test": "admin_look_test",
    "art/state": "admin_art_state", "art/start": "admin_art_start", "art/status": "admin_art_status",
    "art/keep": "admin_art_keep", "art/discard": "admin_art_discard", "art/stop": "admin_art_stop",
    "art/reset": "admin_art_reset",
    "robot/preview": "admin_robot_preview", "robot/relearn": "admin_robot_relearn", "robot/test": "admin_robot_test",
    "firewall/check": "admin_firewall_check", "firewall/fix": "admin_firewall_fix",
    "storage/folders": "admin_storage_folders", "storage/newfolder": "admin_storage_newfolder",
    "storage/clean": "admin_storage_clean", "storage/status": "admin_storage_status",
}
# the supplier's hidden screen: admin login AND the supplier PIN token (header X-RNF-Super)
SUPER_POST = {"cost": "super_cost", "wallet": "super_wallet", "prices": "super_prices", "spend_clear": "super_spend_clear"}
SUPER_ONLY_SETTINGS = ("aifun_usd_php",)
HUMOR_POST = {"add": "add", "delete": "delete", "disable": "disable",
              "settings": "settings", "import": "import_"}
KIOSK_POST = ("start", "mode", "template", "calkind", "calendar", "caldesign", "masterpiece", "people", "capture", "retake", "background", "pframe", "reframe", "print", "copy", "end", "ping",
              "ai_pick", "ai_idea", "ai_how", "ai_back", "ai_agree", "ai_retry", "ai_plain", "pay_qr", "pay_continue", "pay_cancel",
              "video_problem", "look", "look_retry")


def make_handler(app: App, allowed_hosts: set):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RNFKiosk"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype, extra=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _host_ok(self):
            if self.headers.get("Host", "") in allowed_hosts:
                return True
            self._json(403, {"error": "forbidden host"})
            return False

        def _token(self):
            return self.headers.get("X-RNF-Token")

        def _admin_ok(self):
            if app.auth.check(self._token()):
                app.note_ui("admin")
                return True
            self._json(401, {"error": "login required"})
            return False

        def _fail(self, e):
            if isinstance(e, PermissionError):
                return self._json(401, {"error": str(e)})
            if isinstance(e, LookupError):
                return self._json(404, {"error": "not found"})
            if isinstance(e, ValueError):
                code = 409 if "turn on built-in" in str(e) else 400
                return self._json(code, {"error": humor_api.clean_error(e)})
            self._json(500, {"error": "server error"})

        # -- GET --------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return
            url = urlparse(self.path)
            p = url.path
            try:
                if p in ("/", "/kiosk"):
                    return self._send(200, (UI_DIR / "kiosk.html").read_bytes(),
                                      "text/html; charset=utf-8")
                if p == "/api/health":
                    h = app.health()
                    return self._json(200 if h["ok"] else 503, h)
                if p == "/admin":
                    app.note_ui("admin")
                    return self._send(200, (UI_DIR / "admin.html").read_bytes(),
                                      "text/html; charset=utf-8")
                if p in ASSETS:     # fixed list of bundled files, never a path from the request
                    name, ctype = ASSETS[p]
                    return self._send(200, (UI_DIR / "fonts" / name).read_bytes(), ctype)
                if p == "/favicon.ico":
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if p == "/camera.mjpg":
                    return self._mjpeg()
                if p == "/api/kiosk/state":
                    return self._json(200, app.kiosk_state())
                if p == "/api/kiosk/robot":
                    return self._json(200, app.booth.robot_public())
                if p == "/api/kiosk/qr.png":
                    which = parse_qs(url.query).get("which", [""])[0]
                    return self._send(200, app.qr_png(which), "image/png")
                if p == "/api/kiosk/photo.jpg":
                    ph = app.booth.photo
                    if ph is None:
                        raise LookupError("no photo")
                    return self._send(200, camera_mod.to_jpeg(ph, 80, 800), "image/jpeg")
                if p == "/api/kiosk/full.jpg" or (p.startswith("/api/kiosk/fullframe/") and p.endswith(".jpg")):
                    try:
                        idx = int(p[len("/api/kiosk/fullframe/"):-4]) if p != "/api/kiosk/full.jpg" else None
                    except ValueError:
                        idx = -1
                    ph = app.booth.full_image(idx)
                    if ph is None:
                        raise LookupError("no photo")
                    return self._send(200, camera_mod.to_jpeg(ph, 85, 1100), "image/jpeg")
                if p.startswith("/api/kiosk/template/") and p.endswith(".png"):
                    return self._send(200, app.template_png(unquote(p[len("/api/kiosk/template/"):-4])), "image/png")
                if p.startswith("/api/kiosk/frame/") and p.endswith(".jpg"):
                    try:
                        ph = app.booth.frame_image(int(p[len("/api/kiosk/frame/"):-4]))
                    except ValueError:
                        ph = None
                    if ph is None:
                        raise LookupError("no photo")
                    return self._send(200, camera_mod.to_jpeg(ph, 80, 600), "image/jpeg")
                if p == "/api/kiosk/backgrounds":
                    return self._json(200, app.backgrounds_list())
                if p.startswith("/api/kiosk/background/") and p.endswith(".png"):
                    return self._send(200, app.background_png(unquote(p[len("/api/kiosk/background/"):-4])), "image/png")
                if p == "/api/kiosk/looks":
                    return self._json(200, app.looks_list())
                if p.startswith("/api/kiosk/look/") and p.endswith(".png"):
                    return self._send(200, app.look_png(unquote(p[len("/api/kiosk/look/"):-4])), "image/png")
                if p == "/api/kiosk/frames":
                    return self._json(200, app.frames_list())
                if p.startswith("/api/kiosk/pframe/") and p.endswith(".png"):
                    return self._send(200, app.frame_png(unquote(p[len("/api/kiosk/pframe/"):-4])), "image/png")
                if p.startswith("/api/kiosk/pframe_live/") and p.endswith(".png"):
                    aspect = parse_qs(url.query).get("a", [""])[0]
                    return self._send(200, app.frame_live_png(unquote(p[len("/api/kiosk/pframe_live/"):-4]), aspect), "image/png")
                if p == "/api/kiosk/stickers":
                    return self._json(200, app.stickers_list())
                if p.startswith("/api/kiosk/sticker/") and p.endswith(".png"):
                    sid = unquote(p[len("/api/kiosk/sticker/"):-4])
                    return self._send(200, app.sticker_png(sid), "image/png")
                if p == "/api/kiosk/payqr.png":
                    png = app.booth.pay_png()
                    if png is None:
                        raise LookupError("no qr")
                    return self._send(200, png, "image/png")
                if p.startswith("/api/kiosk/mp/") and p.endswith(".jpg"):
                    return self._send(200, app.masterpiece_jpeg(unquote(p[len("/api/kiosk/mp/"):-4])), "image/jpeg")
                if p == "/api/kiosk/calendar.jpg":
                    jpg = app.booth.cal_preview_jpeg()
                    if jpg is None:
                        raise LookupError("no calendar")
                    return self._send(200, jpg, "image/jpeg")
                if p == "/api/kiosk/calendar_review.jpg":
                    jpg = app.booth.cal_review_jpeg()
                    if jpg is None:
                        raise LookupError("no calendar")
                    return self._send(200, jpg, "image/jpeg")
                if p == "/api/kiosk/receipt.png":
                    png = app.booth.sim_receipt_png()
                    if png is None:
                        raise LookupError("no receipt")
                    return self._send(200, png, "image/png")
                if p == "/api/admin/status":
                    return self._json(200, app.admin_status(self._token()))
                if p.startswith("/api/admin/"):
                    if not self._admin_ok():
                        return
                    if p == "/api/admin/state":
                        return self._json(200, app.admin_state())
                    if p.startswith("/api/admin/sticker/") and p.endswith(".png"):
                        art = companions_mod.art_for(unquote(p[len("/api/admin/sticker/"):-4]), app.booth.companions)
                        art.thumbnail((240, 360), Image.LANCZOS)
                        buf = io.BytesIO(); art.save(buf, "PNG")
                        return self._send(200, buf.getvalue(), "image/png")
                    if p.startswith("/api/admin/background/") and p.endswith(".png"):
                        return self._send(200, app.background_png(unquote(p[len("/api/admin/background/"):-4]), admin=True), "image/png")
                    if p.startswith("/api/admin/mp/") and p.endswith(".jpg"):
                        return self._send(200, app.masterpiece_jpeg(unquote(p[len("/api/admin/mp/"):-4]), admin=True), "image/jpeg")
                    if p.startswith("/api/admin/look/") and p.endswith(".png"):
                        return self._send(200, app.look_png(unquote(p[len("/api/admin/look/"):-4]), admin=True), "image/png")
                    if p.startswith("/api/admin/pframe/") and p.endswith(".png"):
                        return self._send(200, app.frame_png(unquote(p[len("/api/admin/pframe/"):-4]), admin=True), "image/png")
                    if p.startswith("/api/admin/art/") and p.endswith(".png"):
                        return self._send(200, app.art.thumb(p[len("/api/admin/art/"):-4]), "image/png")
                    if p == "/api/admin/blend.jpg":
                        return self._send(200, app.admin_blend_preview(parse_qs(url.query)), "image/jpeg")
                    if p == "/api/admin/chroma.jpg":
                        return self._send(200, app.admin_chroma_preview(parse_qs(url.query)), "image/jpeg")
                    if p == "/api/admin/logo.png":
                        return self._send(200, app.admin_logo_png(), "image/png")
                    if p == "/api/admin/camera.jpg":
                        return self._send(200, app.admin_camera_snapshot(), "image/jpeg")
                    if p == "/api/admin/humor/state":
                        return self._json(200, app.humor.state())
                    if p == "/api/admin/humor/export":
                        body = json.dumps(app.humor.export(), ensure_ascii=False, indent=2).encode()
                        return self._send(200, body, "application/json; charset=utf-8", [
                            ("Content-Disposition", 'attachment; filename="rnf-humor-backup.json"')])
                    if p == "/api/admin/humor/preview.png":
                        return self._send(200, app.humor.preview(parse_qs(url.query)), "image/png")
                self._json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:      # noqa: BLE001
                self._fail(e)

        def _mjpeg(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=rnfframe")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                for chunk in app.booth.preview.mjpeg(stop=app.stop.is_set, transform=app.booth.live_frame):
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        # -- POST -------------------------------------------------------
        def _video_upload(self, n):
            """Video Guestbook: the touch screen sends the finished recording as the raw request body."""
            limit = videoshare.max_bytes(app.settings.get()["video_seconds"])
            if n <= 0 or n > limit:
                self.close_connection = True
                if n > limit:
                    app.booth.video_problem("the video file was too big")
                return self._json(413 if n > limit else 400, {"error": "That video was too big. Please record a shorter one."
                                                               if n > limit else "empty video"})
            try:
                data = self.rfile.read(n)
                if len(data) != n:
                    return self._json(400, {"error": "the video did not arrive whole"})
                app.booth.video_upload(data)
                return self._json(200, app.kiosk_state())
            except booth_mod.BoothError as e:
                return self._json(400, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                return None
            except Exception as e:      # noqa: BLE001
                return self._fail(e)

        def do_POST(self):
            if not self._host_ok():
                return
            if self.headers.get("X-RNF") != "1":
                return self._json(403, {"error": "missing X-RNF header"})
            p = urlparse(self.path).path
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._json(400, {"error": "bad length"})
            if p == "/api/kiosk/video_upload":
                return self._video_upload(n)
            limit = MAX_LOGO_BODY if p in ("/api/admin/logo", "/api/admin/companion/add", "/api/admin/background/add",
                                           "/api/admin/pframe/add", "/api/admin/cover/add") else MAX_BODY
            if p == "/api/admin/mp/add":
                limit = MAX_PAINTING_BODY
            if n < 0 or n > limit:
                self.close_connection = True
                return self._json(413, {"error": "file too big"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "bad JSON"})
            try:
                if p.startswith("/api/kiosk/"):
                    name = p[len("/api/kiosk/"):]
                    if name not in KIOSK_POST:
                        raise LookupError(name)
                    return self._json(200, app.kiosk_post(name, body))
                if p == "/api/admin/login":
                    try:
                        return self._json(200, {"token": app.auth.login(str(body.get("pin", "")))})
                    except ValueError as e:
                        return self._json(401, {"error": str(e)})
                if p == "/api/admin/setpin":
                    if app.auth.has_pin() and not self._admin_ok():
                        return
                    return self._json(200, app.admin_setpin(body, self._token()))
                if p == "/api/admin/logout":
                    app.auth.logout(self._token())
                    app.super_auth.logout(self.headers.get("X-RNF-Super"))
                    return self._json(200, {"ok": True})
                if p.startswith("/api/admin/super/"):
                    if not self._admin_ok():
                        return
                    name = p[len("/api/admin/super/"):]
                    stoken = self.headers.get("X-RNF-Super")
                    if name == "status":
                        return self._json(200, app.super_status(stoken))
                    if name == "login":
                        try:
                            return self._json(200, {"token": app.super_auth.login(str(body.get("pin", "")))})
                        except ValueError as e:
                            return self._json(403, {"error": str(e)})     # 403, not 401: the admin login stays
                    if name == "setpin":
                        return self._json(200, app.super_setpin(body, stoken))
                    if name == "logout":
                        app.super_auth.logout(stoken)
                        return self._json(200, {"ok": True})
                    if name not in SUPER_POST:
                        raise LookupError(p)
                    if not app.super_auth.check(stoken):
                        return self._json(403, {"error": "supplier PIN needed"})
                    return self._json(200, getattr(app, SUPER_POST[name])(body))
                if p.startswith("/api/admin/humor/"):
                    if not self._admin_ok():
                        return
                    name = HUMOR_POST.get(p[len("/api/admin/humor/"):])
                    if not name:
                        raise LookupError(p)
                    return self._json(200, getattr(app.humor, name)(body))
                if p.startswith("/api/admin/"):
                    if not self._admin_ok():
                        return
                    name = ADMIN_POST.get(p[len("/api/admin/"):])
                    if not name:
                        raise LookupError(p)
                    return self._json(200, getattr(app, name)(body))
                self._json(404, {"error": "not found"})
            except booth_mod.BoothError as e:
                self._json(400, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:      # noqa: BLE001
                self._fail(e)

    return Handler


def create_server(app: App, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), lambda *a, **k: None)
    p = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(app, {f"127.0.0.1:{p}", f"localhost:{p}"})
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None      # client hang-ups are not errors
    return srv


def start_watchdog(app: App, port: int) -> None:
    """Log the start, begin the self-checks and tell systemd (if it started us) that the booth is up."""
    app.journal.add("start", "booth started" + (" (supervised)" if wd.supervised() else " (no supervisor)"))
    app.monitor = wd.Monitor(app, port)
    app.monitor.start()
    wd.sd_notify("READY=1")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RNF kiosk server")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    a = ap.parse_args(argv)
    app = App(a.data, key_backup_dir=keyvault.default_dir())   # saved keys also kept outside the booth folder
    srv = create_server(app, a.port)
    print(f"RNF kiosk: http://127.0.0.1:{srv.server_address[1]}/  (data: {a.data})", flush=True)
    start_watchdog(app, srv.server_address[1])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
