"""#4047 the Scrape list shelf: a book per channel (oldest first), the all-channels mix (newest
first), unchanged folders skipped without reading a file, positions carried across reorders,
admin-only visibility (Karen cond. 4), and episode search."""

from pathlib import Path

import pytest

from audiplex.config import LibraryRoot
from audiplex.models import Book, Chapter, PlaybackPosition, User
from audiplex.scanner import scan_library
from audiplex.scanners import scrape
from audiplex.scanners.scrape import CHANNELS, MIX_NAME, MIX_TITLE, SCRAPE, scan_scrape
from audiplex.shelves import apply_shelves


@pytest.fixture
def reads(monkeypatch):
    """Every track 100 s long; records each file the scanner actually opens."""
    opened: list[str] = []

    def fake_duration(path):
        opened.append(Path(path).name)
        return 100.0

    monkeypatch.setattr(scrape, "_duration", fake_duration)
    return opened


def _track(root: Path, channel: str, name: str, size: int = 10) -> Path:
    p = root / channel / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    return p


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "Scrape List"
    _track(root, "Osp", "2026-01-05 - Trope Talk Heists [AAAAAAAAAAA].m4a")
    _track(root, "Osp", "2026-03-01 - Trope Talk Mentors [BBBBBBBBBBB].m4a")
    _track(root, "Robert Miles", "2026-02-10 - Reward Hacking [CCCCCCCCCCC].m4a")
    _track(root, "Robert Miles", "2026-02-11 - half done [DDDDDDDDDDD].m4a.part")  # in-flight download
    _track(root, "_staging", "2026-04-01 - not a channel [EEEEEEEEEEE].m4a")
    return root


def _books(db):
    return {b.title: b for b in db.query(Book).filter(Book.shelf == SCRAPE)}


def _titles(db, book):
    return [c.title for c in db.query(Chapter).filter(Chapter.book_id == book.id).order_by(Chapter.index)]


def test_channel_books_oldest_first_and_mix_newest_first(db_session, lib, tmp_path, reads):  # #4047
    result, found = scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    books = _books(db_session)
    assert set(books) == {"Osp", "Robert Miles", MIX_TITLE}
    assert result.added == 3 and not result.errors
    for b in books.values():
        assert b.category == "audiobook_misc" and b.collection is None
    assert _titles(db_session, books["Osp"]) == ["2026-01-05 - Trope Talk Heists", "2026-03-01 - Trope Talk Mentors"]
    assert _titles(db_session, books["Robert Miles"]) == ["2026-02-10 - Reward Hacking"]  # .part left out
    assert _titles(db_session, books[MIX_TITLE]) == [
        "Osp: 2026-03-01 - Trope Talk Mentors",
        "Robert Miles: 2026-02-10 - Reward Hacking",
        "Osp: 2026-01-05 - Trope Talk Heists",
    ]
    mix = books[MIX_TITLE]
    assert mix.file_path == str(lib / MIX_NAME) and mix.duration_seconds == 300.0
    first = db_session.query(Chapter).filter(Chapter.book_id == mix.id, Chapter.index == 0).one()
    assert first.file_path == str(lib / "Osp" / "2026-03-01 - Trope Talk Mentors [BBBBBBBBBBB].m4a")  # no copy
    assert str(lib / MIX_NAME) in found and str(lib / "_staging") not in found


def test_unchanged_rescan_reads_nothing_and_a_new_file_reads_only_itself(db_session, lib, tmp_path, reads):  # #4047
    scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    assert len(reads) == 3
    reads.clear()
    result, _ = scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    assert reads == [] and result.added == 0 and result.updated == 0
    _track(lib, "Osp", "2026-04-02 - Trope Talk Twins [FFFFFFFFFFF].m4a")
    result, _ = scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    assert reads == ["2026-04-02 - Trope Talk Twins [FFFFFFFFFFF].m4a"]
    assert result.updated == 2  # Osp + the mix; Robert Miles untouched
    assert _titles(db_session, _books(db_session)[MIX_TITLE])[0] == "Osp: 2026-04-02 - Trope Talk Twins"


