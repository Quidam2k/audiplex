"""Timecoded voice notes left while reviewing a long music mix (#7167).

Privacy: a note is the owner's own voice. The audio is written to
settings.mix_notes_dir on this machine and never leaves the box. Pantheon's
service account (dj-agent) fetches pending notes over the LAN with its own
token, transcribes them locally, and PUTs the text back.

Endpoints:
  POST   /api/mix-notes                    - upload a note (multipart)
  GET    /api/mix-notes?track_id=N         - my notes for a track
  GET    /api/mix-notes/pending            - service/admin: notes awaiting a transcript
  GET    /api/mix-notes/{id}/audio         - the recording
  PUT    /api/mix-notes/{id}/transcript    - service/admin: store the transcript
  DELETE /api/mix-notes/{id}               - owner or admin only
"""

from datetime import timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.models import MixNote, Track

router = APIRouter(prefix="/api/mix-notes", tags=["mix-notes"])

SERVICE_USERNAME = "dj-agent"  # Pantheon's service account
MAX_BYTES = 25 * 1024 * 1024
MIME_EXT = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/wav": "wav",
}


class TranscriptBody(BaseModel):
    transcript: str = Field(max_length=20000)
    status: Literal["done", "failed"] = "done"


def _is_service_or_admin(user) -> bool:
    return bool(user.is_admin or user.username == SERVICE_USERNAME)


def _dir() -> Path:
    d = Path(get_settings().mix_notes_dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _timecode(position_ms: int) -> str:
    total = max(position_ms, 0) // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _iso(dt) -> str | None:
    """SQLite hands back naive datetimes; they were written as UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _out(note: MixNote, track_title: str | None = None) -> dict:
    return {
        "id": note.id,
        "track_id": note.track_id,
        "track_title": track_title,
        "position_ms": note.position_ms,
        "timecode": _timecode(note.position_ms),
        "duration_ms": note.duration_ms,
        "created_at": _iso(note.created_at),
        "transcript": note.transcript,
        "transcript_status": note.transcript_status,
    }


def _note_for(db: Session, note_id: int, user) -> MixNote:
    note = db.get(MixNote, note_id)
    if note is None or (note.user_id != user.id and not _is_service_or_admin(user)):
        raise HTTPException(status_code=404, detail="Note not found")
    return note


def _track_title(db: Session, track_id: int) -> str | None:
    track = db.get(Track, track_id)
    return track.title if track else None


def _note_path(note: MixNote) -> Path:
    return _dir() / Path(note.audio_file).name  # bare filename only


@router.post("", status_code=201)
def create_note(  # sync: FastAPI runs it in the threadpool, off the event loop
    track_id: int = Form(...),
    position_ms: int = Form(...),
    duration_ms: int = Form(0),
    audio: UploadFile = File(...),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    track = db.get(Track, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    if position_ms < 0:
        raise HTTPException(status_code=422, detail="position_ms must be >= 0")

    mime = (audio.content_type or "").split(";", 1)[0].strip().lower()
    ext = MIME_EXT.get(mime)
    if ext is None:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported audio type '{mime}'. Allowed: {sorted(MIME_EXT)}",
        )

    data = audio.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"Note too large (max {MAX_BYTES} bytes)")
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio upload")

    filename = f"{uuid4().hex}.{ext}"
    (_dir() / filename).write_bytes(data)

    note = MixNote(
        user_id=user.id,
        track_id=track_id,
        position_ms=position_ms,
        duration_ms=duration_ms,
        audio_file=filename,
        mime=mime,
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return _out(note, track.title)


@router.get("")
def list_notes(
    track_id: int = Query(...),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    notes = (
        db.query(MixNote)
        .filter(MixNote.user_id == user.id, MixNote.track_id == track_id)
        .order_by(MixNote.position_ms, MixNote.id)
        .all()
    )
    title = _track_title(db, track_id)
    return {"notes": [_out(n, title) for n in notes]}


@router.get("/pending")
def pending_notes(
    limit: int = Query(50, ge=1, le=200),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_service_or_admin(user):
        raise HTTPException(status_code=403, detail="Service or admin account required")
    notes = (
        db.query(MixNote)
        .filter(MixNote.transcript_status == "pending")
        .order_by(MixNote.created_at, MixNote.id)
        .limit(limit)
        .all()
    )
    tracks = {}
    ids = {n.track_id for n in notes}
    if ids:
        tracks = {t.id: t for t in db.query(Track).filter(Track.id.in_(ids)).all()}
    items = []
    for n in notes:
        track = tracks.get(n.track_id)
        item = _out(n, track.title if track else None)
        item["track_folder"] = Path(track.file_path).parent.name if track and track.file_path else None
        item["user_id"] = n.user_id  # #7630 who left it: Pantheon counts only Todd's notes as feedback
        items.append(item)
    return {"notes": items}


@router.get("/{note_id}/audio")
def note_audio(
    note_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    note = _note_for(db, note_id, user)
    path = _note_path(note)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audio file missing")
    return FileResponse(path, media_type=note.mime)


@router.put("/{note_id}/transcript")
def set_transcript(
    note_id: int,
    body: TranscriptBody,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_service_or_admin(user):
        raise HTTPException(status_code=403, detail="Service or admin account required")
    note = db.get(MixNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found")
    note.transcript = body.transcript
    note.transcript_status = body.status
    db.commit()
    db.refresh(note)
    return _out(note, _track_title(db, note.track_id))


@router.delete("/{note_id}", status_code=204)
def delete_note(
    note_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    note = _note_for(db, note_id, user)
    if note.user_id != user.id and not user.is_admin:
        raise HTTPException(status_code=403, detail="Only the note's owner or an admin can delete it")
    _note_path(note).unlink(missing_ok=True)
    db.delete(note)
    db.commit()
    return Response(status_code=204)
