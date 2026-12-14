"""#4052: remember that OUR music start paused Todd's audiobook, so a set end can say so.

pause-book (the DJ's music start) records the book, chapter and position here. When a
DJ set or ride ends, the persona is told the book is bookmarked and offers to pick it
back up. Nothing here resumes a book: #5892 (failure 1133) says a book resumes only
when Todd asks, and auto-resume is parked for his ruling.

The marker lapses after WINDOW_S, and is dropped as soon as the book is seen playing
again (he resumed it, so the offer is moot).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

WINDOW_S = 3 * 3600  # #4052 the offer only makes sense for a pause from this outing


def _path() -> Path:  # #4052
    explicit = os.environ.get("DJ_PAUSED_BOOK_FILE")
    if explicit:
        return Path(explicit)
    return Path(__file__).resolve().parent.parent / "data" / "dj_paused_book.json"


def record(book: dict, chapter_index: Any, position_seconds: float, source: str,
           now: float | None = None) -> dict:  # #4052
    marker = {"book_id": book.get("id"), "title": book.get("title"),
              "chapter_index": chapter_index if type(chapter_index) is int else None,
              "position_seconds": position_seconds, "source": source,
              "paused_at": time.time() if now is None else now}
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(marker), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass  # fail-open: a lost marker only loses the offer line
    return marker


def clear() -> None:  # #4052
    try:
        _path().unlink()
    except OSError:
        pass


def line(marker: dict) -> str:  # #4052 one wording for every caller (MCP tools, bike END push)
    title = marker.get("title") or "his audiobook"
    ch = marker.get("chapter_index")
    where = f", chapter {ch + 1}" if type(ch) is int else ""
    return (f"His book is bookmarked: {title}{where} (our music start paused it). Tell him, and "
            "offer to pick it back up. Resume it ONLY if he says yes: dj_resume(book_ok=True). "
            "Never resume it on your own (#5892).")


def pending(state: dict | None, now: float | None = None) -> dict | None:  # #4052
    """The marker if the offer still applies, else None (and a moot marker is dropped)."""
    path = _path()
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(marker, dict):
        return None
    now = time.time() if now is None else now
    try:
        age = now - float(marker.get("paused_at") or 0)
    except (TypeError, ValueError):
        age = WINDOW_S + 1
    book = (state or {}).get("book") or {}
    resumed = bool(book) and (state or {}).get("playing") is True
    if age > WINDOW_S or age < 0 or resumed:
        clear()
        return None
    return {**marker, "line": line(marker)}
