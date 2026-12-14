# #7052 P3: the export inventory endpoint keeps every upload and refuses secrets.
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from audiplex.auth import get_current_user
from audiplex.database import get_db  # #7827
from audiplex.routers import migration


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(migration, "_root", lambda: tmp_path)
    app = FastAPI()
    app.include_router(migration.router)
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=7)
    app.dependency_overrides[get_db] = lambda: None  # #7827: only ?user= reads the db
    with TestClient(app) as c:
        yield c


def _inv(**extra):
    body = {"schema": 1, "positions": [{"book_id": 3, "position_seconds": 61.5}], "downloads": []}
    body.update(extra)
    return body


def test_put_then_get(client, tmp_path):
    r = client.put("/api/client/migration-inventory", json=_inv())
    assert r.status_code == 200, r.text
    assert r.json()["count"] == {"positions": 1, "downloads": 0}
    assert (tmp_path / "7" / r.json()["stored"]).exists()
    got = client.get("/api/client/migration-inventory").json()
    assert got["positions"] == [{"book_id": 3, "position_seconds": 61.5}]
    assert got["received_at"]


def test_every_upload_kept_newest_wins(client, tmp_path):
    client.put("/api/client/migration-inventory", json=_inv(run=1))
    client.put("/api/client/migration-inventory", json=_inv(run=2))
    assert len(list((tmp_path / "7").glob("inventory-*.json"))) == 2
    assert client.get("/api/client/migration-inventory").json()["run"] == 2
    listed = client.get("/api/client/migration-inventory/list").json()
    assert len(listed) == 2 and listed[0]["name"] > listed[1]["name"]


@pytest.mark.parametrize("body", [{"positions": []}, {"schema": 2}])
def test_schema_required(client, body):
    assert client.put("/api/client/migration-inventory", json=body).status_code == 422


@pytest.mark.parametrize("extra", [
    {"settings": {"auth_token": "x"}},
    {"recently_played": [{"Password": "y"}]},
])
def test_secrets_refused_and_nothing_written(client, tmp_path, extra):
    r = client.put("/api/client/migration-inventory", json=_inv(**extra))
    assert r.status_code == 422
    assert not (tmp_path / "7").exists()


def test_get_empty_404(client):
    assert client.get("/api/client/migration-inventory").status_code == 404


def test_oversize_413(client, tmp_path, monkeypatch):
    monkeypatch.setattr(migration, "MAX_BYTES", 100)
    r = client.put("/api/client/migration-inventory", json=_inv(pad="x" * 200))
    assert r.status_code == 413
    assert not (tmp_path / "7").exists()


@pytest.mark.parametrize("body", [
    {"schema": 1, "positions": 7},
    {"schema": 1, "downloads": "x"},
])
def test_non_list_refused_before_writing(client, tmp_path, body):
    assert client.put("/api/client/migration-inventory", json=body).status_code == 422
    assert not (tmp_path / "7").exists()


def test_nan_refused_and_get_still_serves(client, tmp_path):
    client.put("/api/client/migration-inventory", json=_inv(run=1))
    r = client.put("/api/client/migration-inventory", content=b'{"schema": 1, "x": NaN}',
                   headers={"content-type": "application/json"})
    assert r.status_code == 422
    assert client.get("/api/client/migration-inventory").json()["run"] == 1


def test_same_microsecond_uploads_both_kept(client, tmp_path, monkeypatch):
    import datetime as real
    fixed = real.datetime(2026, 12, 11, 20, 0, 0, tzinfo=real.timezone.utc)

    class Frozen(real.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed
    monkeypatch.setattr(migration, "datetime", Frozen)
    client.put("/api/client/migration-inventory", json=_inv(run=1))
    client.put("/api/client/migration-inventory", json=_inv(run=2))
    files = list((tmp_path / "7").glob("inventory-*.json"))
    assert len(files) == 2
    assert not list((tmp_path / "7").glob("*.tmp"))
