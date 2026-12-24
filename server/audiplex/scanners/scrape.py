"""#4047 the Scrape list shelf: Todd's watched YouTube channels as audio (Todd msgs 74272/74277).

Pantheon's scripts/scrape_audio.py writes <root>/<Channel>/<date> - <title> [<id>].m4a. Each
channel folder here is one multi-file book (category audiobook_misc, so per-track streaming and
the phone's track-by-track download work as they do for #7367), oldest to newest, on the
'scrape' shelf. One more virtual book, "All channels, newest first", lists every channel's
tracks newest first; its chapters point at the channel files, nothing is copied.

Scale (~12.9k tracks eventually): a folder whose (name, size) listing is unchanged is skipped
without opening a file, and a changed folder reads only its new files; the other durations come
from the stored chapters.

Backfill puts OLDER tracks at the front of a channel book and new uploads go to the front of the
mix, so a stored listening position moves with its track (remap_positions).

Personal library only: shelves.sees_scrape() keeps the shelf to admin users (Karen cond. 4).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path

import mutagen
from sqlalchemy.orm import Session

from audiplex.models import Book, Chapter, PlaybackPosition
from audiplex.schemas import ScanResultSchema
from audiplex.scanners.audiobook_misc import _refresh_sidecar_cover

logger = logging.getLogger(__name__)

SCRAPE = "scrape"  # #4047 Book.shelf value
MIX_NAME = "_mix_newest_first"  # #4047 virtual: no such folder on disk
MIX_TITLE = "All channels, newest first"  # #4047
CHANNELS = "Podcasts"  # #8513 the mix's author (Todd's word, msg 82317); a channel's own book has the channel as its author
EXT = ".m4a"  # #4047 scrape_audio.py writes only .m4a; its .m4a.part never matches
_ID_RE = re.compile(r"\s*\[[\w-]{11}\]$")  # #4047 the trailing [video id]


def _listing(folder: Path) -> list[tuple[str, int]]:  # #4047
    """(name, size) of every finished track directly in folder, sorted by name (= by date)."""
    out = []
    with os.scandir(folder) as it:
        for e in it:
            if e.is_file() and e.name.lower().endswith(EXT):
                out.append((e.name, e.stat().st_size))
    out.sort()
    return out


def _signature(listing) -> str:  # #4047
    return hashlib.md5("\n".join(f"{n}\t{s}" for n, s in listing).encode("utf-8")).hexdigest()


def track_title(name: str) -> str:  # #4047
    """'2026-12-09 - Pelosi's Farewell [Afa90Q5mgpc].m4a' -> '2026-12-09 - Pelosi's Farewell'."""
    stem = name[: -len(EXT)] if name.lower().endswith(EXT) else name
    return _ID_RE.sub("", stem).strip() or stem


def _duration(path: str) -> float:  # #4047
    audio = mutagen.File(path)
    if audio is None or not audio.info:
        raise ValueError(f"mutagen could not parse {path}")
    return float(audio.info.length or 0.0)


def remap_positions(db: Session, book: Book, old: list[tuple[str, float, float]],
                    new: dict[str, tuple[int, float]]) -> int:  # #4047
    """Move each stored position on book to the same spot in the same track after a reorder.

    old = (file_path, start, end) per old chapter; new = file_path -> (index, start). A position
    whose track is gone is left as it was. Returns positions moved.
    """
    if not old:
        return 0
    moved = 0
    for pos in db.query(PlaybackPosition).filter(PlaybackPosition.book_id == book.id).all():
        p = pos.position_seconds or 0.0
        src = next(((fp, s) for fp, s, e in old if s <= p < e), None)
        if src is None and p >= old[-1][2]:
            src = (old[-1][0], old[-1][1])
        if src is None or src[0] not in new:
            continue
        index, start = new[src[0]]
        target = start + (p - src[1])
        if abs(target - p) > 1e-6 or pos.chapter_index != index:
            pos.position_seconds, pos.chapter_index = target, index
            moved += 1
    return moved


def _set_chapters(db: Session, book: Book, entries: list[tuple[str, str, float]]) -> None:  # #4047
    """Replace book's chapters with entries (file_path, title, duration), positions carried."""
    old = [(c.file_path, c.start_seconds, c.end_seconds if c.end_seconds is not None else c.start_seconds)
           for c in db.query(Chapter).filter(Chapter.book_id == book.id).order_by(Chapter.index)]
    db.query(Chapter).filter(Chapter.book_id == book.id).delete()
    new: dict[str, tuple[int, float]] = {}
    t = 0.0
    for i, (fp, title, dur) in enumerate(entries):
        db.add(Chapter(book_id=book.id, index=i, title=title, start_seconds=t,
                       end_seconds=t + dur, file_path=fp))
        new[fp] = (i, t)
        t += dur
    book.duration_seconds = t
    remap_positions(db, book, old, new)


def _author(title: str) -> str:  # #8513
    return CHANNELS if title == MIX_TITLE else title


def _upsert_book(db: Session, path: str, title: str, file_hash: str, size: int) -> tuple[Book, bool]:  # #4047
    book = db.query(Book).filter(Book.file_path == path).first()
    created = book is None
    if created:
        book = Book(title=title, file_path=path, category="audiobook_misc", duration_seconds=0.0)
        db.add(book)
        db.flush()
    book.title, book.author, book.narrator = title, _author(title), None
    book.series = book.series_sequence = book.cue_path = None
    book.category, book.shelf, book.collection = "audiobook_misc", SCRAPE, None
    book.file_hash, book.file_size = file_hash, size
    return book, created


