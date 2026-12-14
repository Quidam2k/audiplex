"""#4052: when OUR music start paused his book, a set end offers it back. Nothing resumes it (#5892)."""

import asyncio
import sys
from pathlib import Path

import pytest

from audiplex import dj_paused_book
from audiplex.playback_bus import bus
from audiplex.routers import playback

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex_mcp import server as mcp_server  # noqa: E402


@pytest.fixture(autouse=True)
def marker_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DJ_PAUSED_BOOK_FILE", str(tmp_path / "dj_paused_book.json"))
    s = playback.get_settings().model_copy(update={"dj_owner_username": "testuser"})
    monkeypatch.setattr(playback, "get_settings", lambda: s)
    bus.reset()
    yield
    bus.reset()


BOOK = {"id": 5, "title": "Dune", "chapter_index": 2}


def test_pending_after_record_and_line_never_resumes():
    dj_paused_book.record(BOOK, 2, 754.0, "jarvis:dj_pool_set", now=1000.0)
    got = dj_paused_book.pending({"playing": False}, now=1000.0 + 600)
    assert got and got["title"] == "Dune" and got["chapter_index"] == 2
    line = got["line"]
    assert "Dune, chapter 3" in line and "offer" in line
    assert "ONLY if he says yes" in line and "Never resume it on your own" in line


def test_lapses_after_window_and_clears():
    dj_paused_book.record(BOOK, 2, 1.0, "x", now=0.0)
    assert dj_paused_book.pending({}, now=dj_paused_book.WINDOW_S + 1) is None
    assert dj_paused_book.pending({}, now=1.0) is None  # dropped, not just hidden


def test_book_playing_again_makes_offer_moot():
    dj_paused_book.record(BOOK, 2, 1.0, "x", now=0.0)
    assert dj_paused_book.pending({"playing": True, "book": BOOK}, now=5.0) is None
    assert dj_paused_book.pending({"playing": False}, now=6.0) is None


def test_music_playing_keeps_the_offer():
    dj_paused_book.record(BOOK, None, 1.0, "x", now=0.0)
    got = dj_paused_book.pending({"playing": True, "track": {"id": 9}}, now=5.0)
    assert got and "chapter" not in got["line"].split("(")[0]


def test_corrupt_or_missing_file_is_no_offer(tmp_path, monkeypatch):
    assert dj_paused_book.pending({}) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    monkeypatch.setenv("DJ_PAUSED_BOOK_FILE", str(bad))
    assert dj_paused_book.pending({}) is None


def test_pause_book_route_records_and_view_reports(client, db_session, sample_book):
    assert client.get("/api/playback/dj-paused-book").json() == {"pending": False}
    bus.set_state({"playing": True, "track": None, "position_ms": 754_250,
                   "book": {"id": sample_book.id, "title": "Test Book", "chapter_index": 1}})
    r = client.post("/api/playback/pause-book", json={"source": "jarvis:dj_pool_set"}).json()
    assert r["paused"] is True
    bus.set_state({"playing": False, "track": None, "position_ms": 754_250,
                   "book": {"id": sample_book.id, "title": "Test Book", "chapter_index": 1}})
    got = client.get("/api/playback/dj-paused-book").json()
    assert got["pending"] is True and got["title"] == "Test Book" and got["chapter_index"] == 1
    assert "dj_resume(book_ok=True)" in got["line"]


def test_no_book_playing_records_nothing(client):
    bus.set_state({"playing": True, "track": {"id": 3}, "position_ms": 0})
    assert client.post("/api/playback/pause-book", json={}).json()["paused"] is False
    assert client.get("/api/playback/dj-paused-book").json() == {"pending": False}


def test_set_end_tools_append_the_offer_and_never_resume(monkeypatch):
    gets, sent = [], []

    async def fake_get(path):
        gets.append(path)
        if path == "/api/playback/dj-paused-book":
            return {"pending": True, "line": "His book is bookmarked: Dune, chapter 3."}
        raise AssertionError(path)

    async def fake_delete(path):
        return {"stopped": True}

    async def fake_post(path, body):
        sent.append(path)
        return {"cancelled_starts": 0}

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    monkeypatch.setattr(mcp_server, "_delete", fake_delete)
    monkeypatch.setattr(mcp_server, "_post", fake_post)
    out = asyncio.run(mcp_server.dj_pool_stop())
    assert out.startswith("Stopped the rolling pool.") and "Dune, chapter 3" in out
    out = asyncio.run(mcp_server.dj_stop("done", "stop the music"))
    assert "Dune, chapter 3" in out
    assert sent == ["/api/playback/stop-latch"]  # no resume / play_book went out


def test_offer_line_fails_open(monkeypatch):
    async def boom(path):
        raise RuntimeError("down")

    async def fake_delete(path):
        return {"stopped": False}

    monkeypatch.setattr(mcp_server, "_get", boom)
    monkeypatch.setattr(mcp_server, "_delete", fake_delete)
    assert asyncio.run(mcp_server.dj_pool_stop()) == "No rolling pool was running."
