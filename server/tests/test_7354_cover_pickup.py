"""#7354 a cover file dropped into an already-scanned misc book's folder shows up on the next scan."""

import os
import time
from unittest.mock import patch

from audiplex.models import Book
from audiplex.scanners.audiobook_misc import scan_misc
from audiplex.utils.cover_art import get_cover_path

from tests.test_scanner_audiobook_misc import _fake_audio, _make_track_files

JPG = b"\xff\xd8\xff\xe0" + b"first" * 10
JPG2 = b"\xff\xd8\xff\xe0" + b"second" * 10
PNG = b"\x89PNG\r\n\x1a\n" + b"third" * 10


def _scan(db, root, covers):
    # patching mutagen.File patches it for cover_art too, so embedded art is stubbed out here
    with patch("audiplex.scanners.audiobook_misc.mutagen.File") as mock_file,             patch("audiplex.scanners.audiobook_misc.extract_embedded_cover", return_value=None):
        mock_file.return_value = _fake_audio(duration=600.0, title="T", album="Session", artist="Us")
        result, _ = scan_misc(db, str(root), str(covers))
        db.commit()
    return result


def _bump(path, seconds):
    t = time.time() + seconds
    os.utime(path, (t, t))


def test_cover_added_after_first_scan_is_picked_up(db_session, tmp_path):
    root, covers = tmp_path / "lib", tmp_path / "covers"
    folder = root / "Session One"
    _make_track_files(folder, ["01.mp3", "02.mp3"])
    assert _scan(db_session, root, covers).added == 1
    book = db_session.query(Book).one()
    assert book.has_cover is False

    (folder / "cover.jpg").write_bytes(JPG)
    result = _scan(db_session, root, covers)
    assert result.added == 0  # still a hash skip: no chapters rebuilt
    db_session.refresh(book)
    assert book.has_cover is True
    cached = get_cover_path(book.id, str(covers))
    assert cached and open(cached, "rb").read() == JPG


def test_newer_cover_replaces_and_unchanged_is_left_alone(db_session, tmp_path):
    root, covers = tmp_path / "lib", tmp_path / "covers"
    folder = root / "Session Two"
    _make_track_files(folder, ["01.mp3"])
    _scan(db_session, root, covers)
    (folder / "cover.jpg").write_bytes(JPG)
    _scan(db_session, root, covers)
    book = db_session.query(Book).one()
    cached = get_cover_path(book.id, str(covers))
    _bump(cached, 100)  # cache newer than the folder file: a rescan must not rewrite it
    before = os.path.getmtime(cached)
    _scan(db_session, root, covers)
    assert os.path.getmtime(cached) == before

    (folder / "cover.jpg").write_bytes(JPG2)
    _bump(folder / "cover.jpg", 200)
    _scan(db_session, root, covers)
    assert open(get_cover_path(book.id, str(covers)), "rb").read() == JPG2


def test_png_replacing_jpg_leaves_no_stale_jpg(db_session, tmp_path):
    root, covers = tmp_path / "lib", tmp_path / "covers"
    folder = root / "Session Three"
    _make_track_files(folder, ["01.mp3"])
    _scan(db_session, root, covers)
    (folder / "cover.jpg").write_bytes(JPG)
    _scan(db_session, root, covers)
    (folder / "cover.jpg").unlink()
    (folder / "cover.png").write_bytes(PNG)
    _bump(folder / "cover.png", 200)
    _scan(db_session, root, covers)
    book = db_session.query(Book).one()
    path = get_cover_path(book.id, str(covers))
    assert path.endswith(".png") and open(path, "rb").read() == PNG


def test_folder_without_cover_stays_coverless(db_session, tmp_path):
    root, covers = tmp_path / "lib", tmp_path / "covers"
    _make_track_files(root / "Bare", ["01.mp3"])
    _scan(db_session, root, covers)
    _scan(db_session, root, covers)
    assert db_session.query(Book).one().has_cover is False


def test_shelf_none_folder_is_skipped_and_swept(db_session, tmp_path, monkeypatch):  # #7354
    """A `shelf: none` folder (voice tests) leaves the library; its neighbours and files stay."""
    from audiplex.scanner import scan_library
    import audiplex.shelves as shelves

    books_root = tmp_path / "Books"
    narrated = books_root / "Narrated"
    _make_track_files(narrated / "Our Story", ["01.mp3", "02.mp3"])
    _make_track_files(narrated / "_tests" / "kokoro_trial", ["01.mp3", "02.mp3"])
    cfg = {"pantheon_root": str(narrated), "rules": [{"match": "_tests", "collection": "Voice Tests"}]}
    monkeypatch.setattr(shelves, "load_config", lambda path=None: dict(cfg))
    roots = [{"category": "audiobook_clean", "path": str(books_root)}]

    def scan():
        with patch("audiplex.scanners.audiobook_misc.mutagen.File") as mock_file, \
                patch("audiplex.scanners.audiobook_misc.extract_embedded_cover", return_value=None):
            mock_file.return_value = _fake_audio(duration=600.0, title="T", album="A", artist="Us")
            return scan_library(db_session, roots, str(tmp_path / "covers"))

    scan()
    assert db_session.query(Book).count() == 2  # before the rule: both on the shelf
    cfg["rules"] = [{"match": "_tests", "shelf": "none"}]
    result = scan()
    assert result.removed == 1
    assert [b.file_path for b in db_session.query(Book)] == [str(narrated / "Our Story")]
    assert (narrated / "_tests" / "kokoro_trial" / "01.mp3").exists()


def test_null_or_odd_shelf_values_never_exclude():  # #7354 Codex P1/P2
    from audiplex.shelves import off_shelf
    root = os.path.join("X:" + os.sep, "Books", "Narrated")
    p = os.path.join(root, "_tests", "a")
    for rule in ({"match": "_tests", "shelf": None}, {"match": "_tests"}, {"match": "_tests", "shelf": 0}):
        assert not off_shelf(p, {"pantheon_root": root, "rules": [rule]}), rule
    assert not off_shelf(p, {"pantheon_root": root, "rules": 42})
    assert off_shelf(p, {"pantheon_root": root, "rules": [{"match": "_tests", "shelf": " None "}]})
