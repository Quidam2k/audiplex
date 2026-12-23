"""#8345 Bring the spoken-word import list into Audiplex, a book at a time.

    python scripts/import_spoken_word.py --db <copy.db> --covers <dir> --pilot 25      # scratch pilot
    python scripts/import_spoken_word.py --backup                                      # live: back up, then all
    python scripts/import_spoken_word.py --whats-new                                   # recordings the list has never seen

Resumable: a book already in with the same files is skipped, so running it again carries on. Between
books it stops while the owner is at the machine or using Pantheon (exit 3, run it again later), when
STOP appears in the data folder, and after --limit new books. It refuses the live database until the
running server knows the shelf: an older one would move every imported book in with the Audible ones. It only ever adds or updates books on
the Spoken Word shelf; it deletes nothing. Nothing on the library drive is written.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SERVER), str(SERVER.parent)]
DATA = SERVER / "data" / "spoken_word"
LIVE_DB = SERVER / "audiplex.db"
LIVE_SERVER = "http://127.0.0.1:8100"


def owner_present() -> str:
    """Why the job should wait, or ''. Can't tell = wait."""
    try:
        import audiplex_paths
        src = audiplex_paths.pantheon("src")
        if src not in sys.path:
            sys.path.append(src)
        import desk_idle
        seen = desk_idle.using()
        return str(seen.get("why") or "present") if seen.get("present") else ""
    except Exception as exc:
        return f"can't tell whether he is here: {exc!r}"


