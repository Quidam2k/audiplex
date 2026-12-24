"""#8514 single-file Audible books take their series from Libation, changed file or not."""

import sqlite3
from unittest.mock import patch

import pytest

from audiplex.config import LibraryRoot
from audiplex.libation import load_index
from audiplex.models import Book
from audiplex.scanner import scan_library
from audiplex.utils.metadata import BookMetadata, compute_file_hash

SCANNER = "audiplex.scanner"


@pytest.fixture
def libation(tmp_path, monkeypatch):
    """add(asin, (series, number), ...) puts one book and its series in a made-up Libation database."""
    path = tmp_path / "LibationContext.db"
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE Books(BookId INTEGER PRIMARY KEY, AudibleProductId TEXT, Title TEXT);
        CREATE TABLE Contributors(ContributorId INTEGER, Name TEXT);
        CREATE TABLE BookContributor(BookId INTEGER, ContributorId INTEGER, Role INTEGER, "Order" INTEGER);
        CREATE TABLE Series(SeriesId INTEGER PRIMARY KEY, Name TEXT UNIQUE);
        CREATE TABLE SeriesBook(SeriesId INTEGER, BookId INTEGER, "Order" TEXT);
    """)
    monkeypatch.setenv("AUDIPLEX_LIBATION_DB", str(path))

    def add(asin, *series):
        book = c.execute("INSERT INTO Books(AudibleProductId, Title) VALUES (?, 'Libation title')", (asin,)).lastrowid
        for name, number in series:
            c.execute("INSERT OR IGNORE INTO Series(Name) VALUES (?)", (name,))
            c.execute('INSERT INTO SeriesBook SELECT SeriesId, ?, ? FROM Series WHERE Name = ?', (book, number, name))
        c.commit()

    yield add
    c.close()


@pytest.fixture
def shelf(db_session, tmp_path):
    """book(asin, ...) = one .m4b in its own folder with an unchanged row; scan() = one audiobook scan."""
    root = tmp_path / "Books"

    class Shelf:
        def book(self, asin, title="Some Title", **row):
            folder = root / f"{title} [{asin}]"
            folder.mkdir(parents=True)
            f = folder / f"{title} [{asin}].m4b"
            f.write_bytes(b"x")
            b = Book(title=title, author="Tag Author", narrator="Tag Reader", category="audiobook_clean",
                     file_path=str(f), file_size=1, file_hash=compute_file_hash(str(f)), duration_seconds=1.0,
                     has_cover=False, **row)
            db_session.add(b)
            db_session.commit()
            return b

        def scan(self, overrides=()):
            with patch(f"{SCANNER}.load_overrides", return_value=list(overrides)):
                result = scan_library(db_session, [LibraryRoot(path=str(root))], str(tmp_path / "covers"))
            assert result.errors == [] and result.added == result.removed == 0
            db_session.expire_all()
            return result

    return Shelf()


def _series(b):
    return b.series, b.series_sequence, b.series_source


def test_an_unchanged_file_is_filled_and_nothing_else_moves(libation, shelf):
    libation("B000000001", ("Aubrey/Maturin", "20"))
    b = shelf.book("B000000001")
    before = (b.id, b.title, b.author, b.narrator, b.file_hash, b.added_at)
    assert shelf.scan().updated == 0
    assert _series(b) == ("Aubrey/Maturin", "20", "libation")
    assert (b.id, b.title, b.author, b.narrator, b.file_hash, b.added_at) == before


def test_libation_beats_a_tag_and_stays_after_the_next_scan(libation, shelf):
    libation("B000000001", ("The Wheel of Time", "2"))
    b = shelf.book("B000000001", series="Wheel Of Time", series_sequence="2", series_source="tag",
                   series_raw="The Great Hunt: Wheel Of Time, Book 2")
    for _ in range(2):
        shelf.scan()
        assert _series(b) == ("The Wheel of Time", "2", "libation")


def test_no_libation_keeps_what_it_said_and_tags_still_work(shelf, tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIPLEX_LIBATION_DB", str(tmp_path / "gone.db"))
    kept = shelf.book("B000000001", series="The Wheel of Time", series_sequence="2", series_source="libation",
                      series_raw="The Great Hunt: Wheel Of Time, Book 2")
    tagged = shelf.book("B000000002", title="Other", series_raw="Other: Dune, Book 3")
    shelf.scan()
    assert _series(kept) == ("The Wheel of Time", "2", "libation")
    assert _series(tagged) == ("Dune", "3", "tag")


def test_an_override_wins_and_its_spelling_covers_the_series(libation, shelf):
    libation("B000000001", ("The Baroque Cycle", "8"))
    libation("B000000002", ("The Baroque Cycle", "1"))
    by_hand = shelf.book("B000000001", title="The System of the World")
    neighbour = shelf.book("B000000002", title="Quicksilver")
    shelf.scan([{"title": "The System of the World", "series": "Baroque Cycle", "sequence": "6"}])
    assert _series(by_hand) == ("Baroque Cycle", "6", "override")
    assert _series(neighbour) == ("Baroque Cycle", "1", "libation")


def test_an_override_written_later_beats_what_is_already_there(libation, shelf):
    libation("B000000001", ("Dune", "3"))
    from_libation = shelf.book("B000000001")
    from_tag = shelf.book("B000000002", title="Tagged", series_raw="Tagged: Dune, Book 3")
    shelf.scan()
    assert _series(from_libation)[2] == "libation" and _series(from_tag)[2] == "tag"
    shelf.scan([{"title": "Some Title", "series": 1984, "sequence": "9"}, {"title": "Tagged", "series": "By hand"}])
    assert _series(from_libation) == ("1984", "9", "override")
    assert _series(from_tag) == ("By hand", "3", "override")


def test_a_changed_file_is_worked_out_again(libation, shelf):
    libation("B000000001", ("Dune", "1"))
    b = shelf.book("B000000001", series="Old", series_source="override")
    b.file_hash = "old"
    meta = BookMetadata(title="Dune", series="Tag series", series_raw="Tag series", file_hash="new")
    with patch(f"{SCANNER}.extract_metadata", return_value=meta):
        assert shelf.scan().updated == 1
    assert _series(b) == ("Dune", "1", "libation")


@pytest.mark.parametrize("series,want", [
    ([("The Cosmere", ""), ("The Stormlight Archive", "3")], ("The Stormlight Archive", "3")),
    ([("The Cosmere", None)], ("The Cosmere", None)),
    ([("Pern Novels [chronological order]", "14"), ("Pern Novels [publication order]", "1")], ("Pern Novels", "1")),
    ([("Nexus (Naam)", "2")], ("Nexus", "2")),
    ([("(Odd)", "1")], ("(Odd)", "1")),
])
def test_which_series_a_book_gets(libation, series, want):
    libation("B000000001", *series)
    lb = load_index()["B000000001"]
    assert (lb.series, lb.series_sequence) == want


def test_the_series_with_more_of_his_books_wins_and_ties_agree(libation):
    libation("B000000001", ("Tawny Man", "1"), ("Realm of the Elderlings", "7"))
    libation("B000000002", ("Realm of the Elderlings", "1"))
    libation("B000000003", ("Captive's War", "1"), ("The Captive's War", "1"))
    libation("B000000004", ("The Captive's War", "2"), ("Captive's War", "2"))
    index = load_index()
    assert index["B000000001"].series == "Realm of the Elderlings"
    assert index["B000000003"].series == index["B000000004"].series
