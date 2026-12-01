"""Start a saved set from the phone's Sets tab (#7082)."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from audiplex import playback_bus, ride_fallback
from audiplex.database import _migrate_create_dj_mix_specs
from audiplex.models import Album, Artist, Track
from audiplex.playback_bus import bus
from audiplex.routers import playback

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex_mcp import buckets  # noqa: E402


def _track(db, title, folder="/music/sets/lp"):
    art = db.query(Artist).filter(Artist.name == "Band").first()
    if art is None:
        art = Artist(name="Band")
        db.add(art)
        db.flush()
    alb = db.query(Album).filter(Album.folder_path == folder).first()
    if alb is None:
        alb = Album(title=folder.rsplit("/", 1)[-1], artist_id=art.id, genre="Rock",
                    folder_path=folder)
        db.add(alb)
        db.flush()
    track = Track(
        title=title, album_id=alb.id, artist_id=art.id, disc_number=1,
        track_number=db.query(Track).count() + 1, duration_seconds=200.0,
        file_path=f"{folder}/{title}.mp3",
    )
    db.add(track)
    db.commit()
    return track.id


def _commands(kind):
    return [rec for rec in bus._commands.values() if rec.type == kind]


def _spec(db, name, sources):
    db.execute(
        text("INSERT INTO dj_mix_specs (name, sources_json) VALUES (:n, :s)"),
        {"n": name, "s": json.dumps(sources)},
    )
    db.commit()


@pytest.fixture
def sets(db_session, tmp_path, monkeypatch):
    class _NoClose:
        def __init__(self, session):
            self._s = session

        def __getattr__(self, key):
            return getattr(self._s, key)

        def close(self):
            pass

    monkeypatch.setattr(playback_bus, "_pool_session", lambda: _NoClose(db_session))
    _migrate_create_dj_mix_specs(db_session.get_bind())
    monkeypatch.setenv("DJ_BUCKETS_DB", str(tmp_path / "buckets.db"))
    monkeypatch.setattr(playback.stop_controller, "latch_active", lambda now: False)
    monkeypatch.setattr(playback.stop_controller, "latch", None)
    from audiplex.routers import music
    monkeypatch.setattr(music, "get_music_roots", lambda: ["/music"])
    bus.reset()
    fast = [_track(db_session, f"fast{i}", "/music/sets/faster/lp") for i in range(3)]
    road = [_track(db_session, f"road{i}") for i in range(3)]
    buckets.save_bucket("on the road", tracks=road)
    try:
        yield {"faster": set(fast), "road": set(road), "db": db_session}
    finally:
        bus.reset()


def test_start_set_plays_its_lanes_and_names_the_skipped_one(client, sets):
    _spec(sets["db"], "phone-set", [
        {"kind": "folder_match", "query": "faster", "label": "faster"},
        {"kind": "bucket", "query": "on the road", "label": "road"},
        {"kind": "genre", "query": "jazz", "label": "unsupported"},
    ])
    response = client.post("/api/playback/mix-specs/phone-set/start")
    assert response.status_code == 200
    body = response.json()
    assert body["started"] is True
    assert body["lanes"] == {"faster": 3, "road": 3}
    assert len(body["skipped"]) == 1 and body["skipped"][0].startswith("unsupported:")
    assert "can't be started from the phone yet" in body["skipped"][0]
    assert body["message"].startswith("Skipped 1 lane:")
    assert not _commands("announce")
    picks = _commands("play_now")[0].payload["track_ids"]
    assert picks and set(picks) <= sets["faster"] | sets["road"]


def test_unknown_set_is_404(client, sets):
    response = client.post("/api/playback/mix-specs/nope/start")
    assert response.status_code == 404
    assert not bus._commands


def test_stop_latch_is_respected(client, sets, monkeypatch):
    _spec(sets["db"], "phone-set", [{"kind": "bucket", "query": "on the road", "label": "road"}])
    monkeypatch.setattr(playback.stop_controller, "latch_active", lambda now: True)
    monkeypatch.setattr(playback.stop_controller, "latch", {"reason": "test stop"})
    response = client.post("/api/playback/mix-specs/phone-set/start")
    assert response.status_code == 409
    assert "test stop" in response.json()["detail"]
    assert not bus._commands


def test_set_with_nothing_resolvable_is_refused(client, sets):
    _spec(sets["db"], "empty-set", [
        {"kind": "folder_match", "query": "no-such-folder", "label": "nothing"},
    ])
    response = client.post("/api/playback/mix-specs/empty-set/start")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail.startswith("Nothing in 'empty-set' could be started")
    assert "nothing: no tracks" in detail
    assert not bus._commands


def test_start_replaces_music_that_is_already_playing(client, sets):
    _spec(sets["db"], "phone-set", [{"kind": "bucket", "query": "on the road", "label": "road"}])
    tid = next(iter(sets["road"]))
    bus.set_state({"playing": True, "track": {"id": tid, "title": "x"},
                   "queue_index": 0, "queue": [{"index": 0, "id": tid}]})
    response = client.post("/api/playback/mix-specs/phone-set/start")
    assert response.status_code == 200
    assert response.json()["started"] is True
    assert _commands("play_now")
