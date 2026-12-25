"""Fill MISSING book covers (#8727). Never replaces a cover.

    python -m audiplex.cover_fill plan  --stage DIR [--watch JSON...] [--libation DB]
    python -m audiplex.cover_fill apply --stage DIR [--exclude IDS] [--dry-run]
    python -m audiplex.cover_fill undo  [--ids IDS]

`plan` only reads the db and cache and stages images; `apply` writes the staged
ones into the cache and logs them to a ledger; `undo` takes them back out.
"""

import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

import mutagen

from audiplex.utils.cover_art import extract_embedded_cover, get_cover_path

SOURCES = ("folder", "embedded", "youtube_meditation", "youtube_channel", "podcast", "libation")
AUDIO_EXTS = {".mp3", ".m4a", ".m4b", ".mp4", ".ogg", ".flac", ".wma"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
MIN_IMAGE, MAX_IMAGE = 2 * 1024, 10 * 1024 * 1024
MAX_EMBEDDED_TRIES = 40
ITUNES_IMAGE = "{http://www.itunes.com/dtds/podcast-1.0.dtd}image"

_last_request = 0.0


def fetch(url: str) -> bytes | None:
    """GET `url`; None on any failure or a body over 10 MB. Tests replace this."""
    global _last_request
    if not url.lower().startswith(("https://", "http://")):  # feed URLs are untrusted: no file://
        return None
    time.sleep(max(0.0, _last_request + 0.5 - time.monotonic()))
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (cover-fill)", "Accept-Language": "en-US"})
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(MAX_IMAGE + 1)
        return data if len(data) <= MAX_IMAGE else None
    except Exception:
        return None
    finally:
        _last_request = time.monotonic()


def image_ext(data: bytes | None) -> str | None:
    """'jpg' / 'png' for a usable image, else None."""
    if not data or not MIN_IMAGE <= len(data) <= MAX_IMAGE:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return None


def fetched(url: str, detail: str | None = None) -> tuple[bytes, str] | None:
    data = fetch(url)
    return (data, detail or url) if image_ext(data) else None


def connect(db: str, mode: str) -> sqlite3.Connection:
    """Open an existing db ('ro' or 'rw'); never creates one."""
    return sqlite3.connect(f"{Path(db).absolute().as_uri()}?mode={mode}", uri=True, timeout=30)


def norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


# --- sources: each returns (image bytes, detail) or None ---------------------

def from_folder(book, ctx):
    shelf = book["shelf"]
    if not (shelf == "spoken_word" or (shelf is None and book["category"] != "meditation")):
        return None
    folder = Path(book["file_path"])
    if not folder.is_dir():
        return None
    own = norm(book["file_path"])
    under = os.path.join(own, "")
    for other_id, other in ctx["paths"]:
        if other_id != book["id"] and (other == own or other.startswith(under)):
            return None

    def rank(path):
        name = path.name.lower()
        if "back" not in name and any(w in name for w in ("cover", "front", "folder")):
            tier = 0
        elif not name.startswith("albumart") and not any(w in name for w in ("back", "scan", "tape")):
            tier = 1
        else:
            tier = 2
        return tier, -path.stat().st_size, name

    images = [p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS and p.is_file()]
    for path in sorted(images, key=rank):
        if MIN_IMAGE <= path.stat().st_size <= MAX_IMAGE:
            data = path.read_bytes()
            if image_ext(data):
                return data, str(path)
    return None


def audio_files(book, ctx) -> list[str]:
    """Chapter files in order, else the book's own file, else its folder's audio."""
    rows = ctx["conn"].execute(
        'SELECT file_path FROM chapters WHERE book_id=? ORDER BY "index"', (book["id"],))
    files = list(dict.fromkeys(r[0] for r in rows if r[0]))
    if files:
        return files
    path = Path(book["file_path"])
    if path.is_file():
        return [str(path)]
    if path.is_dir():
        return sorted(str(p) for p in path.iterdir()
                      if p.suffix.lower() in AUDIO_EXTS and p.is_file())
    return []


def from_embedded(book, ctx):
    for name in audio_files(book, ctx)[:MAX_EMBEDDED_TRIES]:
        art = extract_embedded_cover(Path(name))
        if art and image_ext(art[0]):
            return art[0], name
    return None


def thumbnail(video_id: str, label: str = ""):
    for size in ("maxresdefault", "hqdefault"):
        url = f"https://i.ytimg.com/vi/{video_id}/{size}.jpg"
        found = fetched(url, label + url)
        if found:
            return found
    return None


def from_meditation(book, ctx):
    if book["category"] != "meditation":
        return None
    for name in audio_files(book, ctx)[:MAX_EMBEDDED_TRIES]:
        try:
            tags = mutagen.File(name).tags
            comment = " ".join(str(c) for c in tags.get("\xa9cmt", []))
        except Exception:
            continue
        match = re.search(r"(?:youtu\.be/|watch\?(?:\S*?&)?v=)([\w-]{11})(?![\w-])", comment)
        if match:
            return thumbnail(match[1])
    return None


def safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name or "").strip().rstrip(". ")


