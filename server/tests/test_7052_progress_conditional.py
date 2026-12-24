# #7052 P3: a stamped progress write is one conditional UPDATE; a refused one returns the
# server's whole row (position, chapter, finished) and changes nothing.
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from audiplex.models import PlaybackPosition


def _stamp(dt):
    return dt.isoformat()


def test_refused_stamped_write_returns_full_row_and_keeps_server(client, db_engine, sample_book):
    client.put(f"/api/progress/{sample_book.id}",
               json={"position_seconds": 500, "chapter_index": 4, "is_finished": True})
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    r = client.put(f"/api/progress/{sample_book.id}", json={
        "position_seconds": 10, "chapter_index": 0, "client_updated_at": _stamp(old)})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert (d["position_seconds"], d["chapter_index"], d["is_finished"]) == (500, 4, True)
    got = client.get(f"/api/progress/{sample_book.id}").json()
    assert (got["position_seconds"], got["chapter_index"], got["is_finished"]) == (500, 4, True)


def test_row_made_newer_after_the_read_still_wins(client, db_engine, sample_book):
    """The newer row is committed directly in the DB (as a concurrent writer would): the
    stamped write's condition is evaluated in the UPDATE itself, so it is refused."""
    client.put(f"/api/progress/{sample_book.id}", json={"position_seconds": 500})
    S = sessionmaker(bind=db_engine)
    with S() as s:
        s.execute(update(PlaybackPosition).values(
            position_seconds=777, updated_at=datetime(2099, 1, 1)))
        s.commit()
    r = client.put(f"/api/progress/{sample_book.id}", json={
        "position_seconds": 10, "client_updated_at": _stamp(datetime.now(timezone.utc))})
    assert r.status_code == 409
    assert client.get(f"/api/progress/{sample_book.id}").json()["position_seconds"] == 777


def test_newer_stamped_write_lands(client, db_engine, sample_book):
    client.put(f"/api/progress/{sample_book.id}", json={"position_seconds": 500})
    new = datetime.now(timezone.utc) + timedelta(seconds=2)
    r = client.put(f"/api/progress/{sample_book.id}", json={
        "position_seconds": 650, "chapter_index": 2, "is_finished": True, "finish_confirmed": True,
        "client_updated_at": _stamp(new)})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/progress/{sample_book.id}").json()
    assert (got["position_seconds"], got["chapter_index"], got["is_finished"]) == (650, 2, True)
