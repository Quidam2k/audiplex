"""Playback progress tracking — position sync between client and server."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex import dj_pool, playback_bus
from audiplex.models import Book, Favorite, PlaybackPosition, User
from audiplex.shelves import can_open  # #4047
from audiplex.schemas import ProgressSchema, ProgressUpdate

router = APIRouter(prefix="/api/progress", tags=["progress"])
logger = logging.getLogger(__name__)

# #8630: a saved place replaced by one further off than this is kept in the log.
MOVED_LOG_SECONDS = 60.0


def _naive_utc(ts: datetime | None) -> datetime | None:
    """SQLite hands back naive UTC; clients send aware times. Compare as naive UTC."""
    if ts is None or ts.tzinfo is None:
        return ts
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


def _far_from_end(book: Book, seconds: float) -> bool:
    """#8630: more than 10% of the book left (at least 45 s, at most 5 min). Unknown length: no."""
    duration = book.duration_seconds or 0
    return duration > 0 and seconds < duration - max(45.0, min(300.0, duration * 0.1))


def _conflict(reason: str, position: PlaybackPosition) -> HTTPException:
    """409 with the stored row, which every client takes over as its own place."""
    return HTTPException(
        status_code=409,
        detail={
            "reason": reason,
            "position_seconds": position.position_seconds,
            "chapter_index": position.chapter_index,  # #7052
            "is_finished": position.is_finished,  # #7052
            "updated_at": _naive_utc(position.updated_at).isoformat() + "Z",
        },
    )


def _log_place(db: Session, event: str, user: User, book_id: int, old: tuple, update: ProgressUpdate) -> None:
    """#8630: keep the place that was (or nearly was) overwritten, so it can be put back.

    The owner's only: our seats read these logs, and what other accounts listen to is theirs."""
    if dj_pool.owner_user_id(db) != user.id:
        return
    seconds, chapter, finished, at = old
    logger.warning(
        "%s book=%s stored=%.1f s (chapter %s, finished=%s, saved %s) sent=%.1f s finished=%s",
        event, book_id, seconds, chapter, finished, at, update.position_seconds, update.is_finished)
    playback_bus._append_diag(event, {
        "book_id": book_id,
        "stored_seconds": seconds, "stored_chapter": chapter, "stored_finished": finished,
        "stored_at": at.isoformat() + "Z" if at else None,
        "sent_seconds": update.position_seconds, "sent_finished": update.is_finished,
    })


def _log_if_moved(db: Session, user: User, book_id: int, old: tuple | None, update: ProgressUpdate) -> None:
    """#8630: ordinary listening moves the place by about 30 s a save; a jump is worth keeping."""
    if old and abs(old[0] - update.position_seconds) > MOVED_LOG_SECONDS:
        _log_place(db, "place_overwritten", user, book_id, old, update)


@router.get("", response_model=list[ProgressSchema])
def list_progress(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Get all in-progress books (for 'continue listening')."""
    positions = (
        db.query(PlaybackPosition)
        .filter(
            PlaybackPosition.user_id == user.id,
            PlaybackPosition.is_finished == False,  # noqa: E712
        )
        .order_by(PlaybackPosition.updated_at.desc())
        .all()
    )
    return positions


@router.get("/{book_id}", response_model=ProgressSchema)
def get_progress(book_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    position = db.query(PlaybackPosition).filter(
        PlaybackPosition.book_id == book_id,
        PlaybackPosition.user_id == user.id,
    ).first()
    if not position:
        raise HTTPException(status_code=404, detail="No progress found for this book")
    return position


@router.put("/{book_id}", response_model=ProgressSchema)
def update_progress(
    book_id: int,
    update: ProgressUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    book = db.query(Book).filter(Book.id == book_id).first()
    if not can_open(book, user):  # #4047 a Scrape list book is 404 to a shared user
        raise HTTPException(status_code=404, detail="Book not found")

    position = db.query(PlaybackPosition).filter(
        PlaybackPosition.book_id == book_id,
        PlaybackPosition.user_id == user.id,
    ).first()

    old = None
    if position:
        old = (position.position_seconds, position.chapter_index, position.is_finished,
               _naive_utc(position.updated_at))
        # #8630: the phone's player says "ended" before a book has loaded, and older apps
        # report that as finished. Believe it only near the end, or from an app that checked.
        if (update.is_finished and not update.finish_confirmed and not position.is_finished
                and _far_from_end(book, position.position_seconds)):
            _log_place(db, "finish_refused", user, book_id, old, update)
            raise _conflict("finish_far_from_end", position)

    # #8630: when the place was true. A fast clock is not the future.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    client_ts = min(_naive_utc(update.client_updated_at) or now, now)

    if position and update.client_updated_at is not None:
        # #2680: a position sampled before the stored one was written is stale
        # (e.g. the PC's last push arriving after the phone moved on). Keep the
        # newer one and tell the client which it is.
        # #7052: the check and the write are ONE conditional UPDATE, so a newer row
        # committed between a read and the write can never be overwritten.
        written = (
            db.query(PlaybackPosition)
            .filter(
                PlaybackPosition.id == position.id,
                PlaybackPosition.updated_at <= client_ts,
            )
            .update(
                {
                    PlaybackPosition.position_seconds: update.position_seconds,
                    PlaybackPosition.chapter_index: update.chapter_index,
                    PlaybackPosition.is_finished: update.is_finished,
                    # #8630: a late save stamped "now" would beat a newer one still waiting on
                    # another device.
                    PlaybackPosition.updated_at: client_ts,
                },
                synchronize_session=False,
            )
        )
        if not written:
            db.rollback()
            db.refresh(position)
            raise _conflict("stale", position)
        if update.is_finished:
            _drop_to_read(db, user, book_id)  # #7052
        db.commit()
        db.refresh(position)
        _log_if_moved(db, user, book_id, old, update)
        return position

    if position:
        position.position_seconds = update.position_seconds
        position.chapter_index = update.chapter_index
        position.is_finished = update.is_finished
        position.updated_at = datetime.now(timezone.utc)
    else:
        position = PlaybackPosition(
            book_id=book_id,
            user_id=user.id,
            position_seconds=update.position_seconds,
            chapter_index=update.chapter_index,
            is_finished=update.is_finished,
            updated_at=client_ts,  # #8630
        )
        db.add(position)

    if update.is_finished:
        _drop_to_read(db, user, book_id)  # #7052

    db.commit()
    db.refresh(position)
    _log_if_moved(db, user, book_id, old, update)
    return position


def _drop_to_read(db: Session, user: User, book_id: int) -> None:  # #7052 shared by both write paths
    db.query(Favorite).filter(
        Favorite.entity_type == "to_read",
        Favorite.entity_key == str(book_id),
        Favorite.user_id == user.id,
    ).delete()
