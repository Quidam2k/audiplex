"""Auth API tests — real token verification (no get_current_user override),
sliding refresh, and the password-change/reset paths.

The shared `client` fixture in conftest overrides get_current_user to bypass
auth, which is exactly what must NOT happen here: these tests exist to prove
the token path itself works, so they build their own client that only
overrides the database.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from audiplex.auth import REFRESH_HEADER, hash_password, needs_refresh
from audiplex.database import Base, get_db
from audiplex.models import User
from audiplex.routers import auth_router

JWT_SECRET = "test-secret-not-the-real-one"
EXPIRY_HOURS = 720


class FakeSettings:
    jwt_secret = JWT_SECRET
    token_expiry_hours = EXPIRY_HOURS
    dj_owner_username = "boss"


@pytest.fixture
def auth_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add(User(
        username="boss",
        password_hash=hash_password("boss-password"),
        display_name="Boss",
        is_admin=True,
    ))
    session.add(User(
        username="peon",
        password_hash=hash_password("peon-password"),
        display_name="Peon",
        is_admin=False,
    ))
    session.commit()
    session.close()
    return engine


@pytest.fixture
def auth_client(auth_engine):
    """TestClient with a real auth path — only get_db is overridden."""
    app = FastAPI()
    app.include_router(auth_router.router)
    TestSession = sessionmaker(bind=auth_engine)

    def override_get_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    # auth.py imports get_settings inside the function (so patching the source
    # module reaches it), but auth_router.py binds it at import time — patch
    # both or the router signs tokens with the real secret while auth.py
    # verifies them with the fake one.
    fake = FakeSettings()
    with patch("audiplex.config.get_settings", return_value=fake), \
         patch("audiplex.routers.auth_router.get_settings", return_value=fake):
        with TestClient(app) as c:
            yield c


def _token_for(user_id: int, username: str, expires_in: timedelta) -> str:
    return jwt.encode(
        {
            "sub": str(user_id),
            "username": username,
            "exp": datetime.now(timezone.utc) + expires_in,
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


# --- login / token verification -------------------------------------------

def test_login_succeeds_and_token_authenticates(auth_client):
    resp = _login(auth_client, "boss", "boss-password")
    assert resp.status_code == 200
    token = resp.json()["token"]

    me = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["username"] == "boss"


def test_login_with_wrong_password_is_401(auth_client):
    """This 401 must never be read as 'the stored session died' — it is the
    login endpoint rejecting one attempt. The Android interceptor exempts
    /api/auth/login from its token-clearing path for exactly this reason."""
    assert _login(auth_client, "boss", "wrong").status_code == 401


def test_missing_and_malformed_headers_are_401(auth_client):
    assert auth_client.get("/api/auth/me").status_code == 401
    assert auth_client.get(
        "/api/auth/me", headers={"Authorization": "boss-password"}
    ).status_code == 401


def test_expired_token_is_401_with_expired_detail(auth_client):
    expired = _token_for(1, "boss", timedelta(hours=-1))
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Token expired"


def test_token_signed_with_another_secret_is_401(auth_client):
    forged = jwt.encode(
        {"sub": "1", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        "some-other-secret",
        algorithm="HS256",
    )
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid token"


def test_token_for_deleted_user_is_401(auth_client):
    ghost = _token_for(9999, "ghost", timedelta(hours=100))
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {ghost}"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "User not found"


# --- sliding refresh ------------------------------------------------------

def test_needs_refresh_only_past_halfway():
    now = datetime.now(timezone.utc)
    fresh = {"exp": (now + timedelta(hours=EXPIRY_HOURS)).timestamp()}
    half_spent = {"exp": (now + timedelta(hours=EXPIRY_HOURS / 2 - 1)).timestamp()}
    assert needs_refresh(fresh, EXPIRY_HOURS) is False
    assert needs_refresh(half_spent, EXPIRY_HOURS) is True
    assert needs_refresh({}, EXPIRY_HOURS) is False


def test_fresh_token_gets_no_refresh_header(auth_client):
    token = _login(auth_client, "boss", "boss-password").json()["token"]
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert REFRESH_HEADER not in resp.headers


def test_half_spent_token_is_renewed_and_renewal_works(auth_client):
    """The point of the whole exercise: a token past halfway comes back
    renewed, so an app that gets used never reaches the expiry cliff."""
    old = _token_for(1, "boss", timedelta(hours=EXPIRY_HOURS / 4))
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {old}"})
    assert resp.status_code == 200

    renewed = resp.headers.get(REFRESH_HEADER)
    assert renewed and renewed != old

    # The renewed token authenticates, and is further from expiry than the old.
    again = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {renewed}"})
    assert again.status_code == 200
    assert again.json()["username"] == "boss"
    assert REFRESH_HEADER not in again.headers

    old_exp = jwt.decode(old, JWT_SECRET, algorithms=["HS256"])["exp"]
    new_exp = jwt.decode(renewed, JWT_SECRET, algorithms=["HS256"])["exp"]
    assert new_exp > old_exp


def test_expired_token_is_not_renewed(auth_client):
    expired = _token_for(1, "boss", timedelta(hours=-1))
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401
    assert REFRESH_HEADER not in resp.headers


# --- change own password --------------------------------------------------

def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_change_password_replaces_credential(auth_client):
    token = _login(auth_client, "peon", "peon-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/change-password",
        json={"current_password": "peon-password", "new_password": "brand-new-password"},
        headers=_auth(token),
    )
    assert resp.status_code == 200

    assert _login(auth_client, "peon", "peon-password").status_code == 401
    assert _login(auth_client, "peon", "brand-new-password").status_code == 200

    # The token handed back by change-password must itself work.
    new_token = resp.json()["token"]
    assert auth_client.get("/api/auth/me", headers=_auth(new_token)).status_code == 200


def test_change_password_requires_correct_current_password(auth_client):
    token = _login(auth_client, "peon", "peon-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/change-password",
        json={"current_password": "not-it", "new_password": "brand-new-password"},
        headers=_auth(token),
    )
    assert resp.status_code == 403
    assert _login(auth_client, "peon", "peon-password").status_code == 200


def test_change_password_rejects_short_password(auth_client):
    token = _login(auth_client, "peon", "peon-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/change-password",
        json={"current_password": "peon-password", "new_password": "short"},
        headers=_auth(token),
    )
    assert resp.status_code == 400
    assert _login(auth_client, "peon", "peon-password").status_code == 200


def test_change_password_requires_authentication(auth_client):
    resp = auth_client.post(
        "/api/auth/change-password",
        json={"current_password": "peon-password", "new_password": "brand-new-password"},
    )
    assert resp.status_code == 401


# --- admin reset of someone else's password ------------------------------

def test_admin_can_reset_another_users_password(auth_client):
    admin_token = _login(auth_client, "boss", "boss-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/users/2/reset-password",
        json={"new_password": "reset-by-admin"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 200
    assert resp.json()["username"] == "peon"
    assert _login(auth_client, "peon", "reset-by-admin").status_code == 200


def test_non_admin_cannot_reset_passwords(auth_client):
    peon_token = _login(auth_client, "peon", "peon-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/users/1/reset-password",
        json={"new_password": "privilege-escalation"},
        headers=_auth(peon_token),
    )
    assert resp.status_code == 403
    # The admin's credential is untouched.
    assert _login(auth_client, "boss", "boss-password").status_code == 200


def test_reset_password_unknown_user_is_404(auth_client):
    admin_token = _login(auth_client, "boss", "boss-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/users/4242/reset-password",
        json={"new_password": "reset-by-admin"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 404


def test_reset_password_rejects_short_password(auth_client):
    admin_token = _login(auth_client, "boss", "boss-password").json()["token"]
    resp = auth_client.post(
        "/api/auth/users/2/reset-password",
        json={"new_password": "short"},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 400
    assert _login(auth_client, "peon", "peon-password").status_code == 200


def test_reset_password_requires_authentication(auth_client):
    resp = auth_client.post(
        "/api/auth/users/2/reset-password", json={"new_password": "reset-by-admin"}
    )
    assert resp.status_code == 401


def test_owner_login_never_expires_invitees_keep_30_days():
    """Todd's ruling 2026-09-23: admin (his phone) gets no expiry; invitees keep the 30-day sliding login."""
    from types import SimpleNamespace
    from audiplex.auth import OWNER_TOKEN_HOURS, token_hours_for
    settings = SimpleNamespace(token_expiry_hours=720)
    assert token_hours_for(SimpleNamespace(is_admin=True), settings) == OWNER_TOKEN_HOURS
    assert OWNER_TOKEN_HOURS >= 24 * 365 * 50
    assert token_hours_for(SimpleNamespace(is_admin=False), settings) == 720


