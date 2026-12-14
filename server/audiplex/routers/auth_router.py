"""Authentication endpoints — register, login, current user."""

import hashlib  # #7915
import hmac  # #7915
import re  # #7915
from datetime import datetime, timezone  # #7915

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse  # #7915
from pydantic import BaseModel
from sqlalchemy import delete, select, update  # #7915
from sqlalchemy.exc import IntegrityError  # #7915
from sqlalchemy.orm import Session

from audiplex.auth import (
    create_token,  # #7915
    decode_token,
    get_admin_user,
    get_current_user,
    hash_password,
    issue_token,  # #16867
    token_epoch_ok,  # #16867
    token_hours_for,  # #7915
    verify_password,
)
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.device_auth import PENDING_DEVICE_TTL  # #7915 H5: one TTL for the endpoint and the CLI
from audiplex.models import DeviceCredential, User  # #7915

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    username: str
    password: str
    display_name: str | None = None


class LoginRequest(BaseModel):
    username: str
    password: str


class UserResponse(BaseModel):
    id: int
    username: str
    display_name: str | None
    is_admin: bool
    model_config = {"from_attributes": True}


class LoginResponse(BaseModel):
    token: str
    user: UserResponse


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ResetPasswordRequest(BaseModel):
    new_password: str


MIN_PASSWORD_LENGTH = 8


@router.post("/register", response_model=LoginResponse)
def register(body: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    user_count = db.query(User).count()

    if user_count > 0:
        settings = get_settings()
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise HTTPException(status_code=403, detail="Admin token required for registration")
        try:
            payload = decode_token(auth[7:], settings.jwt_secret)
            admin_id = int(payload["sub"])
        except Exception:
            raise HTTPException(status_code=403, detail="Invalid token")
        admin = db.query(User).filter(User.id == admin_id).first()
        if not admin or not admin.is_admin or not token_epoch_ok(payload, admin):  # #16867
            raise HTTPException(status_code=403, detail="Admin privileges required")

    existing = db.query(User).filter(User.username == body.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="Username already taken")

    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        display_name=body.display_name or body.username,
        is_admin=(user_count == 0),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    settings = get_settings()
    token = issue_token(user, settings)  # #16867
    return LoginResponse(token=token, user=UserResponse.model_validate(user))


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == body.username).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    settings = get_settings()
    token = issue_token(user, settings)  # #16867
    return LoginResponse(token=token, user=UserResponse.model_validate(user))


# #7637 (Todd msg 74593): the browser on Solace itself (the machine running
# this server) signs in as Todd with no password. Trusted: ONLY a request whose
# socket peer is loopback (127.0.0.1 / ::1) and that carries no proxy header.
# uvicorn rewrites request.client from X-Forwarded-For only when the peer is
# itself 127.0.0.1, so a remote device cannot claim loopback; refusing any
# request with a forwarding header also means a local proxy relaying remote
# traffic never gets through. LAN and Tailscale addresses are not loopback and
# keep the normal login.
LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host")


def is_true_loopback(request: Request) -> bool:
    host = request.client.host if request.client else None
    if host not in LOOPBACK_HOSTS:
        return False
    return not any(h in request.headers for h in PROXY_HEADERS)


# #16867: a loopback PEER is not enough. Any web page open in a browser on
# Solace makes loopback requests too, so a hostile page (or a DNS-rebinding
# name that resolves to 127.0.0.1) could POST here and read the owner token.
# So the request must also NAME this machine (Host is a loopback name, which
# kills rebinding) and must come from this server's own page or from no page
# at all (Origin, if sent, is exactly this server; Sec-Fetch-Site, if sent,
# is same-origin or none). Non-browser callers send neither header.
LOOPBACK_HOST_NAMES = {"localhost", "127.0.0.1", "[::1]"}  # #16867
SAFE_FETCH_SITES = {"same-origin", "none"}  # #16867


def _host_name(host_header: str) -> str:  # #16867 strip an optional :port, keep [::1] whole
    h = host_header.strip().lower()  # #16867
    if h.startswith("["):  # #16867
        return h[: h.find("]") + 1] if "]" in h else h  # #16867
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h  # #16867


