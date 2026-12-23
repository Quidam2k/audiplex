"""#8345 Import one book of the owner's spoken-word collection from the import list.

scripts/build_spoken_word_list.py decides which files make which book; this writes one entry of
that list as a Book on the owner-only Spoken Word shelf. Unlike the folder scanners it never walks
a drive and never sweeps: these rows live under no configured library root, so an ordinary scan
can neither add nor delete them.

Category stays "audiobook_misc" (one file per chapter), so streaming, download and position sync
work unchanged, and they are Book rows, so no music shuffle or DJ pool can reach them. All file
reads happen before the first database write, and every book is its own short transaction, so a
position save never waits on a slow drive.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from audiplex.models import Book, Chapter, PlaybackPosition
from audiplex.scanners.scrape import remap_positions
from audiplex.shelves import SPOKEN
from audiplex.utils.cover_art import extract_embedded_cover, save_cover

COVER_FILENAMES = ("cover.jpg", "cover.jpeg", "cover.png", "folder.jpg", "folder.jpeg", "folder.png")
LISTENING = timedelta(minutes=10)  # a place saved this recently may be a player that is still open
FIELDS = ("title", "author", "narrator", "series", "series_sequence", "collection")


def chapter_title(rel: str) -> str:
    """A track's file name as a chapter title: underscores and doubled spaces folded, nothing invented."""
    stem = os.path.splitext(rel.replace("\\", "/").rsplit("/", 1)[-1])[0]
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip() or stem


def entry_hash(entry: dict) -> str:
    """Changes when the entry's files, order or lengths change."""
    return hashlib.md5(repr([(f[0], round(f[1], 2)) for f in entry["files"]]).encode("utf-8")).hexdigest()


def folder_files(folder: str, seen: dict) -> dict[str, int]:
    """{lowercase name: size} of a folder, from ONE listing (a stat per file is 35 ms each on the
    library drive, and the top folder alone holds thousands). Remembered for the run in `seen`."""
    if folder not in seen:
        try:
            with os.scandir(folder) as entries:
                seen[folder] = {e.name.lower(): e.stat().st_size for e in entries if e.is_file()}
        except OSError:
            seen[folder] = {}
    return seen[folder]


def read_cover(paths: list[Path], root: str, seen: dict) -> tuple[bytes, str] | None:
    """The first file's embedded picture, else a cover file beside it (not in the shared top folder)."""
    found = extract_embedded_cover(paths[0])
    if found and found[0]:  # #8514 some files carry an empty picture, which shows as a broken cover
        return found
    folder = paths[0].parent
    if folder == Path(root):
        return None
    beside = next((folder / n for n in COVER_FILENAMES if n in folder_files(str(folder), seen)), None)
    if beside:
        return beside.read_bytes(), "png" if beside.suffix.lower() == ".png" else "jpg"
    return None


def settle_rows(db: Session, root: str, entries: list[dict]) -> int:
    """Before a run: give each row on the shelf the key of the entry that is the same book, so a
    regrouped or reordered list never hands a row, its id or his place to another book. Returns rows moved.

    The same book = the entry holding the most of the row's files, at least half of either side. A row
    that is no entry's book keeps its chapters and his place; if its path is now another entry's key
    it steps aside, and the run reports it as on the shelf but not listed. One short transaction."""
    keys = [os.path.join(root, e["key"]) for e in entries]
    holder = {str(Path(root, f[0])): i for i, e in enumerate(entries) for f in e["files"]}
    theirs: dict[int, list[str]] = {}
    for book_id, path in (db.query(Chapter.book_id, Chapter.file_path).join(Book, Chapter.book_id == Book.id)
                          .filter(Book.shelf == SPOKEN)):
        theirs.setdefault(book_id, []).append(path)
    rows = db.query(Book).filter(Book.shelf == SPOKEN).order_by(Book.id).all()
    claims = []  # (files shared, already has that key, -id, row, entry)
    for row in rows:
        files = theirs.get(row.id, [])
        shared: dict[int, int] = {}
        for path in files:
            if path in holder:
                shared[holder[path]] = shared.get(holder[path], 0) + 1
        claims += [(n, keys[i] == row.file_path, -row.id, row, i) for i, n in shared.items()
                   if 2 * n >= max(len(files), len(entries[i]["files"]))]
        if not shared:  # every file was renamed: the same folder under the same title is still the same book
            claims += [(0, True, -row.id, row, i) for i, key in enumerate(keys)
                       if key == row.file_path and entries[i]["title"] == row.title]
    target: dict[int, str] = {}
    elsewhere = {p for (p,) in db.query(Book.file_path).filter(Book.shelf.is_distinct_from(SPOKEN))}
    given = {i for i, key in enumerate(keys) if key in elsewhere}  # another shelf's book holds that key: not ours to give
    for _n, _same, _id, row, i in sorted(claims, key=lambda c: c[:3], reverse=True):
        if row.id not in target and i not in given:
            target[row.id] = keys[i]
            given.add(i)
    all_keys = set(keys)
    for row in rows:
        if row.id not in target and row.file_path in all_keys:
            target[row.id] = f"{row.file_path}#was-{row.id}"
    moving = [row for row in rows if target.get(row.id, row.file_path) != row.file_path]
    if not moving:
        db.rollback()
        return 0
    for row in moving:  # paths are unique, so every mover lets go of its old one first
        row.file_path = f"{row.file_path}#moving-{row.id}"
    db.flush()
    for row in moving:
        row.file_path = target[row.id]
    db.commit()
    return len(moving)


