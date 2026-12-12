"""#7825: dj_find_candidates prints each candidate's exact YouTube link and keeps
one id per video until it is ingested, so a Review pick card links the exact
upload Todd approves and dj_ingest takes the id on the card.

Karen's condition: existing rows are never renumbered, merged, edited or deleted;
an old id still ingests.
"""
import asyncio
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from audiplex_mcp import server as mcp  # noqa: E402


VID_A = "dQw4w9WgXcQ"
VID_B = "9bZkp7q19f0"


@pytest.fixture
def taste(tmp_path, monkeypatch):
    db = tmp_path / "taste.db"
    monkeypatch.setattr(mcp, "TASTE_DB", db)

    async def _no_library():
        return []

    monkeypatch.setattr(mcp, "_all_music_tracks", _no_library)
    return db


def _search_returns(monkeypatch, entries):
    monkeypatch.setattr(mcp, "_search_youtube", lambda q, limit: list(entries))


def _rows(db):
    c = sqlite3.connect(db)
    try:
        return c.execute("SELECT id, url, rec_id, ingested_at FROM candidates ORDER BY id").fetchall()
    finally:
        c.close()


def test_video_id_parsing():
    f = mcp._yt_video_id
    assert f(VID_A) == VID_A
    assert f(f"https://www.youtube.com/watch?v={VID_A}") == VID_A
    assert f(f"https://www.youtube.com/watch?feature=x&v={VID_A}") == VID_A
    assert f(f"https://youtu.be/{VID_A}") == VID_A
    assert f(f"https://music.youtube.com/watch?v={VID_A}&list=RD") == VID_A
    assert f(f"https://www.youtube.com/shorts/{VID_A}") == VID_A
    assert f("https://www.youtube.com/results?search_query=x") == ""
    assert f(f"https://evil.example/watch?v={VID_A}") == ""
    assert f(f"https://www.youtube.com/watch?v={VID_A}xyz") == ""
    assert f("") == ""


def test_prints_exact_link_and_reuses_id(taste, monkeypatch):
    _search_returns(monkeypatch, [
        {"id": VID_A, "url": f"https://www.youtube.com/watch?v={VID_A}", "title": "Artist - Song", "duration": 200},
        {"id": VID_B, "url": f"https://youtu.be/{VID_B}", "title": "Other - Tune", "duration": 180},
    ])
    out1 = asyncio.run(mcp.dj_find_candidates("artist song", rec_id=7))
    assert f"https://www.youtube.com/watch?v={VID_A}" in out1
    assert f"https://www.youtube.com/watch?v={VID_B}" in out1  # canonicalised from youtu.be
    first = _rows(taste)
    assert len(first) == 2

    out2 = asyncio.run(mcp.dj_find_candidates("artist song again"))  # rec_id=0
    assert _rows(taste) == first  # no new rows, nothing edited (rec_id 7 kept)
    assert f"  {first[0][0]} | " in out2 and f"  {first[1][0]} | " in out2


def test_lowest_unigested_id_wins_and_old_rows_untouched(taste, monkeypatch):
    with mcp._taste_db() as conn:  # creates the schema
        pass
    c = sqlite3.connect(taste)
    # two legacy rows for the same video (pre-#7825 searches), different url forms
    c.execute("INSERT INTO candidates (id, created_at, query, url, title) VALUES (35, 't', 'q', ?, 'Song')",
              (f"https://www.youtube.com/watch?v={VID_A}",))
    c.execute("INSERT INTO candidates (id, created_at, query, url, title) VALUES (40, 't', 'q', ?, 'Song')",
              (f"https://youtu.be/{VID_A}",))
    c.commit()
    c.close()
    before = _rows(taste)
    _search_returns(monkeypatch, [{"id": VID_A, "url": f"https://www.youtube.com/watch?v={VID_A}",
                                   "title": "Artist - Song", "duration": 200}])
    out = asyncio.run(mcp.dj_find_candidates("artist song"))
    assert "  35 | " in out
    assert _rows(taste) == before  # never renumbered, merged, edited or deleted


def test_ingested_video_gets_a_fresh_row(taste, monkeypatch):
    with mcp._taste_db() as conn:
        conn.execute("INSERT INTO candidates (id, created_at, query, url, title, ingested_at, ingested_path) "
                     "VALUES (12, 't', 'q', ?, 'Song', 'yesterday', 'x.m4a')",
                     (f"https://www.youtube.com/watch?v={VID_A}",))
    _search_returns(monkeypatch, [{"id": VID_A, "url": f"https://www.youtube.com/watch?v={VID_A}",
                                   "title": "Artist - Song", "duration": 200}])
    asyncio.run(mcp.dj_find_candidates("artist song"))
    ids = [r[0] for r in _rows(taste)]
    assert ids[0] == 12 and len(ids) == 2


def test_old_id_still_ingests(taste, monkeypatch):
    """Karen cond. 1: an id on an already-filed card (e.g. 35) still reaches the download step."""
    with mcp._taste_db() as conn:
        conn.execute("INSERT INTO candidates (id, created_at, query, url, title, artist, duration) "
                     "VALUES (35, 't', 'q', ?, 'Right on Track', 'Breakfast Club', 324)",
                     (f"https://www.youtube.com/watch?v={VID_A}",))
    _search_returns(monkeypatch, [{"id": VID_A, "url": f"https://www.youtube.com/watch?v={VID_A}",
                                   "title": "Breakfast Club - Right on Track", "duration": 324}])
    asyncio.run(mcp.dj_find_candidates("breakfast club right on track"))  # a later search
    seen = {}

    def _stop_at_download(url, dest):
        seen["url"] = url
        raise RuntimeError("stop: test")

    monkeypatch.setattr(mcp, "_download_audio", _stop_at_download)
    try:
        asyncio.run(mcp.dj_ingest(35, approval="yes, that one"))
    except RuntimeError:
        pass
    assert seen.get("url") == f"https://www.youtube.com/watch?v={VID_A}"
