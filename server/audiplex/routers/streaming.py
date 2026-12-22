"""Audio streaming with HTTP range request support.

#8154: an <audio> tag can't send the Bearer header, and a 20-hour book is far too big to fetch
as a blob, so /web asks POST /api/stream/{book_id}/url for a short-lived signed URL instead
(the music_video video-url pattern), played from the /signed twin of each stream route.
The signature names the user, the book, the user's token
epoch and an expiry, so it opens that one book only, and revoking the user's tokens kills it.
The Bearer routes are unchanged. main.py redacts sig= from the access log.
"""

import hashlib  # #8154
import hmac  # #8154
import os
import time  # #8154
import re  # #8291
from urllib.parse import quote  # #8291

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from audiplex.auth import _reject, get_current_user  # #8154 _reject
from audiplex.config import get_settings  # #1001
from audiplex.database import get_db
from audiplex.models import Book, Chapter, User
from audiplex.shelves import can_open  # #4047
from audiplex.utils.streaming import EXT_MIME, serve_file, storage_root_offline  # #1001

router = APIRouter(prefix="/api/stream", tags=["streaming"])

STREAM_URL_TTL = 6 * 3600  # #8154 longer than a listening session; a reload mints a fresh one


def _stream_sig(user_id: int, book_id: int, epoch: int, exp: int) -> str:  # #8154
    key = get_settings().jwt_secret.encode()  # #8154
    msg = f"book-stream:{user_id}:{book_id}:{epoch}:{exp}".encode()  # #8154
    return hmac.new(key, msg, hashlib.sha256).hexdigest()  # #8154


def signed_user(book_id: int, request: Request, u: int, exp: int, sig: str,
                db: Session = Depends(get_db)) -> User:  # #8154
    """The user a signed /signed URL was minted for, if it is for THIS book and still good."""
    if exp < time.time():  # #8154
        raise _reject(request, "signed stream URL expired", "Stream link expired")  # #8154
    user = db.query(User).filter(User.id == u).first()  # #8154
    epoch = int(getattr(user, "token_epoch", 0) or 0) if user else 0  # #8154 revoking his tokens kills the link
    if not user or not hmac.compare_digest(sig, _stream_sig(u, book_id, epoch, exp)):  # #8154
        raise _reject(request, "bad signed stream URL", "Invalid stream link")  # #8154
    return user  # #8154


@router.post("/{book_id}/url")  # #8154
def stream_url(book_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """#8154 a signed URL /web's <audio> can play, for a book this user may open (Scrape stays owner-only)."""
    book = db.query(Book).filter(Book.id == book_id).first()  # #8154
    if not can_open(book, user):  # #8154 #4047 no link for a book he can't see
        raise HTTPException(status_code=404, detail="Book not found")  # #8154
    exp = int(time.time()) + STREAM_URL_TTL  # #8154
    sig = _stream_sig(user.id, book_id, int(getattr(user, "token_epoch", 0) or 0), exp)  # #8154
    query = f"u={user.id}&exp={exp}&sig={sig}"  # #8154
    tracks = []  # #8154 a misc book plays track by track
    if book.category == "audiobook_misc":  # #8154
        rows = db.query(Chapter.index).filter(Chapter.book_id == book_id).order_by(Chapter.index).all()  # #8154
        tracks = [f"/api/stream/{book_id}/track/{i}/signed?{query}" for (i,) in rows]  # #8154
    return {"url": None if tracks else f"/api/stream/{book_id}/signed?{query}", "track_urls": tracks,  # #8154
            "expires_at": exp}  # #8154


def _as_download(response, file_path: str, download: bool):  # #8291
    """#8291 /web's Download link: the same signed stream, saved as a file instead of played."""
    if download:  # #8291
        name = os.path.basename(file_path)  # #8291
        ascii_name = re.sub(r'[\x00-\x1f\x7f"\\]', "_", name.encode("ascii", "replace").decode())  # #8291 no CR/LF, quote or backslash
        response.headers["Content-Disposition"] = (  # #8291
            f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}')  # #8291
    return response  # #8291


def _missing_file_error(file_path: str) -> HTTPException:
    """404 for a genuinely-deleted file, but 503 when the file's whole library
    root is unreachable (SMB/USB offline) — retryable vs permanent, so Media3
    retries and the app can say "storage offline" instead of failing hard. #1001
    """
    roots = [r.path for r in get_settings().library_roots]
    roots.append(os.path.splitdrive(file_path)[0] + os.sep)  # #8345 imported books sit under no root: the drive itself
    if storage_root_offline(file_path, roots):
        return HTTPException(
            status_code=503,
            detail="Library storage offline; the file's drive is unreachable. Retry shortly.",
        )
    return HTTPException(status_code=404, detail="Audio file not found on disk")


@router.get("/{book_id}")
def stream_audio(book_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _serve_book(book_id, request, db, user)  # #8154


@router.get("/{book_id}/signed")  # #8154 /web's <audio> (no Bearer header)
def stream_audio_signed(book_id: int, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(signed_user), dl: int = 0):  # #8154 #8291 dl=1 saves it
    return _serve_book(book_id, request, db, user, download=bool(dl))  # #8154 #8291


def _serve_book(book_id: int, request: Request, db: Session, user: User, download: bool = False):  # #8154 #8291
    book = db.query(Book).filter(Book.id == book_id).first()
    if not can_open(book, user):  # #4047
        raise HTTPException(status_code=404, detail="Book not found")

    if book.category == "audiobook_misc":
        raise HTTPException(
            status_code=404,
            detail="Misc books stream per-track; use /api/stream/{book_id}/track/{track_index}",
        )

    file_path = book.file_path
    if not os.path.exists(file_path):
        raise _missing_file_error(file_path)  # #1001

    ext = os.path.splitext(file_path)[1].lower()
    return _as_download(serve_file(file_path, EXT_MIME.get(ext, "audio/mp4"), request), file_path, download)  # #8291


@router.get("/{book_id}/track/{track_index}")
def stream_track(
    book_id: int,
    track_index: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return _serve_track(book_id, track_index, request, db, user)  # #8154


@router.get("/{book_id}/track/{track_index}/signed")  # #8154
def stream_track_signed(book_id: int, track_index: int, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(signed_user), dl: int = 0):  # #8154 #8291 dl=1 saves it
    return _serve_track(book_id, track_index, request, db, user, download=bool(dl))  # #8154 #8291


def _serve_track(book_id: int, track_index: int, request: Request, db: Session, user: User,
                 download: bool = False):  # #8154 #8291
    book = db.query(Book).filter(Book.id == book_id).first()
    if not can_open(book, user) or book.category != "audiobook_misc":  # #4047
        raise HTTPException(status_code=404, detail="Track stream not available")

    chapter = (
        db.query(Chapter)
        .filter(Chapter.book_id == book_id, Chapter.index == track_index)
        .first()
    )
    if not chapter or not chapter.file_path:  # #1001
        raise HTTPException(status_code=404, detail="Track file not found")
    if not os.path.exists(chapter.file_path):  # #1001
        raise _missing_file_error(chapter.file_path)  # #1001

    ext = os.path.splitext(chapter.file_path)[1].lower()
    content_type = EXT_MIME.get(ext, "application/octet-stream")
    return _as_download(serve_file(chapter.file_path, content_type, request), chapter.file_path, download)  # #8291
