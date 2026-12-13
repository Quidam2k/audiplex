"""#7915: a paired phone signs in with its device secret, never a password.

Builds its own app and engine (like test_api_auth.py) so the real token path
runs; conftest's `client` bypasses auth and would prove nothing here.
"""  # #7915

import hashlib  # #7915
from unittest.mock import patch  # #7915

import jwt  # #7915
import pytest  # #7915
from fastapi import FastAPI  # #7915
from fastapi.testclient import TestClient  # #7915
from sqlalchemy import create_engine  # #7915
from sqlalchemy.orm import sessionmaker  # #7915
from sqlalchemy.pool import StaticPool  # #7915

from audiplex import device_auth  # #7915
from audiplex.auth import hash_password  # #7915
from audiplex.database import Base, get_db  # #7915
from audiplex.models import DeviceCredential, User  # #7915
from audiplex.routers import auth_router  # #7915

JWT_SECRET = "test-secret-not-the-real-one"  # #7915
DEV = "phone7915abcd"  # #7915
SECRET = "a" * 64  # #7915


class FakeSettings:  # #7915
    jwt_secret = JWT_SECRET  # #7915
    token_expiry_hours = 720  # #7915
    dj_owner_username = "boss"  # #7915
    device_auth_enabled = True  # #7915


@pytest.fixture  # #7915
def env():  # #7915
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)  # #7915
    Base.metadata.create_all(bind=engine)  # #7915
    Session = sessionmaker(bind=engine)  # #7915
    s = Session()  # #7915
    s.add(User(username="boss", password_hash=hash_password("boss-password"), display_name="Boss", is_admin=True))  # #7915
    s.commit()  # #7915
    s.close()  # #7915

    app = FastAPI()  # #7915
    app.include_router(auth_router.router)  # #7915

    def override_get_db():  # #7915
        db = Session()  # #7915
        try:  # #7915
            yield db  # #7915
        finally:  # #7915
            db.close()  # #7915

    app.dependency_overrides[get_db] = override_get_db  # #7915
    fake = FakeSettings()  # #7915
    with patch("audiplex.config.get_settings", return_value=fake), \
         patch("audiplex.routers.auth_router.get_settings", return_value=fake), \
         patch("audiplex.device_auth.get_settings", return_value=fake):  # #7915
        with TestClient(app) as c:  # #7915
            yield c, Session, fake  # #7915


def _pair(c, device_id=DEV, secret=SECRET, label="Pixel"):  # #7915
    return c.post("/api/auth/device", json={"device_id": device_id, "secret": secret, "label": label})  # #7915


def _cli(Session, *argv):  # #7915
    db = Session()  # #7915
    try:  # #7915
        return device_auth.main(list(argv), session=db)  # #7915
    finally:  # #7915
        db.close()  # #7915


def _row(Session, device_id=DEV):  # #7915
    db = Session()  # #7915
    try:  # #7915
        return db.query(DeviceCredential).filter(DeviceCredential.device_id == device_id).first()  # #7915
    finally:  # #7915
        db.close()  # #7915


def _approve(Session):  # #7915
    assert _cli(Session, "approve", DEV, "--owner-confirmed", "msg 1 test yes") == 0  # #7915


def test_flag_off_is_404_and_writes_nothing(env):  # #7915
    c, Session, fake = env  # #7915
    fake.device_auth_enabled = False  # #7915
    assert _pair(c).status_code == 404  # #7915
    assert _row(Session) is None  # #7915


def test_first_contact_is_pending_and_stores_only_the_hash(env):  # #7915
    c, Session, _ = env  # #7915
    r = _pair(c)  # #7915
    assert r.status_code == 202 and r.json() == {"status": "pending"}  # #7915
    row = _row(Session)  # #7915
    assert row.status == "pending" and row.user_id is None  # #7915 no trust on first use
    assert row.secret_hash == hashlib.sha256(SECRET.encode()).hexdigest()  # #7915
    assert SECRET not in (row.secret_hash, row.label, row.device_id, row.approved_note or "")  # #7915
    assert _pair(c).status_code == 202  # #7915 still pending


