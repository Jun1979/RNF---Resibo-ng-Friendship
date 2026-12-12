"""Build the robot buddy pictures (app/robot_art/*.png) from one vector drawing.

The booth itself never runs this: the PNG files are committed, so the kiosk needs no SVG library.
Run it again only after changing the drawing:  python3 tools/robot_art.py   (needs rsvg-convert)

The same head (white shell, dark face screen, glowing eyes, yellow antenna light) is drawn live on the
idle screen in ui/kiosk.html, so the buddy on the photo matches the robot the customer just met.
Every shape has a dark outline so the robot stays clear after the thermal printer turns it into dots.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "robot_art"
INK = "#0F2440"
EYE = "#4FD8FF"

DEFS = f"""
<defs>
  <linearGradient id="shell" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#FFFFFF"/><stop offset=".62" stop-color="#EEF2F8"/><stop offset="1" stop-color="#CFD9E6"/>
  </linearGradient>
  <linearGradient id="shellSide" x1="0" y1="0" x2="1" y2="0">
    <stop offset="0" stop-color="#FFFFFF" stop-opacity="0"/><stop offset=".8" stop-color="#FFFFFF" stop-opacity="0"/>
    <stop offset="1" stop-color="#B9C6D8" stop-opacity=".55"/>
  </linearGradient>
  <linearGradient id="visor" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#1B2F55"/><stop offset="1" stop-color="#0A1427"/>
  </linearGradient>
  <linearGradient id="blue" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#3D74FF"/><stop offset="1" stop-color="#1744B5"/>
  </linearGradient>
  <radialGradient id="eye" cx=".5" cy=".42" r=".62">
    <stop offset="0" stop-color="#E9FBFF"/><stop offset=".45" stop-color="{EYE}"/><stop offset="1" stop-color="#1FA8E0"/>
  </radialGradient>
  <radialGradient id="bulb" cx=".4" cy=".35" r=".7">
    <stop offset="0" stop-color="#FFF4C7"/><stop offset=".5" stop-color="#FFC633"/><stop offset="1" stop-color="#E89A00"/>
  </radialGradient>
  <radialGradient id="heart" cx=".4" cy=".35" r=".75">
    <stop offset="0" stop-color="#FF9BB8"/><stop offset=".6" stop-color="#F23E6E"/><stop offset="1" stop-color="#C2184A"/>
  </radialGradient>
  <filter id="glow" x="-60%" y="-60%" width="220%" height="220%">
    <feGaussianBlur stdDeviation="7" result="b"/>
    <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
  </filter>
  <filter id="soft" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="10"/></filter>
