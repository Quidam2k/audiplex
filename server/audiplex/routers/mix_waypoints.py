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
  GET /api/mix-waypoints/mixes        - (#7649) the mixes /web can review, newest first
"""

import json
import logging
import math
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex.models import MixNote, MixRegion, Track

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


# ---- #7649 the list of mixes, so review has a way in besides a link ---------

MIXES_LIMIT = 200


def _in_mixtapes_folder(file_path: str | None) -> bool:
    if not file_path:
        return False
    # Paths are stored the way the scanner saw them (backslashes on Windows).
    parts = file_path.replace("\\", "/").split("/")[:-1]
    return any(p.casefold() == "mixtapes" for p in parts)


@router.get("/mixes")
def list_mixes(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Mixes to review, newest first.

    A mix is a track whose file sits in a Mixtapes folder, or one this user has
    already left notes or spots on. The candidates come from the DB (no library
    scan); the sidecar is checked only for them.
    """
    notes = dict(db.execute(
        select(MixNote.track_id, func.count()).where(MixNote.user_id == user.id).group_by(MixNote.track_id)
    ).all())
    regions = dict(db.execute(
        select(MixRegion.track_id, func.count()).where(MixRegion.user_id == user.id).group_by(MixRegion.track_id)
    ).all())
    ids = set(notes) | set(regions)
    conds = [func.lower(Track.file_path).like("%mixtapes%")]
    if ids:
        conds.append(Track.id.in_(ids))
    tracks = db.execute(select(Track).where(or_(*conds), Track.duplicate_of.is_(None))).scalars().all()
    out = []
    for t in tracks:
        if not (_in_mixtapes_folder(t.file_path) or t.id in ids):
            continue  # "mixtapes" somewhere else in the path, e.g. a song title
        try:
            has_wp = sidecar_path(t.file_path).is_file() if t.file_path else False
        except OSError:
            has_wp = False
        out.append({
            "track_id": t.id,
            "title": t.title,
            "added_at": t.added_at.isoformat() if t.added_at else None,
            "duration_seconds": t.duration_seconds,
            "has_waypoints": has_wp,
            "note_count": notes.get(t.id, 0),
            "region_count": regions.get(t.id, 0),
        })
    out.sort(key=lambda m: (m["added_at"] or "", m["track_id"]), reverse=True)
    return {"mixes": out[:MIXES_LIMIT]}
