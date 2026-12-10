"""#7649: GET /api/mix-waypoints/mixes lists the mixes /web can review, newest first."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex.models import MixNote, MixRegion, Track, User


@pytest.fixture
def client(db_engine, db_session):
    from audiplex.routers import mix_waypoints

    TestSession = sessionmaker(bind=db_engine)
    app = FastAPI()
    app.include_router(mix_waypoints.router)

    def override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: db_session.query(User).first()
    return TestClient(app)


def _track(db, album, path, title, added):
    t = Track(title=title, album_id=album.id, artist_id=album.artist_id, duration_seconds=7000.0,
              file_path=str(path), file_size=1, added_at=added)
    db.add(t)
    db.commit()
    db.refresh(t)
    return t


def test_mixtapes_folder_newest_first_with_counts(client, db_session, sample_album, tmp_path):
    folder = tmp_path / "Pumpkin Spice" / "Mixtapes"
    folder.mkdir(parents=True)
    now = datetime(2026, 12, 9, 4, 0)
    v6 = _track(db_session, sample_album, folder / "Man & Machine v6.mp3", "Man & Machine v6", now - timedelta(hours=4))
    v7 = _track(db_session, sample_album, folder / "Man & Machine v7.mp3", "Man & Machine (v7)", now)
    (folder / "Man & Machine v7.waypoints.json").write_text('{"waypoints": []}', encoding="utf-8")
    _track(db_session, sample_album, tmp_path / "Rock" / "Panama.mp3", "Panama", now + timedelta(days=1))
    user = db_session.query(User).first()
    db_session.add(MixNote(user_id=user.id, track_id=v6.id, position_ms=1000, audio_file="a.webm", mime="audio/webm"))
    db_session.add(MixRegion(user_id=user.id, track_id=v6.id, start_ms=0, end_ms=5000))
    db_session.commit()

    r = client.get("/api/mix-waypoints/mixes")
    assert r.status_code == 200
    mixes = r.json()["mixes"]
    assert [m["track_id"] for m in mixes] == [v7.id, v6.id]  # the song outside Mixtapes is not a mix
    assert mixes[0]["title"] == "Man & Machine (v7)"
    assert mixes[0]["has_waypoints"] is True and mixes[1]["has_waypoints"] is False
    assert (mixes[1]["note_count"], mixes[1]["region_count"]) == (1, 1)
    assert (mixes[0]["note_count"], mixes[0]["region_count"]) == (0, 0)


def test_noted_track_outside_mixtapes_counts_and_word_in_title_does_not(client, db_session, sample_album, tmp_path):
    other = _track(db_session, sample_album, tmp_path / "Mixes" / "Ride mix.mp3", "Ride mix", datetime(2026, 12, 1))
    _track(db_session, sample_album, tmp_path / "Pop" / "My Mixtapes Song.mp3", "My Mixtapes Song", datetime(2026, 12, 2))
    user = db_session.query(User).first()
    db_session.add(MixNote(user_id=user.id, track_id=other.id, position_ms=0, audio_file="b.webm", mime="audio/webm"))
    db_session.commit()

    mixes = client.get("/api/mix-waypoints/mixes").json()["mixes"]
    assert [m["track_id"] for m in mixes] == [other.id]


def test_another_users_notes_do_not_list_or_count(client, db_session, sample_album, tmp_path):
    t = _track(db_session, sample_album, tmp_path / "x" / "Theirs.mp3", "Theirs", datetime(2026, 12, 1))
    me = db_session.query(User).first()
    other = User(username="someone-else", password_hash="x", display_name="Someone")
    db_session.add(other)
    db_session.commit()
    assert other.id != me.id
    db_session.add(MixNote(user_id=other.id, track_id=t.id, position_ms=0, audio_file="c.webm", mime="audio/webm"))
    db_session.commit()

    assert client.get("/api/mix-waypoints/mixes").json()["mixes"] == []


def test_empty_library(client):
    r = client.get("/api/mix-waypoints/mixes")
    assert r.status_code == 200 and r.json() == {"mixes": []}
