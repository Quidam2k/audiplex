"""#8026 Scrape-list episodes by voice: /api/library/scrape/new (unheard, fits-in-N-minutes,
owner-only) and the MCP tools dj_find_episode / dj_scrape_new (find, ambiguity refusal, play
through dj_play_book at the episode start, talk guard kept)."""

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from audiplex.models import Book, Chapter, PlaybackPosition, User
from audiplex.routers import library as lib_router
from audiplex.scanners.scrape import MIX_NAME, SCRAPE

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex_mcp import server as mcp_server  # noqa: E402


def _channel(db, title, episodes, tmp_path):
    """episodes: [(title, start, end)] -> one scrape channel book with those chapters."""
    book = Book(title=title, file_path=str(tmp_path / title), category="scrape", shelf=SCRAPE)
    db.add(book)
    db.flush()
    for i, (t, start, end) in enumerate(episodes):
        db.add(Chapter(book_id=book.id, index=i, title=t, start_seconds=start, end_seconds=end))
    db.commit()
    return book


@pytest.fixture
def shelf(db_session, tmp_path):
    osp = _channel(db_session, "Osp", [
        ("2026-01-05 - Trope Talk Heists", 0, 1800),
        ("2026-03-01 - Trope Talk Mentors", 1800, 5400),
        ("2026-04-01 - Trope Talk Hacking", 5400, 6000),
    ], tmp_path)
    ra = _channel(db_session, "Rational Animations", [
        ("2026-02-01 - Hacking the Matrix", 0, 600),
        ("2026-05-01 - Fresh Short", 600, 900),
    ], tmp_path)
    mix = Book(title="All channels, newest first", file_path=str(tmp_path / MIX_NAME), category="scrape", shelf=SCRAPE)
    db_session.add(mix)
    db_session.flush()
    db_session.add(Chapter(book_id=mix.id, index=0, title="2026-05-01 - Fresh Short", start_seconds=0, end_seconds=300))
    db_session.commit()
    return {"osp": osp, "ra": ra, "mix": mix}


