"""Revoke every token one user holds by bumping their token_epoch (#16867).

Tokens carry the user's epoch as the "ep" claim (none counts as 0); a token
whose ep no longer matches is refused with 401. Other users' tokens, service
accounts included, are untouched. This is the revocation the owner's 100-year
token never had; rotating jwt_secret instead kills every token on the server.

Run from the server/ directory:

    python -m audiplex.revoke_tokens --username admin          # dry run
    python -m audiplex.revoke_tokens --username admin --apply

The server reads the epoch from the DB on every request, so no restart is
needed. The revoked user signs in again (the phone app; the /web page on this
machine signs itself in through /api/auth/local).
"""

import argparse
import sys

from sqlalchemy import func, update

from audiplex.config import get_settings
from audiplex.database import get_db, init_db
from audiplex.models import User


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--username", required=True)
    parser.add_argument("--apply", action="store_true", help="actually bump (default: dry run)")
    args = parser.parse_args(argv)

    init_db(get_settings().database_url)
    db_gen = get_db()
    db = next(db_gen)
    try:
        user = db.query(User).filter(User.username == args.username).first()
        if user is None:
            print(f"No user '{args.username}'", file=sys.stderr)
            return 2
        old = user.token_epoch or 0
        if not args.apply:
            print(f"DRY RUN: would bump '{user.username}' (id={user.id}) token_epoch {old} -> {old + 1}")
            return 0
        # One atomic UPDATE, so two concurrent runs can't both read the same epoch.
        db.execute(update(User).where(User.id == user.id)
                   .values(token_epoch=func.coalesce(User.token_epoch, 0) + 1))
        db.commit()
        db.refresh(user)
        print(f"Revoked: '{user.username}' (id={user.id}) token_epoch {old} -> {user.token_epoch}")
        return 0
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass


if __name__ == "__main__":
    sys.exit(main())
