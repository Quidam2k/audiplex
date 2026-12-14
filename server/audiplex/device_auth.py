"""Pair, list and revoke phones that sign in with a device secret (#7915).

A phone that has never been seen lands as PENDING when it first calls
POST /api/auth/device. Nothing signs it in until a person approves it here,
naming where the owner said yes. There is no trust on first use.

Run from the server/ directory:

    python -m audiplex.device_auth list
    python -m audiplex.device_auth approve <device_id> --code ABCD-1234 --owner-confirmed "<where the owner said yes>"
    python -m audiplex.device_auth revoke <device_id>
    python -m audiplex.device_auth forget <device_id>     # pending/revoked only: lets it pair again

The endpoint itself is off unless config.yaml sets device_auth_enabled: true.
--code is the pairing code the phone shows on its pairing screen (and logs under
AudiplexAuth); approve refuses unless it matches the row, so a look-alike request
from another device can't be approved by mistake (#7915 item 4).
"""  # #7915

import argparse  # #7915
import sys  # #7915
from datetime import datetime, timedelta, timezone  # #7915

from sqlalchemy import and_, delete, update  # #7915 H4

from audiplex.config import get_settings  # #7915
from audiplex.database import get_db, init_db  # #7915
from audiplex.models import DeviceCredential, User  # #7915

PENDING_DEVICE_TTL = timedelta(hours=24)  # #7915 H5: an unapproved request older than this is dropped, never approved


def _owner(db, settings):  # #7915 the configured owner, else the first admin
    name = getattr(settings, "dj_owner_username", "") or ""  # #7915
    user = db.query(User).filter(User.username == name).first() if name else None  # #7915
    if user is None:  # #7915
        user = db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).first()  # #7915
    return user  # #7915


def _safe(v):  # #7915 H3: a phone-supplied label can't move the cursor or fake a line
    return "".join(ch if ch.isprintable() else f"\\x{ord(ch):02x}" for ch in (v or "")) or "-"  # #7915


def _conflict(device_id, verb):  # #7915 H4: the row changed between our read and our write
    print(f"Refused: {device_id} changed while {verb}; run list and try again.", file=sys.stderr)  # #7915
    return 3  # #7915


def _same(row):  # #7915 H4: the row we read, not a later one that reused its id
    return and_(DeviceCredential.id == row.id, DeviceCredential.device_id == row.device_id,  # #7915
                DeviceCredential.secret_hash == row.secret_hash)  # #7915


def pairing_code(device_id: str) -> str:  # #7915 item 4: the phone shows the same code (DeviceCredentials.pairingCode)
    head = (device_id or "")[:8].upper()  # #7915
    return f"{head[:4]}-{head[4:]}"  # #7915


def _norm_code(code: str) -> str:  # #7915 "abcd 1234", "ABCD-1234" and "abcd1234" all match
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())  # #7915


def _fmt(v):  # #7915
    return v.strftime("%Y-%m-%d %H:%M:%SZ") if isinstance(v, datetime) else (v or "-")  # #7915


