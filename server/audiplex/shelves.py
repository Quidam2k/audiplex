"""#7333 shelves: which top-level shelf a book sits on, and its collection there.

Todd msg 71777: Audiplex has three shelves, Music, Books and Pantheon; Pantheon holds what we made
for him, grouped (D&D, Monthly Essays, ...). Shelf membership is its own column, never a category
change: category is the playback format (streaming and the phone gate on it), and a book never
leaves the scanner that found it, so ids and listening positions cannot move.

apply_shelves() runs after every scan (scanner.scan_library), so a hash-skipped book and an edit
to collections.yaml or a collection.txt both take effect on the next scan. It writes only
Book.shelf and Book.collection, and only when they differ.
"""

from __future__ import annotations

import fnmatch
import logging
import os
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

PANTHEON = "pantheon"  # #7333
BOOKS = "books"  # #7333
SCRAPE = "scrape"  # #4047 the Scrape list shelf (scanners/scrape.py sets it; classify never does)
SPOKEN = "spoken_word"  # #8345 the owner's own recordings (scanners/spoken_word_import.py sets it; classify never does)
OWNER_SHELVES = (SCRAPE, SPOKEN)  # #8345 personal shelves: owner-only, and never re-classified from a path
SIDECAR = "collection.txt"  # #7333
_CONFIG = Path(__file__).with_name("collections.yaml")  # #7333


def _book_roots() -> list[str]:  # #7333
    from audiplex.config import get_settings

    return [str(r.path) for r in get_settings().library_roots
            if getattr(r, "category", None) == "audiobook_clean"]


