"""The browser demo is built from the real kiosk page and the real humor files."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
sys.path.insert(0, os.path.dirname(__file__))

import build_demo  # noqa: E402
import humor as H  # noqa: E402


def test_demo_builds_and_is_self_contained():
    html = build_demo.build()
    assert "DEMO.api" in html and "DEMO.camStart" in html
    # nothing may talk to a server or load anything from outside
    for bad in ("fetch(", "/camera.mjpg", "/api/kiosk/photo.jpg", "/api/kiosk/qr.png", "XMLHttpRequest", "/admin"):
        assert bad not in html, bad
    assert not re.search(r'(src|href)="https?://', html)
    assert "Ctrl" not in html


def test_demo_pool_matches_builtin_humor():
    html = build_demo.build()
    pool = H.load_pool()
    import json
    m = re.search(r"const POOL = (\{.*?\});\n", html, re.S)
    data = json.loads(m.group(1))
    assert {k: len(v) for k, v in data.items()} == {k: len(getattr(pool, k)) for k in data}
    assert any(l["g"] for l in data["hulas"]) and any(l["n"] for l in data["hulas"])