def why_hold(db: Session, book: Book, old: list[tuple[str, float, float]], new: set[str]) -> str:
    """Why this book's tracks must not change now, or ''. His place is never guessed at: when its track
    leaves the book (a split, say) the book stays as it is and the run names it, to be settled by hand."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for place in db.query(PlaybackPosition).filter(PlaybackPosition.book_id == book.id):
        if now - place.updated_at < LISTENING:
            return "played in the last ten minutes; run it again later"
        track = next((o for o in old if o[1] <= place.position_seconds < o[2]), old[-1])
        if (not place.is_finished and place.position_seconds > 0
                and track[0] not in new and any(o[0] in new for o in old)):
            return f"a saved place is in {os.path.basename(track[0])}, which the list no longer puts in this book"
    return ""


def carry_places(db: Session, book: Book, old: list[tuple[str, float, float]],
                 new: dict[str, tuple[int, float]]) -> None:
    """Every saved place stays at the same spot of the same track after the tracks change. If that
    track is gone (only a finished book gets here, see why_hold), it goes to the next one still there."""
    places = db.query(PlaybackPosition).filter(PlaybackPosition.book_id == book.id).all()
    before = {p.id: (p.position_seconds, p.chapter_index) for p in places}
    kept = [o for o in old if o[0] in new]
    for place in places:
        at = place.position_seconds or 0.0
        track = next((o for o in old if o[1] <= at < o[2]), old[-1] if old else None)
        if track and kept and track not in kept:
            place.position_seconds = next((o[1] for o in kept if o[1] >= track[1]), kept[-1][1])
        elif not kept:  # nothing to go by: the same time, but never past the end
            place.position_seconds = min(at, book.duration_seconds)
            place.chapter_index = max((i for i, start in new.values() if start <= place.position_seconds), default=0)
    if kept:
        with db.no_autoflush:  # an early write would stamp the place as just listened to
            remap_positions(db, book, old, new)
    for place in places:  # his "last listened" order must not change because the files did
        if before[place.id] != (place.position_seconds, place.chapter_index):
            flag_modified(place, "updated_at")


def import_entry(db: Session, root: str, entry: dict, cover_cache_dir: str, seen: dict | None = None) -> tuple[str, str]:
    """(action, detail). action: added | updated | unchanged | missing | conflict | held. Commits its own work.
    A row is found by its key alone, so call settle_rows with the whole list first. Pass one `seen`
    dict for a whole run so shared folders are listed once."""
    seen = {} if seen is None else seen
    key = os.path.join(root, entry["key"])
    digest = entry_hash(entry)
    paths = [Path(root, f[0]) for f in entry["files"]]
    book = db.query(Book).filter(Book.file_path == key).first()
    if book is not None and book.shelf != SPOKEN:
        db.rollback()
        return "conflict", f"book {book.id} already holds this path on another shelf"
    known = book is not None and book.file_hash == digest
    if known and all(getattr(book, f) == entry.get(f) for f in FIELDS):
        db.rollback()
        return "unchanged", ""
    db.rollback()  # no transaction is open while the drive is read

    cover, size = None, 0
    if not known:
        gone = 0
        for p in paths:
            have = folder_files(str(p.parent), seen).get(p.name.lower())
            gone += have is None
            size += have or 0
        if gone:
            return "missing", f"{gone} of {len(paths)} files are not on the drive"
        cover = read_cover(paths, root, seen)

    book = db.query(Book).filter(Book.file_path == key).first()
    fresh = book is None
    old = [] if fresh or known else [
        (c.file_path, c.start_seconds, c.end_seconds) for c in
        db.query(Chapter).filter(Chapter.book_id == book.id).order_by(Chapter.index)]
    if old and (why := why_hold(db, book, old, {str(p) for p in paths})):
        db.rollback()
        return "held", f"book {book.id}: {why}"
    if fresh:
        book = Book(file_path=key, category="audiobook_misc", shelf=SPOKEN, has_cover=False)
        db.add(book)
    for f in FIELDS:
        setattr(book, f, entry.get(f))
    if not known:
        book.duration_seconds = sum(f[1] for f in entry["files"])
        book.file_size, book.file_hash = size, digest
        db.flush()
        db.query(Chapter).filter(Chapter.book_id == book.id).delete()
        start, new = 0.0, {}
        for i, (rel, length) in enumerate(entry["files"]):
            db.add(Chapter(book_id=book.id, index=i, title=chapter_title(rel)[:500], start_seconds=start,
                           end_seconds=start + length, file_path=str(paths[i])))
            new[str(paths[i])] = (i, start)
            start += length
        carry_places(db, book, old, new)
        if cover:
            save_cover(str(book.id), cover[0], cover[1], cover_cache_dir)
            book.has_cover = True
    db.commit()
    return ("added" if fresh else "updated"), str(book.id)