def _run(args, db, settings) -> int:  # #7915
    if args.cmd == "list":  # #7915
        rows = db.query(DeviceCredential).order_by(DeviceCredential.id).all()  # #7915
        if not rows:  # #7915
            print("No devices.")  # #7915
        for r in rows:  # #7915 never prints the secret hash
            print(f"{r.device_id}  {r.status:<8}  code={pairing_code(r.device_id)}  label={_safe(r.label)}  created={_fmt(r.created_at)}  "  # #7915
                  f"approved={_fmt(r.approved_at)}  last_used={_fmt(r.last_used_at)}")  # #7915
        return 0  # #7915

    row = db.query(DeviceCredential).filter(DeviceCredential.device_id == args.device_id).first()  # #7915
    if row is None:  # #7915
        print(f"No device '{args.device_id}'", file=sys.stderr)  # #7915
        return 2  # #7915

    label = _safe(row.label)  # #7915 read before any write: the row may be gone after
    if args.cmd == "approve":  # #7915
        note = (args.owner_confirmed or "").strip()  # #7915
        if not note:  # #7915
            print("Refused: --owner-confirmed must say where the owner said yes.", file=sys.stderr)  # #7915
            return 2  # #7915
        if not args.code or _norm_code(args.code) != _norm_code(pairing_code(row.device_id)):  # #7915 item 4
            print("Refused: --code must match the pairing code on the phone's own screen "  # #7915 never echo the row's code: read it off the phone
                  "(list shows each request's code beside its id).", file=sys.stderr)  # #7915
            return 2  # #7915
        if row.status == "approved":  # #7915
            print(f"Already approved: {row.device_id}")  # #7915
            return 0  # #7915
        if row.status != "pending":  # #7915
            print(f"Refused: {row.device_id} is {row.status}; forget it and let the phone pair again.", file=sys.stderr)  # #7915
            return 2  # #7915
        owner = _owner(db, settings)  # #7915
        if owner is None:  # #7915
            print("Refused: no owner account.", file=sys.stderr)  # #7915
            return 2  # #7915
        res = db.execute(update(DeviceCredential).execution_options(synchronize_session=False)  # #7915 H4: only a row that is STILL pending
                         .where(_same(row), DeviceCredential.status == "pending",  # #7915
                                DeviceCredential.created_at >= datetime.now(timezone.utc) - PENDING_DEVICE_TTL)  # #7915 H5
                         .values(status="approved", user_id=owner.id,  # #7915
                                 approved_at=datetime.now(timezone.utc), approved_note=note[:300]))  # #7915
        if res.rowcount != 1:  # #7915
            db.rollback()  # #7915
            return _conflict(args.device_id, "approving")  # #7915
        db.commit()  # #7915
        print(f"Approved: {args.device_id} ({label}) signs in as '{owner.username}'.")  # #7915
        return 0  # #7915

    if args.cmd == "revoke":  # #7915
        res = db.execute(update(DeviceCredential).execution_options(synchronize_session=False).where(_same(row))  # #7915 H4
                         .values(status="revoked"))  # #7915
        if res.rowcount != 1:  # #7915 forgotten meanwhile
            db.rollback()  # #7915
            return _conflict(args.device_id, "revoking")  # #7915
        db.commit()  # #7915
        print(f"Revoked: {args.device_id}. A token it already holds stays valid until: "  # #7915
              f"python -m audiplex.revoke_tokens --username <owner> --apply")  # #7915
        return 0  # #7915

    if args.cmd == "forget":  # #7915
        if row.status == "approved":  # #7915
            print(f"Refused: {row.device_id} is approved; revoke it first.", file=sys.stderr)  # #7915
            return 2  # #7915
        res = db.execute(delete(DeviceCredential).execution_options(synchronize_session=False)  # #7915 H4: never delete a row approved since we read it
                         .where(_same(row),  # #7915
                                DeviceCredential.status.in_(("pending", "revoked"))))  # #7915
        if res.rowcount != 1:  # #7915
            db.rollback()  # #7915
            return _conflict(args.device_id, "forgetting")  # #7915
        db.commit()  # #7915
        print(f"Forgot: {args.device_id}. It can pair again.")  # #7915 the row is gone: don't touch it
        return 0  # #7915
    return 2  # #7915


def _parser() -> argparse.ArgumentParser:  # #7915
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])  # #7915
    sub = p.add_subparsers(dest="cmd", required=True)  # #7915
    sub.add_parser("list")  # #7915
    a = sub.add_parser("approve")  # #7915
    a.add_argument("device_id")  # #7915
    a.add_argument("--owner-confirmed", default="", help="where the owner said yes (message id, date)")  # #7915
    a.add_argument("--code", default="", help="the pairing code shown on the phone, e.g. ABCD-1234")  # #7915 item 4
    for name in ("revoke", "forget"):  # #7915
        sub.add_parser(name).add_argument("device_id")  # #7915
    return p  # #7915


def main(argv=None, session=None) -> int:  # #7915 session: a test's DB session, used as-is
    args = _parser().parse_args(argv)  # #7915
    settings = get_settings()  # #7915
    if session is not None:  # #7915
        return _run(args, session, settings)  # #7915
    init_db(settings.database_url)  # #7915
    db_gen = get_db()  # #7915
    db = next(db_gen)  # #7915
    try:  # #7915
        return _run(args, db, settings)  # #7915
    finally:  # #7915
        try:  # #7915
            next(db_gen)  # #7915
        except StopIteration:  # #7915
            pass  # #7915


if __name__ == "__main__":  # #7915
    sys.exit(main())  # #7915
