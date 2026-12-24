"""DJ playback command bus + now-playing state (remote control, v1).

Endpoints:
  POST /api/playback/command       — agent enqueues a command
  GET  /api/playback/command/next  — client long-polls for the next command
  POST /api/playback/command/{id}/ack — client reports what it did with one
  GET  /api/playback/commands      — recent commands + their delivery status
  POST /api/playback/state         — client reports now-playing
  GET  /api/playback/state         — agent reads now-playing
  GET  /api/playback/devices       — registered renderers + which is active
  POST /api/playback/devices/{id}/activate — transfer playback to a device
  GET  /api/playback/device        — device liveness (last poll / state / command)
  POST /api/playback/client-log    — client ships a diagnostic up
  GET  /api/playback/client-log    — agent reads recent client diagnostics
  GET  /api/playback/client-exits  — process-exit reports, persisted to disk
  GET  /api/playback/link-history  — link gaps/resumes, persisted to disk
  GET  /api/playback/diag-history  — client-log, command and state changes, persisted (#3249)
  GET  /api/playback/most-played            — owner's most-played (read-only)
  GET  /api/playback/likely-skips           — owner's early-skip suspects
  GET  /api/playback/playlists              — owner's playlists (read-only)
  GET  /api/playback/playlists/{id}         — owner's playlist detail
  GET  /api/playback/favorites              — owner's favorites (read-only)
  GET  /api/playback/ratings                — owner's star ratings (read-only)
  GET  /api/playback/track-stats            — owner's completion rates / skip positions
  GET  /api/playback/track-profile/{id}    — loudness profile + dips for a track (#7335)
  GET  /api/playback/tracks/{id}/identity   — recording + work keys for a track
  GET  /api/playback/cooldown               — what the owner heard recently
  POST /api/playback/candidates/filter      — advisory: which picks repeat, and why
  POST /api/playback/mix/plan               — dj_mix: trim, dedupe, shuffle the queue tail

All require a valid Bearer token (get_current_user). v1 is single-device, so
the bus is global: agent and device share one queue + one state regardless of
which account's token they present (see playback_bus for the rationale).
The playlists/favorites reads apply the same rationale: agents DJ the
configured owner's library (settings.dj_owner_username) regardless of which
service token they present, since /api/music/playlists and /api/music/
favorites are per-caller and a service account like dj-agent has none of
its own.

Transport = long-poll (locked decision): the GET blocks up to ~25s (under the
client's 30s read timeout) and returns 204 on timeout, at which point the
client simply re-issues.
"""

import json

from sqlalchemy.exc import IntegrityError  # #7295 review
import logging  # #5683
import re  # #3912
import time
from datetime import datetime, timezone  # #5683
from pathlib import Path  # #5683

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, selectinload

from audiplex import taste
from audiplex.identity import build_identity_map
from audiplex.dj_bans import banned_ids  # #2806
from audiplex.dj_learn import LOVE_MIN_STARS, restore as dj_learn_restore  # #4057
from audiplex import rating_floor  # #5908
from audiplex import dj_paused_book  # #4052
from audiplex.mix import plan_mix, plan_summary
from audiplex.scheduled_stop import controller as stop_controller  # #3505
from audiplex.auth import get_current_user
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.models import Favorite, Playlist, TrackRating, User
from audiplex.playback_bus import (
    LEGACY_DEVICE_ID,
    bus,
    read_diag_history,
    read_link_history,
    read_persisted_exits,
)
from audiplex.routers.music import (
    FAVORITE_TYPES,
    _get_playlist_detail,
    _tracks_by_id,
    likely_skips_for,
    most_played_for,
    recording_stats_view,
    track_identity_for,
)
from audiplex.schemas import (
    CandidateFilterRequest,
    CandidateFilterResult,
    ClientLogEntry,
    CooldownStateSchema,
    MixPlanRequest,
    MixPlanResult,
    RecentPlaySchema,
    RecordingStatsSchema,
    SuppressionSchema,
    TrackIdentitySchema,
    PlaybackCommandAck,
    PlaybackCommandAckResult,
    FavoriteSchema,
    PlaybackCommand,
    PlaybackCommandQueued,
    PlaybackState,
    PlaylistDetail,
    PlaylistSummary,
    SkipSuspectSchema,
    TrackRatingSchema,
    TrackSchema,
    VerbalRatingRequest,  # #3576
    RatingFloorRequest,  # #5908
)

router = APIRouter(prefix="/api/playback", tags=["playback"])
from pydantic import BaseModel as _PydBase  # noqa: E402  #7408

LONGPOLL_TIMEOUT_SECONDS = 25.0


def _resolve_owner(db: Session) -> User:
    """The human whose library agents DJ, per settings.dj_owner_username —
    not the caller (a service account like dj-agent has no library of its own)."""
    owner_username = get_settings().dj_owner_username
    owner = db.query(User).filter(User.username == owner_username).first()
    if not owner:
        raise HTTPException(
            status_code=404,
            detail=f"Configured DJ owner '{owner_username}' not found",
        )
    return owner


@router.post("/command", response_model=PlaybackCommandQueued)
async def post_command(cmd: PlaybackCommand, user: User = Depends(get_current_user)):
    # #3505: a stop Todd asked for holds until an explicit start lifts it.
    refusal = stop_controller.gate(cmd.type, cmd.payload or {}, time.time(), bus)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    # #3552: record who sent it; the MCP adds "<persona>:<tool>".
    source = user.username + (f"/{cmd.source}" if cmd.source else "")
    from audiplex import todd_stop  # #4011
    todd_refusal = todd_stop.gate(cmd.type, cmd.payload or {}, source, get_settings().dj_owner_username, time.time())  # #4011
    if todd_refusal:  # #4011
        raise HTTPException(status_code=409, detail=todd_refusal)  # #4011
    rec = await bus.enqueue(cmd.type, cmd.payload, source=source)
    kept = len(rec.payload.get("track_ids") or []) if "track_ids" in (rec.payload or {}) else None  # #7335
    return PlaybackCommandQueued(id=rec.id, type=rec.type, pending=bus.pending(), notes=rec.guard_notes, kept=kept)  # #7335


class StartClaimBody(_PydBase):  # #7408
    kind: str  # #7408 "music" | "book"
    what: str = ""  # #7408 a short label for the refusal text ("PT set")
    source: str | None = None  # #7408 the MCP's "<persona>:<tool>", as on /command
    replace_reason: str = ""  # #7408 must quote Todd's words or cite his msg id


@router.post("/start-claim")  # #7408
def post_start_claim(body: StartClaimBody, user: User = Depends(get_current_user)):  # #7408
    """#7408 first one there wins (Todd msg 72763): an agent start inside 60 s of ANOTHER persona's
    start is refused with 409 naming who started it and when. Todd's own app never claims."""
    from audiplex import start_claim  # #7408
    source = user.username + (f"/{body.source}" if body.source else "")  # #7408 same shape as /command
    try:  # #7408
        res = start_claim.claim(body.kind, body.what, source, time.time(), body.replace_reason)  # #7408
    except ValueError as exc:  # #7408
        raise HTTPException(status_code=422, detail=str(exc))  # #7408
    if not res["ok"]:  # #7408
        raise HTTPException(status_code=409, detail=res["detail"])  # #7408
    return res  # #7408


@router.delete("/start-claim/{claim_id}")  # #7408
def delete_start_claim(claim_id: int, source: str | None = Query(None), user: User = Depends(get_current_user)):  # #7408
    """#7408 a start whose first command failed to send gives its claim back at once."""
    from audiplex import start_claim  # #7408
    full = user.username + (f"/{source}" if source else "")  # #7408
    return {"released": start_claim.release(claim_id, full)}  # #7408


@router.get("/command/next")
async def next_command(
    request: Request,
    device_id: str | None = Query(None),
    device_name: str | None = Query(None),
    device_type: str | None = Query(None),
    user: User = Depends(get_current_user),
):
    """Long-poll for the next command. 204 (empty) on timeout — re-issue.

    A paramless poll (today's Android app) is served exactly as before. A
    client that identifies itself with device_id joins the device registry and
    only receives commands while it is the active device (Spotify-Connect-style
    targeting); see playback_bus for the fallback rules.
    """
    if device_id in (None, LEGACY_DEVICE_ID):
        # The phone reaches us at ITS configured base URL; the chime bed player
        # needs that absolute URL (#5499). Relative clip URLs don't need it.
        from audiplex import dj_triggers

        dj_triggers.note_client_base_url(str(request.base_url))
    rec = await bus.next(
        LONGPOLL_TIMEOUT_SECONDS,
        device_id=device_id,
        device_name=device_name,
        device_type=device_type,
    )
    if rec is None:
        return Response(status_code=204)
    if await request.is_disconnected():  # #7650 the poller left (a reloaded tab): put it back for the next poll
        bus.unclaim(rec.id)
        return Response(status_code=204)
    return JSONResponse(
        {
            "id": rec.id,
            "type": rec.type,
            "payload": rec.payload,
            "created_at": rec.created_at,
            # Redeliveries are expected under at-least-once; the client dedupes
            # on id and this tells it (and us) which pass it is looking at.
            "delivery_count": rec.delivery_count,
        }
    )


@router.post("/command/{command_id}/ack", response_model=PlaybackCommandAckResult)
def ack_command(
    command_id: int,
    ack: PlaybackCommandAck,
    user: User = Depends(get_current_user),
):
    """The device reports what it actually did with a command.

    This is the half that was missing on 2026-08-14: the command was taken off
    the queue and then silently dropped, and nothing anywhere could tell the
    difference between that and a command still in flight. An ack — including
    a FAILING one — ends the ambiguity, and it is what stops redelivery.
    """
    rec = bus.ack(command_id, ack.status, ack.detail or "")
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown command {command_id}")
    return PlaybackCommandAckResult(**rec.summary())


@router.get("/commands")
def list_commands(
    limit: int = Query(20, ge=1, le=200), user: User = Depends(get_current_user)
):
    """Recent commands and what became of each — the DJ's delivery receipt."""
    return bus.commands(limit)


@router.post("/state", response_model=PlaybackState)
def post_state(
    state: PlaybackState,
    device_id: str | None = Query(None),
    user: User = Depends(get_current_user),
):
    # A state report is also a liveness beat: a client that identifies itself
    # keeps its device fresh between long-polls (rider R2 accuracy).
    if device_id:
        bus.touch_device(device_id)
    bus.set_state(state.model_dump(), device_id)
    return state


@router.get("/resume")
def get_resume(
    device_id: str | None = Query(None),
    user: User = Depends(get_current_user),
):
    """The last real music queue a renderer reported, persisted (#3601).

    The queue otherwise lives only in the phone's RAM: after a pause plus an
    app kill it was gone, and a 1,300-track DJ mix can't be rebuilt by hand.
    dj_resume and the app's own restore read this. 404 when nothing saved.
    """
    from audiplex.playback_bus import read_last_queues

    snap = read_last_queues().get(device_id or LEGACY_DEVICE_ID)
    if not snap:
        raise HTTPException(status_code=404, detail="No saved queue for that device.")
    return {**snap, "age_seconds": round(time.time() - float(snap.get("at") or 0), 1)}


def _private_book(db: Session, book: dict | None, user: User) -> bool:
    """#8345: is this device-reported book on one of the owner's personal shelves, and `user` may not see it?"""
    from audiplex.models import Book
    from audiplex.shelves import can_open, sees_scrape

    if not book or book.get("id") is None or sees_scrape(user):
        return False
    row = db.query(Book).filter(Book.id == book["id"]).first()
    return row is not None and not can_open(row, user)


def _with_spoken_titles(state: dict) -> dict:
    """#5649: track and queue items carry spoken_title, the song name a DJ line should say."""
    from audiplex.tag_repair import spoken_title

    def tag(item):
        if not isinstance(item, dict) or not item.get("title"):
            return item
        return {**item, "spoken_title": spoken_title(item["title"], item.get("artist"))}

    out = {**state, "track": tag(state.get("track"))}
    if isinstance(state.get("queue"), list):
        out["queue"] = [tag(q) for q in state["queue"]]
    return out


@router.get("/state")
def get_state(
    device_id: str | None = Query(None),
    db: Session = Depends(get_db),  # #8345
    user: User = Depends(get_current_user),
):
    """Now-playing of `device_id`, or by default of whichever device is rendering.

    #3505: `stop` carries any armed/finished DJ stop and the stop latch, so a
    persona reading now-playing sees WHY queueing is refused."""
    stop = stop_controller.public(time.time(), bus)
    state = bus.get_state(device_id)
    if state is not None and _private_book(db, state.get("book"), user):  # #8345
        state = {**state, "book": None}
    if state is not None:
        return {**_with_spoken_titles(state), "stop": stop}  # #5649
    return {
        "playing": False,
        "track": None,
        "position_ms": 0,
        "duration_ms": 0,
        "queue_length": 0,
        "queue_index": 0,
        "queue": [],
        "volume": None,
        "updated_at": None,
        "stop": stop,
    }


# ----- #3505: verified stops -----


