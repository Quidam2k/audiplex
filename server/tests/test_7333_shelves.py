"""#7333 the Pantheon shelf: classification, every-scan apply, ids/positions untouched, API filters."""

import os

from audiplex.models import Book, PlaybackPosition, User
from audiplex.scanner import scan_library
from audiplex.shelves import BOOKS, PANTHEON, apply_shelves, classify, load_config


def _cfg(root):
    return {
        "pantheon_root": str(root),
        "default_collection": "Other",
        "rules": [
            {"match": "Engines of Creation", "shelf": "books"},
            {"match": "* Essays", "collection": "Monthly Essays"},
            {"match": "WBtW*", "collection": "D&D"},
            {"match": "Previously on*", "collection": "Recaps"},
            {"match": "_tests", "collection": "Voice Tests"},
        ],
    }


def test_classify_first_folder_nested_sidecar_and_books_override(tmp_path):  # #7333
    root = tmp_path / "Narrated"
    (root / "WBtW Recaps" / "2026.11.12").mkdir(parents=True)
    (root / "November Essays").mkdir(parents=True)
    (root / "Mystery Thing").mkdir(parents=True)
    (root / "Engines of Creation").mkdir(parents=True)
    (root / "Ours").mkdir(parents=True)
    (root / "Ours" / "collection.txt").write_text("Bedtime\n", encoding="utf-8")
    cfg = _cfg(root)
    assert classify(str(root / "WBtW Recaps" / "2026.11.12"), cfg) == (PANTHEON, "D&D")
    assert classify(str(root / "november essays"), cfg) == (PANTHEON, "Monthly Essays")
    assert classify(str(root / "Mystery Thing"), cfg) == (PANTHEON, "Other")
    assert classify(str(root / "Engines of Creation"), cfg) == (BOOKS, None)
    assert classify(str(root / "Ours"), cfg) == (PANTHEON, "Bedtime")
    # a sibling folder whose name merely starts like the root is NOT under it
    assert classify(str(tmp_path / "Narrated2" / "x.m4b"), cfg) == (None, None)
    assert classify(str(tmp_path / "Book" / "b.m4b"), cfg) == (None, None)
    assert classify(str(root / "x"), {}) == (None, None)


def test_shipped_collections_yaml_parses_and_maps_his_folders():  # #7333
    cfg = load_config(book_roots=[os.path.join("X:" + os.sep, "Books")])
    root = cfg["pantheon_root"]
    assert root == os.path.join("X:" + os.sep, "Books", "Narrated")
    assert "pantheon_root" not in load_config(book_roots=[])  # no book root = no Pantheon shelf
    expect = {
        "November Essays": "Monthly Essays", "WBtW Recaps": "D&D", "WBtW Recap 2026.11.19": "D&D",
        "Undermountain, Chapter 1 The Machines Are Friends (tull)": "D&D", "Our Story": "Our Story",
        "Previously on Alex Stern (before Dead Beat)": "Recaps",
        "Absence of Alternatives, Chapter 1 (rudnicki)": "D&D",  # #7354
        "The Witchlight Carnival, Prologue and Chapter One (wiltsie)": "D&D",  # #7354
        "May Essays (Second Draft)": "Monthly Essays",  # #8514
        "The Wild Beyond the Witchlight (Audio Edition)": "D&D",  # #8514
        "Waterdeep Dungeon of the Mad Mage (Audio Edition)": "D&D",  # #8514
    }
    for folder, coll in expect.items():
        assert classify(os.path.join(root, folder, "zz-no-such"), cfg) == (PANTHEON, coll), folder
    for book in ("Engines of Creation", "The Society of Mind"):  # #8514 books we narrated, not things we made
        assert classify(os.path.join(root, book), cfg) == (BOOKS, None)
    from audiplex.shelves import off_shelf  # #7354 voice tests are kept off the library altogether
    assert off_shelf(os.path.join(root, "_tests", "kokoro_trial"), cfg)
    assert not off_shelf(os.path.join(root, "Our Story"), cfg)
    assert not off_shelf(os.path.join(os.path.dirname(root), "_tests", "x"), cfg)  # only under Narrated


def _book(db, path, **kw):
    b = Book(title=os.path.basename(path), file_path=path, duration_seconds=100.0,
             category=kw.pop("category", "audiobook_misc"), **kw)
    db.add(b)
    db.flush()
    return b


def test_apply_moves_only_shelf_columns_mid_listen_position_untouched(db_session, tmp_path):  # #7333
    root = tmp_path / "Narrated"
    (root / "June Essays").mkdir(parents=True)
    user = User(username="todd", password_hash="x", display_name="Todd")
    db_session.add(user)
    essay = _book(db_session, str(root / "June Essays"))
    novel = _book(db_session, str(tmp_path / "Diamond Age" / "d.m4b"), category="audiobook_clean")
    for b, pos in ((essay, 1234.5), (novel, 40000.25)):
        db_session.add(PlaybackPosition(book_id=b.id, user_id=user.id, position_seconds=pos, chapter_index=7))
    db_session.commit()
    ids = (essay.id, novel.id)

    assert apply_shelves(db_session, _cfg(root)) == 1
    assert apply_shelves(db_session, _cfg(root)) == 0  # idempotent
    db_session.expire_all()
    essay, novel = db_session.get(Book, ids[0]), db_session.get(Book, ids[1])
    assert (essay.shelf, essay.collection, essay.category) == (PANTHEON, "Monthly Essays", "audiobook_misc")
    assert (novel.shelf, novel.collection, novel.category) == (None, None, "audiobook_clean")
    got = {p.book_id: (p.position_seconds, p.chapter_index) for p in db_session.query(PlaybackPosition)}
    assert got == {ids[0]: (1234.5, 7), ids[1]: (40000.25, 7)}

    # a rule edit reclassifies on the next apply; still no row or position moves
    cfg = _cfg(root)
    cfg["rules"].insert(0, {"match": "June*", "collection": "Summer"})
    assert apply_shelves(db_session, cfg) == 1
    assert db_session.get(Book, ids[0]).collection == "Summer"
    assert db_session.query(PlaybackPosition).count() == 2