def channel_url(channel: dict) -> str | None:
    if channel.get("channel_url"):
        return channel["channel_url"]
    for key, prefix in (("channel_id", "channel/"), ("playlist_id", "playlist?list="), ("handle", "@")):
        if channel.get(key):
            value = channel[key].lstrip("@") if key == "handle" else channel[key]
            return f"https://www.youtube.com/{prefix}{value}"
    return None


def from_channel(book, ctx):
    """Returns a third element naming the source when it fell back to an episode."""
    path = Path(book["file_path"])
    if book["shelf"] != "scrape" or path.parent.name != "Scrape List":
        return None
    for channel in ctx["channels"]:
        if path.name not in (safe_name(channel.get("name")), safe_name(channel.get("slug"))):
            continue
        url = channel_url(channel)
        page = fetch(url) if url else None
        match = page and re.search(
            r'<meta\s+property="og:image"\s+content="([^"]+)"', page.decode("utf-8", "replace"))
        if match:
            image = html.unescape(match[1])
            found = fetched(image, f"channel image {image}")
            if found:
                return found
        break
    # File names are "<date> - <title> [ID].m4a", so the greatest name is the newest.
    for name in sorted((os.path.basename(f) for f in audio_files(book, ctx)), reverse=True):
        match = re.search(r"\[([\w-]{11})\]\.\w+$", name)
        if match:
            found = thumbnail(match[1], "newest episode ")
            return found and (*found, "youtube_video")
    return None


def from_podcast(book, ctx):
    manifest = Path(book["file_path"]) / "manifest.json"
    if book["shelf"] != "scrape" or not manifest.is_file():
        return None
    rss = json.loads(manifest.read_text(encoding="utf-8-sig")).get("rss")
    feed = fetch(rss) if rss else None
    channel = ET.fromstring(feed).find("channel") if feed else None
    if channel is None:
        return None
    itunes = channel.find(ITUNES_IMAGE)
    url = (itunes.get("href") if itunes is not None else None) or channel.findtext("image/url")
    return fetched(url.strip()) if url else None


def from_libation(book, ctx):
    path = Path(book["file_path"])
    folder = path.parent if path.suffix.lower() in AUDIO_EXTS else path
    match = re.search(r" \[([A-Za-z0-9]{10})\]$", folder.name)
    if not match or not ctx["libation"]:
        return None
    with closing(connect(ctx["libation"], "ro")) as conn:
        row = conn.execute(
            "SELECT PictureId FROM Books WHERE AudibleProductId=?", (match[1],)).fetchone()
    if not row or not row[0]:
        return None
    return fetched(f"https://m.media-amazon.com/images/I/{row[0]}._SL500_.jpg")


def find_cover(book, ctx, sources, errors):
    """(source, bytes, detail) from the first source that has an image, else None."""
    scrape = book["shelf"] == "scrape"
    steps = [("folder", from_folder)]
    if not scrape:
        steps.append(("embedded", from_embedded))
    steps += [("youtube_meditation", from_meditation), ("youtube_channel", from_channel),
              ("podcast", from_podcast)]
    if scrape:
        steps.append(("embedded", from_embedded))
    steps.append(("libation", from_libation))
    for source, step in steps:
        if source not in sources:
            continue
        try:
            found = step(book, ctx)
        except Exception as exc:
            errors.append({"id": book["id"], "source": source, "error": repr(exc)})
            continue
        if found:
            data, detail, *renamed = found
            return (renamed[0] if renamed else source), data, detail
    return None