def test_positions_follow_their_track_when_backfill_and_new_uploads_reorder(db_session, lib, tmp_path, reads):  # #4047
    scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    books = _books(db_session)
    user = db_session.query(User).first()
    # Osp: 30 s into Mentors (track 1, starts at 100). Mix: 40 s into Reward Hacking (track 1).
    db_session.add(PlaybackPosition(user_id=user.id, book_id=books["Osp"].id, position_seconds=130.0, chapter_index=1))
    db_session.add(PlaybackPosition(user_id=user.id, book_id=books[MIX_TITLE].id, position_seconds=140.0, chapter_index=1))
    db_session.commit()
    _track(lib, "Osp", "2025-11-01 - Older Backfill [GGGGGGGGGGG].m4a")  # backfill: front of Osp
    _track(lib, "Robert Miles", "2026-05-01 - Brand New [HHHHHHHHHHH].m4a")  # new upload: front of mix
    scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    osp = db_session.query(PlaybackPosition).filter_by(book_id=books["Osp"].id).one()
    assert (osp.position_seconds, osp.chapter_index) == (230.0, 2)  # still 30 s into Mentors
    mix = db_session.query(PlaybackPosition).filter_by(book_id=books[MIX_TITLE].id).one()
    titles = _titles(db_session, books[MIX_TITLE])
    assert titles[mix.chapter_index] == "Robert Miles: 2026-02-10 - Reward Hacking"
    assert mix.position_seconds == mix.chapter_index * 100.0 + 40.0


def test_full_scan_keeps_shelf_sweeps_a_removed_channel_and_shelves_never_reclassify(db_session, lib, tmp_path, reads):  # #4047
    roots = [LibraryRoot(path=str(lib), category="scrape")]
    scan_library(db_session, roots, str(tmp_path / "covers"))
    assert set(_books(db_session)) == {"Osp", "Robert Miles", MIX_TITLE}
    assert apply_shelves(db_session, cfg={}) == 0  # the #7333 pass leaves scrape rows alone
    assert all(b.shelf == SCRAPE for b in _books(db_session).values())
    for f in (lib / "Robert Miles").iterdir():
        f.unlink()
    (lib / "Robert Miles").rmdir()
    result = scan_library(db_session, roots, str(tmp_path / "covers"))
    assert result.removed == 1 and set(_books(db_session)) == {"Osp", MIX_TITLE}
    assert _titles(db_session, _books(db_session)[MIX_TITLE]) == [
        "Osp: 2026-03-01 - Trope Talk Mentors", "Osp: 2026-01-05 - Trope Talk Heists"]


def test_unreadable_root_sweeps_nothing(db_session, lib, tmp_path, reads):  # #4047 the #842 rule holds
    scan_library(db_session, [LibraryRoot(path=str(lib), category="scrape")], str(tmp_path / "covers"))
    gone = tmp_path / "missing"
    result = scan_library(db_session, [LibraryRoot(path=str(gone), category="scrape")], str(tmp_path / "covers"))
    assert result.removed == 0 and len(_books(db_session)) == 3


def _scanned(db_session, lib, tmp_path):
    scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.add(Book(title="Diamond Age", file_path=str(tmp_path / "d.m4b"), category="audiobook_clean"))
    db_session.commit()
    return _books(db_session)


def test_admin_sees_the_shelf_and_books_shelf_excludes_it(client, db_session, lib, tmp_path, reads):  # #4047
    books = _scanned(db_session, lib, tmp_path)
    scrape_titles = {b["title"] for b in client.get("/api/library/books", params={"shelf": "scrape"}).json()}
    assert scrape_titles == {"Osp", "Robert Miles", MIX_TITLE}
    shelf_books = {b["title"] for b in client.get("/api/library/books", params={"shelf": "books"}).json()}
    assert shelf_books == {"Diamond Age"}
    for params in ({"shelf": "books"}, {}):  # #8513 a channel is an author only on its own shelf
        authors = {a["name"] for a in client.get("/api/library/authors", params=params).json()}
        assert not authors & {"Osp", "Robert Miles", CHANNELS}
    detail = client.get(f"/api/library/books/{books['Osp'].id}").json()
    assert detail["track_urls"] == [f"/api/stream/{books['Osp'].id}/track/0", f"/api/stream/{books['Osp'].id}/track/1"]


