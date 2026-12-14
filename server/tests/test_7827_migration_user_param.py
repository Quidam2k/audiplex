"""#7827: Pantheon's service token (dj-agent) reads Todd's stored inventory with ?user=."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from audiplex.auth import get_current_user, hash_password
from audiplex.database import get_db
from audiplex.models import User
from audiplex.routers import migration

URL = "/api/client/migration-inventory"


@pytest.fixture
def users(db_engine):
    Session = sessionmaker(bind=db_engine)
    s = Session()
    for name, admin in (("admin", True), ("dj-agent", False), ("jimmy", False)):
        s.add(User(username=name, password_hash=hash_password("x"), display_name=name, is_admin=admin))
    s.commit()
    out = {u.username: u for u in s.query(User).all()}
    s.expunge_all()
    s.close()
    return out


@pytest.fixture
def as_user(db_engine, users, tmp_path, monkeypatch):
    monkeypatch.setattr(migration, "_root", lambda: tmp_path)
    Session = sessionmaker(bind=db_engine)
    folder = tmp_path / str(users["admin"].id)
    folder.mkdir()
    (folder / "inventory-20261201T000000000000Z-aaaa.json").write_text(
        json.dumps({"schema": 1, "positions": [{"book_id": 9}], "received_at": "x"}), encoding="utf-8")

    def make(name):
        app = FastAPI()
        app.include_router(migration.router)

        def db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = db
        app.dependency_overrides[get_current_user] = lambda: users[name]
        return TestClient(app)
    return make


def test_service_account_reads_named_user(as_user):
    r = as_user("dj-agent").get(URL, params={"user": "admin"})
    assert r.status_code == 200, r.text
    assert r.json()["positions"] == [{"book_id": 9}]
    listed = as_user("dj-agent").get(URL + "/list", params={"user": "admin"})
    assert [x["name"] for x in listed.json()] == ["inventory-20261201T000000000000Z-aaaa.json"]


def test_service_account_without_param_still_reads_its_own(as_user):
    assert as_user("dj-agent").get(URL).status_code == 404


def test_plain_user_may_not_name_another(as_user):
    r = as_user("jimmy").get(URL, params={"user": "admin"})
    assert r.status_code == 403
    assert as_user("jimmy").get(URL + "/list", params={"user": "admin"}).status_code == 403


def test_naming_yourself_is_fine_for_anyone(as_user):
    assert as_user("jimmy").get(URL, params={"user": "jimmy"}).status_code == 404  # nothing uploaded


def test_unknown_user_404(as_user):
    r = as_user("admin").get(URL, params={"user": "nobody"})
    assert r.status_code == 404
    assert "nobody" in r.json()["detail"]
