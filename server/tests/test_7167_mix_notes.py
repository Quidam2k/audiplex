"""#7167: timecoded voice notes from /web mix review, and the review page wiring."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from audiplex.auth import get_current_user, hash_password
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.models import MixNote, User
from audiplex.routers import mix_notes, web

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64  # bytes are stored as-is; content is not parsed


@pytest.fixture
def notes_dir(tmp_path, monkeypatch):
    d = tmp_path / "mix_notes"
    monkeypatch.setattr(get_settings(), "mix_notes_dir", str(d))
    return d


@pytest.fixture
def users(db_session):
    """testuser (admin, id 1) comes from conftest; add a plain user and the service account."""
    for name, admin in (("jess", False), ("dj-agent", False)):
        db_session.add(User(username=name, password_hash=hash_password("x"), display_name=name, is_admin=admin))
    db_session.commit()
    return {u.username: u.id for u in db_session.query(User).all()}


@pytest.fixture
def as_user(db_engine, users, notes_dir):
    """as_user(name) -> a TestClient authenticated as that user."""
    TestSession = sessionmaker(bind=db_engine)
    clients = []

    def make(name):
        app = FastAPI()
        app.include_router(mix_notes.router)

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
        c = TestClient(app)
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.close()


def _post(client, track_id, pos=2775000, mime="audio/webm;codecs=opus", data=WEBM, dur=1800):
    return client.post("/api/mix-notes",
                       data={"track_id": str(track_id), "position_ms": str(pos), "duration_ms": str(dur)},
                       files={"audio": ("note.webm", data, mime)})


def test_post_list_and_audio_roundtrip(as_user, sample_track, notes_dir):
    owner = as_user("testuser")
    r = _post(owner, sample_track.id)
    assert r.status_code == 201, r.text
    note = r.json()
    assert note["timecode"] == "46:15"
    assert note["transcript_status"] == "pending"
    assert note["created_at"].endswith("+00:00")
    files = list(notes_dir.iterdir())
    assert len(files) == 1 and files[0].suffix == ".webm"
    listed = owner.get(f"/api/mix-notes?track_id={sample_track.id}").json()["notes"]
    assert [n["id"] for n in listed] == [note["id"]]
    audio = owner.get(f"/api/mix-notes/{note['id']}/audio")
    assert audio.status_code == 200 and audio.content == WEBM
    assert audio.headers["content-type"].startswith("audio/webm")


def test_notes_sorted_by_position_and_hour_timecode(as_user, sample_track):
    owner = as_user("testuser")
    _post(owner, sample_track.id, pos=5000000)
    _post(owner, sample_track.id, pos=1000)
    listed = owner.get(f"/api/mix-notes?track_id={sample_track.id}").json()["notes"]
    assert [n["timecode"] for n in listed] == ["0:01", "1:23:20"]


@pytest.mark.parametrize("kwargs,status", [
    ({"mime": "text/plain"}, 415),
    ({"mime": "video/webm"}, 415),
    ({"pos": -1}, 422),
    ({"data": b""}, 400),
])
def test_post_rejects_bad_input(as_user, sample_track, notes_dir, kwargs, status):
    r = _post(as_user("testuser"), sample_track.id, **kwargs)
    assert r.status_code == status
    assert not notes_dir.exists() or not list(notes_dir.iterdir())


def test_post_unknown_track_404(as_user):
    assert _post(as_user("testuser"), 999999).status_code == 404


def test_post_too_large_413(as_user, sample_track, monkeypatch):
    monkeypatch.setattr(mix_notes, "MAX_BYTES", 100)
    assert _post(as_user("testuser"), sample_track.id, data=b"x" * 101).status_code == 413


def test_other_user_cannot_see_list_hear_or_delete(as_user, sample_track):
    note = _post(as_user("testuser"), sample_track.id).json()
    jess = as_user("jess")
    assert jess.get(f"/api/mix-notes?track_id={sample_track.id}").json()["notes"] == []
    assert jess.get(f"/api/mix-notes/{note['id']}/audio").status_code == 404
    assert jess.delete(f"/api/mix-notes/{note['id']}").status_code == 404
    assert jess.get("/api/mix-notes/pending").status_code == 403
    assert jess.put(f"/api/mix-notes/{note['id']}/transcript", json={"transcript": "x"}).status_code == 403


def test_service_account_pending_audio_transcript_flow(as_user, sample_track):
    owner = as_user("testuser")
    a = _post(owner, sample_track.id, pos=60000).json()
    b = _post(owner, sample_track.id, pos=30000).json()
    svc = as_user("dj-agent")
    pending = svc.get("/api/mix-notes/pending").json()["notes"]
    assert [n["id"] for n in pending] == [a["id"], b["id"]]  # oldest first
    assert pending[0]["track_title"] == sample_track.title
    assert "track_folder" in pending[0]
    assert svc.get(f"/api/mix-notes/{a['id']}/audio").status_code == 200
    r = svc.put(f"/api/mix-notes/{a['id']}/transcript", json={"transcript": "turn this bit down"})
    assert r.status_code == 200 and r.json()["transcript_status"] == "done"
    svc.put(f"/api/mix-notes/{b['id']}/transcript", json={"transcript": "", "status": "failed"})
    assert svc.get("/api/mix-notes/pending").json()["notes"] == []
    listed = owner.get(f"/api/mix-notes?track_id={sample_track.id}").json()["notes"]
    assert [(n["timecode"], n["transcript"]) for n in listed] == [("0:30", ""), ("1:00", "turn this bit down")]
    assert svc.put("/api/mix-notes/999999/transcript", json={"transcript": "x"}).status_code == 404
    assert svc.put(f"/api/mix-notes/{a['id']}/transcript", json={"transcript": "x", "status": "bogus"}).status_code == 422


def test_service_account_cannot_delete_but_owner_can(as_user, sample_track, notes_dir, db_session):
    owner = as_user("testuser")
    note = _post(owner, sample_track.id).json()
    assert as_user("dj-agent").delete(f"/api/mix-notes/{note['id']}").status_code == 403
    assert owner.delete(f"/api/mix-notes/{note['id']}").status_code == 204
    assert list(notes_dir.iterdir()) == []
    assert db_session.query(MixNote).count() == 0
    assert owner.get(f"/api/mix-notes/{note['id']}/audio").status_code == 404


def test_audio_path_is_bare_filename(as_user, sample_track, db_session, tmp_path):
    """A row naming a path outside the notes dir is resolved inside it (missing -> 404)."""
    note = _post(as_user("testuser"), sample_track.id).json()
    secret = tmp_path / "secret.webm"
    secret.write_bytes(b"secret")
    row = db_session.get(MixNote, note["id"])
    row.audio_file = str(secret)
    db_session.commit()
    assert as_user("testuser").get(f"/api/mix-notes/{note['id']}/audio").status_code == 404


def test_notes_routes_need_auth():
    app = FastAPI()
    app.include_router(mix_notes.router)
    c = TestClient(app)
    assert c.get("/api/mix-notes?track_id=1").status_code == 401
    assert c.get("/api/mix-notes/pending").status_code == 401
    assert c.post("/api/mix-notes", data={"track_id": "1", "position_ms": "0"},
                  files={"audio": ("n.webm", WEBM, "audio/webm")}).status_code == 401


def test_review_page_served_with_blob_media_and_no_new_auth():
    app = FastAPI()
    app.include_router(web.router)
    c = TestClient(app)
    r = c.get("/web/review.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    js = r.text
    assert "?token" not in js and "sig=" not in js  # R2: no new auth path, Bearer only
    assert "Authorization: `Bearer ${token()}`" in js
    assert "media-src 'self' blob:" in c.get("/web/").headers["content-security-policy"]
    html = c.get("/web/").text
    for needed in ('id="review-view"', 'id="rv-note"', 'id="rv-seek"', 'id="rv-rec"'):
        assert needed in html


def test_pending_names_each_notes_author(as_user, users, sample_track):  # #7630
    """Pantheon's render gate counts a note as Todd's feedback only by this field."""
    a = _post(as_user("testuser"), sample_track.id, pos=60000).json()
    b = _post(as_user("jess"), sample_track.id, pos=30000).json()
    pending = as_user("dj-agent").get("/api/mix-notes/pending").json()["notes"]
    assert {n["id"]: n["user_id"] for n in pending} == {a["id"]: users["testuser"], b["id"]: users["jess"]}
