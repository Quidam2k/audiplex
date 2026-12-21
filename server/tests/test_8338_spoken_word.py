"""#8338: spoken_word roots - one Book per loose lecture file, one per lecture folder."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from audiplex.config import LibraryRoot
from audiplex.models import Book, Chapter
from audiplex.scanner import scan_library
from audiplex.scanners.spoken_word import clean_title, scan_spoken_word


def _fake_audio(duration=1200.0, **tags):
    audio = MagicMock()
    audio.info.length = duration
    audio.get.side_effect = lambda key, default=None: [tags[key]] if key in tags else default
    audio.__contains__ = lambda self, key: key in tags
    return audio


def _touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "Alan Watts"
    _touch(r / "Alan Watts - Zen Tales.mp3")
    _touch(r / "Alan Watts  Eastern  Western Zen - 2 - Uncarved Block .mp3")
    _touch(r / "notes.txt")        # not audio
    _touch(r / "Folder.jpg")       # not audio
    _touch(r / "Alan Watts - Zen Clues" / "01.mp3")
    _touch(r / "Alan Watts - Zen Clues" / "02.mp3")
    _touch(r / "Do It" / "Your Book" / "01.mp3")  # nested folder must not be skipped
    return r


def _scan(db, root, tmp_path, **tags):
    with patch("audiplex.scanners.audiobook_misc.mutagen.File") as mf:
        mf.return_value = _fake_audio(**tags)
        res, found = scan_spoken_word(db, str(root), str(tmp_path / "covers"))
        db.commit()
    return res, found


def test_each_loose_file_is_its_own_book(db_session, root, tmp_path):
    res, found = _scan(db_session, root, tmp_path, artist="Alan Watts")
    loose = db_session.query(Book).filter(Book.file_path.like("%.mp3")).all()
    assert sorted(b.title for b in loose) == ["Eastern Western Zen - 2 - Uncarved Block", "Zen Tales"]
    assert all(b.category == "audiobook_misc" and b.author == "Alan Watts" for b in loose)
    assert all(len(db_session.query(Chapter).filter_by(book_id=b.id).all()) == 1 for b in loose)
    assert str(root / "notes.txt") not in found and str(root / "Folder.jpg") not in found


def test_folders_are_multitrack_books_including_nested(db_session, root, tmp_path):
    _scan(db_session, root, tmp_path, artist="Alan Watts")
    clues = db_session.query(Book).filter(Book.file_path == str(root / "Alan Watts - Zen Clues")).one()
    assert clues.title == "Zen Clues" and len(clues.chapters) == 2
    assert db_session.query(Book).filter(Book.file_path == str(root / "Do It" / "Your Book")).count() == 1
    assert db_session.query(Book).count() == 4


def test_author_falls_back_to_root_name_and_rescan_is_idempotent(db_session, root, tmp_path):
    r1, _ = _scan(db_session, root, tmp_path)  # no tags at all
    assert {b.author for b in db_session.query(Book).all()} == {"Alan Watts"}
    r2, _ = _scan(db_session, root, tmp_path)
    assert (r2.added, r2.updated) == (0, 0) and db_session.query(Book).count() == 4


def test_title_tag_wins_over_filename(db_session, tmp_path):
    r = tmp_path / "Carl Sagan"
    _touch(r / "track07.mp3")
    _scan(db_session, r, tmp_path, title="Cosmic Calendar", artist="Carl Sagan")
    b = db_session.query(Book).one()
    assert (b.title, b.author) == ("Cosmic Calendar", "Carl Sagan")


def test_clean_title():
    assert clean_title("Alan Watts - The_Joker", "Alan Watts") == "The Joker"
    assert clean_title("Alan Watts", "Alan Watts") == "Alan Watts"  # never empty


def test_full_scan_sweeps_gone_files_but_not_when_root_unreadable(db_session, root, tmp_path):
    roots = [LibraryRoot(path=str(root), category="spoken_word")]
    with patch("audiplex.scanners.audiobook_misc.mutagen.File") as mf:
        mf.return_value = _fake_audio(artist="Alan Watts")
        scan_library(db_session, roots, str(tmp_path / "covers"))
        db_session.commit()
        assert db_session.query(Book).count() == 4
        (root / "Alan Watts - Zen Tales.mp3").unlink()
        res = scan_library(db_session, roots, str(tmp_path / "covers"))
        db_session.commit()
        assert res.removed == 1 and db_session.query(Book).count() == 3
        gone = [LibraryRoot(path=str(tmp_path / "offline"), category="spoken_word")]
        scan_library(db_session, gone, str(tmp_path / "covers"))
        db_session.commit()
        assert db_session.query(Book).count() == 3  # unreadable root: nothing swept


def test_pick_title():
    from audiplex.scanners.spoken_word import pick_title
    assert pick_title("Alan Watts - Zen Tales", "Something Else", "Alan Watts") == "Zen Tales"   # filename wins
    assert pick_title("Alan Watts - Ecozen      Endless               ###   26'49 ", "Ecozen: Introduction to Zen",
                      "Alan Watts") == "Ecozen: Introduction to Zen"                              # junk stem -> tag
    assert pick_title("track07", "01 - Track 01", "A") == "track07"                               # junk tag never wins


def test_top_level_folder_title_is_its_folder_name_not_a_repeated_album_tag(db_session, root, tmp_path):
    _scan(db_session, root, tmp_path, artist="Alan Watts", album="Buddhism")
    assert db_session.query(Book).filter(Book.file_path == str(root / "Alan Watts - Zen Clues")).one().title == "Zen Clues"


class TestSpokenWordScanRoute:
    """POST /api/library/scan/spoken_word: spoken_word roots only, never on an empty folder."""

    def _settings(self, tmp_path, monkeypatch, scan):
        from audiplex.config import Settings
        from audiplex.routers import library

        settings = Settings(library_roots=[
            LibraryRoot(path=str(tmp_path / "books"), category="audiobook_clean"),
            LibraryRoot(path=str(tmp_path / "music"), category="music"),
            LibraryRoot(path=str(tmp_path / "talks"), category="spoken_word"),
        ])
        (tmp_path / "talks").mkdir()
        monkeypatch.setattr(library, "get_settings", lambda: settings)
        monkeypatch.setattr(library, "scan_library", scan)

    def test_passes_only_spoken_word_roots(self, client, tmp_path, monkeypatch):
        from audiplex.schemas import ScanResultSchema
        seen = {}

        def fake_scan(db, roots, cover_dir):
            seen["roots"] = [(r.category, r.path) for r in roots]
            return ScanResultSchema(added=1, updated=0, removed=0, errors=[])

        self._settings(tmp_path, monkeypatch, fake_scan)
        _touch(tmp_path / "talks" / "Zen Clues" / "01.mp3")  # nested audio counts
        r = client.post("/api/library/scan/spoken_word")
        assert r.status_code == 200 and r.json()["added"] == 1
        assert seen["roots"] == [("spoken_word", str(tmp_path / "talks"))]

    def test_empty_folder_scans_and_sweeps_nothing(self, client, tmp_path, monkeypatch):
        self._settings(tmp_path, monkeypatch, lambda *a: pytest.fail("must not scan or sweep"))
        _touch(tmp_path / "talks" / "notes.txt")
        r = client.post("/api/library/scan/spoken_word")
        assert r.status_code == 200 and r.json()["removed"] == 0
        assert "nothing scanned or removed" in r.json()["errors"][0]

    def test_no_root_configured(self, client, monkeypatch):
        from audiplex.config import Settings
        from audiplex.routers import library
        monkeypatch.setattr(library, "get_settings", lambda: Settings(library_roots=[]))
        r = client.post("/api/library/scan/spoken_word")
        assert r.status_code == 200 and "No spoken_word roots" in r.json()["errors"][0]


def test_lecture_position_is_saved_and_is_not_a_music_row(client, db_session, tmp_path):
    """A scanned lecture keeps its own position like a book, and is a Book, never an Album/Track."""
    from audiplex.models import Album, Track
    r = tmp_path / "Alan Watts"
    _touch(r / "Alan Watts - Uncarved Block.mp3")
    _scan(db_session, r, tmp_path, artist="Alan Watts")
    book = db_session.query(Book).one()
    put = client.put(f"/api/progress/{book.id}", json={"position_seconds": 612.5, "chapter_index": 0})
    assert put.status_code == 200
    got = client.get(f"/api/progress/{book.id}").json()
    assert got["position_seconds"] == 612.5 and got["is_finished"] is False
    assert db_session.query(Track).count() == 0 and db_session.query(Album).count() == 0
