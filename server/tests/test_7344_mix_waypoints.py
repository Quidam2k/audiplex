"""#7344: jump-to markers in /web mix review, read from the #7246 sidecar."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from audiplex.auth import get_current_user
from audiplex.database import get_db
from audiplex.models import Track, User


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


@pytest.fixture
def mix(db_session, sample_album, tmp_path):
    f = tmp_path / "Man & Machine v5.mp3"
    f.write_bytes(b"\0")
    t = Track(title="Man & Machine v5", album_id=sample_album.id, artist_id=sample_album.artist_id,
              duration_seconds=7927.0, file_path=str(f), file_size=1)
    db_session.add(t)
    db_session.commit()
    db_session.refresh(t)
    return t


def _sidecar(track, body):
    from pathlib import Path
    p = Path(track.file_path).with_name("Man & Machine v5.waypoints.json")
    p.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    return p


def _get(client, track_id):
    return client.get(f"/api/mix-waypoints?track_id={track_id}")


def test_sidecar_read_sorted_and_extra_fields_tolerated(client, mix):
    _sidecar(mix, {
        "name": "man-and-machine-v5", "title": "Man & Machine (v5)", "total_s": 7927.29,
        "rules": "clip: 1 s before the voice; handoff: 5 s before the transition starts",
        "new_top_level_field": [1, 2],
        "waypoints": [
            {"t_s": 318.0, "at_s": 323.0, "kind": "handoff", "ref": "seam0",
             "label": "BSG -> Welcome to the Machine", "gain_db": -3},
            {"t_s": 11.0, "at_s": 12.0, "kind": "clip", "ref": "k01", "label": "Klara and the Sun"},
            {"t_s": 36, "at_s": 37, "kind": "bridge", "ref": "x", "label": "a new kind"},
        ]})
    r = _get(client, mix.id)
    assert r.status_code == 200
    w = r.json()["waypoints"]
    assert [x["ref"] for x in w] == ["k01", "x", "seam0"]
    assert w[0] == {"t_s": 11.0, "at_s": 12.0, "kind": "clip", "ref": "k01", "label": "Klara and the Sun"}
    assert w[1]["kind"] == "other"           # an unknown kind still shows, as a plain marker
    assert w[2]["kind"] == "handoff" and "gain_db" not in w[2]


def test_bad_entries_skipped_one_missing_time_filled(client, mix):
    _sidecar(mix, {"waypoints": [
        "junk", {"kind": "clip"}, {"t_s": -4, "kind": "clip"}, {"t_s": "12"},
        {"at_s": 50, "kind": "clip", "label": None},
        {"t_s": float("nan")} if False else {"t_s": True},
        {"t_s": 20.0, "kind": "handoff"},
    ]})
    w = _get(client, mix.id).json()["waypoints"]
    assert [(x["t_s"], x["at_s"], x["kind"], x["label"]) for x in w] == [
        (20.0, 20.0, "handoff", ""), (50.0, 50.0, "clip", "")]


def test_no_sidecar_is_an_empty_list(client, mix):
    r = _get(client, mix.id)
    assert r.status_code == 200 and r.json() == {"track_id": mix.id, "waypoints": []}


@pytest.mark.parametrize("body", ["{not json", "[]", '{"waypoints": "nope"}', '"x"'])
def test_corrupt_or_odd_sidecar_is_an_empty_list(client, mix, body):
    _sidecar(mix, body)
    assert _get(client, mix.id).json()["waypoints"] == []


@pytest.mark.parametrize("body", [
    '{"waypoints": [{"t_s": 1' + "0" * 400 + '}]}',     # float() overflows
    "[" * 100_000 + "]" * 100_000,                       # nesting too deep
], ids=["overflow", "deep"])
def test_hostile_json_is_an_empty_list_not_a_500(client, mix, body):
    r = _get(client, mix.id)  # warm
    _sidecar(mix, body)
    r = _get(client, mix.id)
    assert r.status_code == 200 and r.json()["waypoints"] == []


def test_lone_surrogate_label_is_replaced_not_a_500(client, mix):
    _sidecar(mix, '{"waypoints": [{"t_s": 3, "kind": "clip", "label": "a\\ud800b", "ref": "\\udfff"}]}')
    r = _get(client, mix.id)
    assert r.status_code == 200
    w = r.json()["waypoints"][0]
    assert w["label"].startswith("a") and w["label"].endswith("b")


def test_oversized_sidecar_and_marker_cap(client, mix):
    from audiplex.routers import mix_waypoints
    _sidecar(mix, {"waypoints": [{"t_s": k} for k in range(mix_waypoints.MAX_WAYPOINTS + 500)]})
    assert len(_get(client, mix.id).json()["waypoints"]) == mix_waypoints.MAX_WAYPOINTS
    _sidecar(mix, '{"waypoints": [], "pad": "' + "x" * (mix_waypoints.MAX_SIDECAR_BYTES + 10) + '"}')
    assert _get(client, mix.id).json()["waypoints"] == []


def test_bare_list_sidecar_accepted(client, mix):
    _sidecar(mix, [{"t_s": 5, "at_s": 6, "kind": "clip", "label": "a"}])
    assert [x["label"] for x in _get(client, mix.id).json()["waypoints"]] == ["a"]


def test_unknown_track_404_and_fake_path_empty(client, sample_track):
    assert _get(client, 999_999).status_code == 404
    assert _get(client, sample_track.id).json()["waypoints"] == []  # its file does not exist


def test_path_comes_only_from_the_track(client, mix, tmp_path):
    (tmp_path / "evil.waypoints.json").write_text(json.dumps({"waypoints": [{"t_s": 1}]}), encoding="utf-8")
    r = client.get(f"/api/mix-waypoints?track_id={mix.id}&path={tmp_path / 'evil.mp3'}")
    assert r.json()["waypoints"] == []


def test_route_needs_auth():
    from audiplex.routers import mix_waypoints
    app = FastAPI()
    app.include_router(mix_waypoints.router)
    assert TestClient(app).get("/api/mix-waypoints?track_id=1").status_code == 401


def test_main_app_mounts_it():
    from audiplex.main import app
    assert any(getattr(r, "path", "") == "/api/mix-waypoints" for r in app.routes)


def test_7639_dur_s_passed_through_when_usable(client, mix):  # #7639
    _sidecar(mix, {"waypoints": [
        {"t_s": 11.0, "at_s": 12.0, "kind": "clip", "ref": "k01", "dur_s": 16.94},
        {"t_s": 318.0, "at_s": 323.0, "kind": "handoff", "ref": "seam0", "dur_s": 438},
        {"t_s": 400.0, "kind": "clip", "ref": "bad", "dur_s": "12"},
        {"t_s": 500.0, "kind": "clip", "ref": "neg", "dur_s": -3},
        {"t_s": 600.0, "kind": "clip", "ref": "zero", "dur_s": 0},
    ]})
    w = {x["ref"]: x for x in _get(client, mix.id).json()["waypoints"]}
    assert w["k01"]["dur_s"] == 16.94 and w["seam0"]["dur_s"] == 438.0
    assert all("dur_s" not in w[r] for r in ("bad", "neg", "zero"))  # no usable length: the page falls back to the gap
