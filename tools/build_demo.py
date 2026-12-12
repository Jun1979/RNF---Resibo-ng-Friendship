"""Build demo/index.html: the whole booth flow in one self-contained page.

It takes the real ui/kiosk.html and the real content/humor files, and swaps the
server, the camera and the printer for code that runs in the browser (tools/demo_shim.js).
Usage:  python3 tools/build_demo.py        (writes demo/index.html)
"""
import base64
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import humor as H  # noqa: E402
import qr  # noqa: E402


def sub(text: str, old: str, new: str, count: int = 1) -> str:
    """Replace and fail loudly if kiosk.html changed and the patch no longer matches."""
    if text.count(old) < 1:
        raise SystemExit(f"demo build: pattern not found in ui/kiosk.html:\n{old[:120]}")
    return text.replace(old, new, count)


def png_uri(text: str) -> str:
    buf = io.BytesIO()
    qr.qr_image(text, scale=6, border=2, ecc="M").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def pool_json() -> str:
    pool = H.load_pool()

    def conv(lines):
        return [{"t": l.text, "c": l.cents, "g": sorted(l.tags), "n": sorted(l.needs)} for l in lines]
    return json.dumps({"stores": conv(pool.stores), "items": conv(pool.items),
                       "closings": conv(pool.closings), "hulas": conv(pool.hulas), "quotes": conv(pool.quotes), "totals": conv(pool.totals)},
                      ensure_ascii=False, separators=(",", ":"))


CSS = """
#rcptView{position:absolute;inset:0;z-index:10;background:rgba(20,16,10,.82);display:none;flex-direction:column;align-items:center;padding:2vmin;gap:2vmin}
#rcptView.on{display:flex}
#rcptView .hd{color:#fff;font-weight:700;font-size:clamp(14px,2.8vmin,22px);text-align:center}
#rcptScroll{flex:1;min-height:0;width:100%;overflow-y:auto;text-align:center;-webkit-overflow-scrolling:touch}
#rcptCanvas{width:min(92%,440px);height:auto;background:#fff;box-shadow:0 1vmin 3vmin rgba(0,0,0,.5);image-rendering:auto}
#rcptView .bar{display:flex;gap:2vmin;flex-wrap:wrap;justify-content:center}
#rcptView .btn{min-height:9vmin;font-size:clamp(16px,3.6vmin,28px);padding:1.2vmin 3vmin}
#demoNote{max-width:90%}
#adminBtn{cursor:default}
"""

OVERLAY = """
<div id="rcptView"><div class="hd">This is what the printer will print (demo)</div>
  <div id="rcptScroll"><canvas id="rcptCanvas" width="576" height="10"></canvas></div>
  <div class="bar"><button class="btn alt" id="rcptSave">Save receipt</button>
  <button class="btn" id="rcptClose">Continue</button></div></div>
"""


def build() -> str:
    s = (ROOT / "ui" / "kiosk.html").read_text(encoding="utf-8")
    shim = (ROOT / "tools" / "demo_shim.js").read_text(encoding="utf-8")
    shim = sub(shim, "/*__POOL__*/null", pool_json())
    shim = sub(shim, "/*__NUMW__*/null", json.dumps({str(k): v for k, v in H.NUMBER_WORDS.items()}))
    shim = sub(shim, "/*__QR__*/null", json.dumps({
        "wifi": png_uri(qr.wifi_payload("RNF-Booth", "demo-only")),
        "url": png_uri("https://example.com/rnf-demo-photo")}))

    s = sub(s, "<title>Friendship Receipt</title>", "<title>Friendship Receipt - demo</title>")
    font = base64.b64encode((ROOT / "ui" / "fonts" / "DMSans-var.woff2").read_bytes()).decode()
    s = sub(s, "url(/assets/DMSans-var.woff2)", "url(data:font/woff2;base64," + font + ")")   # one self-contained file
    s = sub(s, "</style>", CSS + "</style>")
    s = sub(s, '<img id="cam" alt="">', '<canvas id="cam" width="640" height="480"></canvas>')
    s = sub(s, '<p class="small" id="coinInfo"></p>',
            '<p class="small" id="coinInfo"></p>\n    <p class="small" id="demoNote">DEMO: runs in the browser only. '
            'No printer and no photo upload.</p>')
    s = sub(s, '<button id="adminBtn" aria-label="Admin">Admin</button>', '<button id="adminBtn" aria-label="Demo">DEMO</button>')
    s = sub(s, '<div id="wait"><h2>One moment...</h2></div>', '<div id="wait"><h2>One moment...</h2></div>' + OVERLAY)
    s = sub(s, '$("cam").src = "/camera.mjpg?t=" + Date.now(); $("camProblem").classList.remove("on"); camWatch(); }\n  else if ($("cam").getAttribute("src")){ $("cam").removeAttribute("src"); }',
            'DEMO.camStart(); }\n  else { DEMO.camStop(); }')
    s = re.sub(r"/\*CAMWATCH\*/.*?/\*ENDCAMWATCH\*/", "function camWatch(){}", s, count=1, flags=re.S)
    s, n = re.subn(r"/\*ROBOTDEMO\*/.*?/\*ENDROBOTDEMO\*/", "", s, count=1, flags=re.S)   # owner preview needs the booth
    if n != 1:
        raise SystemExit("demo build: robot preview block not found")
    s = sub(s, 'im.src = "/api/kiosk/full.jpg?t=" + Date.now();', 'im.src = DEMO.photoURL();')
    s = sub(s, '$("qrWifi").src = "/api/kiosk/qr.png?which=wifi&t=" + Date.now();', '$("qrWifi").src = DEMO.qr("wifi");')
    s = sub(s, '$("qrUrl").src = "/api/kiosk/qr.png?which=url&t=" + Date.now();', '$("qrUrl").src = DEMO.qr("url");')
    s = re.sub(r"async function api\(path, body\)\{.*?\n\}\n", "async function api(path, body){ return DEMO.api(path, body); }\n", s, count=1, flags=re.S)
    if "DEMO.api" not in s:
        raise SystemExit("demo build: api() was not replaced")
    s = sub(s, '$("adminBtn").onclick = () => { location.href = "/admin"; };',
            '$("adminBtn").onclick = () => DEMO.about();\n'
            '$("rcptClose").onclick = () => DEMO.hideReceipt();\n$("rcptSave").onclick = () => DEMO.saveReceipt();')
    s = sub(s, '<script>\n"use strict";\nconst $ =', "<script>\n" + shim + "\n</script>\n<script>\n\"use strict\";\nconst $ =")
    return s


def main() -> int:
    out = ROOT / "demo" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(build(), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