def test_pre_ruling_30_day_owner_token_upgrades_on_first_use(auth_client):
    """#ride0928: Todd's phone holds a token minted before 2026-09-23 with the
    old 30-day life. Its FIRST authenticated request must come back with a
    ~100-year token, no password step, so one app open fixes the phone."""
    from audiplex.auth import OWNER_TOKEN_HOURS
    fresh_30d = _token_for(1, "boss", timedelta(hours=EXPIRY_HOURS))  # brand-new 30-day token
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh_30d}"})
    assert resp.status_code == 200
    renewed = resp.headers.get(REFRESH_HEADER)
    assert renewed, "owner's 30-day token was not upgraded"
    exp = datetime.fromtimestamp(jwt.decode(renewed, JWT_SECRET, algorithms=["HS256"])["exp"], timezone.utc)
    assert exp - datetime.now(timezone.utc) > timedelta(hours=OWNER_TOKEN_HOURS * 0.99)
    again = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {renewed}"})
    assert again.status_code == 200 and REFRESH_HEADER not in again.headers


def test_invitee_30_day_token_is_not_upgraded(auth_client):
    fresh_30d = _token_for(2, "peon", timedelta(hours=EXPIRY_HOURS))
    resp = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh_30d}"})
    assert resp.status_code == 200 and REFRESH_HEADER not in resp.headers