# --- commands ----------------------------------------------------------------

def save_json(path: Path, value) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=1), encoding="utf-8")
    temp.replace(path)


def plan(args) -> int:
    stage = Path(args.stage)
    stage.mkdir(parents=True, exist_ok=True)
    channels = []
    for name in args.watch:
        channels += json.loads(Path(name).read_text(encoding="utf-8-sig")).get("channels", [])
    items, errors, missing, counts = [], [], 0, Counter()

    def save():
        save_json(stage / "plan.json", items)
        save_json(stage / "errors.json", errors)

    with closing(connect(args.db, "ro")) as conn:
        conn.row_factory = sqlite3.Row
        books = conn.execute("SELECT * FROM books ORDER BY id").fetchall()
        ctx = {"conn": conn, "channels": channels, "libation": args.libation,
               "paths": [(b["id"], norm(b["file_path"])) for b in books if b["file_path"]]}
        candidates = [b for b in books
                      if b["has_cover"] == 0 and get_cover_path(b["id"], args.cache) is None
                      # the all-channels mix is no one channel's: its cover is one we make
                      and os.path.basename(b["file_path"] or "") != "_mix_newest_first"]
        candidates = candidates[:args.limit]
        for done, book in enumerate(candidates, 1):
            try:
                found = find_cover(book, ctx, args.sources, errors)
                if found:
                    source, data, detail = found
                    for ext in ("jpg", "png"):  # drop an earlier run's staged image
                        (stage / f"{book['id']}.{ext}").unlink(missing_ok=True)
                    (stage / f"{book['id']}.{image_ext(data)}").write_bytes(data)
                    items.append({"id": book["id"], "title": book["title"], "author": book["author"],
                                  "shelf": book["shelf"], "source": source, "detail": detail})
                    counts[source] += 1
                else:
                    missing += 1
            except Exception as exc:
                errors.append({"id": book["id"], "source": None, "error": repr(exc)})
                missing += 1
            if done % 100 == 0:
                save()
                print(f"{done}/{len(candidates)} checked, {len(items)} found", flush=True)
    save()
    for source, count in sorted(counts.items()):
        print(f"{source}: {count}")
    print(f"candidates: {len(candidates)}\nno source: {missing}\nerrors: {len(errors)}", flush=True)
    return 0


def backup(db: str) -> Path | None:
    """Copy the db beside itself and verify the copy. None if it does not check out."""
    stem = f"{db}.bak-8727-{datetime.now():%Y%m%dT%H%M%S}"
    target, n = Path(stem), 1
    while target.exists():
        target, n = Path(f"{stem}-{n}"), n + 1
    count = "SELECT COUNT(*) FROM books"
    with closing(connect(db, "rw")) as source:
        with closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
        with closing(connect(str(target), "ro")) as copy:
            ok = (copy.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                  and copy.execute(count).fetchone() == source.execute(count).fetchone())
    return target if ok else None


