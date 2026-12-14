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
CODE = "PHON-E791"  # #7915 item 4: pairing_code(DEV)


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
        with TestClient(app, base_url="http://127.0.0.1:8100", client=("127.0.0.1", 50000)) as c:  # #7915 item 1: the route is loopback-only (Pantheon's proxy)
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
    assert _cli(Session, "approve", DEV, "--code", CODE, "--owner-confirmed", "msg 1 test yes") == 0  # #7915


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
    assert _cli(Session, "approve", DEV, "--code", CODE) == 2  # #7915
    assert _cli(Session, "approve", DEV, "--code", CODE, "--owner-confirmed", "   ") == 2  # #7915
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
    assert _cli(Session, "approve", DEV, "--code", CODE, "--owner-confirmed", "x") == 2  # #7915 revoked can't be re-approved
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


# ---- hardening (Codex core review cr-20261213T164717-1193500-14833) ---- #7915

def test_h2_device_revoked_after_read_gets_no_token(env):  # #7915 H2: the stale-approval race
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    _approve(Session)  # #7915
    from sqlalchemy.orm import Query  # #7915
    orig_first = Query.first  # #7915

    def first_then_revoke(self, *a, **k):  # #7915 the endpoint reads 'approved', then the CLI revokes
        out = orig_first(self, *a, **k)  # #7915
        if isinstance(out, DeviceCredential) and out.status == "approved":  # #7915
            Query.first = orig_first  # #7915 once
            assert _cli(Session, "revoke", DEV) == 0  # #7915
        return out  # #7915

    Query.first = first_then_revoke  # #7915
    try:  # #7915
        r = _pair(c)  # #7915
    finally:  # #7915
        Query.first = orig_first  # #7915
    assert r.status_code == 401, r.text  # #7915 old code: 200 with a live owner token
    assert _row(Session).last_used_at is None  # #7915


def test_h2_token_carries_the_epoch_read_in_the_same_transaction(env):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    _approve(Session)  # #7915
    db = Session()  # #7915
    db.query(User).filter(User.username == "boss").first().token_epoch = 7  # #7915
    db.commit()  # #7915
    db.close()  # #7915
    tok = _pair(c).json()["token"]  # #7915
    assert jwt.decode(tok, JWT_SECRET, algorithms=["HS256"])["ep"] == 7  # #7915


def test_h4_approve_refuses_a_row_revoked_since_it_was_read(env):  # #7915 H4
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    from sqlalchemy.orm import Query  # #7915
    orig_first = Query.first  # #7915

    def first_then_revoke(self, *a, **k):  # #7915 CLI reads 'pending', someone revokes, then it writes
        out = orig_first(self, *a, **k)  # #7915
        if isinstance(out, DeviceCredential) and out.status == "pending":  # #7915
            Query.first = orig_first  # #7915
            assert _cli(Session, "revoke", DEV) == 0  # #7915
        return out  # #7915

    Query.first = first_then_revoke  # #7915
    try:  # #7915
        rc = _cli(Session, "approve", DEV, "--code", CODE, "--owner-confirmed", "msg 1")  # #7915
    finally:  # #7915
        Query.first = orig_first  # #7915
    assert rc == 3  # #7915 old code: 0, and the revoked phone was approved again
    assert _row(Session).status == "revoked"  # #7915


def test_h4_forget_refuses_a_row_approved_since_it_was_read(env):  # #7915 H4
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    from sqlalchemy.orm import Query  # #7915
    orig_first = Query.first  # #7915

    def first_then_approve(self, *a, **k):  # #7915
        out = orig_first(self, *a, **k)  # #7915
        if isinstance(out, DeviceCredential) and out.status == "pending":  # #7915
            Query.first = orig_first  # #7915
            _approve(Session)  # #7915
        return out  # #7915

    Query.first = first_then_approve  # #7915
    try:  # #7915
        rc = _cli(Session, "forget", DEV)  # #7915
    finally:  # #7915
        Query.first = orig_first  # #7915
    assert rc == 3  # #7915
    assert _row(Session).status == "approved"  # #7915


def test_h5_stale_pending_rows_expire(env):  # #7915 H5: a full queue drains on its own
    from datetime import datetime, timedelta, timezone  # #7915
    c, Session, _ = env  # #7915
    for i in range(auth_router.MAX_PENDING_DEVICES):  # #7915
        assert _pair(c, device_id=f"device{i:04d}x").status_code == 202  # #7915
    assert _pair(c, device_id="onetoomany99").status_code == 429  # #7915
    db = Session()  # #7915
    old = datetime.now(timezone.utc) - auth_router.PENDING_DEVICE_TTL - timedelta(minutes=1)  # #7915
    for r in db.query(DeviceCredential).all():  # #7915
        r.created_at = old  # #7915
    db.commit()  # #7915
    db.close()  # #7915
    assert _pair(c, device_id="onetoomany99").status_code == 202  # #7915
    assert _row(Session, "device0000x") is None  # #7915