# ---- #7637 loopback sign-in -------------------------------------------------

def _local_client(auth_engine, peer):
    app = FastAPI()
    app.include_router(auth_router.router)
    TestSession = sessionmaker(bind=auth_engine)

    def override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    # #16867: a real local caller names this machine (Host localhost:8100).
    return app, TestClient(app, client=(peer, 50000), base_url="http://localhost:8100")


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1"])
def test_local_signin_from_loopback_gets_owner(auth_engine, peer):
    app, c = _local_client(auth_engine, peer)
    fake = FakeSettings()
    with patch("audiplex.config.get_settings", return_value=fake), \
         patch("audiplex.routers.auth_router.get_settings", return_value=fake):
        r = c.post("/api/auth/local")
    assert r.status_code == 200
    assert r.json()["user"]["username"] == "boss"


@pytest.mark.parametrize("peer", ["203.0.113.50", "198.51.100.7", "testclient"])
def test_local_signin_refused_off_machine(auth_engine, peer):
    app, c = _local_client(auth_engine, peer)
    assert c.post("/api/auth/local").status_code == 403


@pytest.mark.parametrize("hdr", ["X-Forwarded-For", "Forwarded", "X-Real-IP"])
def test_local_signin_refused_through_a_proxy(auth_engine, hdr):
    app, c = _local_client(auth_engine, "127.0.0.1")
    assert c.post("/api/auth/local", headers={hdr: "203.0.113.50"}).status_code == 403


# ---- #16867 /local refuses web pages; per-user token epoch; no CORS * ------

def _local_post(auth_engine, headers=None, peer="127.0.0.1"):
    app, c = _local_client(auth_engine, peer)
    fake = FakeSettings()
    with patch("audiplex.config.get_settings", return_value=fake), \
         patch("audiplex.routers.auth_router.get_settings", return_value=fake):
        return c.post("/api/auth/local", headers=headers or {})


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://localhost:9999",
                                    "https://localhost:8100", "http://192.0.2.10:8100"])
def test_local_refuses_a_foreign_origin(auth_engine, origin):
    r = _local_post(auth_engine, {"Origin": origin})
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_local_refuses_cross_site_fetch(auth_engine, site):
    assert _local_post(auth_engine, {"Sec-Fetch-Site": site}).status_code == 403


@pytest.mark.parametrize("host", ["192.0.2.10:8100", "solace:8100", "evil.example",
                                  "localhost.evil.example:8100", ""])
def test_local_refuses_a_non_loopback_host_name(auth_engine, host):
    # DNS rebinding: a hostile name that resolves to 127.0.0.1 still sends its own Host.
    assert _local_post(auth_engine, {"Host": host}).status_code == 403


@pytest.mark.parametrize("host,origin", [("localhost:8100", "http://localhost:8100"),
                                         ("127.0.0.1:8100", "http://127.0.0.1:8100"),
                                         ("[::1]:8100", "http://[::1]:8100")])
def test_local_same_origin_page_still_gets_owner(auth_engine, host, origin):
    r = _local_post(auth_engine, {"Host": host, "Origin": origin, "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    assert r.json()["user"]["username"] == "boss"


def test_local_no_page_caller_still_gets_owner(auth_engine):
    r = _local_post(auth_engine, {"Sec-Fetch-Site": "none"})
    assert r.status_code == 200


def _me(client, token):
    return client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})


def _bump(auth_engine, username):
    s = sessionmaker(bind=auth_engine)()
    u = s.query(User).filter(User.username == username).first()
    u.token_epoch = (u.token_epoch or 0) + 1
    s.commit()
    s.close()


def test_issued_tokens_carry_the_epoch(auth_client):
    token = _login(auth_client, "boss", "boss-password").json()["token"]
    assert jwt.decode(token, JWT_SECRET, algorithms=["HS256"])["ep"] == 0