def is_own_page_or_no_page(request: Request) -> bool:  # #16867
    host_header = request.headers.get("host", "")  # #16867
    if _host_name(host_header) not in LOOPBACK_HOST_NAMES:  # #16867
        return False  # #16867
    origin = request.headers.get("origin")  # #16867
    if origin is not None and origin.strip().lower() != f"{request.url.scheme}://{host_header.strip().lower()}":  # #16867
        return False  # #16867
    site = request.headers.get("sec-fetch-site")  # #16867
    if site is not None and site.strip().lower() not in SAFE_FETCH_SITES:  # #16867
        return False  # #16867
    return True  # #16867


@router.post("/local", response_model=LoginResponse)
def local_login(request: Request, db: Session = Depends(get_db)):
    if not is_true_loopback(request) or not is_own_page_or_no_page(request):  # #16867
        raise HTTPException(status_code=403, detail="Local sign-in is only for this machine")
    owner = db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).first()
    if not owner:
        raise HTTPException(status_code=404, detail="No owner account")
    settings = get_settings()
    token = issue_token(owner, settings)  # #16867
    return LoginResponse(token=token, user=UserResponse.model_validate(owner))


# #7915 (Todd's ruling, Pantheon msg 75189: "I shouldn't need a password to get
# into Audiplex on my own phone"): a paired phone swaps its device secret for its
# owner's token. Trust model:
#  - No trust on first use. An unknown device only ever lands as PENDING; a
#    person approves it (python -m audiplex.device_auth approve <id>
#    --owner-confirmed "<where the owner said yes>"). Pending rows are capped so
#    nobody can fill the table.
#  - Only sha256(secret) is stored, compared in constant time; a wrong secret
#    for a known device is refused and never overwrites the row.
#  - issue_token stamps the owner's CURRENT token_epoch, so revoke_tokens on the
#    owner no longer locks his approved phone out: its next exchange gets a fresh
#    token. To lock a lost phone out, revoke the DEVICE (device_auth revoke) and
#    then run revoke_tokens for the token it already holds.
#  - settings.device_auth_enabled is off by default: the endpoint is a 404.
#  - Loopback only (#7915 item 1): the phone reaches it through Pantheon's HTTPS
#    proxy (POST /api/audiplex/device-auth on 7861), so the secret never crosses
#    the LAN in clear. A LAN/Tailscale caller, or any proxy header, gets 403.
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")  # #7915
DEVICE_SECRET_RE = re.compile(r"^[\x21-\x7e]{32,128}$")  # #7915 printable ASCII, no spaces
MAX_PENDING_DEVICES = 10  # #7915


class DeviceSignInRequest(BaseModel):  # #7915
    device_id: str = ""  # #7915 defaults: a missing field gets OUR 422, which never echoes the body (secret)
    secret: str = ""  # #7915
    label: str = ""  # #7915


def hash_device_secret(secret: str) -> str:  # #7915
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()  # #7915