def test_a_channel_is_the_author_of_its_own_book(client, db_session, lib, tmp_path, reads):  # #8513 Todd msg 82313
    books = _scanned(db_session, lib, tmp_path)
    names = {"Osp": "Osp", "Robert Miles": "Robert Miles", MIX_TITLE: CHANNELS}
    osp, first = books["Osp"], db_session.query(User).first()
    db_session.add(PlaybackPosition(book_id=osp.id, user_id=first.id, position_seconds=130.0, chapter_index=1))
    for b in books.values():
        b.author = "Scrape list"  # as the live rows are; no file has changed since
    db_session.commit()
    ids = {b.title: b.id for b in books.values()}
    opened = len(reads)
    result, _ = scan_scrape(db_session, str(lib), str(tmp_path / "covers"))
    db_session.commit()
    assert (result.added, result.updated, len(reads)) == (0, 0, opened)
    after = _books(db_session)
    assert {t: b.author for t, b in after.items()} == names and {t: b.id for t, b in after.items()} == ids
    place = db_session.query(PlaybackPosition).filter(PlaybackPosition.book_id == osp.id).one()
    assert (place.position_seconds, place.chapter_index) == (130.0, 1)
    shelf = client.get("/api/library/books", params={"shelf": "scrape"}).json()
    assert {b["title"]: b["author"] for b in shelf} == names


def test_an_app_without_the_tab_gets_one_name_for_all_channels(client, db_session, lib, tmp_path, reads):  # #8513
    """It lists every book it is sent by author, so 52 channel names would flood that list."""
    _scanned(db_session, lib, tmp_path)
    everything = client.get("/api/library/books").json()
    assert {b["author"] for b in everything if b["shelf"] == SCRAPE} == {CHANNELS}
    assert len(everything) == 4
    db_session.expire_all()
    assert _books(db_session)["Osp"].author == "Osp"  # only the answer differs, not the row


def test_shared_user_never_sees_or_streams_the_scrape_shelf(client, db_session, lib, tmp_path, reads):  # #4047 Karen cond. 4
    books = _scanned(db_session, lib, tmp_path)
    user = db_session.query(User).first()
    user.is_admin = False
    db_session.commit()
    for params in ({}, {"shelf": "scrape"}, {"shelf": "books"}):
        titles = {b["title"] for b in client.get("/api/library/books", params=params).json()}
        assert titles <= {"Diamond Age"}, params
    assert {a["name"] for a in client.get("/api/library/authors").json()} == set()
    bid = books["Osp"].id
    assert client.get(f"/api/library/books/{bid}").status_code == 404
    assert client.get(f"/api/library/books/{bid}/cover").status_code == 404
    assert client.get(f"/api/stream/{bid}/track/0").status_code == 404
    assert client.put(f"/api/progress/{bid}", json={"position_seconds": 5.0, "chapter_index": 0}).status_code == 404
    assert client.get("/api/library/scrape/search", params={"q": "trope"}).json() == []


def test_episode_search_every_word_newest_first_mix_left_out(client, db_session, lib, tmp_path, reads):  # #4047
    books = _scanned(db_session, lib, tmp_path)
    hits = client.get("/api/library/scrape/search", params={"q": "TROPE talk"}).json()
    assert [(h["channel"], h["title"], h["track_index"]) for h in hits] == [
        ("Osp", "2026-03-01 - Trope Talk Mentors", 1), ("Osp", "2026-01-05 - Trope Talk Heists", 0)]
    assert all(h["book_id"] == books["Osp"].id for h in hits)
    assert client.get("/api/library/scrape/search", params={"q": "trope hacking"}).json() == []
    assert client.get("/api/library/scrape/search", params={"q": "  "}).json() == []


def test_scan_scrape_route_reads_only_scrape_roots(client, db_session, lib, tmp_path, reads, monkeypatch):  # #4047
    from types import SimpleNamespace

    from audiplex.routers import library as lib_router

    music = tmp_path / "music_never_read"
    settings = SimpleNamespace(cover_cache_dir=str(tmp_path / "covers"), library_roots=[
        LibraryRoot(path=str(lib), category="scrape"), LibraryRoot(path=str(music), category="music")])
    monkeypatch.setattr(lib_router, "get_settings", lambda: settings)
    out = client.post("/api/library/scan/scrape").json()
    assert out["added"] == 3 and out["errors"] == []  # the missing music root was never even tried
    settings.library_roots = settings.library_roots[1:]
    assert client.post("/api/library/scan/scrape").json()["errors"] == ["No scrape roots are configured."]
