"""#8338 Scanner for a spoken-word root (lectures, talks): one Book per lecture.

audiobook_misc folds every folder that directly holds audio into ONE book, so a root full of loose
lecture mp3s would become a single 65-track book and the listening position would belong to the
whole pile. Here every audio file sitting directly in the root is its OWN single-track book (its
position is kept like any book's), and every folder below it that holds audio is one multi-track
book, exactly as audiobook_misc builds it (a lecture split into parts). Books carry
category "audiobook_misc", so streaming, download and position sync need no client change, and they
are Books rows, never Album/Track rows, so no music shuffle or DJ pool can reach them.

Author: the file's own artist tag, else the root folder's name (a second spoken-word root needs no
code). Title: the title tag, else the filename with the author prefix and track-number noise
removed. Nothing is invented: a name with nothing better stays the cleaned filename.
"""

import logging
import os
import re
from pathlib import Path

from sqlalchemy.orm import Session

from audiplex.models import Book, Chapter
from audiplex.scanners.audiobook_misc import (
    AUDIO_EXTENSIONS,
    COVER_FILENAMES,
    _direct_audio_files,
    _folder_hash,
    _natural_key,
    _populate_cover,
    _process_book_folder,
    _read_track,
    _refresh_sidecar_cover,
)
from audiplex.schemas import ScanResultSchema
from audiplex.utils.cover_art import find_filesystem_cover, save_cover
from audiplex.utils.metadata import normalize_author

logger = logging.getLogger(__name__)


def clean_title(raw: str, author: str | None) -> str:
    """A filename stem or folder name as a lecture title: drop the leading "<author> -", fold the
    underscores and doubled spaces the rippers left. Never returns empty (falls back to raw)."""
    t = re.sub(r"\s+", " ", raw.replace("_", " ")).strip()
    if author:
        t = re.sub(rf"^{re.escape(author)}(?:\s*[-:]\s*|\s+(?=\S))", "", t, flags=re.IGNORECASE)
    t = t.strip(" -.")
    return t or raw.strip()


_STEM_JUNK = re.compile(r"^\W*(track\s*)?\d+\W*$|#|\d+'\d+|^.{0,2}$", re.IGNORECASE)
_TAG_JUNK = re.compile(r"^\W*(\d+\W*-\W*)?(track|audio)\s*\d+\W*$|^www\.|^<unknown>$", re.IGNORECASE)


def pick_title(stem: str, tag: str | None, author: str | None) -> str:
    """The filename is Todd's own label for the lecture, so it wins; the title tag only stands in
    when the cleaned filename is junk (a bare number, a "### 26'49" duration tail) and the tag is
    not itself a generic "Track 01". Nothing is invented."""
    name = clean_title(stem, author)
    if tag and _STEM_JUNK.search(name) and not _TAG_JUNK.search(tag):
        return clean_title(tag, author)
    return name


def _loose_files(root: Path) -> list[Path]:
    return sorted(_direct_audio_files(root), key=lambda p: _natural_key(p.name))


def _process_loose_file(db: Session, path: Path, root: Path, cache_dir: str) -> tuple[str, list[str]]:
    """One loose file -> one single-chapter book keyed by the file's own path."""
    key = str(path)
    try:
        info = _read_track(path)
    except Exception as e:
        return "error", [f"Error reading {path}: {e}"]
    author = normalize_author(info.get("albumartist") or info.get("artist")) or root.name
    title = pick_title(path.stem, _title_tag(path), author)
    size = path.stat().st_size
    file_hash = _folder_hash(key, info["duration"], 1) + f":{size}"  # size too: a re-ripped file differs

    existing = db.query(Book).filter(Book.file_path == key).first()
    if existing and existing.file_hash == file_hash:
        _refresh_sidecar_cover(existing, root, path, cache_dir)
        return "skipped", []

    book = existing or Book(file_path=key)
    book.title, book.author, book.narrator = title, author, None
    book.series = book.series_sequence = None
    book.category = "audiobook_misc"
    book.duration_seconds = info["duration"]
    book.file_size, book.file_hash, book.cue_path = size, file_hash, None
    if not existing:
        book.has_cover = False
        db.add(book)
        db.flush()
    else:
        db.query(Chapter).filter(Chapter.book_id == book.id).delete()
    db.add(Chapter(book_id=book.id, index=0, title=title, start_seconds=0.0,
                   end_seconds=info["duration"], file_path=key))
    book.has_cover = _loose_cover(book.id, path, root, cache_dir)
    return ("updated" if existing else "added"), []


def _title_tag(path: Path) -> str | None:
    """The file's own title tag, or None."""
    import mutagen
    try:
        audio = mutagen.File(str(path), easy=True)
        val = audio.get("title") if audio is not None else None
        return str(val[0]).strip() or None if val else None
    except Exception:
        return None


def _loose_cover(book_id: int, path: Path, root: Path, cache_dir: str) -> bool:
    """Embedded picture first, else the root's Folder.jpg / cover.* shared by every loose file."""
    if _populate_cover(book_id, root, [path], cache_dir):
        return True
    fs = find_filesystem_cover(root, COVER_FILENAMES)
    if fs:
        save_cover(str(book_id), fs.read_bytes(), "png" if fs.suffix.lower() == ".png" else "jpg", cache_dir)
        return True
    return False


def scan_spoken_word(db: Session, lib_path_str: str, cover_cache_dir: str) -> tuple[ScanResultSchema, set[str]]:
    added = updated = 0
    errors: list[str] = []
    found: set[str] = set()
    root = Path(lib_path_str)
    if not root.exists():
        return ScanResultSchema(added=0, updated=0, removed=0,
                                errors=[f"Library path does not exist: {lib_path_str}"]), found

    def tally(action: str, warnings: list[str]) -> None:
        nonlocal added, updated
        errors.extend(warnings)
        added += action == "added"
        updated += action == "updated"

    for path in _loose_files(root):
        found.add(str(path))
        try:
            tally(*_process_loose_file(db, path, root, cover_cache_dir))
        except Exception as e:
            errors.append(f"Error processing {path}: {e}")
            logger.error("Error processing %s", path, exc_info=True)

    for current, dirnames, _files in os.walk(root):
        dirnames.sort()
        folder = Path(current)
        if folder == root or not _direct_audio_files(folder):
            continue
        found.add(str(folder))
        try:
            tally(*_process_book_folder(db, folder, cover_cache_dir))
            _tidy_folder_book(db, folder, root)
        except Exception as e:
            errors.append(f"Error processing {folder}: {e}")
            logger.error("Error processing %s", folder, exc_info=True)

    return ScanResultSchema(added=added, updated=updated, removed=0, errors=errors), found


def _tidy_folder_book(db: Session, folder: Path, root: Path) -> None:
    """A folder book: clean its title ("Alan Watts - Zen Clues" -> "Zen Clues") and, when no tag named
    an author, use the root's name instead of the parent folder's. Idempotent."""
    book = db.query(Book).filter(Book.file_path == str(folder)).first()
    if book is None:
        return
    if not book.author or book.author == folder.parent.name:
        book.author = root.name
    if folder.parent == root:  # a top-level folder's name is the lecture's label; album tags repeat ("Buddhism" x4)
        book.title = clean_title(folder.name, book.author)
    else:
        book.title = clean_title(book.title or folder.name, book.author)
