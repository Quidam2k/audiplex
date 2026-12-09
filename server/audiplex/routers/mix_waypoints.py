"""Jump-to markers for a mix in /web review (#7344, reading #7246's sidecar).

The mixtape renderer (pumpkin_spice render.py write_waypoints) writes
`<mix stem>.waypoints.json` beside the mix file:

    {"name", "title", "total_s", "rules",
     "waypoints": [{"t_s", "at_s", "kind": "clip"|"handoff", "ref", "label", "dur_s"?}]}

t_s is where to jump (1 s before a spoken clip, 5 s before a song change);
at_s is the event itself. dur_s (#7639, optional) is the clip's length, or for a
hand-off the incoming song's length; it is passed through when present. Audiplex only reads this file and never writes it.
The path comes from the track's own file_path, never from the request, and a
sidecar that resolves outside the mix's folder (a symlink) is ignored.
Extra or changed fields are tolerated: anything unusable is dropped, never a 500.

Endpoint:
  GET /api/mix-waypoints?track_id=N  - {track_id, waypoints: [...]} in time order;
                                       an empty list when there is no sidecar
"""

import json
import logging
import math
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex.models import Track

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mix-waypoints", tags=["mix-waypoints"])

MAX_SIDECAR_BYTES = 2_000_000
MAX_WAYPOINTS = 2000
MAX_LABEL = 300


def sidecar_path(file_path: str) -> Path:
    p = Path(file_path)
    return p.with_name(f"{p.stem}.waypoints.json")


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        v = float(v)
    except OverflowError:  # a 300-digit int
        return None
    return v if math.isfinite(v) and v >= 0 else None


def _text(v, limit: int) -> str:
    # A lone surrogate escape in the JSON would break the response: replace it.
    return str(v)[:limit].encode("utf-8", "replace").decode("utf-8")


def _clean(w) -> dict | None:
    """One waypoint, or None when it has no usable time. Extra fields are ignored."""
    if not isinstance(w, dict):
        return None
    t = _num(w.get("t_s"))
    at = _num(w.get("at_s"))
    if t is None and at is None:
        return None
    if t is None:
        t = at
    if at is None:
        at = t
    kind = w.get("kind")
    label = w.get("label")
    ref = w.get("ref")
    dur = _num(w.get("dur_s"))  # #7639 the marker's own length (clip, or the incoming song), when the renderer wrote one
    out = {
        "t_s": round(t, 3),
        "at_s": round(at, 3),
        "kind": kind if kind in ("clip", "handoff") else "other",
        "ref": _text(ref, 80) if ref is not None else None,
        "label": _text(label, MAX_LABEL) if label is not None else "",
    }
    if dur:  # #7639
        out["dur_s"] = round(dur, 3)
    return out


def read_waypoints(file_path: str | None) -> list[dict]:
    if not file_path:
        return []
    path = sidecar_path(file_path)
    try:
        if not path.is_file():
            return []
        if path.resolve().parent != Path(file_path).resolve().parent:  # a symlink pointing elsewhere
            log.warning("mix waypoints: %s points outside the mix folder, ignored", path)
            return []
        with path.open("rb") as f:
            raw_bytes = f.read(MAX_SIDECAR_BYTES + 1)
        if len(raw_bytes) > MAX_SIDECAR_BYTES:
            log.warning("mix waypoints: %s is too big, ignored", path)
            return []
        data = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as e:
        log.warning("mix waypoints: can't read %s: %s", path, e)
        return []
    raw = data.get("waypoints") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        log.warning("mix waypoints: %s has no waypoints list", path)
        return []
    out = [c for c in (_clean(w) for w in raw[: MAX_WAYPOINTS * 2]) if c is not None]
    out.sort(key=lambda w: (w["t_s"], w["at_s"]))
    return out[:MAX_WAYPOINTS]


@router.get("")
def list_waypoints(
    track_id: int = Query(...),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    track = db.get(Track, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return {"track_id": track_id, "waypoints": read_waypoints(track.file_path)}
