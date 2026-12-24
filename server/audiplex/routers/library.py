"""Library API — browse books, authors, series, covers, trigger scans."""

import os  # #8338
import unicodedata  # #8514

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, or_  # #8345
from sqlalchemy.orm import Session

from audiplex.auth import get_admin_user, get_current_user
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.models import Book, User
from audiplex.mp4_index import MP4_SUFFIXES, find_moov
from audiplex.scanner import scan_library
from audiplex.shelves import SCRAPE, SPOKEN, can_open, hide_scrape, sees_scrape  # #4047 #8026 #8345
from audiplex.sleep_beds import find_beds
from audiplex.schemas import (
    AuthorSchema,
    BookDetail,
    BookSummary,
    ScanResultSchema,
    SeriesSchema,
)
from audiplex.utils.cover_art import get_cover_path
from audiplex.utils.openlibrary import enrich_books

router = APIRouter(prefix="/api/library", tags=["library"])


@router.get("/books", response_model=list[BookSummary])
def list_books(
    author: str | None = Query(None),
    series: str | None = Query(None),
    category: str | None = Query(None),
    shelf: str | None = Query(None),  # #7333 'pantheon' | 'books' | 'scrape' (#4047) | 'spoken_word' (#8345)
    collection: str | None = Query(None),  # #7333
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = hide_scrape(_on_shelf(db.query(Book), shelf), user)  # #7333 #4047
    if collection:  # #7333
        query = query.filter(Book.collection == collection)  # #7333
    if author:
        query = query.filter(Book.author == author)
    if series:
        query = query.filter(Book.series == series)
    if category:
        query = query.filter(Book.category == category)
    books = query.order_by(Book.title).all()
    if series:  # #10071: a series reads in sequence order, not title order
        books.sort(key=lambda b: series_seq_key(b.series_sequence))
    if shelf is None:  # #8513 a phone app without a YouTube tab builds its Authors list from this: one name, not 52
        from audiplex.scanners.scrape import CHANNELS
        return [BookSummary.model_validate(b).model_copy(update={"author": CHANNELS}) if b.shelf == SCRAPE else b
                for b in books]
    return books


def _on_shelf(query, shelf: str | None):  # #7333
    """'pantheon' = the Pantheon shelf; 'scrape' = the Scrape list (#4047); 'books' = everything
    else (NULL or 'books'). 'spoken_word' (#8345) = his imported recordings plus the lecture roots
    (#8338); #8514 the two never overlap, so a client that asks for 'books' keeps spoken word apart
    from Audible. None = everything EXCEPT the imported recordings: a phone app without a Spoken Word
    tab sends no shelf, so it must never get two thousand extra titles, nor lose the lectures."""
    if shelf in ("books", SPOKEN):  # #8514
        lectures = [Book.file_path.startswith(os.path.join(str(r.path), ""), autoescape=True)  # #8345
                    for r in get_settings().library_roots if getattr(r, "category", None) == SPOKEN]
    if shelf == "pantheon":  # #7333
        return query.filter(Book.shelf == "pantheon")  # #7333
    if shelf == SCRAPE:  # #4047
        return query.filter(Book.shelf == SCRAPE)  # #4047
    if shelf == SPOKEN:  # #8345
        return query.filter(or_(Book.shelf == SPOKEN, *lectures))  # #8345
    if shelf == "books":  # #7333
        return query.filter((Book.shelf.is_(None)) | (~Book.shelf.in_(("pantheon", SCRAPE, SPOKEN))),  # #7333 #4047 #8345
                            *(~under for under in lectures))  # #8514
    return query.filter((Book.shelf.is_(None)) | (Book.shelf != SPOKEN))  # #8345


def _fold(text: str) -> str:  # #8514
    """Lower case, no accents or apostrophes: "galapagos" and "cats cradle" find the real titles."""
    text = unicodedata.normalize("NFKD", text).lower()
    return "".join(c for c in text if not unicodedata.combining(c) and c not in "'\u2019\u2018`")


SEARCH_SHELVES = (("books", "Books"), (SPOKEN, "Spoken Word"), ("pantheon", "Pantheon"), (SCRAPE, "Podcasts"))  # #8514; #8513 Todd's word, msg 82317


@router.get("/search")  # #8514
def search_library(
    q: str = Query(""),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#8514 every book whose title, author, reader, series or collection holds every word of q, on
    EVERY shelf this user may see, grouped by shelf: `total` matches, the first `limit` of them in
    `books`. Podcasts go by the show's name alone. Meditations are left out. The app offers the
    other tabs by name from this."""
    from audiplex.scanners.scrape import MIX_NAME

    words = _fold(q).split()
    if not words:
        return []
    found = []
    for shelf, label in SEARCH_SHELVES:
        rows = hide_scrape(_on_shelf(db.query(Book), shelf), user).filter(Book.category != "meditation")
        names = rows.order_by(Book.author, Book.title).with_entities(
            Book.id, Book.title, Book.author, Book.narrator, Book.series, Book.collection)
        if shelf == SCRAPE:
            # the author is only the channel's name again, and the mix holds the same episodes again
            names = names.filter(~Book.file_path.like("%" + MIX_NAME)).with_entities(Book.id, Book.title)
        ids = []
        for book_id, *texts in names:
            text = _fold(" ".join(filter(None, texts)))
            if all(w in text for w in words):
                ids.append(book_id)
        if ids:
            books = {b.id: b for b in db.query(Book).filter(Book.id.in_(ids[:limit]))}
            found.append({"shelf": shelf, "label": label, "total": len(ids),
                          "books": [BookSummary.model_validate(books[i]) for i in ids[:limit]]})
    return found


@router.get("/collections")  # #7333
def list_collections(
    shelf: str = Query("pantheon"),  # #7333
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#7333 the groups on a shelf (D&D, Monthly Essays, ...) with book counts, by name."""
    query = hide_scrape(_on_shelf(db.query(Book.collection, func.count(Book.id)), shelf), user)  # #7333 #4047
    rows = query.filter(Book.collection.is_not(None)).group_by(Book.collection).order_by(Book.collection).all()  # #7333
    return [{"name": name, "book_count": count} for name, count in rows]  # #7333


@router.get("/scrape/search")  # #4047
def search_scrape(
    q: str = Query(""),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#4047 episodes on the Scrape list whose title has every word of q, newest first.
    Each hit names its channel book and track, so the app can open the book at that track.
    The mix is left out (it holds the same episodes again)."""
    from audiplex.models import Chapter
    from audiplex.scanners.scrape import MIX_NAME

    words = [w for w in q.lower().split() if w]
    if not words or not hide_scrape(db.query(Book), user).filter(Book.shelf == SCRAPE).first():
        return []
    query = (db.query(Chapter, Book).join(Book, Chapter.book_id == Book.id)
             .filter(Book.shelf == SCRAPE, ~Book.file_path.like("%" + MIX_NAME)))
    for w in words:
        query = query.filter(func.lower(Chapter.title).contains(w, autoescape=True))
    hits = query.order_by(Chapter.title.desc()).limit(limit).all()
    return [{"book_id": b.id, "channel": b.title, "track_index": c.index, "title": c.title,
             "start_seconds": c.start_seconds, "duration_seconds": (c.end_seconds or c.start_seconds) - c.start_seconds}
            for c, b in hits]


@router.get("/scrape/new")  # #8026
def new_scrape(
    max_minutes: float = Query(0, ge=0),
    channel: str = Query(""),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """#8026 Scrape-list episodes the OWNER has probably not heard, newest first.

    'Unheard' = the episode starts at or after the channel book's saved position (the owner's
    row; the first admin's when the configured owner has no account). Audiplex keeps ONE
    position per book, not one per episode, so this is approximate: skipping around a channel
    can call a heard episode unheard or the reverse; episodes heard through the mix book never move a
    channel's spot, so they stay 'unheard'. Good for an offer, never for a played-log.
    max_minutes > 0 keeps only episodes of known length <= that; channel is a title substring.
    The mix book is left out (it holds the same episodes again). Owner-only like the shelf."""
    from sqlalchemy import and_
    from audiplex.models import Chapter, PlaybackPosition
    from audiplex.scanners.scrape import MIX_NAME

    if not sees_scrape(user):  # #8026 her-pantheon / any shared user never sees the shelf
        return []
    owner = (db.query(User).filter(User.username == get_settings().dj_owner_username).first()  # #8026
             or db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).first())  # #8026 as device_auth._owner
    if owner is None:  # #8026 nobody's positions to read: say nothing rather than offer everything
        return []
    query = (db.query(Chapter, Book).join(Book, Chapter.book_id == Book.id)  # #8026
             .outerjoin(PlaybackPosition, and_(PlaybackPosition.book_id == Book.id,  # #8026
                                               PlaybackPosition.user_id == owner.id))
             .filter(Book.shelf == SCRAPE, ~Book.file_path.like("%" + MIX_NAME),  # #8026
                     Chapter.start_seconds >= func.coalesce(PlaybackPosition.position_seconds, 0.0)))
    for w in channel.lower().split():  # #8026
        query = query.filter(func.lower(Book.title).contains(w, autoescape=True))
    if max_minutes > 0:  # #8026 an unknown length (no end) can't be shown to fit
        query = query.filter(Chapter.end_seconds.is_not(None),
                             Chapter.end_seconds - Chapter.start_seconds <= max_minutes * 60)
    hits = query.order_by(Chapter.title.desc()).limit(limit).all()  # #8026
    return [{"book_id": b.id, "channel": b.title, "track_index": c.index, "title": c.title,  # #8026
             "start_seconds": c.start_seconds, "duration_seconds": (c.end_seconds or c.start_seconds) - c.start_seconds}
            for c, b in hits]


def series_seq_key(seq: str | None) -> float:
    """'2' < '2.5' < '10'; a missing or unparseable sequence sorts last."""
    try:
        return float(seq)
    except (TypeError, ValueError):
        return float("inf")


@router.get("/sleep-beds")
def list_sleep_beds(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Beds the app's sleep button can fade into (#3714), default first."""
    return [{"id": b.id, "title": b.title, "stream_url": f"/api/stream/{b.id}"}
            for b in find_beds(db)]


def _fill_moov(book: Book, db: Session) -> None:
    """#4217: find a single-file book's moov range once and keep it. A failed walk
    leaves it null, which the phone treats as unknown (no prefetch)."""
    if book.moov_offset is not None or book.category == "audiobook_misc":
        return
    if not (book.file_path or "").lower().endswith(MP4_SUFFIXES):
        return
    found = find_moov(book.file_path)
    if found:
        book.moov_offset, book.moov_size = found
        db.commit()


@router.get("/books/{book_id}", response_model=BookDetail)
def get_book(book_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    book = db.query(Book).filter(Book.id == book_id).first()
    if not can_open(book, user):  # #4047 a Scrape list book is 404 to a shared user
        raise HTTPException(status_code=404, detail="Book not found")
    _fill_moov(book, db)  # #4217
    detail = BookDetail.model_validate(book)
    if book.category == "audiobook_misc":
        detail.track_urls = [
            f"/api/stream/{book.id}/track/{ch.index}"
            for ch in book.chapters
            if ch.file_path
        ]
    return detail


@router.get("/books/{book_id}/cover")
def get_cover(book_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    book = db.query(Book).filter(Book.id == book_id).first()
    if not can_open(book, user):  # #4047
        raise HTTPException(status_code=404, detail="Book not found")

    settings = get_settings()
    cover_path = get_cover_path(book_id, settings.cover_cache_dir)
    if not cover_path:
        raise HTTPException(status_code=404, detail="No cover art available")

    media_type = "image/jpeg" if cover_path.endswith(".jpg") else "image/png"
    return FileResponse(cover_path, media_type=media_type)


@router.get("/authors", response_model=list[AuthorSchema])
def list_authors(
    category: str | None = Query(None),
    shelf: str | None = Query(None),  # #7333
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(Book.author, func.count(Book.id)).filter(Book.author.is_not(None))
    query = hide_scrape(_on_shelf(query, shelf), user)  # #7333 #4047
    if shelf != SCRAPE:  # #8513 channels are not authors anywhere but on their own shelf
        query = query.filter(Book.shelf.is_distinct_from(SCRAPE))
    if category:
        query = query.filter(Book.category == category)
    results = query.group_by(Book.author).order_by(Book.author).all()
    return [AuthorSchema(name=name, book_count=count) for name, count in results]


@router.get("/series", response_model=list[SeriesSchema])
def list_series(
    category: str | None = Query(None),
    shelf: str | None = Query(None),  # #7333
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(Book.series, func.count(Book.id)).filter(Book.series.is_not(None))
    query = hide_scrape(_on_shelf(query, shelf), user)  # #7333 #4047
    if category:
        query = query.filter(Book.category == category)
    results = query.group_by(Book.series).order_by(Book.series).all()
    return [SeriesSchema(name=name, book_count=count) for name, count in results]


@router.post("/scan", response_model=ScanResultSchema)
def trigger_scan(db: Session = Depends(get_db), user: User = Depends(get_admin_user)):
    settings = get_settings()
    return scan_library(db, settings.library_roots, settings.cover_cache_dir)


@router.post("/scan/music", response_model=ScanResultSchema)
def trigger_music_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Rescan ONLY the music roots. Any authenticated caller, not just admins.

    Exists so the DJ service account can pick up newly-added music without
    being handed admin over the whole library (#2947, and the ingest loop in
    #2945 needs it after every approved download). The narrowing is what makes
    that safe: audiobook and meditation roots are never passed in, so no Book
    row is even considered — and since the #842 sweep only touches families
    whose roots were read this pass, an empty audiobook root list means the
    book sweep is skipped outright rather than seeing an empty found-set and
    deleting everything.
    """
    settings = get_settings()
    music_roots = [
        r for r in settings.library_roots
        if getattr(r, "category", None) == "music"
    ]
    if not music_roots:
        return ScanResultSchema(
            added=0, updated=0, removed=0,
            errors=["No music roots are configured."],
        )
    return scan_library(db, music_roots, settings.cover_cache_dir)


@router.post("/scan/audiobooks", response_model=ScanResultSchema)
def trigger_audiobook_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Rescan ONLY the audiobook_clean roots. Any authenticated caller.

    #4464: "sync my Audible" downloads new books into the audiobook folder and
    must get them into the books table (which feeds the Whisper queue) without
    admin and without walking every music root. Same #842 scoping as
    /scan/music: only the audiobook family is read, so only it can be swept.
    """
    settings = get_settings()
    book_roots = [
        r for r in settings.library_roots
        if getattr(r, "category", None) == "audiobook_clean"
    ]
    if not book_roots:
        return ScanResultSchema(
            added=0, updated=0, removed=0,
            errors=["No audiobook_clean roots are configured."],
        )
    return scan_library(db, book_roots, settings.cover_cache_dir)


@router.post("/scan/scrape", response_model=ScanResultSchema)  # #4047
def trigger_scrape_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """#4047 Rescan ONLY the Scrape list root(s). Any authenticated caller: Pantheon's nightly
    scrape_audio.py calls it after a run that fetched something. Same #842 scoping as
    /scan/audiobooks; an unchanged channel folder costs one directory listing."""
    settings = get_settings()
    roots = [r for r in settings.library_roots if getattr(r, "category", None) == SCRAPE]
    if not roots:
        return ScanResultSchema(added=0, updated=0, removed=0,
                                errors=["No scrape roots are configured."])
    return scan_library(db, roots, settings.cover_cache_dir)


@router.post("/scan/meditations", response_model=ScanResultSchema)
def trigger_meditation_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Rescan ONLY the meditation roots, sweep included (#9295). Any authenticated caller.

    Same #842 scoping as /scan/audiobooks. One extra guard: an empty or
    unreadable meditation folder (a drive hiccup) scans and sweeps nothing,
    so "zero files" is never read as "every meditation was deleted".
    """
    from audiplex.meditation_watch import snapshot

    settings = get_settings()
    roots = [r for r in settings.library_roots if getattr(r, "category", None) == "meditation"]
    if not roots:
        return ScanResultSchema(added=0, updated=0, removed=0,
                                errors=["No meditation roots are configured."])
    if snapshot([r.path for r in roots]) is None:
        return ScanResultSchema(added=0, updated=0, removed=0, errors=[
            "Meditation folder is empty or unreadable; nothing scanned or removed."])
    return scan_library(db, roots, settings.cover_cache_dir)


@router.post("/scan/spoken_word", response_model=ScanResultSchema)  # #8338
def trigger_spoken_word_scan(db: Session = Depends(get_db), user: User = Depends(get_current_user)):  # #8338
    """Rescan ONLY the spoken_word roots (lectures, one Book each), sweep included. Any authenticated
    caller (#8338, shaped like /scan/meditations #9295). Same #842 scoping: no other root is passed
    in, so no other Book can be swept. An empty or unreadable lecture folder (a drive hiccup)
    scans and sweeps nothing, so "zero files" is never read as "every lecture was deleted".
    """  # #8338
    from audiplex.scanners.audiobook_misc import AUDIO_EXTENSIONS  # #8338

    settings = get_settings()  # #8338
    roots = [r for r in settings.library_roots if getattr(r, "category", None) == "spoken_word"]  # #8338
    if not roots:  # #8338
        return ScanResultSchema(added=0, updated=0, removed=0,  # #8338
                                errors=["No spoken_word roots are configured."])  # #8338
    if not any(f.lower().endswith(tuple(AUDIO_EXTENSIONS))  # #8338
               for r in roots for _d, _n, files in os.walk(r.path) for f in files):  # #8338
        return ScanResultSchema(added=0, updated=0, removed=0, errors=[  # #8338
            "Spoken-word folder is empty or unreadable; nothing scanned or removed."])  # #8338
    return scan_library(db, roots, settings.cover_cache_dir)  # #8338


class EnrichResultSchema(BaseModel):
    checked: int
    enriched: int


@router.post("/enrich-series", response_model=EnrichResultSchema)
async def enrich_series(db: Session = Depends(get_db), user: User = Depends(get_admin_user)):
    """One-time bulk OpenLibrary lookup for books missing series info."""
    candidates = (
        db.query(Book)
        .filter(Book.series.is_(None), Book.series_raw.is_not(None))
        .filter(Book.category == "audiobook_clean")
        .all()
    )
    if not candidates:
        return EnrichResultSchema(checked=0, enriched=0)

    book_list = [
        {"id": b.id, "title": b.title, "author": b.author}
        for b in candidates
    ]
    results = await enrich_books(book_list)

    for r in results:
        book = db.query(Book).filter(Book.id == r["id"]).first()
        if book:
            book.series = r["series"]
            if r.get("sequence"):
                book.series_sequence = r["sequence"]
            book.series_source = "openlibrary"

    db.commit()
    return EnrichResultSchema(checked=len(candidates), enriched=len(results))
