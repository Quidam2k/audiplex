"""#5762: public (party) DJ mode ends when the set stops.

The mode lives in the repo's data/dj_patter.json ('public' + 'public_until', written by
the dj_patter tool). Stopping the pool (dj_pool_stop, a scheduled stop) is the event
being over, so it clears both keys. Best-effort: a stop never fails over this file.
"""
import json
import os
from datetime import datetime  # #5697
from pathlib import Path


def patter_file() -> Path:
    if os.environ.get("DJ_PATTER_FILE"):
        return Path(os.environ["DJ_PATTER_FILE"])
    return Path(__file__).resolve().parents[2] / "data" / "dj_patter.json"


def end_public_mode() -> bool:
    """Clear public mode. True only if it was set."""
    path = patter_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not ({"public", "public_until"} & raw.keys()):
            return False
        raw.pop("public", None)
        raw.pop("public_until", None)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except (OSError, ValueError) as e:
        print(f"[public_mode] could not end public DJ mode: {e}", flush=True)
        return False


def placement_public() -> bool:
    """#990: the mode for placing a line over music. A file that is there but can't be read
    counts as public, the stricter rule: quiet stretches only, and no dip. Never raises."""
    if is_public_live():
        return True
    try:
        return not isinstance(json.loads(patter_file().read_text(encoding="utf-8")), dict)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def is_public_live(now: datetime | None = None) -> bool:
    """#5697: public mode is on only until its public_until (same rule as the DJ watcher's
    public_live): missing or past time = private. Never raises; the phone asks this to
    decide whether a skip crossfades."""
    try:
        raw = json.loads(patter_file().read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not raw.get("public"):
            return False
        until = datetime.fromisoformat(str(raw.get("public_until")))
        return until.astimezone() > (now or datetime.now().astimezone())
    except (OSError, ValueError, TypeError):
        return False