def test_owner_epoch_bump_kills_owner_tokens_only(auth_client, auth_engine):
    owner = _login(auth_client, "boss", "boss-password").json()["token"]
    legacy_owner = _token_for(1, "boss", timedelta(days=365))  # pre-#16867: no ep claim
    service = _token_for(2, "peon", timedelta(days=365))       # a service token, no ep claim
    assert _me(auth_client, owner).status_code == 200
    assert _me(auth_client, legacy_owner).status_code == 200

    _bump(auth_engine, "boss")

    assert _me(auth_client, owner).status_code == 401
    assert _me(auth_client, legacy_owner).status_code == 401
    assert _me(auth_client, service).status_code == 200  # Karen's check: services survive

    fresh = _login(auth_client, "boss", "boss-password").json()["token"]
    assert jwt.decode(fresh, JWT_SECRET, algorithms=["HS256"])["ep"] == 1
    assert _me(auth_client, fresh).status_code == 200


def test_refresh_token_carries_the_current_epoch(auth_client, auth_engine):
    _bump(auth_engine, "peon")
    old_but_current = jwt.encode({"sub": "2", "username": "peon", "ep": 1,
                                  "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                                 JWT_SECRET, algorithm="HS256")
    r = _me(auth_client, old_but_current)
    assert r.status_code == 200
    renewed = r.headers[REFRESH_HEADER]
    assert jwt.decode(renewed, JWT_SECRET, algorithms=["HS256"])["ep"] == 1


@pytest.mark.parametrize("bad_ep", ["x", None, [1]])
def test_garbage_epoch_claim_is_refused_or_zero(auth_client, bad_ep):
    tok = jwt.encode({"sub": "1", "username": "boss", "ep": bad_ep,
                      "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                     JWT_SECRET, algorithm="HS256")
    # None counts as "no claim" (0, matches); anything unparseable is refused.
    assert _me(auth_client, tok).status_code == (200 if bad_ep is None else 401)


def test_register_refuses_a_revoked_admin_token(auth_client, auth_engine):
    owner = _login(auth_client, "boss", "boss-password").json()["token"]
    _bump(auth_engine, "boss")
    r = auth_client.post("/api/auth/register", json={"username": "x", "password": "longenough"},
                         headers={"Authorization": f"Bearer {owner}"})
    assert r.status_code == 403


def test_main_app_has_no_wildcard_cors():
    from audiplex import config
    from audiplex.main import app
    cors = [m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware"]
    assert len(cors) == 1
    kw = cors[0].kwargs
    assert "*" not in kw["allow_origins"]
    assert kw["allow_credentials"] is False
    assert kw["allow_origins"] == config.cors_origins_at_import()


def test_evil_preflight_gets_no_acao():
    from fastapi.middleware.cors import CORSMiddleware
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=[], allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])

    @app.post("/api/auth/local")
    def _x():
        return {"token": "owner"}

    c = TestClient(app, base_url="http://localhost:8100")
    pre = c.options("/api/auth/local", headers={"Origin": "http://evil.example",
                                                "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in pre.headers
    simple = c.post("/api/auth/local", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in simple.headers


def test_phone_style_request_without_origin_still_works(auth_client):
    token = _login(auth_client, "boss", "boss-password").json()["token"]
    assert _me(auth_client, token).status_code == 200


@pytest.mark.parametrize("cfg,want", [({"cors_origins": ["*"]}, []),
                                      ({"cors_origins": "*"}, []),
                                      ({"cors_origins": ["http://a.example", "*"]}, ["http://a.example"]),
                                      ({}, [])])
def test_cors_list_never_admits_wildcard(cfg, want):
    from audiplex import config
    with patch.object(config, "_load_yaml_config", return_value=cfg):
        assert config.cors_origins_at_import() == want


def test_revoke_tokens_cli_bumps_one_user(auth_engine):
    from audiplex import revoke_tokens
    TestSession = sessionmaker(bind=auth_engine)

    def fake_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    class S:
        database_url = "unused"
    with patch.object(revoke_tokens, "get_settings", return_value=S()), \
         patch.object(revoke_tokens, "init_db", lambda url: auth_engine), \
         patch.object(revoke_tokens, "get_db", fake_get_db):
        assert revoke_tokens.main(["--username", "boss"]) == 0           # dry run
        assert revoke_tokens.main(["--username", "boss", "--apply"]) == 0
        assert revoke_tokens.main(["--username", "boss", "--apply"]) == 0
        assert revoke_tokens.main(["--username", "nobody", "--apply"]) == 2
    s = TestSession()
    got = {u.username: u.token_epoch for u in s.query(User)}
    s.close()
    assert got == {"boss": 2, "peon": 0}