def _heard(db, book, seconds, username=None):
    user = db.query(User).filter(User.username == username).first() if username else db.query(User).first()
    db.add(PlaybackPosition(book_id=book.id, user_id=user.id, position_seconds=seconds, chapter_index=0,
                            updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()


def _new(client, **params):
    return client.get("/api/library/scrape/new", params=params).json()


def test_never_opened_channel_is_all_unheard_newest_first_mix_left_out(client, shelf):
    titles = [h["title"] for h in _new(client)]
    assert titles == ["2026-05-01 - Fresh Short", "2026-04-01 - Trope Talk Hacking",
                      "2026-03-01 - Trope Talk Mentors", "2026-02-01 - Hacking the Matrix",
                      "2026-01-05 - Trope Talk Heists"]  # no second Fresh Short from the mix book
    first = _new(client)[0]
    assert (first["channel"], first["book_id"], first["track_index"], first["start_seconds"],
            first["duration_seconds"]) == ("Rational Animations", shelf["ra"].id, 1, 600, 300)


def test_unheard_is_after_the_saved_spot(client, db_session, shelf):
    _heard(db_session, shelf["osp"], 1800)  # Heists heard; Mentors starts exactly here, so not started
    got = [h["title"] for h in _new(client, channel="osp")]
    assert got == ["2026-04-01 - Trope Talk Hacking", "2026-03-01 - Trope Talk Mentors"]
    _heard(db_session, shelf["ra"], 700)  # past the start of Fresh Short: both RA episodes count as heard
    assert _new(client, channel="rational") == []


def test_max_minutes_keeps_only_known_lengths_that_fit(client, shelf, db_session):
    got = {h["title"] for h in _new(client, max_minutes=10)}
    assert got == {"2026-04-01 - Trope Talk Hacking", "2026-02-01 - Hacking the Matrix", "2026-05-01 - Fresh Short"}
    assert {h["title"] for h in _new(client, max_minutes=5)} == {"2026-05-01 - Fresh Short"}
    chap = db_session.query(Chapter).filter(Chapter.title.like("%Fresh Short")).first()
    chap.end_seconds = None  # an unknown length can't be shown to fit
    db_session.commit()
    assert "2026-05-01 - Fresh Short" not in {h["title"] for h in _new(client, max_minutes=5)}


def test_limit(client, shelf):
    assert len(_new(client, limit=2)) == 2


def test_the_configured_owner_row_decides_not_the_caller(client, db_session, shelf, monkeypatch):
    db_session.add(User(username="todd", password_hash="x", display_name="Owner", is_admin=True))
    db_session.commit()
    monkeypatch.setattr(lib_router, "get_settings", lambda: SimpleNamespace(dj_owner_username="todd"))
    _heard(db_session, shelf["osp"], 6000, username="testuser")  # the caller (dj-agent stand-in) heard it all
    assert len(_new(client, channel="osp")) == 3  # but the owner has not
    _heard(db_session, shelf["osp"], 6000, username="todd")
    assert _new(client, channel="osp") == []


def test_a_shared_user_gets_nothing(client, db_session, shelf):  # her-pantheon never sees the shelf
    user = db_session.query(User).first()
    user.is_admin = False
    db_session.commit()
    assert _new(client) == []
    assert _new(client, max_minutes=60, channel="osp") == []


def _as(client, db_engine, username):
    """Make the client act as `username` (the conftest default is the first user)."""
    from fastapi import Depends
    from sqlalchemy.orm import sessionmaker
    from audiplex.auth import get_current_user
    from audiplex.database import get_db

    def who(db=Depends(get_db)):
        return db.query(User).filter(User.username == username).first()

    client.app.dependency_overrides[get_current_user] = who


def test_the_dj_service_account_sees_the_shelf_and_other_non_admins_do_not(client, db_session, db_engine, shelf):
    # #8026 the MCP signs in as dj-agent, which is NOT an admin in the live DB (reviewer finding)
    for name in ("dj-agent", "jimmy_bodolay", "pc-solace"):
        db_session.add(User(username=name, password_hash="x", display_name=name, is_admin=False))
    db_session.commit()
    _as(client, db_engine, "dj-agent")
    assert len(_new(client)) == 5
    assert len(client.get("/api/library/scrape/search", params={"q": "hacking"}).json()) == 2
    assert {b["title"] for b in client.get("/api/library/books", params={"shelf": "scrape"}).json()} >= {"Osp"}
    for other in ("jimmy_bodolay", "pc-solace"):
        _as(client, db_engine, other)
        assert _new(client) == []
        assert client.get("/api/library/scrape/search", params={"q": "hacking"}).json() == []
        assert client.get("/api/library/books", params={"shelf": "scrape"}).json() == []


def test_dj_agent_reads_the_owners_spot_not_its_own(client, db_session, db_engine, shelf, monkeypatch):
    db_session.add(User(username="dj-agent", password_hash="x", display_name="DJ", is_admin=False))
    db_session.commit()
    monkeypatch.setattr(lib_router, "get_settings", lambda: SimpleNamespace(dj_owner_username="nobody"))
    _heard(db_session, shelf["osp"], 6000, username="dj-agent")  # its own row must never count
    _as(client, db_engine, "dj-agent")
    assert len(_new(client, channel="osp")) == 3  # falls back to the first admin (testuser), who has heard nothing
    _heard(db_session, shelf["osp"], 6000, username="testuser")
    assert _new(client, channel="osp") == []


def test_no_owner_and_no_admin_means_nothing_to_offer(client, db_session, db_engine, shelf, monkeypatch):
    db_session.add(User(username="dj-agent", password_hash="x", display_name="DJ", is_admin=False))
    db_session.query(User).filter(User.username == "testuser").update({"is_admin": False})
    db_session.commit()
    monkeypatch.setattr(lib_router, "get_settings", lambda: SimpleNamespace(dj_owner_username="nobody"))
    _as(client, db_engine, "dj-agent")
    assert _new(client) == []


# ---- MCP tools ----

HITS = [
    {"book_id": 7, "channel": "Osp", "track_index": 2, "title": "2026-04-01 - Trope Talk Hacking",
     "start_seconds": 5400.0, "duration_seconds": 600.0},
    {"book_id": 8, "channel": "Rational Animations", "track_index": 0, "title": "2026-02-01 - Hacking the Matrix",
     "start_seconds": 0.0, "duration_seconds": 600.0},
]


@pytest.fixture
def wire(monkeypatch, tmp_path):
    calls = []

    async def fake_get(path):
        calls.append(("GET", path))
        if path.startswith("/api/library/scrape/search"):
            return list(HITS)
        if path.startswith("/api/library/scrape/new"):
            return list(HITS)
        if path == "/api/library/books":
            return [{"id": 7, "title": "Osp"}, {"id": 8, "title": "Rational Animations"}]
        if path.startswith("/api/playback/book-position/"):
            puts = [c for c in calls if c[0] == "PUT" and c[1] == path]
            return {"owner": "admin", "position_seconds": puts[-1][2]["position_seconds"] if puts else None}
        return {}

    async def fake_put(path, body):
        calls.append(("PUT", path, body))
        return {}

    async def fake_raw(cmd, payload):
        calls.append(("CMD", cmd, payload))
        return {"id": 5, "pending": 1}

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    monkeypatch.setattr(mcp_server, "_put", fake_put)
    monkeypatch.setattr(mcp_server, "_enqueue_raw", fake_raw)
    monkeypatch.setenv("DJ_SPEECH_STATE_FILE", str(tmp_path / "no-speech.json"))  # missing = no talk signal
    return calls


def _cmds(calls):
    return [c for c in calls if c[0] == "CMD"]


def test_find_lists_without_playing(wire):
    out = asyncio.run(mcp_server.dj_find_episode("hacking"))
    assert out.startswith("2 episode(s):") and "Trope Talk Hacking" in out and "Hacking the Matrix" in out
    assert "10 min" in out and not _cmds(wire)
    assert any(c[0] == "GET" and "q=hacking" in c[1] for c in wire)


def test_find_channel_narrows_and_empty_answers(wire):
    out = asyncio.run(mcp_server.dj_find_episode("hacking", channel="rational", play=True))
    assert ("CMD", "play_book", {"book_id": 8, "playing": True, "position_ms": 0}) in wire  # one hit: plays
    assert "Hacking the Matrix" in out
    assert asyncio.run(mcp_server.dj_find_episode("hacking", channel="nope")) == "No Scrape-list episode matches 'hacking' on 'nope'."
    assert asyncio.run(mcp_server.dj_find_episode("  ")) == "Give some words from the episode title."


def test_play_with_several_matches_refuses_and_lists(wire):
    out = asyncio.run(mcp_server.dj_find_episode("hacking", play=True))
    assert "nothing started" in out and "pick=N" in out and not _cmds(wire)


def test_pick_plays_that_episode_at_its_start(wire):
    asyncio.run(mcp_server.dj_find_episode("hacking", play=True, pick=1))
    assert ("PUT", "/api/playback/book-position/7") == wire[[c[0] for c in wire].index("PUT")][:2]  # the start is saved first
    assert ("CMD", "play_book", {"book_id": 7, "playing": True, "position_ms": 5_400_000}) in wire
    assert "pick must be" in asyncio.run(mcp_server.dj_find_episode("hacking", play=True, pick=9))


def test_play_is_held_while_todd_talks(wire, tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    state = tmp_path / "talking.json"
    state.write_text(json.dumps({"updated_at": now, "stt_active": True,
                                 "todd_talking": {"talking": True, "why": "stt", "at": now}}), encoding="utf-8")
    monkeypatch.setenv("DJ_SPEECH_STATE_FILE", str(state))
    out = asyncio.run(mcp_server.dj_find_episode("matrix", channel="rational", play=True))
    assert "todd_talking" in out
    assert not _cmds(wire)


def test_scrape_new_passes_filters_and_flags_the_approximation(wire):
    out = asyncio.run(mcp_server.dj_scrape_new(max_minutes=40, channel="osp", limit=3))
    url = [c[1] for c in wire if c[0] == "GET"][-1]
    assert url.startswith("/api/library/scrape/new?") and "max_minutes=40" in url and "channel=osp" in url and "limit=3" in url
    assert "approximate" in out and "Trope Talk Hacking" in out and not _cmds(wire)  # read-only: nothing plays


def test_scrape_new_nothing(wire, monkeypatch):
    async def none(path):
        return []
    monkeypatch.setattr(mcp_server, "_get", none)
    assert asyncio.run(mcp_server.dj_scrape_new(max_minutes=15)) == "Nothing new on the Scrape list that fits 15 minutes."
