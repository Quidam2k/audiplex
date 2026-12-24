"""Regression tests for audiobook chapter lookup and owner bookmarks (#7836)."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends
from sqlalchemy.orm import Session

from audiplex.auth import get_current_user, hash_password
from audiplex.database import get_db
from audiplex.models import PlaybackPosition, User
from audiplex.playback_bus import bus
from audiplex.routers import playback

BOOK_POSITION = "/api/playback/book-position"


@pytest.fixture(autouse=True)
def owner_is_testuser(monkeypatch):
    s = playback.get_settings().model_copy(update={"dj_owner_username": "testuser"})
    monkeypatch.setattr(playback, "get_settings", lambda: s)
    bus.reset()
    yield
    bus.reset()


@pytest.fixture
def dj_agent(client, db_session, monkeypatch):
    user = User(
        username="dj-agent",
        password_hash=hash_password("testpass"),
        display_name="DJ Agent",
        is_admin=False,
    )
    db_session.add(user)
    db_session.commit()
    user_id = user.id

    def override_get_current_user(db: Session = Depends(get_db)):
        return db.query(User).filter_by(id=user_id).one()

    monkeypatch.setitem(
        client.app.dependency_overrides, get_current_user, override_get_current_user
    )
    return user_id


@pytest.fixture
def device_book(sample_book):
    bus.set_state({
        "playing": True,
        "position_ms": 1_500_000,
        "book": {"id": sample_book.id, "title": "Test Book"},
    })
    return sample_book


def _owner_id(db):
    return db.query(User).filter_by(username="testuser").one().id


def _bookmark(db, book, is_finished=False):
    row = PlaybackPosition(
        user_id=_owner_id(db),
        book_id=book.id,
        position_seconds=750.0,
        chapter_index=1,
        is_finished=is_finished,
        updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(row)
    db.commit()
    return row


def _position_payload(minutes_ago=0):
    timestamp = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return {
        "position_seconds": 1500.0,
        "client_updated_at": timestamp.isoformat().replace("+00:00", "Z"),
    }


def test_pause_book_derives_missing_chapter(client, db_session, device_book):
    response = client.post("/api/playback/pause-book")
    assert response.status_code == 200
    assert response.json()["chapter_index"] == 2
    row = db_session.query(PlaybackPosition).filter_by(
        user_id=_owner_id(db_session), book_id=device_book.id
    ).one()
    assert row.chapter_index == 2
    assert row.position_seconds == 1500.0


def test_device_book_position_derives_missing_chapter(client, device_book):
    response = client.get(BOOK_POSITION)
    assert response.status_code == 200
    assert response.json()["chapter_index"] == 2


def test_dj_agent_writes_and_reads_owner_position(client, db_session, sample_book, dj_agent):
    path = f"{BOOK_POSITION}/{sample_book.id}"
    response = client.put(path, json=_position_payload())
    assert response.status_code == 200
    saved = response.json()
    assert saved["owner"] == "testuser"
    assert saved["position_seconds"] == 1500.0
    assert saved["chapter_index"] == 2

    positions = db_session.query(PlaybackPosition)
    row = positions.filter_by(user_id=_owner_id(db_session), book_id=sample_book.id).one()
    assert row.position_seconds == 1500.0
    assert row.chapter_index == 2
    assert positions.filter_by(user_id=dj_agent).one_or_none() is None

    response = client.get(path)
    assert response.status_code == 200
    assert response.json() == saved


def test_dj_agent_cannot_overwrite_newer_owner_position(client, db_session, sample_book, dj_agent):
    row = _bookmark(db_session, sample_book)
    updated_at = row.updated_at
    response = client.put(f"{BOOK_POSITION}/{sample_book.id}", json=_position_payload(10))
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "stale"
    db_session.refresh(row)
    assert row.position_seconds == 750.0
    assert row.chapter_index == 1
    assert row.updated_at == updated_at
    assert row.is_finished is False


def test_a_place_set_in_a_finished_book_opens_it_again(client, db_session, sample_book, dj_agent):
    """#8630: Play starts a finished book at 0:00, so a kept mark would lose the place just set."""
    row = _bookmark(db_session, sample_book, is_finished=True)
    response = client.put(f"{BOOK_POSITION}/{sample_book.id}", json=_position_payload())
    assert response.status_code == 200
    db_session.refresh(row)
    assert row.position_seconds == 1500.0
    assert row.chapter_index == 2
    assert row.is_finished is False