def apply(args) -> int:
    stage, cache = Path(args.stage), Path(args.cache)
    items = json.loads((stage / "plan.json").read_text(encoding="utf-8"))
    written, skipped = Counter(), Counter()

    if not args.dry_run:
        copy = backup(args.db)
        if copy is None:
            print("backup failed its check; nothing written")
            return 1
        print(f"backup: {copy}", flush=True)
        cache.mkdir(parents=True, exist_ok=True)
        Path(args.ledger).parent.mkdir(parents=True, exist_ok=True)

    def one(conn, item, ledger) -> str | None:
        """Write one cover; returns why it was skipped, or None."""
        book_id = item["id"]
        if book_id in args.exclude:
            return "excluded"
        if ledger is not None:
            # hold the write lock across the checks and the file write, so a running scan
            # cannot save its own cover in between (and have it deleted below)
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT title, has_cover FROM books WHERE id=?", (book_id,)).fetchone()
        if row is None:
            return "row gone"
        if row[1] != 0:
            return "has cover"
        if row[0] != item["title"]:
            return "title changed"
        if get_cover_path(book_id, str(cache)) is not None:
            return "cached cover exists"
        staged = get_cover_path(book_id, str(stage))
        data = Path(staged).read_bytes() if staged else None
        ext = image_ext(data)
        if ext is None:
            return "no staged image"
        if ledger is None:
            return None
        target = cache / f"{book_id}.{ext}"
        out = open(target, "xb")  # outside the try: a file we did not create is never deleted
        try:
            with out:
                out.write(data)
            changed = conn.execute(
                "UPDATE books SET has_cover=1 WHERE id=? AND has_cover=0", (book_id,)).rowcount
            if changed:
                ledger.write(json.dumps({
                    "id": book_id, "source": item["source"], "detail": item["detail"],
                    "file": str(target), "sha256": hashlib.sha256(data).hexdigest(),
                    "ts": datetime.now().isoformat(timespec="seconds")}) + "\n")
                ledger.flush()
        except BaseException:
            conn.rollback()
            target.unlink()
            raise
        if not changed:
            target.unlink()
            return "has cover"
        return None

    ledger = None if args.dry_run else open(args.ledger, "a", encoding="utf-8")
    try:
        with closing(connect(args.db, "ro" if args.dry_run else "rw")) as conn:
            for item in items:
                try:
                    reason = one(conn, item, ledger)
                finally:
                    conn.commit()  # one short transaction per book; keeps the db in step with the ledger
                if reason:
                    skipped[reason] += 1
                else:
                    written[item["source"]] += 1
    finally:
        if ledger:
            ledger.close()
    verb = "would write" if args.dry_run else "written"
    for source, count in sorted(written.items()):
        print(f"{verb} {source}: {count}")
    for reason, count in sorted(skipped.items()):
        print(f"skipped {reason}: {count}")
    print(f"{verb}: {sum(written.values())}, skipped: {sum(skipped.values())}", flush=True)
    return 0


def undo(args) -> int:
    removed = kept = 0
    lines = Path(args.ledger).read_text(encoding="utf-8").splitlines()
    with closing(connect(args.db, "rw")) as conn:
        for line in filter(str.strip, lines):
            record = json.loads(line)
            if args.ids and record["id"] not in args.ids:
                continue
            target = Path(args.cache) / Path(record["file"]).name
            if (target.is_file()
                    and hashlib.sha256(target.read_bytes()).hexdigest() == record["sha256"]):
                with conn:  # rolls back if the file cannot be deleted
                    conn.execute("UPDATE books SET has_cover=0 WHERE id=?", (record["id"],))
                    target.unlink()
                removed += 1
            else:
                print(f"left alone: {record['id']} (cover missing or changed)")
                kept += 1
    print(f"removed: {removed}, left alone: {kept}", flush=True)
    return 0


def id_list(text: str) -> set[int]:
    return {int(part) for part in text.split(",") if part.strip()}


def source_list(text: str) -> set[str]:
    names = {part.strip() for part in text.split(",") if part.strip()}
    if names - set(SOURCES):
        raise argparse.ArgumentTypeError(f"sources are: {', '.join(SOURCES)}")
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="audiplex.cover_fill", description="Fill missing covers.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run in (("plan", plan), ("apply", apply), ("undo", undo)):
        sub = commands.add_parser(name)
        sub.set_defaults(run=run)
        sub.add_argument("--db", default="audiplex.db")
        sub.add_argument("--cache", default="covers")
        if name != "undo":
            sub.add_argument("--stage", required=True)
        if name != "plan":
            sub.add_argument("--ledger", default="data/covers_filled.jsonl")
        if name == "plan":
            sub.add_argument("--watch", nargs="+", action="extend", default=[])
            sub.add_argument("--libation")
            sub.add_argument("--sources", type=source_list, default=set(SOURCES))
            sub.add_argument("--limit", type=int)
        elif name == "apply":
            sub.add_argument("--exclude", type=id_list, default=set())
            sub.add_argument("--dry-run", action="store_true")
        else:
            sub.add_argument("--ids", type=id_list)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