def test_h5_lost_first_contact_race_is_judged_not_500(env):  # #7915 H5
    c, Session, _ = env  # #7915
    from sqlalchemy.orm import Query  # #7915
    orig_first = Query.first  # #7915

    def miss_then_winner_inserts(self, *a, **k):  # #7915 our lookup misses; a twin request inserts first
        out = orig_first(self, *a, **k)  # #7915
        if out is None and Query.first is miss_then_winner_inserts:  # #7915
            Query.first = orig_first  # #7915
            db = Session()  # #7915
            db.add(DeviceCredential(device_id=DEV, secret_hash=hashlib.sha256(SECRET.encode()).hexdigest(),  # #7915
                                    label="twin", status="pending"))  # #7915
            db.commit()  # #7915
            db.close()  # #7915
        return out  # #7915

    Query.first = miss_then_winner_inserts  # #7915
    try:  # #7915
        r = _pair(c)  # #7915
    finally:  # #7915
        Query.first = orig_first  # #7915
    assert r.status_code == 202, r.text  # #7915 old code: IntegrityError -> 500
    assert _row(Session).label == "twin"  # #7915


def test_h3_list_escapes_control_characters_in_labels(env, capsys):  # #7915
    c, Session, _ = env  # #7915
    _pair(c, label="Pixel\x1b[2K\rfake approved row")  # #7915
    assert _cli(Session, "list") == 0  # #7915
    out = capsys.readouterr().out  # #7915
    assert "\x1b" not in out and "\r" not in out  # #7915
    assert "\\x1b" in out  # #7915


def test_h5_cli_will_not_approve_an_expired_request(env):  # #7915 Codex review round 2
    from datetime import datetime, timedelta, timezone  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    db = Session()  # #7915
    db.query(DeviceCredential).first().created_at = (datetime.now(timezone.utc)  # #7915
        - device_auth.PENDING_DEVICE_TTL - timedelta(minutes=1))  # #7915
    db.commit()  # #7915
    db.close()  # #7915
    assert _cli(Session, "approve", DEV, "--code", CODE, "--owner-confirmed", "msg 1") == 3  # #7915
    assert _row(Session).status == "pending"  # #7915


def test_trailing_newline_id_and_missing_secret_are_our_422(env):  # #7915 Codex review round 2
    c, _, _ = env  # #7915
    assert _pair(c, device_id=DEV + "\n").status_code == 422  # #7915
    r = c.post("/api/auth/device", json={"device_id": DEV, "label": SECRET})  # #7915 no secret field
    assert r.status_code == 422 and SECRET not in r.text  # #7915 the body is never echoed back


def test_item1_device_route_refuses_a_lan_caller(env):  # #7915 item 1: the secret only arrives via the local HTTPS proxy
    _, Session, _ = env  # #7915
    app = env[0].app  # #7915
    with TestClient(app, base_url="http://192.0.2.10:8100", client=("192.0.2.55", 40000)) as lan:  # #7915
        r = lan.post("/api/auth/device", json={"device_id": DEV, "secret": SECRET, "label": "x"})  # #7915
    assert r.status_code == 403, r.text  # #7915 old code: 202, a pending row from plain HTTP
    assert _row(Session) is None  # #7915


def test_item1_device_route_refuses_a_forwarded_request(env):  # #7915 a local proxy relaying someone else
    c, Session, _ = env  # #7915
    r = c.post("/api/auth/device", json={"device_id": DEV, "secret": SECRET, "label": "x"},  # #7915
               headers={"X-Forwarded-For": "192.0.2.55"})  # #7915
    assert r.status_code == 403, r.text  # #7915
    assert _row(Session) is None  # #7915


def test_item4_approve_needs_the_phones_pairing_code(env, capsys):  # #7915 item 4
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    assert device_auth.pairing_code(DEV) == CODE  # #7915
    capsys.readouterr()  # #7915
    assert _cli(Session, "approve", DEV, "--owner-confirmed", "msg 1") == 2  # #7915 old code: 0, no code asked
    assert _cli(Session, "approve", DEV, "--code", "ABCD-1234", "--owner-confirmed", "msg 1") == 2  # #7915
    err = capsys.readouterr().err  # #7915
    assert CODE not in err  # #7915 the refusal never hands the operator the right code
    assert _row(Session).status == "pending"  # #7915
    assert _cli(Session, "approve", DEV, "--code", "phon e791", "--owner-confirmed", "msg 1") == 0  # #7915 case/spacing forgiven
    assert _row(Session).status == "approved"  # #7915


def test_item4_list_shows_the_pairing_code(env, capsys):  # #7915
    c, Session, _ = env  # #7915
    _pair(c)  # #7915
    capsys.readouterr()  # #7915
    assert _cli(Session, "list") == 0  # #7915
    assert f"code={CODE}" in capsys.readouterr().out  # #7915
