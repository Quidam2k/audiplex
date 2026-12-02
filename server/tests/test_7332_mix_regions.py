"""#7332: spans marked over a mix in /web review ("room for more spoken word")."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from audiplex.auth import get_current_user, hash_password
from audiplex.database import get_db
from audiplex.models import MixRegion, User
from audiplex.routers import mix_regions, web


@pytest.fixture
def users(db_session):
    """testuser (admin, id 1) comes from conftest; add a plain user."""
    db_session.add(User(username="jess", password_hash=hash_password("x"), display_name="jess", is_admin=False))
    db_session.commit()
    return {u.username: u.id for u in db_session.query(User).all()}


@pytest.fixture
def as_user(db_engine, users):
    TestSession = sessionmaker(bind=db_engine)

    def make(name):
        app = FastAPI()
        app.include_router(mix_regions.router)

        def override_get_db():
            s = TestSession()
            try:
                yield s
            finally:
                s.close()

        def override_user(db: Session = Depends(get_db)):
            return db.query(User).filter(User.username == name).first()

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = override_user
        return TestClient(app)

    return make


def _post(c, track_id, start, end, **kw):
    return c.post("/api/mix-regions", json={"track_id": track_id, "start_ms": start, "end_ms": end, **kw})


def test_create_list_sorted_with_timecodes(as_user, sample_track):
    me = as_user("testuser")
    b = _post(me, sample_track.id, 120_000, 150_000)
    a = _post(me, sample_track.id, 10_000, 25_500, label="after the intro")
    assert b.status_code == 201 and a.status_code == 201
    assert a.json()["kind"] == "spoken_word_room"
    got = me.get(f"/api/mix-regions?track_id={sample_track.id}").json()["regions"]
    assert [(r["start"], r["end"], r["label"]) for r in got] == [
        ("0:10", "0:25", "after the intro"), ("2:00", "2:30", None)]


@pytest.mark.parametrize("start,end", [(5_000, 6_000), (5_000, 5_000), (9_000, 2_000)])
def test_too_short_or_backwards_refused(as_user, sample_track, start, end):
    assert _post(as_user("testuser"), sample_track.id, start, end).status_code == 422


def test_past_end_refused_with_small_slack(as_user, sample_track):
    me = as_user("testuser")  # sample_track is 240 s
    assert _post(me, sample_track.id, 230_000, 241_500).status_code == 201  # decoded length can run a bit long
    assert _post(me, sample_track.id, 230_000, 250_000).status_code == 422


def test_bad_kind_negative_and_unknown_track(as_user, sample_track):
    me = as_user("testuser")
    assert _post(me, sample_track.id, 0, 5_000, kind="music").status_code == 422
    assert _post(me, sample_track.id, -1, 5_000).status_code == 422
    assert _post(me, 999_999, 0, 5_000).status_code == 404


def test_resize_move_relabel(as_user, sample_track):
    me = as_user("testuser")
    r = _post(me, sample_track.id, 10_000, 20_000, label="x").json()
    u = me.put(f"/api/mix-regions/{r['id']}", json={"end_ms": 40_000})
    assert u.status_code == 200 and (u.json()["start_ms"], u.json()["end_ms"], u.json()["label"]) == (10_000, 40_000, "x")
    u = me.put(f"/api/mix-regions/{r['id']}", json={"start_ms": 60_000, "end_ms": 90_000, "label": None})
    assert (u.json()["start_ms"], u.json()["end_ms"], u.json()["label"]) == (60_000, 90_000, None)
    # a resize that collapses the span is refused and changes nothing
    assert me.put(f"/api/mix-regions/{r['id']}", json={"end_ms": 61_000}).status_code == 422
    assert me.get(f"/api/mix-regions?track_id={sample_track.id}").json()["regions"][0]["end_ms"] == 90_000


def test_other_user_cannot_see_edit_or_delete(as_user, sample_track, db_session):
    r = _post(as_user("testuser"), sample_track.id, 0, 10_000).json()
    jess = as_user("jess")
    assert jess.get(f"/api/mix-regions?track_id={sample_track.id}").json()["regions"] == []
    assert jess.put(f"/api/mix-regions/{r['id']}", json={"end_ms": 20_000}).status_code == 404
    assert jess.delete(f"/api/mix-regions/{r['id']}").status_code == 404
    assert as_user("testuser").delete(f"/api/mix-regions/{r['id']}").status_code == 204
    assert db_session.query(MixRegion).count() == 0


def test_routes_need_auth():
    app = FastAPI()
    app.include_router(mix_regions.router)
    c = TestClient(app)
    assert c.get("/api/mix-regions?track_id=1").status_code == 401
    assert c.post("/api/mix-regions", json={"track_id": 1, "start_ms": 0, "end_ms": 5000}).status_code == 401


def test_main_app_mounts_the_router():
    from audiplex.main import app
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/mix-regions" in paths and "/api/mix-regions/{region_id}" in paths


def test_review_page_has_the_span_layer_and_keys():
    app = FastAPI()
    app.include_router(web.router)
    c = TestClient(app)
    html = c.get("/web/").text
    for needed in ('id="rv-regions"', 'id="rv-spots"', 'id="rv-mark"'):
        assert needed in html
    js = c.get("/web/review.js").text
    assert "/api/mix-regions" in js
    assert "e.ctrlKey || e.metaKey || e.altKey" in js  # Ctrl+R must still reload
