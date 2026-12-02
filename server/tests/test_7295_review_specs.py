"""#7295 review: the phone's set editor never overwrites a set and removes exactly one lane."""

import json

import pytest
from sqlalchemy import text

from audiplex.database import _migrate_create_dj_mix_specs
from audiplex.playback_bus import bus


@pytest.fixture
def specs(db_session):
    _migrate_create_dj_mix_specs(db_session.get_bind())
    bus.reset()
    yield db_session
    bus.reset()


def _spec(db, name, sources):
    db.execute(text("INSERT INTO dj_mix_specs (name, sources_json) VALUES (:n, :s)"),
               {"n": name, "s": json.dumps(sources)})
    db.commit()


def _sources(client, name):
    return client.get(f"/api/playback/mix-specs/{name}").json()["sources"]


def test_create_only_refuses_an_existing_name_any_case(client, specs):
    _spec(specs, "Ride Set", [{"kind": "bucket", "query": "a", "label": "a"}])
    r = client.post("/api/playback/mix-specs", json={"name": "ride set", "sources": [], "create_only": True})
    assert r.status_code == 409
    assert "Ride Set" in r.json()["detail"]
    assert _sources(client, "Ride Set") == [{"kind": "bucket", "query": "a", "label": "a"}]


def test_create_only_makes_a_new_set(client, specs):
    src = [{"kind": "bucket", "query": "b", "label": "bucket: b"}]
    r = client.post("/api/playback/mix-specs", json={"name": "fresh", "sources": src, "create_only": True})
    assert r.status_code == 200
    assert _sources(client, "fresh") == src


def test_create_only_refuses_a_slash(client, specs):
    r = client.post("/api/playback/mix-specs", json={"name": "rock/pop", "sources": [], "create_only": True})
    assert r.status_code == 400


def test_plain_create_still_replaces_for_the_desktop(client, specs):
    _spec(specs, "web", [{"kind": "bucket", "query": "a", "label": "a"}])
    r = client.post("/api/playback/mix-specs", json={"name": "web", "sources": []})
    assert r.status_code == 200
    assert _sources(client, "web") == []


def test_remove_exact_takes_one_lane_only(client, specs):
    lanes = [
        {"kind": "bucket", "query": "a", "label": "shared"},
        {"kind": "bucket", "query": "b", "label": "shared"},
        {"kind": "folder", "query": "a", "label": "other"},
    ]
    _spec(specs, "s", lanes)
    r = client.patch("/api/playback/mix-specs/s", json={"remove_exact": [lanes[0]]})
    assert r.status_code == 200
    assert _sources(client, "s") == lanes[1:]


def test_remove_exact_with_no_match_changes_nothing(client, specs):
    lanes = [{"kind": "bucket", "query": "a", "label": "a"}]
    _spec(specs, "s", lanes)
    r = client.patch("/api/playback/mix-specs/s", json={"remove_exact": [{"kind": "bucket", "query": "zz", "label": "a"}]})
    assert r.status_code == 200
    assert _sources(client, "s") == lanes


def test_remove_exact_tells_two_track_lanes_apart(client, specs):
    lanes = [
        {"kind": "tracks", "label": "picks", "ids": [1, 2]},
        {"kind": "tracks", "label": "picks", "ids": [3]},
    ]
    _spec(specs, "s", lanes)
    r = client.patch("/api/playback/mix-specs/s", json={"remove_exact": [lanes[1]]})
    assert r.status_code == 200
    assert _sources(client, "s") == lanes[:1]


def test_create_only_never_deletes_on_a_unique_clash(client, specs, monkeypatch):
    # The NOCASE pre-check passes (a racer inserted between), the UNIQUE index refuses: 409, row kept.
    _spec(specs, "Race", [{"kind": "bucket", "query": "a", "label": "a"}])
    from audiplex.routers import playback as pb
    real = pb.HTTPException
    calls = {"n": 0}
    orig_execute = specs.execute

    def execute(stmt, *a, **k):
        if "COLLATE NOCASE" in str(stmt) and calls["n"] == 0:
            calls["n"] += 1
            return orig_execute(text("SELECT name FROM dj_mix_specs WHERE 0"))
        return orig_execute(stmt, *a, **k)

    monkeypatch.setattr(specs, "execute", execute)
    r = client.post("/api/playback/mix-specs", json={"name": "Race", "sources": [], "create_only": True})
    assert r.status_code == 409 and real
    monkeypatch.undo()
    assert _sources(client, "Race") == [{"kind": "bucket", "query": "a", "label": "a"}]


def test_replan_leaves_a_manual_queue_alone(monkeypatch):
    from audiplex.dj_pool import get_pool
    pool = get_pool()
    monkeypatch.setattr(pool, "is_active", lambda: True)
    monkeypatch.setattr(bus, "get_state", lambda: {"track": {"id": 5}, "queue_origin": "manual"})
    assert bus.replan_pool("t") == {"replanned": False, "reason": "a manual queue is playing"}
