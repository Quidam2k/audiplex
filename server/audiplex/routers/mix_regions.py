"""Spans of a mix marked while reviewing it in /web (#7332).

Todd presses R in review, drags over the timeline, and the span is saved as
"room for more spoken word" (kind spoken_word_room). Spans can be resized,
moved and deleted, and are jumpable like the voice-note ticks (#7167).

Endpoints:
  GET    /api/mix-regions?track_id=N   - my spans for a track, in time order
  POST   /api/mix-regions              - create {track_id, start_ms, end_ms, kind?, label?}
  PUT    /api/mix-regions/{id}         - move / resize / relabel (owner only)
  DELETE /api/mix-regions/{id}         - owner or admin only
"""

from datetime import timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex.models import MixRegion, Track

router = APIRouter(prefix="/api/mix-regions", tags=["mix-regions"])

MIN_SPAN_MS = 2000   # a shorter drag is a stray click, not a span
END_SLACK_MS = 2000  # the browser's decoded duration can run a little past the scanned one

Kind = Literal["spoken_word_room"]


class RegionIn(BaseModel):
    track_id: int
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    kind: Kind = "spoken_word_room"
    label: str | None = Field(default=None, max_length=200)


class RegionPatch(BaseModel):
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    label: str | None = Field(default=None, max_length=200)


def _timecode(ms: int) -> str:
    total = max(ms, 0) // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _iso(dt) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _out(r: MixRegion) -> dict:
    return {
        "id": r.id,
        "track_id": r.track_id,
        "start_ms": r.start_ms,
        "end_ms": r.end_ms,
        "start": _timecode(r.start_ms),
        "end": _timecode(r.end_ms),
        "kind": r.kind,
        "label": r.label,
        "created_at": _iso(r.created_at),
        "updated_at": _iso(r.updated_at),
    }


def _check_span(track: Track, start_ms: int, end_ms: int) -> None:
    if end_ms - start_ms < MIN_SPAN_MS:
        raise HTTPException(status_code=422, detail=f"A span must be at least {MIN_SPAN_MS // 1000} s long")
    dur_ms = int((track.duration_seconds or 0) * 1000)
    if dur_ms > 0 and end_ms > dur_ms + END_SLACK_MS:
        raise HTTPException(status_code=422, detail="The span runs past the end of the mix")


def _track(db: Session, track_id: int) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return track


def _mine(db: Session, region_id: int, user) -> MixRegion:
    r = db.get(MixRegion, region_id)
    if r is None or r.user_id != user.id:
        raise HTTPException(status_code=404, detail="Span not found")
    return r


@router.get("")
def list_regions(
    track_id: int = Query(...),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(MixRegion)
        .filter(MixRegion.user_id == user.id, MixRegion.track_id == track_id)
        .order_by(MixRegion.start_ms, MixRegion.id)
        .all()
    )
    return {"regions": [_out(r) for r in rows]}


@router.post("", status_code=201)
def create_region(
    body: RegionIn,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    track = _track(db, body.track_id)
    _check_span(track, body.start_ms, body.end_ms)
    r = MixRegion(
        user_id=user.id, track_id=body.track_id, start_ms=body.start_ms, end_ms=body.end_ms,
        kind=body.kind, label=(body.label or None),
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    return _out(r)


@router.put("/{region_id}")
def update_region(
    region_id: int,
    body: RegionPatch,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    r = _mine(db, region_id, user)
    start = r.start_ms if body.start_ms is None else body.start_ms
    end = r.end_ms if body.end_ms is None else body.end_ms
    _check_span(_track(db, r.track_id), start, end)
    r.start_ms, r.end_ms = start, end
    if "label" in body.model_fields_set:
        r.label = body.label or None
    db.commit()
    db.refresh(r)
    return _out(r)


@router.delete("/{region_id}", status_code=204)
def delete_region(
    region_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    r = db.get(MixRegion, region_id)
    if r is None or (r.user_id != user.id and not user.is_admin):
        raise HTTPException(status_code=404, detail="Span not found")
    db.delete(r)
    db.commit()
    return Response(status_code=204)
