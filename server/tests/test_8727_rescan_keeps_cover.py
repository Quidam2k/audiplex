"""#8727 a rescan of a changed folder must not clear the flag of a cover filled in from elsewhere."""

from unittest.mock import patch

from audiplex.models import Book
from audiplex.scanner import scan_library
from audiplex.utils.cover_art import get_cover_path, save_cover

from tests.test_scanner_audiobook_misc import _fake_audio, _make_track_files

JPG = b"\xff\xd8\xff\xe0" + b"filled" * 10


def _scan(db, root, covers):
    with patch("audiplex.scanners.audiobook_misc.mutagen.File") as mock_file, \
            patch("audiplex.scanners.audiobook_misc.extract_embedded_cover", return_value=None):
        mock_file.return_value = _fake_audio(duration=600.0, title="T", album="A", artist="Us")
        return scan_library(db, [{"category": "audiobook_misc", "path": str(root)}], str(covers))


def test_changed_folder_keeps_filled_cover(db_session, tmp_path):
    root, covers = tmp_path / "lib", tmp_path / "covers"
    folder = root / "Session"
    _make_track_files(folder, ["01.mp3"])
    _scan(db_session, root, covers)
    book = db_session.query(Book).one()
    save_cover(str(book.id), JPG, "jpg", str(covers))  # what cover_fill does
    book.has_cover = True
    db_session.commit()

    _make_track_files(folder, ["02.mp3"])  # the folder's hash changes, so it is re-read
    result = _scan(db_session, root, covers)

    assert result.updated == 1
    db_session.refresh(book)
    assert book.has_cover is True
    assert open(get_cover_path(book.id, str(covers)), "rb").read() == JPG