@router.post("/scheduled-stop")
def arm_scheduled_stop(body: dict, user: User = Depends(get_current_user)):
    """Arm a server-run, device-verified stop.

    body {"mode": "after_current"}: trim the queue tail, stop the DJ pool,
    latch against refills, and make sure the device stops at the end of the
    current song (pause ~1 s before its end if the trim isn't acked ok).
    body {"mode": "fade", "minutes": m, "fade_seconds": f}: after m minutes
    ramp the volume to 0 over the last f seconds, pause, restore the volume.
    Poll GET for the verdict: YES only once the device reports playing=no.
    """
    mode = body.get("mode")
    now = time.time()
    if mode == "after_current":
        result = stop_controller.arm_after_current(bus, now)
    elif mode == "fade":
        try:
            minutes = float(body.get("minutes"))
            fade = float(body.get("fade_seconds", 5))  # #5876: matches the app's sleep fade
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="fade needs numeric minutes (and fade_seconds)")
        result = stop_controller.arm_fade(bus, now, minutes, fade)
    else:
        raise HTTPException(status_code=422, detail="mode must be 'after_current' or 'fade'")
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result.get("error"))
    return result


@router.get("/scheduled-stop")
def get_scheduled_stop(user: User = Depends(get_current_user)):
    return stop_controller.public(time.time(), bus)


@router.delete("/scheduled-stop")
def cancel_scheduled_stop(user: User = Depends(get_current_user)):
    """Cancel any armed stop and lift the stop latch."""
    had = stop_controller.clear("cancelled by DELETE", bus, time.time())
    return {"cleared": had, **stop_controller.public(time.time(), bus)}


# ----- #4011: Todd's own stop, persisted and lifted only by his words -----


@router.get("/stop-latch")
def get_stop_latch(user: User = Depends(get_current_user)):  # #4011
    from audiplex import todd_stop  # #4011

    state = todd_stop.read_latch()  # #4011
    return {"latched": state is not None, "state": state}  # #4011


@router.post("/stop-latch")
def set_stop_latch(body: dict, user: User = Depends(get_current_user)):  # #4011
    """dj_stop: pause, stop the DJ pool, refuse outstanding starts, and latch.

    body {"reason": str, "todd_quote": str}. todd_quote is required: it is the
    record of what Todd said. The latch never times out; only DELETE lifts it.
    """
    from audiplex import todd_stop  # #4011

    quote = str(body.get("todd_quote") or "")  # #4011
    if not quote.strip():  # #4011
        raise HTTPException(status_code=422, detail="todd_quote is required")  # #4011
    now = time.time()  # #4011
    state = todd_stop.set_latch(str(body.get("reason") or "Todd stopped the DJ"), quote, now)  # #4011
    cancelled = bus.cancel_outstanding_starts()  # #4011
    stop_controller._stop_pool()  # #4011
    pause = bus._enqueue("pause", {}, source="todd_stop")  # #4011
    return {"latched": True, "state": state, "cancelled_starts": cancelled, "pause_id": pause.id}  # #4011


@router.delete("/stop-latch")
def lift_stop_latch(todd_quote: str = Query(..., min_length=1), user: User = Depends(get_current_user)):  # #4011
    """dj_stop_lift: the only way the latch comes off. Quote required, kept in history."""  # #4011
    from audiplex import todd_stop  # #4011

    if not todd_quote.strip():  # #4011
        raise HTTPException(status_code=422, detail="todd_quote is required")  # #4011
    result = todd_stop.lift(todd_quote, time.time())  # #4011
    retired = bus.retire_todd_stop_pauses()  # #2345 the stop's undelivered pause dies with the stop
    return {**result, "retired_stop_pauses": retired} if isinstance(result, dict) else result  # #2345


@router.get("/devices")
def list_devices(user: User = Depends(get_current_user)):
    """Every renderer that has announced itself, with liveness + which is active.

    This is how the DJ (and a follow-me client) learns what it can hand playback
    to. A device drops out of `connected` on its own once it stops polling.
    """
    return {"active_device_id": bus.active_device_id, "devices": bus.devices()}


def _chapter_at(db: Session, book_id: int, seconds: float) -> int:  # #7836
    """The chapter (0-based Chapter.index) containing a book-global position; 0 when none."""
    from audiplex.models import Chapter  # #7836
    idx = (db.query(Chapter.index)  # #7836
           .filter(Chapter.book_id == book_id, Chapter.start_seconds <= seconds)  # #7836
           .order_by(Chapter.start_seconds.desc()).limit(1).scalar())  # #7836
    return int(idx) if idx is not None else 0  # #7836


# #7836: the DJ service accounts allowed to set the OWNER's saved book position. Explicit list.
DJ_POSITION_ACCOUNTS = frozenset({"dj-agent"})  # #7836
BOOK_END_SLACK_S = 5.0  # #8630 the phone's own rule: this close to the end is the end


def _owner_position_row(db: Session, book_id: int):  # #7836
    from audiplex.models import PlaybackPosition  # #7836
    owner = _resolve_owner(db)  # #7836
    row = db.query(PlaybackPosition).filter(  # #7836
        PlaybackPosition.book_id == book_id, PlaybackPosition.user_id == owner.id).first()  # #7836
    return owner, row  # #7836


def _position_view(owner: User, book_id: int, row) -> dict:  # #7836
    return {"book_id": book_id, "owner": owner.username,  # #7836
            "position_seconds": row.position_seconds if row else None,  # #7836
            "chapter_index": row.chapter_index if row else None,  # #7836
            "updated_at": (row.updated_at.isoformat() if row and row.updated_at else None)}  # #7836


def _require_dj_account(user: User) -> None:  # #7836
    if user.username not in DJ_POSITION_ACCOUNTS:  # #7836
        raise HTTPException(status_code=403, detail="Only the DJ service account may set the owner's book position")  # #7836