def process_channel(db: Session, folder: Path, cover_cache_dir: str) -> tuple[str, list[str], str]:  # #4047
    """One channel folder -> one book. Returns (action, warnings, signature); action is
    added | updated | skipped | empty."""
    warnings: list[str] = []
    listing = _listing(folder)
    if not listing:
        return "empty", warnings, ""
    sig = _signature(listing)
    path = str(folder)
    existing = db.query(Book).filter(Book.file_path == path).first()
    if existing is not None and existing.file_hash == sig:
        existing.shelf, existing.collection, existing.author = SCRAPE, None, _author(existing.title)
        _refresh_sidecar_cover(existing, folder, None, cover_cache_dir)
        return "skipped", warnings, sig
    known: dict[str, float] = {}
    if existing is not None:
        for c in db.query(Chapter).filter(Chapter.book_id == existing.id):
            if c.file_path and c.end_seconds is not None:
                known[c.file_path] = c.end_seconds - c.start_seconds
    entries = []
    for name, _size in listing:
        fp = str(folder / name)
        dur = known.get(fp)
        if dur is None:
            try:
                dur = _duration(fp)
            except Exception as e:  # a bad file is left out; the changed signature retries it
                warnings.append(f"Error reading {fp}: {e}")
                continue
        entries.append((fp, track_title(name), dur))
    if not entries:
        return "empty", warnings, ""
    book, created = _upsert_book(db, path, folder.name, sig, sum(s for _, s in listing))
    _set_chapters(db, book, entries)
    _refresh_sidecar_cover(book, folder, None, cover_cache_dir)
    return ("added" if created else "updated"), warnings, sig


def _channel_folders(root: Path) -> list[Path]:  # #4047 '_' / '.' folders are never channels
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))


def build_mix(db: Session, root: Path, channel_paths: list[str], sigs: list[str]) -> str:  # #4047
    """The all-channels mix, newest first, rebuilt only when some channel changed.
    Returns added | updated | skipped | none (no tracks: no mix book; the sweep drops an old one)."""
    if not channel_paths:
        return "none"
    mix_sig = hashlib.md5("\n".join(sorted(sigs)).encode("utf-8")).hexdigest()
    mix_path = str(root / MIX_NAME)
    existing = db.query(Book).filter(Book.file_path == mix_path).first()
    if existing is not None and existing.file_hash == mix_sig:
        existing.shelf, existing.collection, existing.author = SCRAPE, None, _author(existing.title)
        return "skipped"
    db.flush()
    rows = []
    q = (db.query(Chapter, Book.title).join(Book, Chapter.book_id == Book.id)  # never a stale relationship cache
         .filter(Book.file_path.in_(channel_paths)))
    for c, channel in q:
        if c.file_path and c.end_seconds is not None:
            name = os.path.basename(c.file_path)
            rows.append((name[:10], channel, name, c.file_path,
                         f"{channel}: {c.title}", c.end_seconds - c.start_seconds))
    rows.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)  # date desc, then channel, then title
    size = sum(b.file_size or 0 for b in db.query(Book).filter(Book.file_path.in_(channel_paths)))
    book, created = _upsert_book(db, mix_path, MIX_TITLE, mix_sig, size)
    _set_chapters(db, book, [(fp, title, dur) for _, _, _, fp, title, dur in rows])
    return "added" if created else "updated"


def scan_scrape(db: Session, lib_path_str: str, cover_cache_dir: str) -> tuple[ScanResultSchema, set[str]]:  # #4047
    """Scan the scrape-list root: a book per channel folder plus the mix."""
    added = updated = 0
    errors: list[str] = []
    found: set[str] = set()
    root = Path(lib_path_str)
    if not root.exists():
        errors.append(f"Library path does not exist: {lib_path_str}")
        return ScanResultSchema(added=0, updated=0, removed=0, errors=errors), found
    channel_paths, sigs = [], []
    for folder in _channel_folders(root):
        try:
            action, warnings, sig = process_channel(db, folder, cover_cache_dir)
        except Exception as e:
            errors.append(f"Error processing {folder}: {e}")
            logger.error("Error processing %s", folder, exc_info=True)
            found.add(str(folder))  # unreadable this pass: keep its book, never sweep it
            existing = db.query(Book).filter(Book.file_path == str(folder)).first()
            if existing is not None:
                channel_paths.append(str(folder))
                sigs.append(existing.file_hash or "")
            continue
        errors.extend(warnings)
        if action == "empty":
            continue
        found.add(str(folder))
        channel_paths.append(str(folder))
        sigs.append(sig)
        added += action == "added"
        updated += action == "updated"
    try:
        mix = build_mix(db, root, channel_paths, sigs)
        if mix != "none":
            found.add(str(root / MIX_NAME))
        added += mix == "added"
        updated += mix == "updated"
    except Exception as e:
        errors.append(f"Error building the scrape mix: {e}")
        logger.error("Error building the scrape mix", exc_info=True)
        found.add(str(root / MIX_NAME))  # keep the old mix rather than sweep it
    return ScanResultSchema(added=added, updated=updated, removed=0, errors=errors), found