@pytest.mark.parametrize("finished", [True, False])
@pytest.mark.parametrize("seconds", [3596.0, 3600.0])
def test_a_place_set_at_the_very_end_leaves_the_mark_alone(client, db_session, sample_book, dj_agent, seconds, finished):
    """#8630: the test book is 3600 s long."""
    row = _bookmark(db_session, sample_book, is_finished=finished)
    payload = {**_position_payload(), "position_seconds": seconds}
    assert client.put(f"{BOOK_POSITION}/{sample_book.id}", json=payload).status_code == 200
    db_session.refresh(row)
    assert (row.position_seconds, row.is_finished) == (seconds, finished)


def test_a_refused_place_leaves_a_finished_book_finished(client, db_session, sample_book, dj_agent):
    """#8630: a place older than the stored row changes nothing, the mark included."""
    row = _bookmark(db_session, sample_book, is_finished=True)
    assert client.put(f"{BOOK_POSITION}/{sample_book.id}", json=_position_payload(10)).status_code == 409
    db_session.refresh(row)
    assert (row.position_seconds, row.is_finished) == (750.0, True)


def test_owner_book_position_refuses_non_allowlisted_user(client, db_session, sample_book):
    path = f"{BOOK_POSITION}/{sample_book.id}"
    assert client.put(path, json=_position_payload()).status_code == 403
    assert client.get(path).status_code == 403
    assert db_session.query(PlaybackPosition).count() == 0


def test_dj_agent_owner_position_validation(client, sample_book, dj_agent):
    path = f"{BOOK_POSITION}/{sample_book.id}"
    payload = _position_payload()
    for invalid in (
        {**payload, "position_seconds": -1},
        {**payload, "position_seconds": "abc"},
        {"position_seconds": 1500.0},
    ):
        assert client.put(path, json=invalid).status_code == 422

    assert client.put(f"{BOOK_POSITION}/{sample_book.id + 1}", json=payload).status_code == 404


def test_phone_state_report_without_chapter_still_derives_it(client, db_session, sample_book):  # #7836 Codex P1
    report = {"playing": True, "position_ms": 1_500_000, "book": {"id": sample_book.id, "title": "Test Book"}}
    assert client.post("/api/playback/state", json=report).status_code == 200
    assert client.get(BOOK_POSITION).json()["chapter_index"] == 2
    assert client.post("/api/playback/pause-book").json()["chapter_index"] == 2


def test_first_bookmark_race_is_stale_not_500(client, db_session, sample_book, dj_agent, monkeypatch):  # #7836 Codex P2
    _bookmark(db_session, sample_book)  # the owner saved after the DJ looked
    real = playback._owner_position_row
    calls = []

    def looked_before_owner_saved(db, book_id):
        owner, row = real(db, book_id)
        calls.append(1)
        return (owner, None) if len(calls) == 1 else (owner, row)

    monkeypatch.setattr(playback, "_owner_position_row", looked_before_owner_saved)
    response = client.put(f"{BOOK_POSITION}/{sample_book.id}", json=_position_payload(10))
    assert response.status_code == 409


def test_overflowing_values_are_422(client, sample_book, dj_agent):  # #7836 Codex P3
    path = f"{BOOK_POSITION}/{sample_book.id}"
    assert client.put(path, json={"position_seconds": 10**400, "client_updated_at": "2026-12-12T00:00:00Z"}).status_code == 422
    assert client.put(path, json={"position_seconds": 1.0, "client_updated_at": "0001-01-01T00:00:00+14:00"}).status_code == 422


def test_a_time_from_a_fast_clock_is_cut_back_to_now(client, db_session, sample_book, dj_agent):
    """#8630: a row 5 min ahead of the server is not beaten by a stamp 10 min ahead."""
    row = _bookmark(db_session, sample_book)
    row.updated_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).replace(tzinfo=None)
    db_session.commit()
    response = client.put(f"{BOOK_POSITION}/{sample_book.id}", json=_position_payload(-10))
    assert response.status_code == 409
