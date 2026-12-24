"""#990: copy the length, title, album and artist of the recording behind each stored lyric.

dj_notes.db keeps the lyric text and an LRCLIB id, but its duration column is our own
library's, so nothing there proves the lyric was timed to the recording we play. This reads
the LRCLIB dump (by primary key, read-only) and writes server/data/lyric_sources.db, which
dj_vocal_window needs. Re-run it after a lyrics import; ids already copied are skipped.

    python server/scripts/build_lyric_sources.py --dump <lrclib.sqlite3> [--notes <dj_notes.db>] [--out <db>]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audiplex import dj_vocal_window as vw  # noqa: E402


def build(dump: Path, notes: Path, out: Path) -> tuple[int, int]:
    """(copied, not in the dump)."""
    with closing(sqlite3.connect(f"file:{notes.as_posix()}?mode=ro", uri=True, timeout=5)) as db:
        wanted = {r[0] for r in db.execute(
            "SELECT DISTINCT lrclib_id FROM lyrics WHERE lrclib_id IS NOT NULL"
            " AND (status = 'instrumental' OR (status = 'ok' AND synced IS NOT NULL))")}
    out.parent.mkdir(parents=True, exist_ok=True)
    copied = missing = 0
    with closing(sqlite3.connect(out)) as to, \
            closing(sqlite3.connect(f"file:{dump.as_posix()}?mode=ro&immutable=1", uri=True)) as src:
        to.execute("CREATE TABLE IF NOT EXISTS recordings (lrclib_id INTEGER PRIMARY KEY, artist TEXT,"
                   " title TEXT, album TEXT, duration REAL)")
        wanted -= {r[0] for r in to.execute("SELECT lrclib_id FROM recordings")}
        for n, lid in enumerate(sorted(wanted), 1):  # id order = file order
            row = src.execute("SELECT id, artist_name, name, album_name, duration FROM tracks WHERE id = ?",
                              (lid,)).fetchone()
            if row is None:
                missing += 1
            else:
                to.execute("INSERT INTO recordings VALUES (?, ?, ?, ?, ?)", row)
                copied += 1
            if n % 500 == 0:
                to.commit()
        to.commit()
    return copied, missing


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dump", type=Path, required=True)
    ap.add_argument("--notes", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if not args.dump.is_file():
        ap.error(f"no dump at {args.dump}")
    copied, missing = build(args.dump, args.notes or vw._notes_db(), args.out or vw.sources_db())
    print(f"copied {copied}, not in the dump {missing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