def test_wrong_secret_is_refused_and_never_overwrites(env):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    before = _row(Session).secret_hash  # #7915
    assert _pair(c, secret="b" * 64).status_code == 401  # #7915
    assert _row(Session).secret_hash == before  # #7915


def test_approve_needs_the_owners_yes(env):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    assert _cli(Session, "approve", DEV) == 2  # #7915
    assert _cli(Session, "approve", DEV, "--owner-confirmed", "   ") == 2  # #7915
    assert _row(Session).status == "pending"  # #7915
    _approve(Session)  # #7915
    row = _row(Session)  # #7915
    assert row.status == "approved" and row.approved_note == "msg 1 test yes"  # #7915


def test_approved_device_gets_a_working_owner_token(env):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    _approve(Session)  # #7915
    r = _pair(c)  # #7915
    assert r.status_code == 200  # #7915
    token = r.json()["token"]  # #7915
    payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])  # #7915
    db = Session()  # #7915
    boss = db.query(User).filter(User.username == "boss").first()  # #7915
    db.close()  # #7915
    assert payload["sub"] == str(boss.id) and payload["ep"] == 0  # #7915
    assert _row(Session).user_id == boss.id and _row(Session).last_used_at is not None  # #7915
    me = c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})  # #7915
    assert me.status_code == 200 and me.json()["username"] == "boss"  # #7915


def test_owner_revocation_heals_through_the_device(env):  # #7915 the 12/09 lockout, never again
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    _approve(Session)  # #7915
    old = _pair(c).json()["token"]  # #7915
    db = Session()  # #7915
    boss = db.query(User).filter(User.username == "boss").first()  # #7915
    boss.token_epoch = 1  # #7915 what revoke_tokens --apply does
    db.commit()  # #7915
    db.close()  # #7915
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {old}"}).status_code == 401  # #7915
    new = _pair(c).json()["token"]  # #7915
    assert jwt.decode(new, JWT_SECRET, algorithms=["HS256"])["ep"] == 1  # #7915
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {new}"}).status_code == 200  # #7915


def test_revoke_then_forget_then_pair_again(env):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    _approve(Session)  # #7915
    assert _cli(Session, "forget", DEV) == 2  # #7915 approved: revoke first
    assert _cli(Session, "revoke", DEV) == 0  # #7915
    assert _pair(c).status_code == 401  # #7915
    assert _cli(Session, "approve", DEV, "--owner-confirmed", "x") == 2  # #7915 revoked can't be re-approved
    assert _cli(Session, "forget", DEV) == 0  # #7915
    assert _row(Session) is None  # #7915
    assert _pair(c).status_code == 202  # #7915 pending again, not approved


def test_pending_rows_are_capped(env):  # #7915
    c, Session, _ = env  # #7915
    for i in range(auth_router.MAX_PENDING_DEVICES):  # #7915
        assert _pair(c, device_id=f"device{i:04d}x").status_code == 202  # #7915
    assert _pair(c, device_id="onetoomany99").status_code == 429  # #7915
    assert _row(Session, "onetoomany99") is None  # #7915


@pytest.mark.parametrize("device_id,secret", [  # #7915
    ("short", SECRET),  # #7915
    ("has/slash/1234", SECRET),  # #7915
    (DEV, "tooshort10"),  # #7915
    (DEV, "a" * 31 + " "),  # #7915 space is not allowed
])  # #7915
def test_bad_input_is_422(env, device_id, secret):  # #7915
    c, Session, _ = env  # #7915
    assert _pair(c, device_id=device_id, secret=secret).status_code == 422  # #7915
    assert _row(Session, device_id) is None  # #7915


def test_unknown_device_cli_and_list_never_prints_secret(env, capsys):  # #7915
    c, Session, _ = env  # #7915
    assert _cli(Session, "revoke", "nosuchdevice") == 2  # #7915
    _pair(c)  # #7915
    assert _cli(Session, "list") == 0  # #7915
    out = capsys.readouterr().out  # #7915
    assert DEV in out and "pending" in out  # #7915
    assert SECRET not in out and hashlib.sha256(SECRET.encode()).hexdigest() not in out  # #7915
