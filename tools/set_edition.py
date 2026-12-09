"""Set which booth type a unit offers before it is delivered:  python3 tools/set_edition.py event [data-dir]
friendship = joke receipt only, event = photo-strip layouts only, both = the customer chooses.
The owner can change it later in Admin (hidden screen), so this is only for preparing a unit."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
from settings import Settings  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("friendship", "event", "both"):
        raise SystemExit("usage: set_edition.py friendship|event|both [data-dir]")
    Settings(Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data").update({"edition": sys.argv[1]})
    print("edition =", sys.argv[1])
