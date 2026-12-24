"""#8630: a quick start and stop must not finish a book, and an old place must not win.

The server half: a "finished" nobody checked is refused while the saved place is far from the
end, a time from a fast clock is cut back to now, and an overwritten place is kept in the log.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from audiplex import config, playback_bus
from audiplex.models import Favorite, PlaybackPosition, User

END = 3600.0  # sample_book's length


@pytest.fixture(autouse=True)
def owner_is_testuser(monkeypatch):
    settings = config.get_settings().model_copy(update={"dj_owner_username": "testuser"})
    monkeypatch.setattr(config, "get_settings", lambda: settings)


def _put(client, book, **body):
    return client.put(f"/api/progress/{book.id}", json=body)


def _get(client, book):
    return client.get(f"/api/progress/{book.id}").json()


def _iso(minutes=0.0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _diag(kind):
    path = playback_bus.DIAG_LOG_PATH
    if not path.exists():
        return []
    return [r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if r["kind"] == kind]


@pytest.mark.parametrize("stamp", [None, 0.0])
def test_false_finish_from_an_old_app_is_refused_and_logged(client, sample_book, stamp):
    """All Clear, 12/23 15:02: saved mid-book, "finished" at the end a moment after Play."""
    _put(client, sample_book, position_seconds=666.0, chapter_index=3)
    body = {"position_seconds": END, "chapter_index": 4, "is_finished": True}
    if stamp is not None:  # the old app's later push of the same row carries a time
        body["client_updated_at"] = _iso(stamp)
    r = _put(client, sample_book, **body)
    assert r.status_code == 409
    d = r.json()["detail"]
    # The shape the old app already takes over on a 409 (PlaybackPositionRepository.conflictSpot).
    assert (d["reason"], d["position_seconds"], d["chapter_index"], d["is_finished"]) == (
        "finish_far_from_end", 666.0, 3, False)
    assert d["updated_at"].endswith("Z")
    got = _get(client, sample_book)
    assert (got["position_seconds"], got["is_finished"]) == (666.0, False)
    assert [b["book_id"] for b in client.get("/api/progress").json()] == [sample_book.id]
    [line] = _diag("finish_refused")
    assert (line["book_id"], line["stored_seconds"]) == (sample_book.id, 666.0)


def test_a_refused_finish_keeps_want_to_read(client, db_session, sample_book):
    user = db_session.query(User).first()
    db_session.add(Favorite(entity_type="to_read", entity_key=str(sample_book.id), user_id=user.id))
    db_session.commit()
    _put(client, sample_book, position_seconds=666.0)
    _put(client, sample_book, position_seconds=END, is_finished=True)
    assert db_session.query(Favorite).count() == 1


def test_true_finish_from_an_old_app_still_lands(client, sample_book):
    """It saves every 30 s, so the stored place is close to the end by then."""
    _put(client, sample_book, position_seconds=END - 30)
    assert _put(client, sample_book, position_seconds=END, is_finished=True).status_code == 200
    assert _get(client, sample_book)["is_finished"] is True


@pytest.mark.parametrize("stamped", [False, True])
def test_confirmed_finish_lands_from_anywhere(client, sample_book, stamped):
    """Dragged to the end, or finished offline: the new apps and the web page say so."""
    _put(client, sample_book, position_seconds=666.0)
    body = {"position_seconds": END, "is_finished": True, "finish_confirmed": True}
    if stamped:
        body["client_updated_at"] = _iso()
    assert _put(client, sample_book, **body).status_code == 200
    assert _get(client, sample_book)["is_finished"] is True


def test_finish_with_no_saved_place_or_already_finished_is_accepted(client, sample_book):
    assert _put(client, sample_book, position_seconds=END, is_finished=True).status_code == 200
    assert _put(client, sample_book, position_seconds=END, is_finished=True).status_code == 200


@pytest.mark.parametrize("duration,stored,refused", [
    (547.0, 480.0, True),     # 67 s left of a short piece: 10% is 54.7 s
    (547.0, 495.0, False),
    (200.0, 150.0, True),     # never less than 45 s
    (200.0, 156.0, False),
    (85321.0, 85000.0, True),  # never more than 5 min
    (85321.0, 85022.0, False),
    (0.0, 10.0, False),       # length unknown: the server can't judge
])
def test_what_counts_as_far_from_the_end(client, db_session, sample_book, duration, stored, refused):
    sample_book.duration_seconds = duration
    db_session.commit()
    _put(client, sample_book, position_seconds=stored)
    r = _put(client, sample_book, position_seconds=duration, is_finished=True)
    assert r.status_code == (409 if refused else 200)


def test_going_back_on_purpose_lands(client, sample_book):
    _put(client, sample_book, position_seconds=3000.0, client_updated_at=_iso())
    assert _put(client, sample_book, position_seconds=12.0, client_updated_at=_iso()).status_code == 200
    assert _get(client, sample_book)["position_seconds"] == 12.0


def test_late_save_loses_to_a_newer_place(client, sample_book):
    sampled = _iso(-1)
    _put(client, sample_book, position_seconds=3000.0)
    assert _put(client, sample_book, position_seconds=2.0, client_updated_at=sampled).status_code == 409
    assert _get(client, sample_book)["position_seconds"] == 3000.0


def test_a_time_from_a_fast_clock_is_cut_back_to_now(client, db_session, sample_book):
    """The stored row is 5 min ahead of the server; a save stamped 10 min ahead must not beat it."""
    _put(client, sample_book, position_seconds=3000.0)
    row = db_session.query(PlaybackPosition).one()
    row.updated_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).replace(tzinfo=None)
    db_session.commit()
    r = _put(client, sample_book, position_seconds=2.0, client_updated_at=_iso(10))
    assert r.status_code == 409
    assert _get(client, sample_book)["position_seconds"] == 3000.0


def test_a_fast_clock_does_not_get_its_live_saves_refused(client, sample_book):
    for pos in (30.0, 60.0, 90.0):
        assert _put(client, sample_book, position_seconds=pos, client_updated_at=_iso(10)).status_code == 200
    stored = datetime.fromisoformat(_get(client, sample_book)["updated_at"])
    assert stored <= datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.mark.parametrize("stamped", [False, True])
def test_an_overwritten_place_is_logged_and_ordinary_listening_is_not(client, sample_book, stamped):
    extra = (lambda: {"client_updated_at": _iso()}) if stamped else dict
    _put(client, sample_book, position_seconds=1500.0, chapter_index=2)
    _put(client, sample_book, position_seconds=1530.0, chapter_index=2, **extra())
    assert _diag("place_overwritten") == []
    _put(client, sample_book, position_seconds=2.0, **extra())
    [line] = _diag("place_overwritten")
    assert (line["stored_seconds"], line["stored_chapter"], line["sent_seconds"]) == (1530.0, 2, 2.0)
    assert line["stored_at"]


def test_another_account_stays_out_of_the_log(client, sample_book, monkeypatch, caplog):
    settings = config.get_settings().model_copy(update={"dj_owner_username": "somebody-else"})
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    _put(client, sample_book, position_seconds=1500.0)
    assert _put(client, sample_book, position_seconds=END, is_finished=True).status_code == 409
    _put(client, sample_book, position_seconds=2.0)
    assert _diag("finish_refused") == _diag("place_overwritten") == []
    assert "place_overwritten" not in caplog.text and "finish_refused" not in caplog.text


def test_two_unsent_places_end_on_the_newer_one_whichever_arrives_first(client, db_session, sample_book):
    """Both apps were offline; the older place is sent first and must not become the newest."""
    _put(client, sample_book, position_seconds=100.0)
    row = db_session.query(PlaybackPosition).one()
    row.updated_at = (datetime.now(timezone.utc) - timedelta(minutes=60)).replace(tzinfo=None)
    db_session.commit()
    assert _put(client, sample_book, position_seconds=200.0, client_updated_at=_iso(-40)).status_code == 200
    assert _put(client, sample_book, position_seconds=900.0, client_updated_at=_iso(-20)).status_code == 200
    assert _put(client, sample_book, position_seconds=300.0, client_updated_at=_iso(-30)).status_code == 409
    assert _get(client, sample_book)["position_seconds"] == 900.0


def test_the_answer_carries_the_servers_clock(client, sample_book):
    for body in (_put(client, sample_book, position_seconds=100.0).json(), _get(client, sample_book)):
        said = datetime.fromisoformat(body["server_now"].replace("Z", "+00:00"))
        assert abs((datetime.now(timezone.utc) - said).total_seconds()) < 10