@router.get("/book-position/{book_id}")  # #7836
def get_owner_book_position(book_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Read-back of the OWNER's saved position for one book (what Continue resumes from)."""
    _require_dj_account(user)  # #7836
    owner, row = _owner_position_row(db, book_id)  # #7836
    return _position_view(owner, book_id, row)  # #7836


@router.put("/book-position/{book_id}")  # #7836
def set_owner_book_position(book_id: int, body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Set the OWNER's saved position for a book (dj_set_book_position), not the caller's.

    body: {position_seconds, client_updated_at}. Writes position + chapter (derived), and #8630
    clears is_finished, or Play would start a finished book at 0:00 instead of at this place.
    A place at the very end leaves the mark alone. One conditional UPDATE: a row the owner saved after
    client_updated_at is never overwritten (409 with the stored row). Every write is logged.
    """
    import math  # #7836
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert  # #7836
    from audiplex.models import Book, PlaybackPosition  # #7836
    _require_dj_account(user)  # #7836
    seconds = (body or {}).get("position_seconds")  # #7836
    raw_ts = (body or {}).get("client_updated_at")  # #7836
    try:  # #7836 every malformed value is a 422, never a 500
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:  # #7836
            raise ValueError("position_seconds must be a finite number >= 0")  # #7836
        seconds = float(seconds)  # #7836
        client_ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))  # #7836
        if client_ts.tzinfo is not None:  # #7836 SQLite stores naive UTC
            client_ts = client_ts.astimezone(timezone.utc).replace(tzinfo=None)  # #7836
    except (ValueError, OverflowError, TypeError) as exc:  # #7836
        raise HTTPException(status_code=422, detail=f"need finite position_seconds >= 0 and ISO-8601 client_updated_at ({exc})")  # #7836
    book = db.query(Book.id, Book.duration_seconds).filter(Book.id == book_id).first()  # #7836 #8630
    if book is None:  # #7836
        raise HTTPException(status_code=404, detail="Book not found")  # #7836
    chapter = _chapter_at(db, book_id, seconds)  # #7836
    owner, row = _owner_position_row(db, book_id)  # #7836
    before = _position_view(owner, book_id, row)  # #7836
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # #7836
    client_ts = min(client_ts, now)  # #8630 a fast clock is not the future
    table = PlaybackPosition.__table__  # #7836
    # #7836 one atomic upsert: a first bookmark the owner wrote meanwhile hits the conflict branch,
    # and the stale rule applies there too (never overwrite a row saved after client_updated_at).
    stmt = sqlite_insert(table).values(  # #7836
        book_id=book_id, user_id=owner.id, position_seconds=seconds, chapter_index=chapter,  # #7836
        is_finished=False, updated_at=now)  # #7836
    values = {"position_seconds": seconds, "chapter_index": chapter, "updated_at": now}  # #7836
    if not book.duration_seconds or seconds < book.duration_seconds - BOOK_END_SLACK_S:  # #8630
        values["is_finished"] = False  # #8630
    stmt = stmt.on_conflict_do_update(  # #7836
        index_elements=[table.c.user_id, table.c.book_id],  # #7836
        set_=values,  # #7836
        where=table.c.updated_at <= client_ts)  # #7836
    written = db.execute(stmt).rowcount  # #7836
    if not written:  # #7836
        db.rollback()  # #7836
        owner, row = _owner_position_row(db, book_id)  # #7836
        logger.info("owner book position refused stale caller=%s book=%s stored=%s", user.username, book_id,  # #7836
                    _position_view(owner, book_id, row))  # #7836
        raise HTTPException(status_code=409, detail={"reason": "stale", **_position_view(owner, book_id, row)})  # #7836
    db.expire_all()  # #7836
    _, row = _owner_position_row(db, book_id)  # #7836 read INSIDE the write transaction: this write, not a later one
    after = _position_view(owner, book_id, row)  # #7836
    db.commit()  # #7836
    logger.info("owner book position set caller=%s book=%s before=%s after=%s", user.username, book_id, before, after)  # #7836
    return after  # #7836


@router.post("/pause-book")  # #4052
def pause_book(body: dict | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Pause the audiobook and bookmark it for the owner, before the DJ starts music.

    body: {source?}. A no-op when no book is playing, so a DJ can call it
    unconditionally. The bookmark is the live position from the device's last
    state report, written as the owner's progress (the caller is a service
    account with no books of its own).
    """
    from datetime import datetime, timezone

    from audiplex.models import PlaybackPosition

    state = bus.get_state() or {}
    book = state.get("book")
    shown = None if _private_book(db, book, user) else book  # #8345
    if not book or not state.get("playing"):
        return {"paused": False, "reason": "no book playing", "book": shown}
    owner = _resolve_owner(db)
    seconds = round((state.get("position_ms") or 0) / 1000.0, 3)
    chapter = book.get("chapter_index")  # #7836 the phone's state report carries no chapter
    if type(chapter) is not int:  # #7836
        chapter = _chapter_at(db, book["id"], seconds)  # #7836 derive it from the book-global position
    row = db.query(PlaybackPosition).filter(
        PlaybackPosition.book_id == book["id"], PlaybackPosition.user_id == owner.id).first()
    if row is None:
        row = PlaybackPosition(book_id=book["id"], user_id=owner.id)
        db.add(row)
    row.position_seconds, row.chapter_index, row.updated_at = seconds, chapter, datetime.now(timezone.utc)
    db.commit()
    source = str((body or {}).get("source") or "dj:pause_book")
    cmd = bus._enqueue("pause", {}, source=source)
    dj_paused_book.record(book, chapter, seconds, source)  # #4052 so a set end can offer it back
    return {"paused": True, "book": shown, "position_seconds": seconds, "chapter_index": chapter,
            "command_id": cmd.id}


@router.get("/dj-paused-book")  # #4052
def dj_paused_book_view(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Did OUR music start pause his book in the last 3 h, and is it still paused?

    {pending: false} or {pending: true, title, chapter_index, position_seconds, paused_at,
    line}. `line` is what a set-end tells the persona: say the book is bookmarked and
    offer it back. Nothing resumes it (#5892: only when Todd asks).
    """
    marker = dj_paused_book.pending(bus.get_state() or {})
    if marker is not None and _private_book(db, {"id": marker.get("book_id")}, user):  # #8345
        marker = None
    return {"pending": False} if marker is None else {"pending": True, **marker}


@router.get("/book-position")  # #4059
def book_position(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Where the owner is in an audiobook: the book on the device now, else the owner's last bookmark.

    Read-only. Lets a persona join the position to the book's transcript even
    while the book is paused (the caller is a service account, so /api/progress,
    which is per-caller, has nothing for it). 404 when the owner has no book.
    """
    from audiplex.models import Book, PlaybackPosition
    from audiplex.shelves import can_open  # #8345

    state = bus.get_state() or {}
    book = state.get("book")
    if book and book.get("id") is not None:
        if _private_book(db, book, user):  # #8345 a shared user learns nothing of his shelves
            raise HTTPException(status_code=404, detail="No audiobook position for the owner")
        chapter = book.get("chapter_index")
        position_s = round((state.get("position_ms") or 0) / 1000.0, 3)  # #7836
        if type(chapter) is not int:  # #7836
            chapter = _chapter_at(db, book["id"], position_s)  # #7836
        return {"book_id": book["id"], "title": book.get("title"),
                "position_s": position_s,  # #7836
                "chapter_index": chapter if type(chapter) is int else None,
                "playing": state.get("playing") is True, "updated_at": state.get("updated_at"),
                "source": "device"}
    owner = _resolve_owner(db)
    row = (db.query(PlaybackPosition)
           .filter(PlaybackPosition.user_id == owner.id, PlaybackPosition.is_finished == False)  # noqa: E712
           .order_by(PlaybackPosition.updated_at.desc()).first())
    if row is None:
        raise HTTPException(status_code=404, detail="No audiobook position for the owner")
    marked = db.query(Book).filter(Book.id == row.book_id).first()  # #8345
    if marked is not None and not can_open(marked, user):  # #8345
        raise HTTPException(status_code=404, detail="No audiobook position for the owner")
    title = marked.title if marked is not None else None  # #8345
    return {"book_id": row.book_id, "title": title, "position_s": row.position_seconds,
            "chapter_index": row.chapter_index, "playing": False,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None, "source": "bookmark"}


@router.post("/devices/{device_id}/activate")
def activate_device(device_id: str, user: User = Depends(get_current_user)):
    """Transfer playback to `device_id` (Spotify-Connect handoff).

    The previous renderer is told to pause and report where it was; the new one
    then resumes that queue at that position (see PlaybackBus.transfer).
    """
    rec = bus.transfer(device_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown device {device_id}")
    return {"active_device_id": bus.active_device_id, "devices": bus.devices()}


@router.get("/device")
def get_device(user: User = Depends(get_current_user)):
    """Device liveness: is a player actually out there listening?

    Distinct from /state, which only says what was last *played*. A device can
    be connected and idle (polling, nothing loaded) or gone entirely, and those
    two produced identical /state responses before this existed (#2961).
    """
    return bus.device_status()


@router.post("/client-log")
def post_client_log(entry: ClientLogEntry, user: User = Depends(get_current_user)):
    """Client-shipped diagnostic (player error, process-exit reason, etc.)."""
    return bus.add_client_log(entry.model_dump())


@router.get("/client-log")
def get_client_log(
    limit: int = Query(50, ge=1, le=200), user: User = Depends(get_current_user)
):
    return bus.client_log(limit)


@router.get("/client-exits")
def get_client_exits(
    limit: int = Query(50, ge=1, le=200), user: User = Depends(get_current_user)
):
    """Process-exit reports from disk — the ones that survive a restart.

    The ring buffer above is memory-only, and the phone advances its report
    watermark the moment we accept an entry, so a restart would otherwise
    destroy a death report nobody had read yet (#3021).
    """
    return read_persisted_exits(limit)


@router.get("/link-history")
def get_link_history(
    limit: int = Query(50, ge=1, le=200), user: User = Depends(get_current_user)
):
    """When the DJ link dropped, and when it came back.

    Durable because the live view is not: last-poll is a single in-memory
    float, so "did the link hold overnight?" was unanswerable on 2026-08-18
    even with the foreground service running (#3031). A `resumed` entry with
    after_restart means the SERVER restarted — not a device fault, and
    deliberately not recorded as a gap.
    """
    return read_link_history(limit)


@router.get("/playlists", response_model=list[PlaylistSummary])
def list_owner_playlists(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    owner = _resolve_owner(db)
    playlists = (
        db.query(Playlist)
        .options(selectinload(Playlist.entries))
        .filter(Playlist.user_id == owner.id)
        .order_by(Playlist.name)
        .all()
    )
    result = []
    for p in playlists:
        s = PlaylistSummary.model_validate(p)
        s.track_count = len(p.entries)
        result.append(s)
    return result


@router.get("/playlists/{playlist_id}", response_model=PlaylistDetail)
def get_owner_playlist(
    playlist_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    owner = _resolve_owner(db)
    return _get_playlist_detail(playlist_id, owner.id, db)


@router.get("/favorites", response_model=list[FavoriteSchema])
def list_owner_favorites(
    entity_type: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    owner = _resolve_owner(db)
    query = db.query(Favorite).filter(Favorite.user_id == owner.id)
    if entity_type:
        if entity_type not in FAVORITE_TYPES:
            raise HTTPException(status_code=400, detail=f"Unknown entity_type: {entity_type}")
        query = query.filter(Favorite.entity_type == entity_type)
    return query.order_by(Favorite.created_at.desc()).all()


@router.get("/ratings", response_model=list[TrackRatingSchema])
def list_owner_ratings(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """The owner's star ratings, best first (#3024).

    Owner-scoped for the same reason the playlists and favorites reads above
    are: the DJ authenticates as dj-agent, which has never rated anything, so
    a per-caller read would hand it an empty list and it would conclude Todd
    has no opinions rather than that it was looking at the wrong account.
    """
    owner = _resolve_owner(db)
    return (
        db.query(TrackRating)
        .filter(TrackRating.user_id == owner.id)
        .order_by(TrackRating.rating.desc(), TrackRating.updated_at.desc())
        .all()
    )


def stored_stars(stars: float) -> float:
    """What's stored for a spoken rating: exact halves since #6117 (it was the
    floor while the app could only show whole stars, #3576)."""
    return max(0.5, min(5.0, float(stars)))


def verbal_note(stars: float, words: str, persona: str) -> str:
    """'[Juno, said 4.5] one of the all-time greats' — who relayed it, the exact
    number he said, and his own words, which carry the most signal."""
    head = f"[{persona.strip() or 'DJ'}, said {stars:g}]"
    words = " ".join(words.split())
    return (f"{head} {words}" if words else head)[:500]


@router.put("/ratings")
def set_owner_ratings(
    body: VerbalRatingRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Set the OWNER's star rating on tracks — the same track_ratings row the
    app's star tap writes (#3576).

    Owner-scoped like the reads above: personas authenticate as dj-agent, and
    /api/music/tracks/{id}/rating would rate as dj-agent, which Todd never
    sees. One short transaction for every id (busy_timeout covers a scan lock).
    """
    if body.stars * 2 != int(body.stars * 2):
        raise HTTPException(status_code=422, detail="Stars go in halves: 1, 1.5 ... 5.")
    from datetime import datetime, timezone

    from audiplex.models import Track

    owner = _resolve_owner(db)
    ids = sorted({int(i) for i in body.track_ids})
    known = {r[0] for r in db.query(Track.id).filter(Track.id.in_(ids)).all()}
    stored = stored_stars(body.stars)
    note = verbal_note(body.stars, body.words, body.persona)
    existing = {
        r.track_id: r
        for r in db.query(TrackRating).filter(
            TrackRating.user_id == owner.id, TrackRating.track_id.in_(known)
        )
    }
    now = datetime.now(timezone.utc)
    rated = []
    for tid in sorted(known):
        row = existing.get(tid)
        was = row.rating if row else None
        if row:
            row.rating, row.note, row.updated_at = stored, note, now
        else:
            db.add(TrackRating(user_id=owner.id, track_id=tid, rating=stored, note=note))
        rated.append({"track_id": tid, "rating": stored, "was": was})
    db.commit()
    restored = []  # #4057: a 4+ star rating brings back a track the rides dropped
    if stored >= LOVE_MIN_STARS:
        restored = [tid for tid in sorted(known) if dj_learn_restore(db, tid)]
    return {
        "restored": restored,
        "stars": body.stars,
        "stored": stored,
        "note": note,
        "rated": rated,
        "unknown": [i for i in ids if i not in known],
    }


@router.put("/ratings/floor")
def floor_owner_ratings(
    body: RatingFloorRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#5908: at least min_stars for the owner, once per source; never lowers a rating,
    and a rating he lowered by hand after an earlier floor wins (outcome "vetoed")."""
    if body.min_stars * 2 != int(body.min_stars * 2):
        raise HTTPException(status_code=422, detail="Stars go in halves: 1, 1.5 ... 5.")
    owner = _resolve_owner(db)
    return rating_floor.apply_floor(
        db, owner.id, body.track_ids, body.min_stars, body.source_id, body.reason, body.persona
    )


@router.get("/ratings/floors")
def list_rating_floors(
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#5908: the auto-floor log, newest first, so Todd can veto a wrong one."""
    from audiplex.models import RatingFloor, Track

    rows = (
        db.query(RatingFloor, Track.title)
        .outerjoin(Track, Track.id == RatingFloor.track_id)
        .order_by(RatingFloor.created_at.desc(), RatingFloor.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {"track_id": f.track_id, "title": title, "source_id": f.source_id, "outcome": f.outcome,
         "old": f.old_rating, "new": f.new_rating, "reason": f.reason, "at": f.created_at.isoformat()}
        for f, title in rows
    ]


@router.get("/playing-at")
def get_playing_at(
    at: str = Query(..., description="ISO-8601; naive means UTC"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#5908: the owner's track whose play window covers `at`, or null."""
    try:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail="at must be ISO-8601")
    owner = _resolve_owner(db)
    return {"track": rating_floor.playing_at(db, owner.id, when)}


@router.delete("/ratings")
def clear_owner_ratings(
    body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """body: {track_ids}. Clear the owner's stars — "never mind, take that back"."""
    ids = {int(i) for i in body.get("track_ids") or []}
    if not ids:
        return {"deleted": 0}
    owner = _resolve_owner(db)
    deleted = (
        db.query(TrackRating)
        .filter(TrackRating.user_id == owner.id, TrackRating.track_id.in_(ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted": deleted}


@router.get("/most-played", response_model=list[TrackSchema])
def list_owner_most_played(
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The owner's most-played tracks (#3028).

    Owner-scoped for the same reason as /ratings above, and this one was a
    known-broken read rather than a hypothetical: /api/music/most-played
    filters by the CALLER, the DJ authenticates as dj-agent, and dj-agent has
    never played anything — so dj_taste's read was always an empty list, and
    the DJ would conclude Todd has no history rather than that it was asking
    as the wrong account.
    """
    owner = _resolve_owner(db)
    return most_played_for(db, owner.id, limit)


@router.get("/likely-skips", response_model=list[SkipSuspectSchema])
def list_owner_likely_skips(
    limit: int = Query(25, ge=1, le=200),
    min_skips: int = Query(2, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The owner's early-skip suspects — same scoping story as most-played."""
    owner = _resolve_owner(db)
    return likely_skips_for(db, owner.id, limit, min_skips)


# ----- Taste aggregation + recency cooldown, owner-scoped (#947/#948) -----


@router.get("/track-stats", response_model=list[RecordingStatsSchema])
def list_owner_track_stats(
    limit: int = Query(50, ge=1, le=500),
    min_starts: int = Query(1, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Completion rates and skip positions for the OWNER (#947).

    completion_rate separates "played eight times, finished twice" from
    "played twice, finished twice" — raw play counts read the same for both.
    mean/median skip position says WHERE it loses him, which is the difference
    between a song he dislikes and one that is simply too long.

    Owner-scoped for the reason in [list_owner_most_played] (#3028): a service
    account has no listening history, so a per-caller read hands the DJ an
    empty list forever.
    """
    owner = _resolve_owner(db)
    return recording_stats_view(db, owner.id, limit, min_starts)


@router.get("/tracks/{track_id}/identity", response_model=TrackIdentitySchema)
def get_owner_track_identity(
    track_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    """The recording and work keys for one track, plus what shares them."""
    identity = track_identity_for(db, track_id)
    if identity is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return identity


logger = logging.getLogger(__name__)  # #5683
BIG_RAISE_DB = 9.0  # #5683
BIG_RAISE_LOG = Path(__file__).resolve().parents[2] / "data" / "loudness-big-raise.jsonl"  # #5683
_big_raise_seen: set[tuple[str, int]] = set()  # #5683 one line per item per server run


def _log_big_raise(kind: str, item_id: int, gain: float, peak, ceiling: float, ref: str) -> None:  # #5683
    """First time an item is served a raise over BIG_RAISE_DB: one JSON line (id, raise, headroom)."""
    if (kind, item_id) in _big_raise_seen:
        return
    _big_raise_seen.add((kind, item_id))
    headroom = None if peak is None else round(ceiling - peak, 2)
    line = {"at": datetime.now(timezone.utc).isoformat(), "kind": kind, "id": item_id,
            "raise_db": gain, "headroom_db": headroom, "ref": ref}
    logger.info("big raise %s", line)
    try:
        BIG_RAISE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with BIG_RAISE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass


@router.get("/gain/{kind}/{item_id}")  # #3504 / #4222
def get_gain(kind: str, item_id: int, album: bool = False,  # #5683
             db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Playback gain for one track or book, in dB (audiplex/gain.py).

    Music: to music_target_lufs, raised by at most music_max_boost_db (#4118).
    Book: raised to book_target_lufs (clamped), mode=boost_needs_limiter; the
    app applies a raise through its limiter (#4222). With book_max_boost_db 0,
    cut to target, mode=attenuate_only (#5282). gain_db=null when unmeasured.
    #5683: a raise stops at the true-peak ceiling (unmeasured peak = the old +6 dB cap).
    album=true (the phone is playing an album in order) levels the whole album as one
    when its tags are complete, so its quiet and loud songs keep their places; ref says
    which was used ("album" or "track").
    """
    from audiplex.gain import book_gain_db, music_gain_db, served_music_target  # #3501
    from audiplex.models import Book, Track
    s = get_settings()
    if kind == "track":
        row = db.get(Track, item_id)
        target = served_music_target(s)  # #3501 DJ offset while a pool runs (0 = off)
        mode = "boost_needs_limiter" if s.music_max_boost_db > 0 else "attenuate_only"  # #4118
    elif kind == "book":
        row = db.get(Book, item_id)
        target = s.book_target_lufs
        mode = "boost_needs_limiter" if s.book_max_boost_db > 0 else "attenuate_only"  # #5282
    else:
        raise HTTPException(status_code=400, detail="kind must be track or book")
    if row is None:
        raise HTTPException(status_code=404, detail=f"{kind} not found")
    from audiplex.gain import album_reference  # #5683
    lufs, peak, ref = row.loudness_lufs, getattr(row, "true_peak_dbtp", None), kind  # #5683
    if kind == "track" and album and row.album_id is not None:  # #5683 album gain
        album_rows = (db.query(Track.loudness_lufs, Track.true_peak_dbtp, Track.duration_seconds,
                               Track.track_number)
                      .filter(Track.album_id == row.album_id, Track.content_kind == "music").all())
        found = album_reference(album_rows)
        if found is not None:
            lufs, peak, ref = found[0], found[1], "album"
    ceiling, unknown_cap, budget = s.true_peak_ceiling_dbtp, s.unknown_peak_max_boost_db, s.limiter_budget_db  # #5683
    gain = (music_gain_db(lufs, target, s.music_max_boost_db, peak, ceiling, unknown_cap, budget) if kind == "track"
            else book_gain_db(lufs, target, s.book_max_boost_db, peak, ceiling, unknown_cap, budget))  # #5683
    if gain is not None and gain > BIG_RAISE_DB:  # #5683 rider: trace any pumping Todd hears
        _log_big_raise(kind, item_id, gain, peak, ceiling, ref)
    return {"kind": kind, "id": item_id, "lufs": row.loudness_lufs,
            "target_lufs": target, "gain_db": gain, "mode": mode,
            "true_peak_dbtp": getattr(row, "true_peak_dbtp", None), "ref": ref,  # #5683
            "ref_lufs": lufs}


@router.get("/track-profile/{track_id}")  # #7335 / #3981
def get_track_profile(track_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Loudness profile and dips for one track (scripts/measure_profile.py).

    Unmeasured tracks answer 200 with measured=false, so a DJ break can say
    "not measured yet" without an error. 404 only when the track does not exist.
    """
    from audiplex.models import Track, TrackAudioProfile, TrackDip  # #7335
    if db.get(Track, track_id) is None:
        raise HTTPException(status_code=404, detail="Track not found")
    row = db.get(TrackAudioProfile, track_id)
    if row is None:
        return {"track_id": track_id, "measured": False, "profile": None, "dips": []}
    dips = (db.query(TrackDip).filter(TrackDip.track_id == track_id)
            .order_by(TrackDip.start_s).all())
    return {
        "track_id": track_id,
        "measured": True,
        "profile": {
            "integrated_lufs": row.integrated_lufs, "intro_quiet_s": row.intro_quiet_s,
            "outro_fade_s": row.outro_fade_s, "duration_s": row.duration_s,
            "analyzed_at": row.analyzed_at, "analyzer_version": row.analyzer_version,
            # #3981 informational: the phone's LoudnessGain (#7109) attenuate-only trim, never applied here
            "norm_gain_db": (round(min(0.0, get_settings().music_target_lufs - row.integrated_lufs), 2)
                             if row.integrated_lufs is not None else None),  # #3981
        },
        "dips": [{"start_s": d.start_s, "end_s": d.end_s, "depth_db": d.depth_db, "kind": d.kind,
                  "texture": d.texture, "texture_conf": d.texture_conf}  # #3981
                 for d in dips],
    }


def _cooldown_settings(
    recording_minutes: float | None, work_minutes: float | None
) -> tuple[float, float]:
    """Caller's override, else the configured default. Tunable both ways —
    the twenty minutes is Todd's number, not a law."""
    settings = get_settings()
    return (
        float(
            recording_minutes
            if recording_minutes is not None
            else settings.dj_recording_cooldown_minutes
        ),
        float(
            work_minutes
            if work_minutes is not None
            else settings.dj_work_cooldown_minutes
        ),
    )


@router.get("/cooldown", response_model=CooldownStateSchema)
def get_owner_cooldown(
    recording_cooldown_minutes: float | None = Query(None, ge=0, le=1440),
    work_cooldown_minutes: float | None = Query(None, ge=0, le=1440),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """What the owner has heard inside the cooldown window (#948).

    Needs no new storage: PlayStat already carries timestamps, so recency is
    a query over history that has been accumulating all along.
    """
    owner = _resolve_owner(db)
    recording_minutes, work_minutes = _cooldown_settings(
        recording_cooldown_minutes, work_cooldown_minutes
    )
    plays = taste.recent_plays_for(
        db, owner.id, max(recording_minutes, work_minutes)
    )
    tracks = _tracks_by_id(db, [play.track_id for play in plays])
    return CooldownStateSchema(
        recording_cooldown_minutes=recording_minutes,
        work_cooldown_minutes=work_minutes,
        recent_plays=[
            RecentPlaySchema(
                track_id=play.track_id,
                recording_id=play.recording_id,
                work_id=play.work_id,
                event=play.event,
                at=play.at,
                minutes_ago=play.minutes_ago,
                title=tracks[play.track_id].title if play.track_id in tracks else None,
                artist_name=(
                    tracks[play.track_id].artist.name
                    if play.track_id in tracks and tracks[play.track_id].artist
                    else None
                ),
            )
            for play in plays
        ],
    )


@router.post("/candidates/filter", response_model=CandidateFilterResult)
def filter_owner_candidates(
    body: CandidateFilterRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Which of these picks would repeat something the owner just heard (#948).

    ADVISORY. It returns an opinion; it does not queue, block, or alter
    playback. When Todd asks for a song by name he gets that song — cooldown
    exists to stop the DJ repeating ITSELF. Suppressed candidates come back
    with a reason attached rather than silently vanishing, so the DJ can say
    why it passed over something instead of quietly narrowing its own world.
    """
    owner = _resolve_owner(db)
    recording_minutes, work_minutes = _cooldown_settings(
        body.recording_cooldown_minutes, body.work_cooldown_minutes
    )
    verdict = taste.filter_candidates(
        db,
        owner.id,
        body.track_ids,
        recording_minutes,
        work_minutes,
        body.min_rating,
    )
    tracks = _tracks_by_id(db, [s.track_id for s in verdict.suppressed])
    return CandidateFilterResult(
        allowed=verdict.allowed,
        suppressed=[
            SuppressionSchema(
                track_id=s.track_id,
                reason=s.reason,
                detail=s.detail,
                minutes_ago=s.minutes_ago,
                clears_in_minutes=s.clears_in_minutes,
                title=tracks[s.track_id].title if s.track_id in tracks else None,
                artist_name=(
                    tracks[s.track_id].artist.name
                    if s.track_id in tracks and tracks[s.track_id].artist
                    else None
                ),
            )
            for s in verdict.suppressed
        ],
        recording_cooldown_minutes=verdict.recording_cooldown_minutes,
        work_cooldown_minutes=verdict.work_cooldown_minutes,
    )


@router.post("/mix/plan", response_model=MixPlanResult)
def plan_owner_mix(
    body: MixPlanRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Plan the queue tail for a dj_mix add — Todd's standing order (#2842).

    Pure planning: queues nothing. Dedupes on RECORDING identity so the same
    file in two folders is one entry, and counts as played both what the phone
    already got through this set (body.played_ids) and anything the owner heard
    inside the recording cooldown window, so a mix built after a restart still
    doesn't open with the song that just ended.
    """
    identities = build_identity_map(db)
    recording_minutes, _ = _cooldown_settings(None, None)
    owner = _resolve_owner(db)
    recent = taste.recent_plays_for(db, owner.id, recording_minutes, identities)
    skip = non_music(db, body.new_ids)  # #ride0928: no podcast/clip/ambient in a mix
    long_ids = too_long_for_mix(db, body.new_ids)  # #3249
    skip |= long_ids
    skip |= banned_ids(db, identities)  # #2806
    plan = plan_mix(
        body.current_id,
        list(body.played_ids) + [p.track_id for p in recent],
        body.upcoming_ids,
        [i for i in body.new_ids if i not in skip],
        {track_id: ident.work_id for track_id, ident in identities.items()},  # #7335: one song, any version
        shuffle=body.shuffle,
        seed=body.seed,
    )
    return MixPlanResult(
        upcoming=plan.upcoming,
        kept_from_queue=plan.kept_from_queue,
        added=plan.added,
        trimmed_played=plan.trimmed_played,
        trimmed_duplicates=plan.trimmed_duplicates,
        summary=plan_summary(plan),
        skipped_long=sorted(long_ids),
    )


# ----- #3249: which track ids can actually stream -----
#
# 2026-09-28: a drive letter moved (E: -> H:) under 277 tracks. The stream route
# 404'd them, the phone ACKED play_now anyway, and Todd heard nothing. The DJ
# MCP asks here before it sends a track list, so a dead path is never queued.

from pydantic import BaseModel as _BaseModel  # noqa: E402  #3249


class PlayableRequest(_BaseModel):  # #3249
    track_ids: list[int] = []


class PlayableResult(_BaseModel):  # #3249
    playable: list[int]
    missing: list[int]


@router.post("/tracks/playable", response_model=PlayableResult)
def playable_tracks(
    body: PlayableRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Split track ids into ones whose file is on disk and ones that aren't (#3249).

    Order is preserved. An id with no track row counts as missing. Negative ids
    (DJ voice breaks) pass through untouched; they are not library files.
    """
    import os  # #3249
    from audiplex.models import Track  # #3249

    wanted = [i for i in body.track_ids if i > 0]
    paths = dict(db.query(Track.id, Track.file_path).filter(Track.id.in_(wanted)).all()) if wanted else {}
    playable: list[int] = []
    missing: list[int] = []
    for i in body.track_ids:
        if i <= 0 or (paths.get(i) and os.path.exists(paths[i])):
            playable.append(i)
        else:
            missing.append(i)
    return PlayableResult(playable=playable, missing=missing)


# ----- DJ Pool: persistent mix state (#5470, #5473, #5477, #5495) -----
#
# The pool lives in THIS process (get_pool() singleton) because the bus hook
# that tops it up runs here. The MCP server is a separate process and must go
# through these routes; a DJPool() it builds itself never reaches the bus.


def _lane_turns(db: Session, body: dict, spec_id) -> dict[str, int]:
    """#6730: turns per lane label: the body's lane_turns, else the spec's sources."""
    from sqlalchemy import text
    from audiplex.dj_pool import clamp_turns, turns_by_label

    if isinstance(body.get("lane_turns"), dict):
        return {str(k): clamp_turns(v) for k, v in body["lane_turns"].items()}
    if spec_id is None:
        return {}
    row = db.execute(text("SELECT sources_json FROM dj_mix_specs WHERE id = :id"), {"id": spec_id}).first()
    try:
        return turns_by_label(json.loads(row[0]) if row and row[0] else [])
    except (TypeError, ValueError):
        return {}


def _bucket_lane_ids(db: Session, name: str) -> list[int]:
    """#6730: a bucket's tracks as a live lane, filtered like POST /pool/set filters lanes."""
    from audiplex.routers.buckets import _buckets

    ids = [int(t) for t in _buckets().track_ids(name)]
    skip = non_music(db, ids) | too_long_for_mix(db, ids) | banned_ids(db)
    return [t for t in ids if t not in skip]


def _spec_row(db: Session, name: str):
    from sqlalchemy import text

    def _get(n):  # #8246
        return db.execute(
            text("SELECT id, name, request_text, sources_json, balance, ahead, "
                 "exclude_recent_hours, notes_json FROM dj_mix_specs WHERE name = :name"),
            {"name": n},
        ).first()

    row = _get(name)  # #8246
    from audiplex.ride_fallback import spec_alias  # #8246 one alias table for both lookups
    alias = spec_alias(name, db) if row is None else None  # #8246 never shadows a real row in any case
    if alias:  # #8246
        row = _get(alias)  # #8246
    return row  # #8246


def _spec_cues(db: Session, spec_id) -> list[dict]:
    """A spec's not-yet-fired cues, ready to become the pool's pending_cues."""
    from sqlalchemy import text

    if not spec_id:
        return []
    row = db.execute(
        text("SELECT notes_json FROM dj_mix_specs WHERE id = :id"), {"id": spec_id}
    ).first()
    notes = json.loads(row[0]) if row and row[0] else []
    return [
        # planned: a spec's cues never go stale on Todd speaking (#5544)
        {**n, "done": False, "held_boundaries": n.get("held_boundaries", 0), "planned": True}
        for n in notes
        if n.get("status", "pending") == "pending"
    ]


def _wants_priority_lane(db: Session, body: dict, spec_id) -> bool:
    """#1006 (Jarvis ruling): the lane joins ONLY a pool that opts in, by body flag
    or by its spec's priority_lane column. Rides, PT, sleep and hand-built sets never
    get songs from outside what they name, so everything else defaults to no lane."""
    if "priority_lane" in body:
        return bool(body.get("priority_lane"))
    if not spec_id:
        return False
    from sqlalchemy import text

    try:
        row = db.execute(text("SELECT priority_lane FROM dj_mix_specs WHERE id = :id"),
                         {"id": spec_id}).first()
    except Exception:  # a DB from before the column: no lane
        return False
    return bool(row and row[0])


def _priority_lane_ids(db: Session) -> list[int]:
    """Every member of the configured priority groups, in id order (#1006)."""
    from audiplex import dj_priority
    from audiplex.config import get_settings

    try:
        groups = dj_priority.groups_from_config(get_settings().dj_priority_groups)
        return sorted(set().union(*dj_priority.group_members(db, groups).values()))
    except Exception as e:  # a bad group config never stops a pool from starting
        print(f"[dj_pool] WARNING priority lane unavailable, starting without it: {e}", flush=True)
        return []


@router.get("/pool", tags=["dj_pool"])
def get_pool_status(user: User = Depends(get_current_user)):
    """Current DJ pool status: per-lane details, pending cues."""
    from audiplex.dj_pool import get_pool

    return get_pool().status()


@router.post("/pool", tags=["dj_pool"])
def set_pool(
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Start (or replace) the DJ pool.

    body: {spec_id?, lanes: {label: [track_ids]}, balance, ahead,
           exclude_recent_hours, starvation_config?, prime_current_id?}
    Legacy body {track_ids, source_labels} still works (one "default" lane).
    Lanes are resolved by the caller; a zero-track lane is kept, marked
    zero_on_resolve and exhausted. With spec_id, the spec's pending cues load.
    prime_current_id (the track playing now, 0 if nothing is loaded) runs one
    top-up immediately and returns its picks as initial_picks, so the caller
    can replace the upcoming queue once; after that the bus hook appends.
    """
    from audiplex.dj_pool import PRIORITY_LANE, get_pool, lanes_from_ids  # #1006 PRIORITY_LANE

    # #6913: a pool would refill a queue Todd asked to end.
    if stop_controller.latch_active(time.time()):
        raise HTTPException(status_code=409, detail=(
            f"STOPPED: {stop_controller.latch['reason']}. The pool was not started. "
            "If Todd asks for music again, dj_play_now lifts the stop (or dj_stop_cancel)."))
    pool = get_pool()
    spec_id = body.get("spec_id")
    balance = body.get("balance", "even")
    ahead = int(body.get("ahead", 4))
    refill_at = body.get("refill_at")  # #3644
    refill_at = int(refill_at) if refill_at is not None else None
    exclude_recent_hours = body.get("exclude_recent_hours", 12)
    raw_lanes = body.get("lanes")
    if raw_lanes:
        lanes = {str(label): [int(t) for t in ids] for label, ids in raw_lanes.items()}
        speech = non_music(db, [t for ids in lanes.values() for t in ids])  # #ride0928
        long_ids: set[int] = set()  # #3249: per lane, so a one-track lane is kept
        for ids in lanes.values():
            long_ids |= too_long_for_mix(db, ids)
        banned = banned_ids(db)  # #2806
        dropped = {  # #7108: so a lane left empty can say why
            label: {"non-music": sum(t in speech for t in ids),
                    "too long for a mix": sum(t in long_ids and t not in speech for t in ids),
                    "banned": sum(t in banned and t not in speech | long_ids for t in ids)}
            for label, ids in lanes.items()
        }
        skip = speech | long_ids | banned
        lanes = {label: [t for t in ids if t not in skip] for label, ids in lanes.items()}
        if PRIORITY_LANE not in lanes and _wants_priority_lane(db, body, spec_id):  # #1006
            # filtered on its own, so it can never knock a named lane's track out
            prio_ids = _priority_lane_ids(db)
            prio_drop = non_music(db, prio_ids) | too_long_for_mix(db, prio_ids) | banned
            prio_lane = [t for t in prio_ids if t not in prio_drop]
            if prio_lane:
                lanes[PRIORITY_LANE] = prio_lane
        track_ids = [t for ids in lanes.values() for t in ids]
        source_labels = {t: label for label, ids in lanes.items() for t in ids}
        no_repeat = body.get("no_repeat_picks")  # #7108
        result = pool.set_pool(
            spec_id, track_ids, source_labels,
            lanes=lanes_from_ids(lanes, dropped, _lane_turns(db, body, spec_id)),  # #6730
            balance=balance, ahead=ahead, exclude_recent_hours=exclude_recent_hours,
            refill_at=refill_at, no_repeat_picks=int(no_repeat) if no_repeat is not None else None,
        )
    else:
        legacy_ids = [int(t) for t in body.get("track_ids", [])]
        long_ids = too_long_for_mix(db, legacy_ids)  # #3249
        drop = long_ids | banned_ids(db)  # #2806
        result = pool.set_pool(
            spec_id, [t for t in legacy_ids if t not in drop],  # #2806
            body.get("source_labels", {}),
            balance=balance, ahead=ahead, exclude_recent_hours=exclude_recent_hours,
            refill_at=refill_at,
        )
    if PRIORITY_LANE in pool.state.get("lanes", {}) and raw_lanes and PRIORITY_LANE not in raw_lanes:
        pool.state["lanes"][PRIORITY_LANE]["injected"] = True  # #1006: a spec edit keeps it
    result["skipped_long"] = sorted(long_ids)  # #3249
    if isinstance(body.get("starvation_config"), dict):
        pool.state["starvation_config"].update(body["starvation_config"])
    pool.state["pending_cues"] = _spec_cues(db, spec_id)
    pool.state["replace_reason"] = body.get("replace_reason")  # #4054
    pool._persist()

    prime = body.get("prime_current_id")
    if prime is not None:
        top = pool.top_up(
            current_track_id=int(prime),
            upcoming_track_ids=[int(prime)],
            current_played_track_ids=[int(t) for t in body.get("queued_ids") or []],
            db=db,
        )
        result["initial_picks"] = top.get("picks", [])
        result["per_lane_details"] = top.get("per_lane_details", [])  # #7108
    return result


@router.post("/pool/removed", tags=["dj_pool"])
def pool_removed(body: dict, user: User = Depends(get_current_user)):
    """#5684: the phone swiped a song out of its queue; the pool never re-picks it this set."""
    from audiplex.dj_pool import get_pool

    try:
        track_id = int(body.get("track_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Give track_id.")
    pool = get_pool()
    return {"removed": pool.remove_pick(track_id), "track_id": track_id,
            "removed_this_session": pool.state.get("removed_this_session", [])}


@router.post("/pool/forget", tags=["dj_pool"])
def forget_pool_picks(body: dict, user: User = Depends(get_current_user)):
    """#4051: drop picks that were never delivered from the session history."""
    from audiplex.dj_pool import get_pool

    return {"forgotten": get_pool().forget_picks([int(t) for t in body.get("track_ids") or []])}


@router.get("/public-mode", tags=["dj_pool"])
def public_mode_state(user: User = Depends(get_current_user)):
    """#5697: is public (party) DJ mode live? The phone fades a skip only while it is."""
    from audiplex.public_mode import is_public_live

    return {"public": is_public_live()}


@router.delete("/pool", tags=["dj_pool"])
def stop_pool(user: User = Depends(get_current_user)):
    """Stop the DJ pool. stopped is true only if one was running."""
    from audiplex.dj_pool import get_pool
    from audiplex.public_mode import end_public_mode  # #5762 the set is over

    stopped = get_pool().stop()
    return {"stopped": stopped, "public_ended": end_public_mode()}


@router.post("/pool/outro", tags=["dj_pool"])
async def arm_pool_outro(body: dict, user: User = Depends(get_current_user)):
    """Arm a one-shot ride-end outro (#5515): a track_end cue on the CURRENT track
    that inserts the outro clip after it, then pauses once the clip has played.
    Never cuts a song. body: {clip_id} or {say} (rendered here with the DJ TTS),
    optional title, agent, duration_seconds.
    409 when nothing is playing; 503 when {say} cannot be rendered."""
    from audiplex import dj_triggers

    agent = body.get("agent")
    title = body.get("title") or (f"Ride outro · {agent}" if agent else "Ride outro")
    say = body.get("say")
    clip_id = body.get("clip_id")
    duration = body.get("duration_seconds")
    rendered_at = None
    st = bus.get_state() or {}
    track = st.get("track") or {}
    if not st.get("playing") or not isinstance(track.get("id"), int) or track["id"] <= 0:
        return JSONResponse({"armed": False, "reason": "nothing playing"}, status_code=409)
    if clip_id is None:
        if not isinstance(say, str) or not say.strip():
            raise HTTPException(status_code=400, detail="clip_id or say required")
        try:
            clip = await dj_triggers.render_say(say.strip(), title)
        except Exception as e:
            return JSONResponse({"armed": False, "reason": f"render failed: {e}"}, status_code=503)
        clip_id, duration, rendered_at = clip["clip_id"], clip["duration_seconds"], clip["rendered_at"]
    try:
        clip_id = int(clip_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="clip_id must be an integer")
    result = dj_triggers.arm_outro(
        bus, clip_id, title, duration_seconds=duration, rendered_at=rendered_at,
        agent=agent, say=say,
    )
    if not result.get("armed"):
        return JSONResponse(result, status_code=409)
    return result


@router.delete("/pool/outro", tags=["dj_pool"])
def disarm_pool_outro(user: User = Depends(get_current_user)):
    """Cancel an armed outro that has not paused yet (rider back on the bike)."""
    from audiplex import dj_triggers

    return {"disarmed": dj_triggers.disarm_outro()}


@router.post("/pool/prepared", tags=["dj_pool"])
def prepare_break(body: dict, user: User = Depends(get_current_user)):
    """File a DJ break for the end of the CURRENT song, rendered ahead (#5648).
    body: {say, title?, agent?, for_track?, expect_next?, fallback_kind?, artist?}.
    Returns at once; the render and its retries run on the ticker. 409 when the
    song is not playing (or for_track is not the current song)."""
    from audiplex import dj_prepare

    say = body.get("say")
    if not isinstance(say, str) or not say.strip():
        raise HTTPException(status_code=400, detail="say required")

    def _opt_int(k):
        v = body.get(k)
        if v is None:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"{k} must be an integer")

    delivery = body.get("delivery") or "insert"  # #5648 insert = gap clip (default); over = over-music hook
    if delivery not in dj_prepare.DELIVERIES:  # #5648
        raise HTTPException(status_code=400, detail=f"delivery must be one of {', '.join(dj_prepare.DELIVERIES)}")  # #5648
    result = dj_prepare.prepare(
        bus, say, title=body.get("title") or "DJ break", for_track=_opt_int("for_track"),
        expect_next=_opt_int("expect_next"), agent=body.get("agent"),
        fallback_kind=body.get("fallback_kind"), artist=body.get("artist"), delivery=delivery,  # #5648
    )
    if not result.get("prepared"):
        return JSONResponse(result, status_code=409)
    return result


@router.get("/pool/prepared", tags=["dj_pool"])
def prepared_breaks(track_id: int | None = None, user: User = Depends(get_current_user)):
    """Prepared DJ breaks and the fallback setting (#5648). With track_id: that
    song's break or {"entry": null} (the watcher's T-20 backstop asks this)."""
    from audiplex import dj_prepare

    if track_id is not None:  # #5648 the watcher's T-20 backstop reads exists
        e = dj_prepare.open_for(track_id)
        return {"exists": e is not None,  # #5648
                "entry": None if e is None else {k: e.get(k) for k in ("id", "status", "for_track", "delivery")}}  # #5648
    return dj_prepare.status()


@router.put("/pool/prepared/settings", tags=["dj_pool"])
def set_prepared_settings(body: dict, user: User = Depends(get_current_user)):
    """{fallback: pause|bank|silent}: what a break does when every render try fails (#5648)."""
    from audiplex import dj_prepare

    try:
        return dj_prepare.set_settings(fallback=body.get("fallback"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/ride-fallback", tags=["dj_pool"])
async def ride_fallback_start(
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Start ride music without the DJ persona (#3924): Pantheon's bike sweep
    calls this when a ride started but nothing plays ~90 s later.

    body: {clip_id} or {say} (the announce, rendered here like the outro),
    optional title, duration_seconds, spec (default todd-ride-mix).
    Plays the announce now, then about 10 s later starts the pool on all the
    spec's sources (#7190). 200 {started: false} when music is already playing
    or a pool runs; 409 when a stop is latched or no source resolves;
    503 when {say} cannot be rendered."""
    from audiplex import dj_triggers, ride_fallback as rf
    from audiplex.dj_pool import get_pool
    from audiplex.playback_bus import _pool_session

    def refuse(reason: str, code: int = 200):
        rf.last.clear()
        rf.last.update({"started": False, "reason": reason, "phase": "announce", "at": time.time()})
        return JSONResponse({"started": False, "reason": reason}, status_code=code)

    if stop_controller.latch_active(time.time()):
        return refuse(f"a stop is latched: {stop_controller.latch['reason']}", 409)
    if (bus.get_state() or {}).get("playing"):
        return refuse("already playing")
    if get_pool().is_active():
        return refuse("a DJ pool is already running")
    spec = str(body.get("spec") or rf.RIDE_SPEC)
    lanes, skipped = rf.ride_lanes(db, spec)  # #7190: every source, not only buckets
    if not lanes:
        return refuse(f"no ride source on spec '{spec}' resolved"
                      + (f" ({'; '.join(skipped)})" if skipped else ""), 409)

    title = body.get("title") or "Ride music"
    # #5848 A1: the fallback takes the persona start gate as holder "system": it backs off
    # when a persona started music inside 60 s, and a persona cannot stomp it either.
    # Todd's own starts (/command from his phone, headset, /web) never consult the gate.
    from starlette.concurrency import run_in_threadpool
    from audiplex import start_claim
    gate_source = f"{user.username}/system:ride_fallback"
    try:  # SQLite work off the event loop; a gate error never costs the ride its music
        gate = await run_in_threadpool(start_claim.claim, "music", title, gate_source, time.time())
    except Exception as e:
        logger.warning("ride fallback: start gate failed (%s); starting without a claim", e)
        gate = {"ok": True, "gated": False}
    if not gate["ok"]:
        return refuse(f"a persona started music: {gate['detail']}")

    async def give_back():  # nothing was sent: the gate goes back
        if gate.get("claim_id") is not None:
            try:
                await run_in_threadpool(start_claim.release, gate["claim_id"], gate_source)
            except Exception:
                pass
    try:
        clip_id, duration = body.get("clip_id"), body.get("duration_seconds")
        if clip_id is None:
            say = body.get("say")
            if not isinstance(say, str) or not say.strip():
                raise HTTPException(status_code=400, detail="clip_id or say required")
            try:
                clip = await dj_triggers.render_say(say.strip(), title)
            except Exception as e:
                await give_back()
                return refuse(f"announce render failed: {e}", 503)
            clip_id, duration = clip["clip_id"], clip["duration_seconds"]
        try:
            clip_id = int(clip_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="clip_id must be an integer")

        payload = {**dj_triggers._announce_payload(clip_id, title, duration), "mode": "now"}
        rec = await bus.enqueue("announce", payload, source=f"{user.username}/ride_fallback")
    except BaseException:
        await give_back()
        raise
    delay = max(rf.START_GAP_S, float(duration or 0) + 1.0)  # never cut the announce

    def start_pool() -> dict:
        session = _pool_session()
        try:
            return set_pool({"lanes": lanes, "balance": "even", "ahead": rf.POOL_AHEAD,
                             "refill_at": rf.POOL_REFILL_AT, "exclude_recent_hours": 12,
                             "prime_current_id": 0}, db=session, user=user)
        finally:
            session.close()

    rf.schedule(rf.start_after_announce(
        bus, start_pool, delay, latched=lambda: stop_controller.latch_active(time.time())))
    counts = {label: len(ids) for label, ids in lanes.items()}
    rf.last.clear()
    rf.last.update({"started": True, "phase": "announce", "announce_command_id": rec.id,
                    "music_in_s": delay, "lanes": counts, "skipped": skipped, "at": time.time()})
    return {"started": True, "announce_command_id": rec.id, "music_in_s": delay,
            "lanes": counts, "skipped": skipped}


@router.post("/mix-specs/{name}/start", tags=["dj_specs"])
def start_mix_spec(
    name: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#7082: start a saved set from the phone's Sets tab. Same lanes as the ride
    fallback (ride_lanes), but no announce, and it replaces whatever is playing:
    Todd tapped it. A lane that cannot resolve is skipped and named in `message`."""
    from audiplex import ride_fallback as rf

    row = _spec_row(db, name)
    if not row:
        raise HTTPException(status_code=404, detail=f"No set called '{name}'")
    if stop_controller.latch_active(time.time()):
        raise HTTPException(status_code=409, detail=(
            f"Stopped: {stop_controller.latch['reason']}. Ask for music again to lift the stop."))
    lanes, skipped = rf.ride_lanes(db, name)
    plain = [s.replace("is not resolved by the ride fallback", "can't be started from the phone yet")
             for s in skipped]
    message = ("Skipped " + str(len(plain)) + (" lane: " if len(plain) == 1 else " lanes: ")
               + "; ".join(plain)) if plain else ""
    if not lanes:
        raise HTTPException(status_code=409, detail=(
            f"Nothing in '{name}' could be started." + (f" {message}" if message else "")))
    result = set_pool({"spec_id": row[0], "lanes": lanes, "balance": row[4] or "even",
                       "ahead": rf.POOL_AHEAD, "refill_at": rf.POOL_REFILL_AT,
                       "exclude_recent_hours": 12, "prime_current_id": 0,
                       "replace_reason": f"phone set {name}"}, db=db, user=user)
    picks = result.get("initial_picks") or []
    if not picks:
        raise HTTPException(status_code=409, detail=(
            f"'{name}' has nothing new to play (everything was played recently)."
            + (f" {message}" if message else "")))
    bus.send_tracks("play_now", picks, source=f"{user.username}/phone_set")
    return {"started": True, "name": name, "count": len(picks),
            "lanes": {label: len(ids) for label, ids in lanes.items()},
            "skipped": plain, "message": message}


@router.get("/ride-fallback", tags=["dj_pool"])
def ride_fallback_status(user: User = Depends(get_current_user)):
    """The latest ride-fallback outcome (#3924), {} if none since the server started."""
    from audiplex import ride_fallback as rf

    return dict(rf.last)


@router.patch("/pool/chimes", tags=["dj_pool"])
def set_pool_chimes(body: dict, user: User = Depends(get_current_user)):
    """Chime settings (#5499): {enabled?, volume? 0-1, hour_strikes?}."""
    from audiplex import dj_triggers

    vol = body.get("volume")
    if vol is not None and not isinstance(vol, (int, float)):
        raise HTTPException(status_code=400, detail="volume must be a number 0-1")
    return dj_triggers.set_chime_settings(
        enabled=body.get("enabled"), volume=vol, hour_strikes=body.get("hour_strikes"),
    )


@router.patch("/pool/lanes", tags=["dj_pool"])
def set_pool_lane(body: dict, user: User = Depends(get_current_user)):
    """Pause, resume or remove one lane of the running pool (#2806).

    body: {lane: <label, case-insensitive prefix ok>, action: pause|resume|remove}.
    #3644: a pause or remove also re-picks what is queued after the current
    song, since the pool now keeps a deep queue (a resume shows at the next
    refill).
    """
    from audiplex.dj_pool import get_pool

    action = str(body.get("action", ""))
    try:
        result = get_pool().set_lane(str(body.get("lane", "")), action)
    except (KeyError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e.args[0] if e.args else e))
    if action in ("pause", "remove"):
        result["queue"] = bus.replan_pool(f"{user.username}/pool_lane:{action}")
    return result


# ----- #2806: DJ bans: never pick this track again (reversible) -----


@router.get("/bans", tags=["dj_library"])
def list_bans(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from audiplex.models import DjBan, Track

    rows = db.query(DjBan, Track).outerjoin(Track, Track.id == DjBan.track_id).order_by(DjBan.created_at).all()
    return [
        {"track_id": b.track_id, "title": t.title if t else None,
         "artist": t.artist.name if t and t.artist else None,
         "reason": b.reason, "persona": b.persona, "created_at": b.created_at.isoformat()}
        for b, t in rows
    ]


@router.post("/bans", tags=["dj_library"])
def add_bans(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """body: {track_ids: [...], reason?, persona?}. Positive catalog ids only."""
    from audiplex.models import DjBan, Track

    ids = {int(i) for i in body.get("track_ids") or [] if int(i) > 0}
    known = {r[0] for r in db.query(Track.id).filter(Track.id.in_(ids)).all()} if ids else set()
    added = []
    for tid in sorted(known):
        if db.get(DjBan, tid) is None:
            db.add(DjBan(track_id=tid, reason=body.get("reason"), persona=body.get("persona")))
            added.append(tid)
    db.commit()
    return {"banned": added, "already": sorted(known - set(added)), "unknown": sorted(ids - known)}


@router.delete("/bans", tags=["dj_library"])
def remove_bans(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """body: {track_ids: [...]}. Lifts the ban; the track can be picked again."""
    from audiplex.models import DjBan

    ids = {int(i) for i in body.get("track_ids") or []}
    removed = [r.track_id for r in db.query(DjBan).filter(DjBan.track_id.in_(ids)).all()] if ids else []
    if removed:
        db.query(DjBan).filter(DjBan.track_id.in_(removed)).delete(synchronize_session=False)
        db.commit()
    return {"unbanned": sorted(removed), "not_banned": sorted(ids - set(removed))}


# ----- #2806: DJ tags (applied, never inferred) and measured-energy arcs -----


def _norm_tags(tags) -> list[str]:
    out = []
    for t in tags or []:
        t = " ".join(str(t).lower().split())[:40]
        if t and t not in out:
            out.append(t)
    return out


@router.get("/tags", tags=["dj_library"])
def list_tags(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every DJ tag with how many tracks carry it."""
    from sqlalchemy import func

    from audiplex.models import DjTrackTag

    rows = db.query(DjTrackTag.tag, func.count()).group_by(DjTrackTag.tag).order_by(DjTrackTag.tag).all()
    return [{"tag": t, "count": n} for t, n in rows]


@router.get("/tags/{tag}", tags=["dj_library"])
def tagged_tracks(tag: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The tracks carrying one tag, with their measured energy (None = unmeasured)."""
    from audiplex.models import DjTrackTag, Track

    norm = _norm_tags([tag])
    rows = (db.query(Track).join(DjTrackTag, DjTrackTag.track_id == Track.id)
            .filter(DjTrackTag.tag == (norm[0] if norm else "")).order_by(Track.id).all())
    return [{"track_id": t.id, "title": t.title, "artist": t.artist.name if t.artist else None,
             "energy": t.energy} for t in rows]


@router.post("/tags", tags=["dj_library"])
def add_tags(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """body: {track_ids, tags, persona?}. Idempotent; unknown ids are reported."""
    from audiplex.models import DjTrackTag, Track

    tags = _norm_tags(body.get("tags"))
    if not tags:
        raise HTTPException(status_code=400, detail="Give at least one tag.")
    ids = {int(i) for i in body.get("track_ids") or [] if int(i) > 0}
    known = {r[0] for r in db.query(Track.id).filter(Track.id.in_(ids)).all()} if ids else set()
    have = {(r.track_id, r.tag) for r in db.query(DjTrackTag).filter(DjTrackTag.track_id.in_(known)).all()} if known else set()
    added = 0
    for tid in sorted(known):
        for tag in tags:
            if (tid, tag) not in have:
                db.add(DjTrackTag(track_id=tid, tag=tag, persona=body.get("persona")))
                added += 1
    db.commit()
    if "loved" in tags:  # #4057: dj_love brings back a track the rides dropped
        for tid in sorted(known):
            dj_learn_restore(db, tid)
    return {"tags": tags, "tracks": sorted(known), "added": added, "unknown": sorted(ids - known)}


@router.delete("/tags", tags=["dj_library"])
def remove_tags(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """body: {track_ids, tags?}. No tags = every tag on those tracks."""
    from audiplex.models import DjTrackTag

    ids = {int(i) for i in body.get("track_ids") or []}
    if not ids:
        return {"removed": 0}
    q = db.query(DjTrackTag).filter(DjTrackTag.track_id.in_(ids))
    tags = _norm_tags(body.get("tags"))
    if tags:
        q = q.filter(DjTrackTag.tag.in_(tags))
    removed = q.delete(synchronize_session=False)
    db.commit()
    return {"removed": removed}


@router.post("/energy/arc", tags=["dj_library"])
def energy_arc(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Order candidates into an energy arc (#2806). Pure planning: queues nothing.

    body: {track_ids, arc: rise|peak|wind_down|steady, minutes?, tags?: all
    required, min_energy?, max_energy?, seed?}. Tracks without a measured
    energy are left out and counted; banned, too-long and non-music are dropped.
    """
    from audiplex.energy_arc import order_arc
    from audiplex.models import DjTrackTag, Track

    ids = list(dict.fromkeys(int(i) for i in body.get("track_ids") or []))
    drop = non_music(db, ids) | too_long_for_mix(db, ids) | banned_ids(db)
    ids = [i for i in ids if i not in drop]
    tags = _norm_tags(body.get("tags"))
    untagged = 0
    if tags and ids:
        rows = db.query(DjTrackTag.track_id, DjTrackTag.tag).filter(
            DjTrackTag.track_id.in_(ids), DjTrackTag.tag.in_(tags)).all()
        has: dict[int, set] = {}
        for tid, tag in rows:
            has.setdefault(tid, set()).add(tag)
        keep = [i for i in ids if has.get(i, set()) >= set(tags)]
        untagged, ids = len(ids) - len(keep), keep
    lo, hi = body.get("min_energy"), body.get("max_energy")
    rows = db.query(Track.id, Track.energy, Track.duration_seconds).filter(Track.id.in_(ids)).all() if ids else []
    measured = [(t, e, d) for t, e, d in rows if e is not None
                and (lo is None or e >= int(lo)) and (hi is None or e <= int(hi))]
    try:
        ordered = order_arc(measured, str(body.get("arc", "")), float(body.get("minutes") or 0), body.get("seed"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    by_id = {t: (e, d) for t, e, d in measured}
    return {
        "ordered": ordered,
        "energies": [by_id[t][0] for t in ordered],
        "minutes": round(sum(by_id[t][1] or 0 for t in ordered) / 60, 1),
        "unmeasured": sum(1 for _, e, _ in rows if e is None),
        "out_of_range": sum(1 for _, e, _ in rows if e is not None) - len(measured),
        "untagged": untagged,
        "dropped": len(drop),
    }


@router.post("/harmonic/order", tags=["dj_library"])
def harmonic_order(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Order candidates so each hand-off is key- and tempo-compatible (#1002). Queues nothing.

    body: {track_ids, minutes?, start_track_id?, bpm_tolerance? (0.06 = 6%),
    arc?: rise|peak|wind_down|steady, seed?}. Tracks without a measured tempo
    and key are left out and counted; banned, too-long and non-music are dropped.
    """
    from audiplex.harmonic import order_harmonic
    from audiplex.models import Track

    ids = list(dict.fromkeys(int(i) for i in body.get("track_ids") or []))
    drop = non_music(db, ids) | too_long_for_mix(db, ids) | banned_ids(db)
    ids = [i for i in ids if i not in drop]
    rows = db.query(Track.id, Track.bpm, Track.musical_key, Track.duration_seconds, Track.energy).filter(
        Track.id.in_(ids)).all() if ids else []
    analysed = [tuple(r) for r in rows if r[1] and r[2]]
    start = body.get("start_track_id")
    try:
        res = order_harmonic(
            analysed, float(body.get("minutes") or 0), int(start) if start else None,
            float(body.get("bpm_tolerance") or 0.06), body.get("arc") or None, body.get("seed"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    by_id = {r[0]: r for r in analysed}
    return {
        **res,
        "bpms": [by_id[t][1] for t in res["ordered"]],
        "keys": [by_id[t][2] for t in res["ordered"]],
        "minutes": round(sum(by_id[t][3] or 0 for t in res["ordered"]) / 60, 1),
        "unanalysed": len(rows) - len(analysed),
        "dropped": len(drop),
    }


# ----- DJ Specs: persistent mix specs with cues (#5477) -----


@router.post("/mix-specs", tags=["dj_specs"])
def create_mix_spec(
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Create or replace a DJ mix spec.

    body: {name, request_text, sources, balance, ahead, exclude_recent_hours,
           notes_json?, last_counts?}
    """
    from sqlalchemy import text

    name = body.get("name", "")
    if not name:
        raise HTTPException(status_code=400, detail="name required")
    if body.get("create_only"):  # #7295 review: the phone's "new set" never replaces one
        if "/" in name:
            raise HTTPException(status_code=400, detail="A set name can't contain /")
        clash = db.execute(text("SELECT name FROM dj_mix_specs WHERE name = :name COLLATE NOCASE"),
                           {"name": name}).first()
        if clash:
            raise HTTPException(status_code=409, detail=f'A set called "{clash[0]}" already exists.')

    # request_text is a TEXT column; a structured value (the seed keeps Todd's
    # verbatim messages as a list) 500'd the insert (#5530), so encode it.
    request_text = body.get("request_text", "")
    if request_text is None:
        request_text = ""
    elif not isinstance(request_text, str):
        request_text = json.dumps(request_text)

    # #1006: a re-save that doesn't mention priority_lane keeps the spec's old value.
    if "priority_lane" in body:
        priority_lane = 1 if body.get("priority_lane") else None
    else:
        prior = db.execute(text("SELECT priority_lane FROM dj_mix_specs WHERE name = :name"),
                           {"name": name}).first()
        priority_lane = prior[0] if prior else None
    if not body.get("create_only"):  # #7295 review: create_only never deletes; UNIQUE(name) refuses a racer
        db.execute(text("DELETE FROM dj_mix_specs WHERE name = :name"), {"name": name})
    insert = (
        text("""
            INSERT INTO dj_mix_specs
            (name, request_text, sources_json, balance, ahead, exclude_recent_hours,
             notes_json, last_counts_json, priority_lane, created_at, updated_at)  -- #1006
            VALUES (:name, :request_text, :sources_json, :balance, :ahead,
                    :exclude_recent_hours, :notes_json, :last_counts_json, :priority_lane,  -- #1006
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """),
        {
            "name": name,
            "request_text": request_text,
            "sources_json": json.dumps(body.get("sources", [])),
            "balance": body.get("balance", "even"),
            "ahead": body.get("ahead", 4),
            "exclude_recent_hours": body.get("exclude_recent_hours", 12),
            "notes_json": json.dumps(body.get("notes_json", [])),
            "last_counts_json": json.dumps(body.get("last_counts", {})),
            "priority_lane": priority_lane,  # #1006
        },
    )
    try:
        db.execute(*insert)
        db.commit()
    except IntegrityError:  # #7295 review: a create_only that lost a race
        db.rollback()
        raise HTTPException(status_code=409, detail=f'A set called "{name}" already exists.')
    row = _spec_row(db, name)
    return {"name": name, "id": row[0] if row else None, "status": "saved"}


@router.get("/mix-specs", tags=["dj_specs"])
def list_mix_specs(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List all saved mix specs."""
    from sqlalchemy import text

    result = db.execute(text(
        "SELECT id, name, request_text, balance, ahead, sources_json, priority_lane "  # #1006
        "FROM dj_mix_specs ORDER BY name"))
    return [
        {"id": row[0], "name": row[1], "request_text": row[2], "balance": row[3], "ahead": row[4],
         "sources": json.loads(row[5]) if row[5] else [],  # #4054 the one-lane guard counts lanes from this
         "priority_lane": bool(row[6])}  # #1006
        for row in result
    ]


@router.get("/mix-specs/{name}", tags=["dj_specs"])
def get_mix_spec(
    name: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get a specific mix spec by name."""
    row = _spec_row(db, name)
    if not row:
        raise HTTPException(status_code=404, detail=f"Spec '{name}' not found")
    return {
        "id": row[0],
        "name": row[1],
        "request_text": row[2],
        "sources": json.loads(row[3]) if row[3] else [],
        "balance": row[4],
        "ahead": row[5],
        "exclude_recent_hours": row[6],
        "notes": json.loads(row[7]) if row[7] else [],
    }


@router.patch("/mix-specs/{name}", tags=["dj_specs"])
def update_mix_spec(
    name: str,
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Edit a spec's sources; re-sync the running pool if it is this spec's.

    body: {add_sources?: [src], remove_sources?: [query or label],
           lanes?: {label: [track_ids]}}
    `lanes` is the caller's resolution of the spec's sources AFTER the edit.
    When the active pool was started from this spec, its lanes are replaced
    with them (per-lane history kept for labels that survive).
    """
    from sqlalchemy import text
    from audiplex.dj_pool import get_pool

    row = _spec_row(db, name)
    if not row:
        raise HTTPException(status_code=404, detail=f"Spec '{name}' not found")
    spec_id = row[0]
    sources = json.loads(row[3]) if row[3] else []

    from audiplex.dj_pool import PRIORITY_LANE, clamp_turns, source_label

    removed_labels: set[str] = set()
    if body.get("add_sources"):
        sources.extend(body["add_sources"])
    for want in body.get("remove_exact") or []:  # #7295 review: remove ONE lane, matched on all its fields
        key = (want.get("kind"), want.get("query"), want.get("label"), want.get("ids"))  # ids: two "tracks" lanes
        hit = next((i for i, s in enumerate(sources)
                    if (s.get("kind"), s.get("query"), s.get("label"), s.get("ids")) == key), None)
        if hit is not None:
            gone_src = sources.pop(hit)
            if all(source_label(s) != source_label(gone_src) for s in sources):
                removed_labels.add(source_label(gone_src))
    if body.get("remove_sources"):
        gone = set(body["remove_sources"])
        removed_labels |= {source_label(s) for s in sources if s.get("query") in gone or s.get("label") in gone}
        sources = [s for s in sources if s.get("query") not in gone and s.get("label") not in gone]
    lane_turns = {str(k): clamp_turns(v) for k, v in (body.get("lane_turns") or {}).items()}  # #6730
    for s in sources:
        if source_label(s) in lane_turns:
            s["turns"] = lane_turns[source_label(s)]

    db.execute(
        text("UPDATE dj_mix_specs SET sources_json = :sources_json, "
             "updated_at = CURRENT_TIMESTAMP WHERE id = :id"),
        {"sources_json": json.dumps(sources), "id": spec_id},
    )
    db.commit()

    resynced = False
    pool = get_pool()
    lanes = body.get("lanes")
    live = pool.is_active() and pool.state.get("spec_id") == spec_id
    turns_now = {source_label(s): clamp_turns(s.get("turns")) for s in sources}  # #6730
    if lanes is None and live and (removed_labels or any(  # #6730 a web edit: resolve buckets here
            s.get("kind") == "bucket" for s in body.get("add_sources") or [])):
        current = {n: l.get("track_ids", []) for n, l in pool.state.get("lanes", {}).items()
                   if n != PRIORITY_LANE and n not in removed_labels}
        for s in body.get("add_sources") or []:
            if s.get("kind") == "bucket":
                try:
                    current[source_label(s)] = _bucket_lane_ids(db, s.get("query", ""))
                except ValueError:
                    current[source_label(s)] = []
        lanes = current
    if lanes is not None and live:
        pool.resync_lanes({str(k): [int(t) for t in v] for k, v in lanes.items()}, turns=turns_now)
        resynced = True
        if removed_labels and body.get("replan", True):  # #7295 review: a removed lane's queued songs go now
            bus.replan_pool(f"{user.username}/spec_edit")
    elif lane_turns and live:
        pool.set_lane_turns(lane_turns)  # #6730 turns alone: no re-plan needed
        resynced = True
        if body.get("replan", True):  # #4054 a bucket joining the ride set only appends its lane
            bus.replan_pool(f"{user.username}/spec_edit")  # #3644: show the edit now

    return {"name": name, "id": spec_id, "sources": sources, "status": "updated",
            "pool_resynced": resynced}


@router.post("/mix-specs/{name}/notes", tags=["dj_specs"])
def add_spec_note(
    name: str,
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Add a cue/note to a mix spec.

    body: {after_track_id?, play_track_id?, say?, trigger_kind?, clip_id?}
    If the running pool is this spec's, the cue is armed on it as well.
    """
    from sqlalchemy import text
    import time
    from audiplex.dj_pool import get_pool

    row = _spec_row(db, name)
    if not row:
        raise HTTPException(status_code=404, detail=f"Spec '{name}' not found")
    notes = json.loads(row[7]) if row[7] else []

    note = {
        "id": int(time.time() * 1000) % 1000000,
        "trigger": {
            "kind": body.get("trigger_kind", "track_end"),
            "track_id": body.get("after_track_id"),
        },
        "play_track": body.get("play_track_id"),
        "say": body.get("say"),
        "clip_id": body.get("clip_id"),
        "status": "pending",
    }
    # A pre-rendered patter clip (#5480): the cue fires the clip, never live speech.
    for key in ("clip_title", "clip_duration", "rendered_at", "voice", "agent"):
        if body.get(key) is not None:
            note[key] = body[key]
    if note["clip_id"] is not None:
        try:
            note["clip_id"] = int(note["clip_id"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="clip_id must be an integer")
    notes.append(note)

    db.execute(
        text("UPDATE dj_mix_specs SET notes_json = :notes_json, "
             "updated_at = CURRENT_TIMESTAMP WHERE id = :id"),
        {"notes_json": json.dumps(notes), "id": row[0]},
    )
    db.commit()

    pool = get_pool()
    if pool.is_active() and pool.state.get("spec_id") == row[0]:
        pool.state.setdefault("pending_cues", []).append({**note, "done": False, "held_boundaries": 0})
        pool._persist()
    return note


@router.get("/mix-specs/{name}/notes", tags=["dj_specs"])
def get_spec_notes(
    name: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get all cues/notes for a mix spec."""
    row = _spec_row(db, name)
    if not row:
        raise HTTPException(status_code=404, detail=f"Spec '{name}' not found")
    return {"name": name, "notes": json.loads(row[7]) if row[7] else []}


# ----- #ride0928: content kinds, play history, DJ pair notes, owner playlists -----

CONTENT_KINDS = ("music", "podcast", "clip", "ambient")  # #ride0928


def non_music(db: Session, track_ids) -> set[int]:  # #ride0928
    """The ids whose content_kind is NOT music. DJ mixes and pools drop them, so
    a podcast or an ambient bed never lands in a ride. Unknown ids aren't here."""
    from audiplex.models import Track

    ids = {int(i) for i in track_ids if int(i) > 0}
    if not ids:
        return set()
    rows = db.query(Track.id).filter(Track.id.in_(ids), Track.content_kind != "music").all()
    return {r[0] for r in rows}


# #3249: 2026-09-28 21:49 a 62-minute soundtrack file ("Mr. Robot OST Vol 4")
# landed in the ride mix and Todd skipped it at 9 minutes. A MUSIC mix or pool
# drops anything longer than this. It never applies to what a mix doesn't touch
# (play_now of a named track, audiobooks), and a source that resolves to ONE
# track is kept, since that one was asked for by name.
MAX_MIX_TRACK_SECONDS = 20 * 60
_long_skip_logged: set[int] = set()


def too_long_for_mix(db: Session, track_ids) -> set[int]:  # #3249
    """Music ids in a multi-track source whose duration is over the cap.
    Each skipped id is logged once per process so a long track that someone
    really wanted is visible, not silently gone."""
    from audiplex.models import Track
    from audiplex.playback_bus import _append_diag

    ids = {int(i) for i in track_ids if int(i) > 0}
    if len(ids) <= 1:
        return set()
    rows = (
        db.query(Track.id, Track.title, Track.duration_seconds)
        .filter(
            Track.id.in_(ids),
            Track.content_kind == "music",
            Track.duration_seconds > MAX_MIX_TRACK_SECONDS,
        )
        .all()
    )
    for tid, title, secs in rows:
        if tid not in _long_skip_logged:
            _long_skip_logged.add(tid)
            print(f"[mix] #3249 skipped over-{MAX_MIX_TRACK_SECONDS // 60}-min track "
                  f"{tid} {title!r} ({secs / 60:.0f} min)", flush=True)
            _append_diag("mix_skip_long", {"track_id": tid, "title": title,
                                           "duration_seconds": secs})
    return {r[0] for r in rows}


@router.put("/content-kind", tags=["dj_library"])
def set_content_kind(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Set content_kind on track_ids and/or every track under folder (#ride0928).

    body: {kind, track_ids?: [int], folder?: path}. Returns {kind, updated}.
    """
    import os
    from audiplex.models import Track

    kind = str(body.get("kind") or "")
    if kind not in CONTENT_KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {', '.join(CONTENT_KINDS)}")
    ids = [int(i) for i in body.get("track_ids") or []]
    folder = body.get("folder")
    if not ids and not folder:
        raise HTTPException(status_code=400, detail="give track_ids or folder")
    matched = db.query(Track).filter(Track.id.in_(ids)).all() if ids else []
    if folder:
        prefix = os.path.normcase(os.path.normpath(str(folder))).rstrip("\\/") + os.sep
        matched += [t for t in db.query(Track).all()
                    if os.path.normcase(os.path.normpath(t.file_path)).startswith(prefix)]
    seen = set()
    for t in matched:
        if t.id not in seen:
            seen.add(t.id)
            t.content_kind = kind
    db.commit()
    return {"kind": kind, "updated": len(seen)}


@router.get("/history", tags=["dj_library"])
def owner_history(
    limit: int = Query(20, ge=1, le=500),
    since: float | None = Query(None, description="epoch seconds"),
    events: str = Query("start", description="'start' (one row per play) or 'all'"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """What the OWNER played, newest first (#ride0928). Built on PlayStat.

    Owner-scoped like /most-played: the DJ asks as dj-agent, who never plays.
    """
    from datetime import datetime, timezone
    from audiplex.models import PlayStat, Track

    owner = _resolve_owner(db)
    q = db.query(PlayStat, Track).join(Track, Track.id == PlayStat.track_id).filter(
        PlayStat.user_id == owner.id
    )
    if events != "all":
        q = q.filter(PlayStat.event == "start")
    if since is not None:
        q = q.filter(PlayStat.timestamp >= datetime.fromtimestamp(since, timezone.utc).replace(tzinfo=None))
    # #6837: collapse duplicate starts (extra phone listeners), so over-fetch then trim
    from audiplex.play_dedupe import collapse_dup_starts
    rows = q.order_by(PlayStat.timestamp.desc(), PlayStat.id.desc()).limit(limit * 4).all()
    rows = collapse_dup_starts(
        rows, lambda r: r[0].track_id, lambda r: r[0].event, lambda r: r[0].timestamp.timestamp()
    )[:limit]

    def epoch(ts):
        if ts is None:
            return None
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.timestamp()

    # #3255: pair each start with the first stop/complete/skip of the same
    # track after it (and before that track starts again), so a caller can
    # join on "what was playing between start and end".
    ends_by_track: dict[int, list] = {}
    starts_by_track: dict[int, list] = {}
    start_rows = [ps for ps, _ in rows if ps.event == "start"]
    if start_rows:
        track_ids = {ps.track_id for ps in start_rows}
        earliest = min(ps.timestamp for ps in start_rows)
        for ps in (
            db.query(PlayStat)
            .filter(
                PlayStat.user_id == owner.id,
                PlayStat.track_id.in_(track_ids),
                PlayStat.timestamp >= earliest,
            )
            .order_by(PlayStat.timestamp, PlayStat.id)
        ):
            bucket = starts_by_track if ps.event == "start" else ends_by_track
            bucket.setdefault(ps.track_id, []).append(ps)

    def end_of(start):
        if start.event != "start":
            return None
        next_start = next(
            (s for s in starts_by_track.get(start.track_id, [])
             if (s.timestamp, s.id) > (start.timestamp, start.id)),
            None,
        )
        for e in ends_by_track.get(start.track_id, []):
            if (e.timestamp, e.id) < (start.timestamp, start.id):
                continue
            if next_start is not None and (e.timestamp, e.id) > (next_start.timestamp, next_start.id):
                break
            return e
        return None

    out = []
    for ps, t in rows:
        at = epoch(ps.timestamp)
        end = end_of(ps)
        out.append({
            "track_id": t.id,
            "id": t.id,
            "title": t.title,
            "artist_name": t.artist.name if t.artist else None,
            "event": ps.event,
            "played_seconds": ps.played_seconds,
            "at": at,
            "start": at,
            "end": epoch(end.timestamp) if end is not None else None,
            "end_event": end.event if end is not None else None,
            "loudness_lufs": t.loudness_lufs,
        })
    return out


def _callout_tracks(db: Session, ids: list[int]) -> dict[int, dict]:  # #3912
    from audiplex.models import Artist, Track

    rows = (db.query(Track.id, Track.title, Track.file_path, Artist.name)
            .outerjoin(Artist, Artist.id == Track.artist_id).filter(Track.id.in_(ids)).all())
    return {r[0]: {"id": r[0], "title": r[1], "path": r[2], "artist": r[3]} for r in rows}


def _lane_of(track_id: int) -> str | None:  # #3912: the pool lane this track was picked from
    from audiplex.dj_pool import get_pool

    labels = get_pool().state.get("source_labels") or {}
    return labels.get(track_id) or labels.get(str(track_id))


def _fame_of(db: Session, ids: list[int]) -> dict[int, str]:  # #5694
    from audiplex.dj_callouts import FAME_PREFIX
    from audiplex.models import DjTrackTag

    rows = (db.query(DjTrackTag.track_id, DjTrackTag.tag)
            .filter(DjTrackTag.track_id.in_(ids), DjTrackTag.tag.like(FAME_PREFIX + "%")).all())
    out: dict[int, str] = {}
    for tid, tag in rows:  # two tags on one track (a re-tag): speaking wins over famous
        kind = tag[len(FAME_PREFIX):]
        if out.get(tid) in (None, "famous_original"):
            out[tid] = kind
    return out


@router.get("/callouts/fame-todo", tags=["dj_pool"])
def fame_todo(limit: int = Query(200, ge=1, le=5000), db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    """#5694: tracks with no fame tag yet, for the tagger (Pantheon, credit-lane Haiku).
    The live DJ pool's tracks come first, then the most-played. Never-played tracks
    outside the pool are left for on-demand tagging."""
    from sqlalchemy import func

    from audiplex.dj_callouts import FAME_PREFIX
    from audiplex.dj_pool import get_pool
    from audiplex.models import Album, Artist, DjTrackTag, PlayStat, Track

    tagged = db.query(DjTrackTag.track_id).filter(DjTrackTag.tag.like(FAME_PREFIX + "%"))
    labels = get_pool().state.get("source_labels") or {}
    pool_ids = [int(k) for k in labels if str(k).isdigit()]
    done = {r[0] for r in tagged.filter(DjTrackTag.track_id.in_(pool_ids)).all()} if pool_ids else set()
    plays = (db.query(PlayStat.track_id).filter(PlayStat.track_id.notin_(tagged.scalar_subquery()))
             .group_by(PlayStat.track_id).order_by(func.count().desc()).limit(limit).all())
    want = list(dict.fromkeys([t for t in pool_ids if t not in done] + [r[0] for r in plays]))[:limit]
    rows = (db.query(Track.id, Track.title, Artist.name, Album.title)
            .outerjoin(Artist, Artist.id == Track.artist_id).outerjoin(Album, Album.id == Track.album_id)
            .filter(Track.id.in_(want)).all()) if want else []
    by_id = {r[0]: {"id": r[0], "title": r[1], "artist": r[2], "album": r[3]} for r in rows}
    return {"tracks": [by_id[t] for t in want if t in by_id]}


@router.get("/callouts", tags=["dj_pool"])
def get_callouts(
    ids: str = Query(""),
    consume: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#3912: should the DJ NAME these songs? {tracks: {id: {callout, why, lane,
    title, artist}}, sources, exceptions}. consume=true counts one play off any
    "what was that?" exception that matched (the bridge watcher sets it)."""
    from audiplex import dj_callouts

    wanted = [int(x) for x in re.findall(r"\d+", ids)]
    state = dj_callouts.load_state()
    tracks = _callout_tracks(db, wanted) if wanted else {}
    fame = _fame_of(db, wanted) if wanted else {}  # #5694
    out, changed = {}, False
    for tid in wanted:
        t = tracks.get(tid) or {"id": tid, "path": None, "artist": None, "title": None}
        out[tid] = {**dj_callouts.decide(t, _lane_of(tid), state), "title": t["title"], "artist": t["artist"],
                    "fame": fame.get(tid)}  # #5694 None = not tagged yet (the public callout speaks)
        if consume and out[tid].get("exception"):
            changed |= dj_callouts.consume(state, t)
    if changed:
        dj_callouts.save_state(state)
    return {"tracks": out, "sources": state["sources"], "exceptions": state["exceptions"]}


@router.put("/callouts/source", tags=["dj_pool"])
def put_callout_source(body: dict, user: User = Depends(get_current_user)):
    """#3912: {source: <pool lane label>, mode: callout|silent|auto}."""
    from audiplex import dj_callouts

    source = str(body.get("source") or "").strip()
    if not source:
        raise HTTPException(status_code=400, detail="source is required")
    state = dj_callouts.load_state()
    try:
        mode = dj_callouts.set_source(state, source, str(body.get("mode") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    dj_callouts.save_state(state)
    return {"source": source, "mode": mode or "auto", "sources": state["sources"]}


@router.post("/callouts/exception", tags=["dj_pool"])
def post_callout_exception(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """#3912 "what was that?": {track_id, scope: track|artist} -> named the next few plays."""
    from audiplex import dj_callouts

    tid = int(body.get("track_id") or 0)
    t = _callout_tracks(db, [tid]).get(tid)
    if t is None:
        raise HTTPException(status_code=404, detail=f"no track {tid}")
    scope = str(body.get("scope") or "track")
    key = str(tid) if scope == "track" else (t["artist"] or "")
    label = f"{t['title']} - {t['artist']}" if scope == "track" else (t["artist"] or "")
    state = dj_callouts.load_state()
    try:
        entry = dj_callouts.add_exception(state, scope, key, label)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    dj_callouts.save_state(state)
    return {"exception": entry, "track": t}


@router.get("/pair-notes", tags=["dj_library"])
def get_pair_notes(
    track_a: int | None = Query(None),
    track_b: int | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """DJ notes, newest first (#ride0928). track_a + track_b = notes on that
    pair plus each track's own notes (track_b NULL); track_a alone = every
    note touching track_a; neither = the latest notes."""
    from sqlalchemy import and_, or_
    from audiplex.models import DjPairNote

    q = db.query(DjPairNote)
    if track_a is not None and track_b is not None:
        q = q.filter(or_(
            and_(DjPairNote.track_a == track_a, DjPairNote.track_b == track_b),
            and_(DjPairNote.track_a.in_([track_a, track_b]), DjPairNote.track_b.is_(None)),
        ))
    elif track_a is not None:
        q = q.filter(or_(DjPairNote.track_a == track_a, DjPairNote.track_b == track_a))
    rows = q.order_by(DjPairNote.id.desc()).limit(limit).all()
    return [
        {"id": r.id, "track_a": r.track_a, "track_b": r.track_b, "note": r.note,
         "persona": r.persona, "created_at": r.created_at.isoformat() if r.created_at else None}
        for r in rows
    ]


@router.post("/pair-notes", tags=["dj_library"])
def add_pair_note(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """body: {track_a, track_b?, note, persona?} (#ride0928)."""
    from audiplex.models import DjPairNote, Track

    try:
        a = int(body["track_a"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="track_a (int) is required")
    b = body.get("track_b")
    b = int(b) if b not in (None, "", 0) else None
    note = str(body.get("note") or "").strip()
    if not note:
        raise HTTPException(status_code=400, detail="note is required")
    for tid in [a] + ([b] if b is not None else []):
        if db.get(Track, tid) is None:
            raise HTTPException(status_code=404, detail=f"no track {tid}")
    row = DjPairNote(track_a=a, track_b=b, note=note[:2000], persona=(body.get("persona") or None))
    db.add(row)
    db.commit()
    return {"id": row.id, "track_a": a, "track_b": b, "note": row.note, "persona": row.persona}


@router.post("/playlists", response_model=PlaylistSummary, tags=["dj_library"])
def create_owner_playlist(body: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Create a playlist in the OWNER's library from track ids (#ride0928, dj_folder).

    /api/music/playlists writes to the caller, and dj-agent's playlists are
    invisible on Todd's phone. body: {name, track_ids}.
    """
    from audiplex.models import PlaylistTrack, Track

    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    owner = _resolve_owner(db)
    wanted = [int(i) for i in body.get("track_ids") or []]
    known = {r[0] for r in db.query(Track.id).filter(Track.id.in_(wanted)).all()} if wanted else set()
    pl = Playlist(name=name[:200], user_id=owner.id)
    db.add(pl)
    db.flush()
    pos = 0
    for tid in wanted:
        if tid in known:
            db.add(PlaylistTrack(playlist_id=pl.id, track_id=tid, position=pos))
            pos += 1
    db.commit()
    return PlaylistSummary(id=pl.id, name=pl.name, track_count=pos)


@router.post("/playlists/{playlist_id}/tracks", response_model=PlaylistSummary, tags=["dj_library"])
def append_owner_playlist(playlist_id: int, body: dict, db: Session = Depends(get_db),  # #7768
                          user: User = Depends(get_current_user)):
    """Append track ids to one of the OWNER's playlists (#7768, the passage deck).

    Unknown ids and ids already in the list are skipped, so a repeat adds nothing.
    body: {track_ids}.
    """
    from audiplex.models import PlaylistTrack, Track

    owner = _resolve_owner(db)
    pl = db.query(Playlist).filter(Playlist.id == playlist_id, Playlist.user_id == owner.id).first()
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist not found")
    wanted = [int(i) for i in body.get("track_ids") or []]
    known = {r[0] for r in db.query(Track.id).filter(Track.id.in_(wanted)).all()} if wanted else set()
    rows = db.query(PlaylistTrack).filter(PlaylistTrack.playlist_id == pl.id).all()
    have = {r.track_id for r in rows}
    pos = max((r.position for r in rows), default=-1) + 1
    for tid in wanted:
        if tid in known and tid not in have:
            db.add(PlaylistTrack(playlist_id=pl.id, track_id=tid, position=pos))
            have.add(tid)
            pos += 1
    db.commit()
    return PlaylistSummary(id=pl.id, name=pl.name, track_count=len(have))


@router.get("/diag-history")
def get_diag_history(
    limit: int = Query(200, ge=1, le=2000),
    kind: str | None = Query(None),
    user: User = Depends(get_current_user),
):
    """Client-log entries, command queued/delivered/ack, and now-playing
    changes, from disk (#3249). The live views are memory-only, and a restart
    on 2026-09-27 and 09-28 wiped the evidence for why two rides halted ~6 s
    before the last song ended. `kind` filters to one of client_log,
    cmd_queued, cmd_delivered, cmd_ack, state.
    """
    return read_diag_history(limit, kind)
