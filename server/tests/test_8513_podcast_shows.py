"""#8513 (Todd msg 82317) podcasts Pantheon saved, as shows on the Podcasts shelf beside the channels: titles and
order from the manifest, one mix over both roots, ids and places kept, a damaged folder takes nothing away."""

import json

import pytest

from audiplex.config import LibraryRoot
from audiplex.models import Book, Chapter, PlaybackPosition, User
from audiplex.scanner import scan_library
from audiplex.scanners import scrape
from audiplex.scanners.scrape import MIX_NAME, MIX_TITLE, SCRAPE

OLD, NEW = "2021-06-01-entangling-alliances.mp3", "2026-02-01-second.mp3"
EPISODES = {OLD: "Entangling Alliances", NEW: "Second: a   try"}
SHOW = ["2021-06-01 - Entangling Alliances", "2026-02-01 - Second: a try"]


@pytest.fixture
def reads(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(scrape, "_duration", lambda path: opened.append(path.replace("\\", "/").split("/")[-1]) or 100.0)
    return opened


def _podcast(folder, episodes, **changes):
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for file, title in episodes.items():
        (folder / file).write_bytes(b"x" * 10)
        rows.insert(0, {"title": title, "date": file[:10], "file": file, "status": "ok", **changes.get(file[:10], {})})
    (folder / "manifest.json").write_text(json.dumps({"slug": folder.name, "name": "Now & Then", "episodes": rows}), encoding="utf-8")


@pytest.fixture
def roots(tmp_path, reads):
    osp = tmp_path / "Scrape List" / "Osp"
    osp.mkdir(parents=True)
    for name in ("2026-01-05 - Heists [AAAAAAAAAAA].m4a", "2026-03-01 - Mentors [BBBBBBBBBBB].m4a"):
        (osp / name).write_bytes(b"x" * 10)
    _podcast(tmp_path / "podcasts" / "now-and-then", EPISODES)
    (tmp_path / "podcasts" / "last_fetch.json").write_text("{}")
    return tmp_path / "Scrape List", tmp_path / "podcasts"


@pytest.fixture
def scan(db_session, tmp_path):
    def run(*roots):
        result = scan_library(db_session, [LibraryRoot(path=str(r), category="scrape") for r in roots], str(tmp_path / "covers"))
        db_session.expire_all()
        return result
    return run


def _books(db):
    books = db.query(Book).filter(Book.shelf == SCRAPE).all()
    assert len({b.title for b in books}) == len(books)
    return {b.title: b for b in books}


def _titles(db, title):
    return [c.title for c in db.query(Chapter).filter(Chapter.book_id == _books(db)[title].id).order_by(Chapter.index)]


def _spots(db):
    """{book: (the file he is in, how far, finished)}"""
    out = {}
    for p in db.query(PlaybackPosition):
        c = db.query(Chapter).filter_by(book_id=p.book_id, index=p.chapter_index).one()
        out[db.get(Book, p.book_id).title] = (c.file_path, round(p.position_seconds - c.start_seconds, 3), p.is_finished)
    return out


def _listen(db):
    user = db.query(User).first()
    for title, seconds, index in (("Osp", 130.0, 1), ("Now & Then", 40.0, 0), (MIX_TITLE, 120.0, 1)):
        db.add(PlaybackPosition(user_id=user.id, book_id=_books(db)[title].id, position_seconds=seconds,
                                chapter_index=index, is_finished=title == "Now & Then"))
    db.commit()
    return _spots(db)


def test_a_podcast_is_a_show_like_a_channel(db_session, roots, scan):
    disk = lambda: {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in roots[1].rglob("*")}
    before = disk()
    result = scan(*roots)
    assert (result.added, result.errors) == (3, [])
    books = _books(db_session)
    show = books["Now & Then"]
    assert set(books) == {"Osp", "Now & Then", MIX_TITLE}
    assert (show.author, show.category, show.duration_seconds) == ("Now & Then", "audiobook_misc", 200.0)
    assert _titles(db_session, "Now & Then") == SHOW
    assert books[MIX_TITLE].file_path == str(roots[0] / MIX_NAME)
    assert _titles(db_session, MIX_TITLE) == ["Osp: 2026-03-01 - Mentors", f"Now & Then: {SHOW[1]}",
                                              "Osp: 2026-01-05 - Heists", f"Now & Then: {SHOW[0]}"]
    assert disk() == before


def test_the_second_root_keeps_every_id_and_an_unchanged_scan_opens_nothing(db_session, roots, scan, reads):
    scan(roots[0])
    ids = {t: b.id for t, b in _books(db_session).items()}
    scan(*roots)
    after = {t: b.id for t, b in _books(db_session).items()}
    assert ids.items() <= after.items() and len(after) == 3
    reads.clear()
    result = scan(*reversed(roots))
    assert (reads, result.added, result.updated, result.removed) == ([], 0, 0, 0)
    assert {t: b.id for t, b in _books(db_session).items()} == after


def test_his_place_stays_in_the_same_episode_when_new_ones_arrive(db_session, roots, scan, reads):
    scan(*roots)
    spots = _listen(db_session)
    reads.clear()
    _podcast(roots[1] / "now-and-then", {**EPISODES, "2026-12-20-third.mp3": "Third"})
    (roots[0] / "Osp" / "2025-11-01 - Older [GGGGGGGGGGG].m4a").write_bytes(b"x" * 10)
    scan(*roots)
    assert sorted(reads) == ["2025-11-01 - Older [GGGGGGGGGGG].m4a", "2026-12-20-third.mp3"]
    assert _titles(db_session, MIX_TITLE)[0] == "Now & Then: 2026-12-20 - Third"
    assert _spots(db_session) == spots


@pytest.mark.parametrize("damage", ["half written", "empty", "no name", "deleted", "folder gone"])
def test_a_folder_that_cannot_be_read_takes_nothing_away(db_session, roots, scan, damage):
    scan(*roots)
    spots = _listen(db_session)
    before = {t: (b.id, _titles(db_session, t)) for t, b in _books(db_session).items()}
    manifest = roots[1] / "now-and-then" / "manifest.json"
    if damage == "deleted":
        manifest.unlink()
    elif damage == "folder gone":
        roots[1].rename(roots[1].with_name("elsewhere"))
    else:
        manifest.write_text({"half written": '{"name": "Now', "empty": "", "no name": '{"episodes": []}'}[damage])
    result = scan(*roots)
    assert result.removed == 0 and "podcasts" in " ".join(result.errors)
    assert {t: (b.id, _titles(db_session, t)) for t, b in _books(db_session).items()} == before
    assert _spots(db_session) == spots


def test_a_show_named_like_its_folder_survives_a_missing_manifest(db_session, roots, scan):
    folder = roots[1] / "now-and-then"
    manifest = folder / "manifest.json"
    manifest.write_text(manifest.read_text().replace("Now & Then", folder.name))
    scan(*roots)
    manifest.unlink()
    result = scan(*roots)
    assert result.removed == 0 and "manifest is gone" in " ".join(result.errors)
    assert _titles(db_session, folder.name) == SHOW


@pytest.mark.parametrize("order", [1, -1])
def test_a_removed_channel_leaves_the_mix_in_the_same_scan(db_session, roots, scan, order):
    scan(*roots)
    for f in (roots[0] / "Osp").iterdir():
        f.unlink()
    (roots[0] / "Osp").rmdir()
    assert scan(*roots[::order]).removed == 1
    assert _titles(db_session, MIX_TITLE) == [f"Now & Then: {t}" for t in reversed(SHOW)]


def test_an_episode_that_could_not_be_read_is_tried_again(db_session, roots, scan, monkeypatch):
    good = scrape._duration

    def busy(path):
        if path.endswith(NEW):
            raise PermissionError("in use")
        return good(path)

    monkeypatch.setattr(scrape, "_duration", busy)
    assert "in use" in " ".join(scan(*roots).errors)
    assert _titles(db_session, "Now & Then") == SHOW[:1]
    monkeypatch.setattr(scrape, "_duration", good)
    assert scan(*roots).errors == []
    assert _titles(db_session, "Now & Then") == SHOW


def test_an_episode_the_feed_dropped_stays_while_its_file_does(db_session, roots, scan):
    scan(*roots)
    spots, folder = _listen(db_session), roots[1] / "now-and-then"
    _podcast(folder, {NEW: EPISODES[NEW]})
    (folder / "2026-05-01-never-listed.mp3").write_bytes(b"x" * 10)
    scan(*roots)
    assert _titles(db_session, "Now & Then") == SHOW and _spots(db_session) == spots
    (folder / OLD).unlink()
    scan(*roots)
    assert _titles(db_session, "Now & Then") == SHOW[1:]


def test_an_episode_that_did_not_download_is_not_shown(db_session, roots, scan):
    folder = roots[1] / "now-and-then"
    _podcast(folder, {**EPISODES, "2026-12-20-third.mp3": "Third", "2026-12-21-fourth.mp3": "Fourth"}, **{"2026-12-20": {"status": "failed"}})
    (folder / "2026-12-21-fourth.mp3").unlink()
    scan(*roots)
    assert _titles(db_session, "Now & Then") == SHOW


def test_a_scan_of_the_podcasts_alone_leaves_the_channels_in_the_mix(db_session, roots, scan):
    scan(*roots)
    _podcast(roots[1] / "now-and-then", {**EPISODES, "2026-12-20-third.mp3": "Third"})
    assert scan(roots[1]).removed == 0
    assert len(_titles(db_session, MIX_TITLE)) == 5 and set(_books(db_session)) == {"Osp", "Now & Then", MIX_TITLE}


def test_a_corrected_title_shows_without_opening_a_file(db_session, roots, scan, reads):
    scan(*roots)
    spots = _listen(db_session)
    reads.clear()
    _podcast(roots[1] / "now-and-then", {**EPISODES, OLD: "Entangling Alliances (fixed)"})
    scan(*roots)
    assert reads == [] and _spots(db_session) == spots
    assert _titles(db_session, "Now & Then")[0] == "2021-06-01 - Entangling Alliances (fixed)"


def test_only_the_owner_sees_a_podcast(client, db_session, roots, scan):
    scan(*roots)
    show = _books(db_session)["Now & Then"].id
    assert client.get(f"/api/library/books/{show}").status_code == 200
    db_session.query(User).first().is_admin = False
    db_session.commit()
    assert client.get(f"/api/library/books/{show}").status_code == 404
    assert "Now & Then" not in {b["title"] for b in client.get("/api/library/books").json()}
