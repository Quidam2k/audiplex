"""Authentication endpoints — register, login, current user."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from audiplex.auth import (
    decode_token,
    get_admin_user,
    get_current_user,
    hash_password,
    issue_token,  # #16867
    token_epoch_ok,  # #16867
    verify_password,
)
from audiplex.config import get_settings
from audiplex.database import get_db
from audiplex.models import User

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
