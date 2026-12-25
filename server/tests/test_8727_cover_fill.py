"""#8727 cover_fill: tmp_path only, no network, no real library."""

import json
import sqlite3

import pytest

from audiplex import cover_fill

JPG = b"\xff\xd8\xff" + b"j" * 3000
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 3000


def make_db(path, books, chapters=()):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE books(id INTEGER PRIMARY KEY, title, author, category, shelf,"
                 " collection, file_path, has_cover)")
    conn.execute('CREATE TABLE chapters(book_id, "index", file_path)')
    conn.executemany("INSERT INTO books VALUES(?,?,'A',NULL,?,NULL,?,?)", books)
    conn.executemany("INSERT INTO chapters VALUES(?,?,?)", chapters)
    conn.commit()
    conn.close()


def flags(db):
    conn = sqlite3.connect(db)
    result = dict(conn.execute("SELECT id, has_cover FROM books"))
    conn.close()
    return result


def folder_with_image(root, name):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "cover.jpg").write_bytes(JPG)
    return folder


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(cover_fill, "fetch", lambda url: None)


def test_plan_apply_undo(tmp_path):
    db, cache, stage, ledger = (tmp_path / n for n in ("t.db", "covers", "stage", "ledger.jsonl"))
    shared = folder_with_image(tmp_path, "shared")
    make_db(db, [
        (1, "fill", "spoken_word", str(folder_with_image(tmp_path, "one")), 0),
        (2, "flagged", "spoken_word", str(folder_with_image(tmp_path, "two")), 1),
        (3, "cached", "spoken_word", str(folder_with_image(tmp_path, "three")), 0),
        (4, "shares", "spoken_word", str(shared), 0),
        (5, "inside", "spoken_word", str(shared / "virtual.mp3"), 0),
    ])
    cache.mkdir()
    (cache / "3.png").write_bytes(PNG)
    common = ["--db", str(db), "--cache", str(cache)]
    apply = ["apply", *common, "--stage", str(stage), "--ledger", str(ledger)]
    before = db.read_bytes()

    assert cover_fill.main(["plan", *common, "--stage", str(stage)]) == 0
    assert [i["id"] for i in json.loads((stage / "plan.json").read_text())] == [1]
    assert db.read_bytes() == before

    assert cover_fill.main([*apply, "--dry-run"]) == 0
    assert db.read_bytes() == before and not ledger.exists()
    assert [p.name for p in cache.iterdir()] == ["3.png"]
    assert not list(tmp_path.glob("t.db.bak-*"))

    assert cover_fill.main(apply) == 0
    [copy] = tmp_path.glob("t.db.bak-8727-*")
    assert flags(copy)[1] == 0
    assert (cache / "1.jpg").read_bytes() == JPG
    assert flags(db) == {1: 1, 2: 1, 3: 0, 4: 0, 5: 0}
    assert [json.loads(line)["id"] for line in ledger.read_text().splitlines()] == [1]

    assert cover_fill.main(["undo", *common, "--ledger", str(ledger)]) == 0
    assert flags(db) == {1: 0, 2: 1, 3: 0, 4: 0, 5: 0}
    assert [p.name for p in cache.iterdir()] == ["3.png"]


def test_scrape_web_sources(tmp_path, monkeypatch):
    db, stage = tmp_path / "t.db", tmp_path / "stage"
    scrape = tmp_path / "Scrape List"
    pod = tmp_path / "pod"
    pod.mkdir()
    (pod / "manifest.json").write_text(json.dumps({"rss": "https://feed"}))
    make_db(db, [
        (1, "channel", "scrape", str(scrape / "Has Page"), 0),
        (2, "episode", "scrape", str(scrape / "No Page"), 0),
        (3, "podcast", "scrape", str(pod), 0),
    ], [(2, 0, "2026-01-01 - old [aaaaaaaaaaa].m4a"), (2, 1, "2026-02-01 - new [bbbbbbbbbbb].m4a")])
    watch = tmp_path / "watch.json"
    watch.write_text(json.dumps({"channels": [{"name": "Has: Page", "handle": "@has"}]}))
    web = {
        "https://www.youtube.com/@has": b'<meta property="og:image" content="https://art?a&amp;b">',
        "https://art?a&b": JPG,
        "https://i.ytimg.com/vi/bbbbbbbbbbb/hqdefault.jpg": JPG,
        "https://feed": b'<rss><channel><image><url>https://pod.png</url></image></channel></rss>',
        "https://pod.png": PNG,
    }
    monkeypatch.setattr(cover_fill, "fetch", web.get)

    assert cover_fill.main(["plan", "--db", str(db), "--cache", str(tmp_path / "covers"),
                            "--stage", str(stage), "--watch", str(watch)]) == 0
    found = {i["id"]: i["source"] for i in json.loads((stage / "plan.json").read_text())}
    assert found == {1: "youtube_channel", 2: "youtube_video", 3: "podcast"}
    assert (stage / "3.png").read_bytes() == PNG
