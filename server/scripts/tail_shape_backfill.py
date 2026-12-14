"""#4921: idle-gated backfill of tracks.tail_kind (how a song ends: cliff / stinger / natural).

Dry-run by default (prints counts and a sample). --apply measures, one ffmpeg at a time,
1 thread, below-normal, and only while the gate holds: >= 12 GB RAM free, >= 10 min
without input, phone not streaming (loudness_backfill's gate, #5683). The gate is checked
before every track (each takes well under a second), so it stops the moment Todd is back.
Run on Athena overnight or idle-gated here; never on a GPU.
"""  # #4921
import argparse
import sqlite3
import sys
import time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from audiplex.tail_shape import measure_tail  # noqa: E402  # #4921
from loudness_backfill import make_gate  # noqa: E402  # #4921 same idle/RAM/phone gate

SELECT = ("SELECT id, title, file_path, end_trim_seconds FROM tracks "
          "WHERE content_kind = 'music' AND file_path IS NOT NULL "
          "AND (tail_kind IS NULL OR tail_trim IS NOT end_trim_seconds) ORDER BY id")  # #4921


def select_todo(con, max_tracks=0):  # #4921
    cols = {r[1] for r in con.execute("PRAGMA table_info(tracks)")}
    if "tail_kind" not in cols:
        raise SystemExit("tracks.tail_kind is missing: restart the Audiplex server once to migrate")
    rows = con.execute(SELECT).fetchall()
    return rows[:max_tracks] if max_tracks else rows


def run(con, todo, *, measure=measure_tail, gate=lambda: True, sleep=time.sleep,
        emit=print, poll_s=60.0):  # #4921
    res = {"cliff": 0, "stinger": 0, "natural": 0, "failed": 0}
    for n, (tid, title, path, trim) in enumerate(todo, 1):
        while not gate():
            sleep(poll_s)
        try:
            kind = measure(path, trim)
        except Exception:
            res["failed"] += 1
            continue
        con.execute("UPDATE tracks SET tail_kind = ?, tail_trim = ? WHERE id = ?", (kind, trim, tid))
        con.commit()
        res[kind] += 1
        if kind != "natural":
            emit(f"{kind}\t{tid}\t{title}")
        if n % 250 == 0:
            emit(f"progress {n}/{len(todo)} {res}")
    return res


def main(argv=None):  # #4921
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(SERVER / "audiplex.db"))
    ap.add_argument("--max-tracks", type=int, default=0)
    ap.add_argument("--poll-s", type=float, default=60)
    ap.add_argument("--min-ram-gb", type=float, default=12.0)
    ap.add_argument("--min-idle-s", type=float, default=600)
    ap.add_argument("--apply", action="store_true", help="measure and write (default: dry run)")
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db, timeout=30)
    try:
        todo = select_todo(con, a.max_tracks)
        print(f"to label: {len(todo)}")
        if not a.apply:
            for row in todo[:5]:
                print("  ", row[0], row[1])
            return 0
        res = run(con, todo, gate=make_gate(a.min_ram_gb, a.min_idle_s), poll_s=a.poll_s)
    finally:
        con.close()
    print(f"done: {res}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