@router.post("/device", response_model=LoginResponse)  # #7915
def device_sign_in(body: DeviceSignInRequest, request: Request, db: Session = Depends(get_db)):  # #7915
    settings = get_settings()  # #7915
    if not getattr(settings, "device_auth_enabled", False):  # #7915
        raise HTTPException(status_code=404, detail="Device sign-in is off")  # #7915
    if not is_true_loopback(request) or not is_own_page_or_no_page(request):  # #7915 item 1: only Pantheon's HTTPS proxy on this machine, never plain HTTP off the LAN
        raise HTTPException(status_code=403, detail="Device sign-in only through the local proxy")  # #7915
    if not DEVICE_ID_RE.fullmatch(body.device_id or "") or not DEVICE_SECRET_RE.fullmatch(body.secret or ""):  # fullmatch: "$" lets a trailing newline through  # #7915
        raise HTTPException(status_code=422, detail="Bad device id or secret")  # #7915
    digest = hash_device_secret(body.secret)  # #7915
    now = datetime.now(timezone.utc)  # #7915
    row = db.query(DeviceCredential).filter(DeviceCredential.device_id == body.device_id).first()  # #7915
    if row is None:  # #7915
        db.execute(delete(DeviceCredential).execution_options(synchronize_session=False).where(  # #7915 H5: pending rows expire (only new ids pay this write)
            DeviceCredential.status == "pending",  # #7915
            DeviceCredential.created_at < now - PENDING_DEVICE_TTL))  # #7915
        label = (body.label or "").encode("utf-8", "ignore").decode("utf-8").strip()[:100]  # #7915 drops lone surrogates
        db.add(DeviceCredential(device_id=body.device_id, secret_hash=digest,  # #7915
                                label=label, status="pending"))  # #7915
        try:  # #7915 H5: insert first, then count inside the same write transaction, so the cap is exact
            db.flush()  # #7915
            pending = db.query(DeviceCredential).filter(DeviceCredential.status == "pending").count()  # #7915
            if pending > MAX_PENDING_DEVICES:  # #7915
                db.rollback()  # #7915
                raise HTTPException(status_code=429, detail="Too many devices waiting")  # #7915
            db.commit()  # #7915
            return JSONResponse(status_code=202, content={"status": "pending"})  # #7915
        except IntegrityError:  # #7915 H5: lost a first-contact race for this id; judge the winner's row
            db.rollback()  # #7915
            row = db.query(DeviceCredential).filter(DeviceCredential.device_id == body.device_id).first()  # #7915
            if row is None:  # #7915
                raise HTTPException(status_code=409, detail="Retry")  # #7915
    if not hmac.compare_digest(row.secret_hash, digest):  # #7915
        raise HTTPException(status_code=401, detail="Device not recognized")  # #7915
    if row.status == "pending":  # #7915
        return JSONResponse(status_code=202, content={"status": "pending"})  # #7915
    if row.status != "approved" or row.user_id is None:  # #7915
        raise HTTPException(status_code=401, detail="Device revoked")  # #7915
    # H2 (#7915): the approval check, the epoch read and the signing share ONE write
    # transaction. The conditional UPDATE takes SQLite's write lock, so a device revoke
    # or an owner epoch bump either committed before it (rowcount 0, or the new epoch is
    # read) or waits until after we commit (and then invalidates this token). The token
    # is built from that snapshot and only returned once the commit succeeds.
    res = db.execute(update(DeviceCredential).execution_options(synchronize_session=False)  # #7915
                     .where(DeviceCredential.id == row.id, DeviceCredential.device_id == body.device_id,  # #7915
                            DeviceCredential.secret_hash == digest,  # #7915 a recycled row id can't stand in
                            DeviceCredential.status == "approved",  # #7915
                            DeviceCredential.user_id == row.user_id)  # #7915
                     .values(last_used_at=now))  # #7915
    if res.rowcount != 1:  # #7915 revoked or re-owned since we read it
        db.rollback()  # #7915
        raise HTTPException(status_code=401, detail="Device revoked")  # #7915
    snap = db.execute(select(User.id, User.username, User.is_admin, User.token_epoch)  # #7915
                      .where(User.id == row.user_id)).first()  # #7915
    if snap is None:  # #7915
        db.rollback()  # #7915
        raise HTTPException(status_code=401, detail="Device not recognized")  # #7915
    token = create_token(snap.id, snap.username, settings.jwt_secret,  # #7915
                         token_hours_for(snap, settings), epoch=snap.token_epoch or 0)  # #7915
    db.commit()  # #7915
    user = db.get(User, snap.id)  # #7915
    return LoginResponse(token=token, user=UserResponse.model_validate(user))  # #7915


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user)):
    return user


@router.post("/change-password", response_model=LoginResponse)
def change_password(
    body: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Change your own password. Requires the current one, so a stolen token
    alone can't lock the real owner out."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    if len(body.new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"New password must be at least {MIN_PASSWORD_LENGTH} characters",
        )

    user.password_hash = hash_password(body.new_password)
    db.commit()
    db.refresh(user)

    # Hand back a fresh token so the caller isn't left holding one it might
    # reasonably assume was invalidated by the password change.
    settings = get_settings()
    token = issue_token(user, settings)  # #16867
    return LoginResponse(token=token, user=UserResponse.model_validate(user))


@router.post("/users/{user_id}/reset-password", response_model=UserResponse)
def reset_password(
    user_id: int,
    body: ResetPasswordRequest,
    admin: User = Depends(get_admin_user),
    db: Session = Depends(get_db),
):
    """Admin-only reset of another account's password, for when someone
    forgets theirs. No current-password check — that's the whole point."""
    if len(body.new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"New password must be at least {MIN_PASSWORD_LENGTH} characters",
        )

    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    target.password_hash = hash_password(body.new_password)
    db.commit()
    db.refresh(target)
    return UserResponse.model_validate(target)