def test_scan_runs_apply_and_deletes_nothing_under_narrated(db_session, tmp_path, monkeypatch):  # #7333
    books_root = tmp_path / "Books"
    essays = books_root / "Narrated" / "May Essays"
    essays.mkdir(parents=True)
    existing = _book(db_session, str(essays))
    db_session.add(PlaybackPosition(book_id=existing.id, position_seconds=55.0, chapter_index=2))
    db_session.commit()
    keep_id = existing.id

    import audiplex.shelves as shelves
    monkeypatch.setattr(shelves, "load_config", lambda path=None: _cfg(books_root / "Narrated"))
    monkeypatch.setattr("audiplex.scanner._scan_libation",
                        lambda db, path, cover: (type("R", (), {"added": 0, "updated": 0, "errors": []})(),
                                                 {str(essays)}))
    result = scan_library(db_session, [{"category": "audiobook_clean", "path": str(books_root)}],
                          str(tmp_path / "covers"))
    assert result.removed == 0
    db_session.expire_all()
    b = db_session.get(Book, keep_id)
    assert (b.shelf, b.collection, b.category) == (PANTHEON, "Monthly Essays", "audiobook_misc")
    assert db_session.query(PlaybackPosition).one().position_seconds == 55.0


def test_api_shelf_filters_and_collections(client, db_session, tmp_path):  # #7333
    _book(db_session, "/x/a.m4b", category="audiobook_clean", author="Stephenson", series="S")
    _book(db_session, "/n/e1", shelf=PANTHEON, collection="Monthly Essays", author="Pantheon")
    _book(db_session, "/n/e2", shelf=PANTHEON, collection="Monthly Essays", author="Pantheon")
    _book(db_session, "/n/r", shelf=PANTHEON, collection="D&D", author="Pantheon")
    _book(db_session, "/n/eoc", shelf=BOOKS, author="Drexler")
    db_session.commit()

    titles = lambda r: sorted(b["title"] for b in r.json())  # noqa: E731
    assert titles(client.get("/api/library/books?shelf=pantheon")) == ["e1", "e2", "r"]
    assert titles(client.get("/api/library/books?shelf=books")) == ["a.m4b", "eoc"]
    assert len(client.get("/api/library/books").json()) == 5  # no shelf = everything (old apps)
    assert titles(client.get("/api/library/books?shelf=pantheon&collection=D%26D")) == ["r"]
    assert client.get("/api/library/collections").json() == [
        {"name": "D&D", "book_count": 1}, {"name": "Monthly Essays", "book_count": 2}]
    assert [a["name"] for a in client.get("/api/library/authors?shelf=books").json()] == ["Drexler", "Stephenson"]
    one = client.get("/api/library/books?shelf=pantheon&collection=D%26D").json()[0]
    assert (one["shelf"], one["collection"], one["category"]) == ("pantheon", "D&D", "audiobook_misc")


def test_bad_sidecar_ignored_and_offline_root_keeps_rows(db_session, tmp_path):  # #7333 Codex review
    root = tmp_path / "Narrated"
    (root / "June Essays").mkdir(parents=True)
    (root / "June Essays" / "collection.txt").write_bytes(b"\xff\xfe\xfa bad")
    b = _book(db_session, str(root / "June Essays"))
    db_session.commit()
    assert apply_shelves(db_session, _cfg(root)) == 1
    assert (b.shelf, b.collection) == (PANTHEON, "Monthly Essays")
    b.collection = "Kept"  # e.g. a sidecar override from an earlier scan
    db_session.commit()
    assert apply_shelves(db_session, _cfg(tmp_path / "Offline")) == 0
    assert db_session.get(Book, b.id).collection == "Kept"


def test_migration_adds_columns_and_index_even_after_a_half_run(tmp_path):  # #7333 Codex review
    from sqlalchemy import create_engine, inspect, text
    from audiplex.database import _migrate_book_shelf

    eng = create_engine(f"sqlite:///{tmp_path / 'a.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, shelf VARCHAR(20))"))
        c.execute(text("INSERT INTO books (id, title) VALUES (42, 'Diamond Age')"))
    _migrate_book_shelf(eng)
    _migrate_book_shelf(eng)  # idempotent
    insp = inspect(eng)
    assert {"shelf", "collection"} <= {col["name"] for col in insp.get_columns("books")}
    assert "ix_books_shelf" in {i["name"] for i in insp.get_indexes("books")}
    with eng.connect() as c:
        assert c.execute(text("SELECT id, title FROM books")).all() == [(42, "Diamond Age")]
