"""Local admin server for the humor pool (hidden admin screen).

Serves ui/admin.html and a small JSON API so the buyer can add their own
store names, items, closing lines and hula lines, switch built-in lines off,
back up / restore their lines, and see a live receipt preview.

Safety:
  * listens on 127.0.0.1 only (never on the network)
  * rejects requests whose Host header is not localhost (DNS rebinding)
  * POSTs must carry the header  X-RNF: 1  and a JSON body (blocks forms
    posted from other web pages)
  * every line goes through the same validation as the built-in files
  * the preview uses a synthetic demo photo; no customer photo is touched

The admin PIN and the Ctrl+Shift+Alt+S hotkey belong to the kiosk UI that
opens this page; they are not part of this server yet.

Run:  python3 app/admin_server.py            (data goes to ./data)
      python3 app/admin_server.py --data /var/lib/rnf --port 8765
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import random
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import humor as H  # noqa: E402
import receipt as R  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
UI_FILE = ROOT / "ui" / "admin.html"
MAX_BODY = 1_000_000
DEFAULT_PORT = 8765

_DEMO = None


def _demo_photo():
    global _DEMO
    if _DEMO is None:
        _DEMO = R.demo_photo()
    return _DEMO


class Api:
    """All admin operations; the HTTP handler only routes to these."""

    def __init__(self, store: H.CustomStore):
        self.store = store
        self.lock = threading.Lock()

    def state(self) -> dict:
        built = H.load_builtin()
        out = {"settings": dict(self.store.settings), "tags": {
            "people": sorted(H.PEOPLE_TAGS, key=["solo", "duo", "trio", "group"].index),
            "time": ["umaga", "tanghali", "hapon", "gabi"],
            "day": ["weekend", "weekday"]},
            "fields": sorted(H.FIELDS), "kinds": {}}
        for kind in H.KINDS:
            off = set(self.store.data["disabled"][kind])
            builtin = [{"text": l.text, "tags": sorted(l.tags),
                        "price": f"{l.cents / 100:.2f}" if kind == "items" else None,
                        "disabled": l.text in off} for l in built[kind]]
            mine = [dict(e, index=i)
                    for i, e in enumerate(self.store.entries(kind))]
            out["kinds"][kind] = {
                "label": H.KIND_LABEL[kind], "max_len": H.MAX_LEN[kind],
                "builtin": builtin, "custom": mine}
        try:
            pool = H.load_pool(custom=self.store)
            out["counts"] = pool.counts()
            out["variety"] = pool.variety()
            out["pool_error"] = None
        except ValueError as e:
            out["counts"], out["variety"], out["pool_error"] = None, 0, str(e)
        return out

    def add(self, b: dict) -> dict:
        with self.lock:
            self.store.add(_kind(b), str(b.get("text", "")), b.get("price", "0"),
                           b.get("tags", []))
        return self.state()

    def delete(self, b: dict) -> dict:
        with self.lock:
            self.store.delete(_kind(b), _int(b.get("index")))
        return self.state()

    def disable(self, b: dict) -> dict:
        with self.lock:
            self.store.set_disabled(_kind(b), str(b.get("text", "")),
                                    bool(b.get("disabled")))
        return self.state()

    def settings(self, b: dict) -> dict:
        with self.lock:
            self.store.set_settings(b.get("include_builtin"),
                                    b.get("custom_boost"))
        return self.state()

    def import_(self, b: dict) -> dict:
        if not isinstance(b.get("data"), dict):
            raise ValueError("file is not a RNF humor backup")
        with self.lock:
            res = self.store.import_data(b["data"], bool(b.get("replace")))
        st = self.state()
        st["import"] = res
        return st

    def export(self) -> dict:
        return self.store.export_data()

    def preview(self, q: dict) -> bytes:
        layout = q.get("layout", ["short"])[0]
        if layout not in ("short", "full"):
            raise ValueError("layout must be short or full")
        width = _int(q.get("width", ["576"])[0])
        if width not in (384, 576):
            raise ValueError("width must be 384 or 576")
        people_raw = q.get("people", [""])[0]
        people = None if people_raw in ("", "0", "none") else _int(people_raw)
        if people is not None and not 1 <= people <= 99:
            raise ValueError("people must be 1-99")
        seed = q.get("seed", [""])[0]
        rng = random.Random(_int(seed) if seed else None)
        theme = q.get("theme", [""])[0] or None
        with self.lock:
            pool = H.load_pool(custom=self.store, theme=theme)
        r = R.make_receipt(pool, rng, number=rng.randint(1, 9999),
                           when=dt.datetime.now(), people=people)
        img = R.render(r, _demo_photo(), layout, width)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()


def _clean(e: Exception) -> str:
    """Drop internal 'line: ' style prefixes from messages shown to the buyer."""
    return re.sub(r"^(line|custom|price): ", "", str(e))


def _kind(b: dict) -> str:
    k = b.get("kind")
    if k not in H.KINDS:
        raise ValueError("unknown kind")
    return k


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError("expected a whole number") from None


POST_ROUTES = {"/api/add": "add", "/api/delete": "delete",
               "/api/disable": "disable", "/api/settings": "settings",
               "/api/import": "import_"}


def make_handler(api: Api, allowed_hosts: set):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RNFAdmin"
        sys_version = ""

        def log_message(self, *a):  # keep the kiosk console quiet
            pass

        # -- helpers -------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str, extra=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' blob: data:; "
                             "style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            if self.headers.get("Host", "") in allowed_hosts:
                return True
            self._json(403, {"error": "forbidden host"})
            return False

        # -- routes --------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return
            url = urlparse(self.path)
            try:
                if url.path in ("/", "/admin"):
                    self._send(200, UI_FILE.read_bytes(),
                               "text/html; charset=utf-8")
                elif url.path == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                elif url.path == "/api/state":
                    self._json(200, api.state())
                elif url.path == "/api/export":
                    body = json.dumps(api.export(), ensure_ascii=False,
                                      indent=2).encode()
                    self._send(200, body, "application/json; charset=utf-8", [
                        ("Content-Disposition",
                         'attachment; filename="rnf-humor-backup.json"')])
                elif url.path == "/api/preview.png":
                    self._send(200, api.preview(parse_qs(url.query)),
                               "image/png")
                else:
                    self._json(404, {"error": "not found"})
            except ValueError as e:
                code = 409 if "turn on built-in" in str(e) else 400
                self._json(code, {"error": _clean(e)})
            except Exception:  # never leak a traceback to the browser
                self._json(500, {"error": "server error"})

        def do_POST(self):
            if not self._host_ok():
                return
            if self.headers.get("X-RNF") != "1":
                return self._json(403, {"error": "missing X-RNF header"})
            name = POST_ROUTES.get(urlparse(self.path).path)
            if not name:
                return self._json(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._json(400, {"error": "bad length"})
            if n > MAX_BODY:
                return self._json(413, {"error": "file too big"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "bad JSON"})
            try:
                self._json(200, getattr(api, name)(body))
            except ValueError as e:
                self._json(400, {"error": _clean(e)})
            except Exception:
                self._json(500, {"error": "server error"})

    return Handler


def create_server(data_dir: Path, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Build the server (bound to 127.0.0.1). port=0 picks a free port."""
    store = H.CustomStore(Path(data_dir) / "humor_custom.json")
    srv = ThreadingHTTPServer(("127.0.0.1", port), lambda *a, **k: None)
    p = srv.server_address[1]
    handler = make_handler(Api(store), {f"127.0.0.1:{p}", f"localhost:{p}"})
    srv.RequestHandlerClass = handler
    srv.daemon_threads = True
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RNF humor admin server")
    ap.add_argument("--data", type=Path, default=ROOT / "data",
                    help="folder for humor_custom.json (default ./data)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    a = ap.parse_args(argv)
    srv = create_server(a.data, a.port)
    print(f"Humor admin: http://127.0.0.1:{srv.server_address[1]}/  "
          f"(data: {a.data})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