def server_unready() -> str:
    """Why the running server can't take the import yet, or ''. Can't tell = not ready. A server from
    before the shelf ignores the filter, so both lists come back the same."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path: str, token: str = "", data: bytes | None = None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with opener.open(urllib.request.Request(LIVE_SERVER + path, data=data, headers=headers), timeout=60) as r:
            return json.load(r)

    try:
        token = call("/api/auth/local", data=b"")["token"]
        everything, spoken = ({b["id"] for b in call(f"/api/library/books{q}", token)} for q in ("", "?shelf=spoken_word"))
    except Exception as exc:
        return f"can't ask the server: {exc!r}"
    return "it runs code from before the Spoken Word shelf; restart it first" if everything == spoken else ""


def whats_new(root: str, inventory: Path) -> list[str]:
    """#8514 what sits in the library folder now but not in the inventory the list was made from. One
    folder listing; it sees a new recording or folder at the top, not a file added inside an old one."""
    known = {t["name"].lower() for t in json.loads(inventory.read_text(encoding="utf-8"))["titles"]}
    return sorted(e.name for e in Path(root).iterdir() if e.name.lower() not in known)


def pilot_pick(books: list[dict], n: int) -> list[dict]:
    """n books of different shapes: one file, many files, joined parts, each collection, no series, longest..."""
    picked: list[dict] = []

    def take(rows, count):
        for b in rows:
            if count and b not in picked and len(picked) < n:
                picked.append(b)
                count -= 1

    take(sorted(books, key=lambda b: -len(b["files"])), 2)
    take([b for b in books if any(f.startswith("joined from") and "loose" in f for f in b["flags"])], 4)
    take([b for b in books if any(f.startswith("joined from") and "folders" in f for f in b["flags"])], 3)
    take([b for b in books if any(f.startswith("incomplete") for f in b["flags"])], 1)
    take([b for b in books if any("Audible" in f for f in b["flags"])], 1)
    for ext in (".m4b", ".m4a", ".ogg"):
        take([b for b in books if b["files"][0][0].lower().endswith(ext)], 1)
    for group in sorted({b["collection"] for b in books}):
        take([b for b in books if b["collection"] == group][7:], 1)
    take([b for b in books if b["author"] == "Unknown"], 1)
    take(books[::max(1, len(books) // n)], n)
    return picked


def backup(db: str) -> Path:
    target = Path(f"{db}.bak-spoken-{time.strftime('%Y%m%dT%H%M%S')}")
    src, dst = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError(f"backup {target} failed its check")
    finally:
        dst.close()
        src.close()
    return target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", type=Path, default=DATA / "import_list.json")
    ap.add_argument("--db", default=str(LIVE_DB))
    ap.add_argument("--covers", default=str(SERVER / "covers"))
    ap.add_argument("--pilot", type=int, default=0, help="only this many, of different shapes")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many new or changed books")
    ap.add_argument("--pace", type=float, default=0.2, help="seconds to rest after each book")
    ap.add_argument("--backup", action="store_true", help="back the database up first")
    ap.add_argument("--even-if-present", action="store_true", help="don't stop while he is here (small runs)")
    ap.add_argument("--whats-new", action="store_true", help="only say which recordings are not in the inventory yet")
    args = ap.parse_args(argv)

    if args.whats_new:
        import audiplex_paths
        inventory = Path(audiplex_paths.pantheon("data", "audiobook_whisper", "spoken_word_inventory.json"))
        new = whats_new(json.loads(args.list.read_text(encoding="utf-8"))["root"], inventory)
        print(f"{len(new)} not in the inventory yet" + "".join(f"\n  {name}" for name in new))
        return 0

    from audiplex.database import get_engine
    from audiplex.scanners.spoken_word_import import import_entry, settle_rows
    from sqlalchemy.orm import sessionmaker

    if not Path(args.db).exists():
        print(f"no database at {args.db}")
        return 2
    if Path(args.db).resolve() == LIVE_DB.resolve() and (why := server_unready()):
        print(f"nothing imported: {why}")
        return 2
    plan = json.loads(args.list.read_text(encoding="utf-8"))
    books = pilot_pick(plan["books"], args.pilot) if args.pilot else plan["books"]
    if args.backup:
        print(f"backup: {backup(args.db)}", flush=True)
    db = sessionmaker(bind=get_engine(f"sqlite:///{Path(args.db).as_posix()}"))()
    counts: dict[str, int] = {}
    problems: list[str] = []
    seen: dict = {}  # folder listings, shared by the whole run
    listed = {str(Path(plan["root"], b["key"])).lower() for b in plan["books"]}
    slowest, began, stopped = 0.0, time.time(), ""
    try:
        moved = settle_rows(db, plan["root"], plan["books"])
        if moved:
            print(f"{moved} books already in moved to their new place in the list", flush=True)
        for n, entry in enumerate(books, 1):
            if (DATA / "STOP").exists():
                stopped = "STOP file"
            elif not args.even_if_present and n % 5 == 1:
                stopped = owner_present()
            if args.limit and counts.get("added", 0) + counts.get("updated", 0) >= args.limit:
                stopped = f"limit of {args.limit}"
            if stopped:
                break
            t0 = time.time()
            try:
                action, detail = import_entry(db, plan["root"], entry, args.covers, seen)
            except Exception as exc:
                db.rollback()
                action, detail = "error", repr(exc)[:200]
            counts[action] = counts.get(action, 0) + 1
            slowest = max(slowest, time.time() - t0)
            if action in ("missing", "conflict", "held", "error"):
                problems.append(f"{action}: {entry['author']} - {entry['title']}: {detail}")
            if action != "unchanged":
                time.sleep(args.pace)
            if n % 100 == 0:
                print(f"{n}/{len(books)} {counts}", flush=True)
    finally:
        db.close()
    done = sum(counts.values())
    con = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro", uri=True)
    try:  # left over from an older list: named here, never deleted by this script
        orphans = [f"{i} {t}" for i, t, p in con.execute(
            "SELECT id, title, file_path FROM books WHERE shelf = 'spoken_word'") if str(Path(p)).lower() not in listed]
    finally:
        con.close()
    state = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "db": args.db, "listed": len(books), "seen": done, "counts": counts,
             "stopped": stopped, "seconds": round(time.time() - began, 1), "slowest_book_s": round(slowest, 2),
             "problems": problems, "on_the_shelf_but_not_listed": orphans}
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "import_state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{done} of {len(books)} looked at: {counts}; {state['seconds']} s, slowest {state['slowest_book_s']} s"
          + (f"; stopped: {stopped}" if stopped else ""))
    if orphans:
        print(f"{len(orphans)} on the shelf are not in the list: {'; '.join(orphans[:10])}")
    for p in problems[:20]:
        print("  " + p)
    return 3 if stopped and not stopped.startswith("limit") else 0


if __name__ == "__main__":
    sys.exit(main())