</defs>"""


def head(x: float, y: float, happy: bool = True) -> str:
    """The robot head, top-left corner at (x, y), 320 x 280 (antenna above)."""
    eyes = ("".join(f'<path d="M {cx-26} {y+168} Q {cx} {y+128} {cx+26} {y+168}" fill="none" stroke="url(#eye)" '
                    f'stroke-width="15" stroke-linecap="round" filter="url(#glow)"/>' for cx in (x + 112, x + 208))
            if happy else
            "".join(f'<rect x="{cx-23}" y="{y+120}" width="46" height="66" rx="23" fill="url(#eye)" filter="url(#glow)"/>'
                    f'<circle cx="{cx+8}" cy="{y+138}" r="7" fill="#FFFFFF" opacity=".85"/>' for cx in (x + 112, x + 208)))
    return f"""
  <g>
    <line x1="{x+160}" y1="{y+6}" x2="{x+160}" y2="{y-34}" stroke="{INK}" stroke-width="14" stroke-linecap="round"/>
    <line x1="{x+160}" y1="{y+6}" x2="{x+160}" y2="{y-34}" stroke="#9AA9BF" stroke-width="6" stroke-linecap="round"/>
    <circle cx="{x+160}" cy="{y-46}" r="22" fill="#FFC633" opacity=".55" filter="url(#soft)"/>
    <circle cx="{x+160}" cy="{y-46}" r="17" fill="url(#bulb)" stroke="{INK}" stroke-width="6"/>
    <rect x="{x-20}" y="{y+100}" width="34" height="96" rx="17" fill="url(#blue)" stroke="{INK}" stroke-width="6"/>
    <rect x="{x+306}" y="{y+100}" width="34" height="96" rx="17" fill="url(#blue)" stroke="{INK}" stroke-width="6"/>
    <rect x="{x}" y="{y}" width="320" height="280" rx="76" fill="url(#shell)" stroke="{INK}" stroke-width="7"/>
    <rect x="{x}" y="{y}" width="320" height="280" rx="76" fill="url(#shellSide)"/>
    <path d="M {x+52} {y+40} Q {x+90} {y+16} {x+150} {y+18}" fill="none" stroke="#FFFFFF" stroke-width="10" stroke-linecap="round" opacity=".9"/>
    <rect x="{x+32}" y="{y+44}" width="256" height="196" rx="52" fill="url(#visor)" stroke="{INK}" stroke-width="5"/>
    <path d="M {x+60} {y+76} Q {x+70} {y+58} {x+104} {y+56} L {x+170} {y+56}" fill="none" stroke="#FFFFFF" stroke-width="7"
          stroke-linecap="round" opacity=".16"/>
    {eyes}
    <ellipse cx="{x+86}" cy="{y+202}" rx="19" ry="10" fill="#FF7AA8" opacity=".55"/>
    <ellipse cx="{x+234}" cy="{y+202}" rx="19" ry="10" fill="#FF7AA8" opacity=".55"/>
    <path d="M {x+128} {y+196} Q {x+160} {y+232} {x+192} {y+196} Z" fill="#FF8FB1" stroke="url(#eye)" stroke-width="7"
          stroke-linejoin="round" filter="url(#glow)"/>
  </g>"""


def arm(sx: float, sy: float, ex: float, ey: float) -> str:
    """One arm from the shoulder (sx, sy) to a round hand at (ex, ey)."""
    return f"""
  <line x1="{sx}" y1="{sy}" x2="{ex}" y2="{ey}" stroke="{INK}" stroke-width="40" stroke-linecap="round"/>
  <line x1="{sx}" y1="{sy}" x2="{ex}" y2="{ey}" stroke="url(#shell)" stroke-width="26" stroke-linecap="round"/>
  <circle cx="{ex}" cy="{ey}" r="27" fill="url(#blue)" stroke="{INK}" stroke-width="7"/>"""


def body(x: float, y: float) -> str:
    """Rounded body with a tiny receipt coming out of the chest (the booth's own joke)."""
    return f"""
  <rect x="{x+80}" y="{y-44}" width="60" height="60" rx="18" fill="#9AA9BF" stroke="{INK}" stroke-width="7"/>
  <rect x="{x}" y="{y}" width="220" height="200" rx="70" fill="url(#shell)" stroke="{INK}" stroke-width="7"/>
  <rect x="{x}" y="{y}" width="220" height="200" rx="70" fill="url(#shellSide)"/>
  <rect x="{x+50}" y="{y+36}" width="120" height="74" rx="20" fill="url(#visor)" stroke="{INK}" stroke-width="5"/>
  <rect x="{x+70}" y="{y+62}" width="80" height="10" rx="5" fill="#0A1427" stroke="#4FD8FF" stroke-width="3"/>
  <path d="M {x+76} {y+70} L {x+144} {y+70} L {x+144} {y+132} L {x+136} {y+126} L {x+128} {y+132} L {x+120} {y+126}
           L {x+112} {y+132} L {x+104} {y+126} L {x+96} {y+132} L {x+88} {y+126} L {x+80} {y+132} L {x+76} {y+128} Z"
        fill="#FFFFFF" stroke="{INK}" stroke-width="4" stroke-linejoin="round"/>
  <line x1="{x+86}" y1="{y+86}" x2="{x+134}" y2="{y+86}" stroke="{INK}" stroke-width="3"/>
  <line x1="{x+86}" y1="{y+97}" x2="{x+122}" y2="{y+97}" stroke="{INK}" stroke-width="3"/>
  <line x1="{x+86}" y1="{y+108}" x2="{x+128}" y2="{y+108}" stroke="{INK}" stroke-width="3"/>
  <circle cx="{x+110}" cy="{y+164}" r="12" fill="url(#bulb)" stroke="{INK}" stroke-width="5"/>"""


def heart(cx: float, cy: float, s: float = 1.0) -> str:
    return (f'<path transform="translate({cx} {cy}) scale({s})" d="M 0 30 C -52 -6 -40 -52 -10 -46 C 0 -44 0 -36 0 -32 '
            f'C 0 -36 0 -44 10 -46 C 40 -52 52 -6 0 30 Z" fill="url(#heart)" stroke="{INK}" stroke-width="{7 / s:.2f}" '
            f'stroke-linejoin="round"/>')


def buddy(pose: str) -> str:
    """Whole robot, 520 x 650 canvas, transparent background."""
    hx, hy = 100, 110                 # head
    bx, by = 150, 420                 # body
    left_sh, right_sh = (bx + 18, by + 70), (bx + 202, by + 70)
    if pose == "wave":
        arms = arm(*left_sh, bx - 50, by + 170) + arm(*right_sh, bx + 300, by - 40)
        extra = ""
    elif pose == "cheer":
        arms = arm(*left_sh, bx - 80, by - 50) + arm(*right_sh, bx + 300, by - 50)
        extra = ""
    elif pose == "heart":
        arms = arm(*left_sh, bx + 44, by + 124) + arm(*right_sh, bx + 176, by + 124)
        extra = heart(bx + 110, by + 112, 1.45)
    else:
        raise ValueError(pose)
    back = arms if pose != "heart" else ""
    front = arms if pose == "heart" else ""      # hands in front of the chest, holding the heart
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="520" height="650" viewBox="0 0 520 650">{DEFS}'
            f'{back}{body(bx, by)}{head(hx, hy, happy=pose != "wave")}{front}{extra}</svg>')


POSES = ("wave", "cheer", "heart")


def main() -> int:
    if not shutil.which("rsvg-convert"):
        print("rsvg-convert is needed (Ubuntu: sudo apt install librsvg2-bin)", file=sys.stderr)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    for pose in POSES:
        svg = buddy(pose)
        (OUT / f"buddy_{pose}.svg").write_text(svg, encoding="utf-8")
        subprocess.run(["rsvg-convert", "-w", "520", "-h", "650", "-o", str(OUT / f"buddy_{pose}.png"),
                        str(OUT / f"buddy_{pose}.svg")], check=True)
        print("made", OUT / f"buddy_{pose}.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
