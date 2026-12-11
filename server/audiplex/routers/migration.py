# #7052 P3: the old Audiplex app's export inventory for the Pantheon merge.
"""Store the inventory the old Audiplex phone app exports before the merge.

The merged Pantheon app is another Android package, so it cannot read the old
app's private files. The old app PUTs one JSON inventory here (positions with
their push outcome, copied book uris, non-secret settings, history); Solace
checks it per id, and the merged app reads it back after sign-in. Every upload
is kept (never overwritten, never deleted); GET returns the newest.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from audiplex.auth import get_current_user
from audiplex.config import get_settings

router = APIRouter(prefix="/api/client", tags=["migration"])

MAX_BYTES = 20 * 1024 * 1024
SECRET_KEYS = {"auth_token", "token", "password", "jwt"}


def _root() -> Path:
    return Path(getattr(get_settings(), "migration_dir", "./migration"))


def _user_dir(user) -> Path:
    return _root() / str(user.id)


def _secret_path(node, path: str = "$") -> str | None:
    """Path of the first key that names a secret, or None."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}"
            if str(key).lower() in SECRET_KEYS:
                return here
            found = _secret_path(value, here)
            if found:
                return found
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found = _secret_path(value, f"{path}[{i}]")
            if found:
                return found
    return None


@router.put("/migration-inventory")
def put_inventory(request: Request, payload: dict = Body(...), user=Depends(get_current_user)):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"inventory is {declared} bytes; cap {MAX_BYTES}")
    if payload.get("schema") != 1:
        raise HTTPException(status_code=422, detail="schema must be 1")
    secret = _secret_path(payload)
    if secret:
        raise HTTPException(status_code=422, detail=f"secret key not allowed: {secret}")

    for key in ("positions", "downloads"):
        if not isinstance(payload.get(key) or [], list):
            raise HTTPException(status_code=422, detail=f"{key} must be a list")
    count = {k: len(payload.get(k) or []) for k in ("positions", "downloads")}

    now = datetime.now(timezone.utc)
    stored = dict(payload)
    stored["received_at"] = now.isoformat()
    try:
        data = json.dumps(stored, ensure_ascii=False, indent=1, allow_nan=False).encode("utf-8")
    except (ValueError, UnicodeEncodeError) as e:  # NaN/Infinity, lone surrogates: GET could not serve it back
        raise HTTPException(status_code=422, detail=f"inventory is not storable JSON: {e}")
    size = len(data)
    if size > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"inventory is {size} bytes; cap {MAX_BYTES}")

    folder = _user_dir(user)
    folder.mkdir(parents=True, exist_ok=True)
    # Timestamp first so names sort newest-last; a random suffix so two uploads never share a name.
    name = f"inventory-{now.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:12]}.json"
    tmp = folder / f".{name}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "xb") as f:
        f.write(data)
    try:
        os.link(tmp, folder / name)  # no-clobber publish: fails if the name exists
    finally:
        os.unlink(tmp)

    return {
        "stored": name,
        "received_at": stored["received_at"],
        "bytes": size,
        "count": count,
    }


def _stored(user) -> list[Path]:
    folder = _user_dir(user)
    if not folder.is_dir():
        return []
    return sorted(folder.glob("inventory-*.json"), reverse=True)


@router.get("/migration-inventory")
def get_inventory(user=Depends(get_current_user)):
    files = _stored(user)
    if not files:
        raise HTTPException(status_code=404, detail="no inventory uploaded")
    with open(files[0], encoding="utf-8") as f:
        return json.load(f)


@router.get("/migration-inventory/list")
def list_inventories(user=Depends(get_current_user)):
    out = []
    for p in _stored(user):
        try:
            with open(p, encoding="utf-8") as f:
                received = json.load(f).get("received_at")
        except (OSError, ValueError):
            received = None
        out.append({"name": p.name, "bytes": p.stat().st_size, "received_at": received})
    return out
