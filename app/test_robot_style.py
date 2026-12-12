"""Robot look option: 1 robot head (default) or 2 face only (glowing eyes and mouth, no head)."""
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import robot as RB  # noqa: E402
import settings as S  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KIOSK = (ROOT / "ui" / "kiosk.html").read_text(encoding="utf-8")
ADMIN = (ROOT / "ui" / "admin.html").read_text(encoding="utf-8")


def test_default_is_the_current_head_look():
    assert S.DEFAULTS["robot_style"] == "head"
    assert RB.STYLES == ("head", "face")


@pytest.mark.parametrize("v", ["head", "face"])
def test_both_looks_are_accepted(v):
    assert S.validate_patch({"robot_style": v}) == {"robot_style": v}


@pytest.mark.parametrize("v", ["", "Face", "skull", 2, None, True])
def test_other_values_are_refused(v):
    with pytest.raises(ValueError):
        S.validate_patch({"robot_style": v})


def test_kiosk_state_and_admin_carry_the_look(tmp_path):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path, sync_print=True)
    try:
        assert c.j("GET", "/api/kiosk/state")[1]["robot_style"] == "head"
        c.app.settings.update({"robot_idle": True, "robot_style": "face"})
        assert c.j("GET", "/api/kiosk/state")[1]["robot_style"] == "face"
        assert c.app.admin_state()["robot"]["styles"] == ["head", "face"]
        c.app.settings.update({"robot_style": "head"})
        assert c.j("GET", "/api/kiosk/state")[1]["robot_style"] == "head"
    finally:
        TK.close(c)


def test_face_look_hides_every_head_part_but_keeps_the_face():
    svg = KIOSK[KIOSK.index('<svg id="rf"'):KIOSK.index("</svg>", KIOSK.index('<svg id="rf"'))]
    head = svg[svg.index('<g id="rfHead">'):svg.index('<g id="rfFeat">')]
    # every drawn shape before the face features is a head part marked "hd"
    shapes = re.findall(r"<(line|circle|rect|path|ellipse)\b[^>]*>", head)
    tags = re.findall(r"<(?:line|circle|rect|path|ellipse)\b([^>]*)>", head)
    assert shapes and all(re.search(r'class="[^"]*\bhd\b', t) for t in tags)
    feat = svg[svg.index('<g id="rfFeat">'):]
    assert 'id="rfEyes"' in feat and 'class="mouth"' in feat and "hd" not in feat.split("</g>\n            <text")[0]
    assert '#robotPanel[data-style="face"] #rf .hd{display:none}' in KIOSK
    assert 'dataset.style = rbLook' in KIOSK and 'classList.toggle("robotface"' in KIOSK


def test_admin_offers_both_looks_and_saves_the_choice():
    assert '"Robot look"' in ADMIN and "robot_style: look.get()" in ADMIN
    assert "1. Robot head" in ADMIN and "2. Face only" in ADMIN