def load_config(path: Path | None = None, book_roots: list[str] | None = None) -> dict:  # #7333
    """The collections.yaml rules; an unreadable file means no Pantheon shelf (all Books).

    pantheon_root = pantheon_folder inside the first audiobook_clean root of config.yaml, so the
    drive path lives only in the local (gitignored) config, never in this public repo.
    """
    try:
        with open(path or _CONFIG, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        logger.warning("collections.yaml unreadable; every book stays on Books", exc_info=True)
        return {}
    if not isinstance(cfg, dict):
        return {}
    folder = cfg.get("pantheon_folder")
    if folder and not cfg.get("pantheon_root"):
        try:
            roots = book_roots if book_roots is not None else _book_roots()
        except Exception:
            logger.warning("No library roots readable; no Pantheon shelf", exc_info=True)
            roots = []
        if roots:
            cfg["pantheon_root"] = os.path.join(roots[0], folder)
    return cfg


def _norm(p: str) -> str:  # #7333
    return os.path.normcase(os.path.normpath(p))


def _relative_parts(file_path: str, root: str) -> list[str] | None:  # #7333
    """The path's folders below root, original case, or None when it is not under root."""
    fp, rt = _norm(file_path), _norm(root)
    if not fp.startswith(rt.rstrip("\\/") + os.sep):
        return None
    rel = os.path.normpath(file_path)[len(os.path.normpath(root).rstrip("\\/")) + 1:]
    return [p for p in rel.split(os.sep) if p]


def _sidecar(file_path: str, root: str, depth: int) -> str | None:  # #7333
    """collection.txt in the book's own folder or any folder up to the first one under root."""
    start = Path(os.path.normpath(file_path))  # #7333 walk the same normalized path containment used
    if not start.is_dir():
        start = start.parent
    root_n = _norm(root)
    folder = start
    for _ in range(depth + 1):
        if _norm(str(folder)) == root_n or len(_norm(str(folder))) <= len(root_n):
            break
        try:
            text = (folder / SIDECAR).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            text = ""
        except UnicodeDecodeError:  # #7333 a bad sidecar is ignored, never fatal to the scan
            logger.warning("Unreadable %s in %s; ignored", SIDECAR, folder)
            text = ""
        if text:
            return text.splitlines()[0].strip()
        folder = folder.parent
    return None


def _first_rule(first: str, cfg: dict) -> dict | None:  # #7333
    """The first rule whose match glob fits the first folder name under the root."""
    rules = cfg.get("rules")
    if not isinstance(rules, list):  # #7354 a malformed yaml never aborts a scan
        return None
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("match"):
            continue
        if fnmatch.fnmatch(first.lower(), str(rule["match"]).lower()):
            return rule
    return None


def off_shelf(file_path: str, cfg: dict) -> bool:  # #7354
    """True for a folder a `shelf: none` rule keeps out of the library entirely.

    Todd msg 72741: voice tests and trials "should never have hit the shelf". The scanner skips
    these, so the usual sweep drops their rows; nothing on disk is touched.
    """
    root = cfg.get("pantheon_root")
    if not root or not file_path:
        return False
    parts = _relative_parts(file_path, root)
    if not parts:
        return False
    rule = _first_rule(parts[0], cfg)
    shelf = rule.get("shelf") if rule is not None else None
    # only the literal string: YAML `shelf:` / `shelf: null` parse to None and must never delete
    return isinstance(shelf, str) and shelf.strip().lower() == "none"


def classify(file_path: str, cfg: dict) -> tuple[str | None, str | None]:  # #7333
    """(shelf, collection) for one book path. (None, None) = the Books shelf, as before."""
    root = cfg.get("pantheon_root")
    if not root or not file_path:
        return None, None
    parts = _relative_parts(file_path, root)
    if not parts:
        return None, None
    collection = cfg.get("default_collection") or "Other"
    rule = _first_rule(parts[0], cfg)
    if rule is not None:
        if rule.get("shelf") == BOOKS:
            return BOOKS, None
        collection = rule.get("collection") or collection
    override = _sidecar(file_path, root, len(parts))
    return PANTHEON, (override or collection)


def apply_shelves(db, cfg: dict | None = None, commit: bool = True) -> int:  # #7333
    """Set Book.shelf/collection for every book from its path. Returns rows changed.

    Touches nothing else: no position, progress, id or category is read or written.
    """
    from audiplex.models import Book

    if cfg is None:
        cfg = load_config()
    root = cfg.get("pantheon_root")
    if root and not os.path.isdir(root):  # #7333 share offline: keep what we had, never fall back
        logger.warning("Pantheon root %s unreadable; shelves left as they were", root)
        return 0
    # Classify first (file reads, no DB writes), so no sidecar read happens while this session
    # holds SQLite's writer lock: no_autoflush keeps a scan's pending sweep unflushed until then.
    with db.no_autoflush:  # #7333
        books = db.query(Book).all()
        wanted = []
        for book in books:
            if book.shelf in OWNER_SHELVES:  # #4047 #8345 the scanner that made these rows owns their shelf
                continue
            try:
                wanted.append((book, classify(book.file_path, cfg)))
            except OSError:  # #7333 a share hiccup mid-walk: leave this book as it is
                logger.warning("Shelf check failed for %s; left as it was", book.file_path, exc_info=True)
    changed = 0
    for book, (shelf, collection) in wanted:
        if book.shelf != shelf or book.collection != collection:
            book.shelf = shelf
            book.collection = collection
            changed += 1
    if changed and commit:  # #7333 the scanner commits with its own sweep
        db.commit()
    return changed


SCRAPE_SERVICE_USERS = frozenset({"dj-agent"})  # #8026 the owner's own DJ service account (is_admin=0 in the live DB)


def sees_scrape(user) -> bool:  # #4047
    """The Scrape list is the owner's personal library: admin users and the DJ service account
    (#8026: the MCP signs in as dj-agent, which is not an admin), never a shared user."""
    return bool(getattr(user, "is_admin", False)) or getattr(user, "username", None) in SCRAPE_SERVICE_USERS  # #8026


def hide_scrape(query, user):  # #4047
    """query minus the owner's personal shelves (#8345: Scrape list, Spoken Word) for a user who may
    not see them (Book must be in the query)."""
    from audiplex.models import Book

    if sees_scrape(user):
        return query
    return query.filter((Book.shelf.is_(None)) | (~Book.shelf.in_(OWNER_SHELVES)))  # #8345


def can_open(book, user) -> bool:  # #4047 a by-id lookup answers 404 when this is False
    return book is not None and (book.shelf not in OWNER_SHELVES or sees_scrape(user))  # #8345
