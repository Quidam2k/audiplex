"""#8514: spoken word stays apart from Audible, a search looks on every shelf, and a book is never filed
under the library folder's name or the studio's."""

import json
import sys
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).resolve().parents[2])]
import import_spoken_word as runner  # noqa: E402
from audiplex.config import LibraryRoot  # noqa: E402
from audiplex.models import Book, User  # noqa: E402
from audiplex.scanner import apply_series_authors, scan_library  # noqa: E402
from audiplex.shelves import SPOKEN  # noqa: E402


@pytest.fixture
def library(db_session, sample_book, tmp_path, monkeypatch):
    lectures = tmp_path / "Alan Watts"
    db_session.add_all([
        Book(title="Cat's Cradle", author="Kurt Vonnegut", shelf=SPOKEN, category="audiobook_misc", file_path="/s/cradle"),
        Book(title="Galápagos", author="Kurt Vonnegut", shelf=SPOKEN, category="audiobook_misc", file_path="/s/gala"),
        Book(title="Zen", author="Alan Watts", category="audiobook_misc", file_path=str(lectures / "Zen.mp3")),
        Book(title="A Channel", author="Scrape list", shelf="scrape", category="audiobook_misc", file_path="/c/a"),
        Book(title="Vonnegut's Corner", author="Us", shelf="pantheon", category="audiobook_misc", file_path="/p/v")])
    db_session.commit()
    from audiplex.routers import library as routes
    real = routes.get_settings()
    monkeypatch.setattr(routes, "get_settings", lambda: real.model_copy(
        update={"library_roots": [LibraryRoot(path=str(lectures), category="spoken_word")]}))


def _names(client, route, **params):
    return {x.get("title") or x["name"] for x in client.get(f"/api/library/{route}", params=params).json()}


def test_books_and_spoken_word_never_overlap(client, library):
    assert _names(client, "books", shelf="books") == {"Test Book"}
    assert _names(client, "books", shelf="spoken_word") == {"Cat's Cradle", "Galápagos", "Zen"}
    assert "Alan Watts" not in _names(client, "authors", shelf="books")
    assert _names(client, "authors", shelf="spoken_word") == {"Alan Watts", "Kurt Vonnegut"}


def test_an_app_without_the_tab_keeps_the_lectures(client, library):
    assert "Zen" in _names(client, "books") and "Cat's Cradle" not in _names(client, "books")


def _search(client, q):
    return {g["label"]: [b["title"] for b in g["books"]] for g in client.get("/api/library/search", params={"q": q}).json()}


def test_search_finds_a_book_on_whichever_shelf_it_is(client, library):
    assert _search(client, "vonnegut") == {"Spoken Word": ["Cat's Cradle", "Galápagos"], "Pantheon": ["Vonnegut's Corner"]}
    assert _search(client, "galapagos") == {"Spoken Word": ["Galápagos"]}
    assert _search(client, "cats cradle kurt") == {"Spoken Word": ["Cat's Cradle"]}
    assert _search(client, "channel") == {"YouTube": ["A Channel"]}
    assert _search(client, "test book") == {"Books": ["Test Book"]}
    assert _search(client, "  ") == {}


def test_youtube_matches_channel_names_only(client, db_session, library):
    """Every channel's author is "Scrape list", and the mix is every channel's episodes over again."""
    db_session.add(Book(title="All channels, newest first", author="Scrape list", shelf="scrape",
                        category="audiobook_misc", file_path="/c/_mix_newest_first"))
    db_session.commit()
    assert _search(client, "list") == {} and _search(client, "newest") == {}
    assert _search(client, "channel") == {"YouTube": ["A Channel"]}


def test_search_counts_all_and_sends_only_the_first_ones(client, library):
    (group,) = client.get("/api/library/search", params={"q": "kurt", "limit": 1}).json()
    assert group["total"] == 2 and [b["title"] for b in group["books"]] == ["Cat's Cradle"]
    assert client.get("/api/library/search", params={"q": "kurt", "limit": 0}).status_code == 422


def test_a_shared_user_cannot_search_the_owners_shelves(client, db_session, library):
    db_session.query(User).first().is_admin = False
    db_session.commit()
    assert _search(client, "vonnegut") == {"Pantheon": ["Vonnegut's Corner"]}
    assert _search(client, "channel") == {}


@pytest.mark.parametrize("category", ["audiobook_clean", "audiobook_misc"])
def test_the_library_folders_name_is_never_an_author(db_session, tmp_path, monkeypatch, category):
    from audiplex.scanners import audiobook_misc
    monkeypatch.setattr(audiobook_misc, "_read_track", lambda p: {"title": p.stem, "duration": 60.0})
    monkeypatch.setattr(audiobook_misc, "_populate_cover", lambda *a: False)
    monkeypatch.setenv("AUDIPLEX_LIBATION_DB", str(tmp_path / "none.db"))
    root = tmp_path / "Books"
    for folder in ("Plague [B08JM7RY9B]", "Jane Doe/Her Book"):
        (root / folder).mkdir(parents=True)
        (root / folder / "1.mp3").write_bytes(b"x")
    scan_library(db_session, [LibraryRoot(path=str(root), category=category)], str(tmp_path / "covers"))
    assert {Path(b.file_path).name: b.author for b in db_session.query(Book)} == {
        "Plague [B08JM7RY9B]": None, "Her Book": "Jane Doe"}


def test_the_studio_gives_way_to_the_author(db_session):
    db_session.add_all([Book(title=t, author=a, series=s, category="audiobook_misc", file_path=t) for t, a, s in (
        ("Plague", "Books", "The Anthropocene Reviewed"), ("Halley", "Complexly", "The Anthropocene Reviewed"),
        ("No Tag", None, "The Anthropocene Reviewed"), ("Else", "Complexly", None))])
    db_session.commit()
    assert apply_series_authors(db_session) == 3
    assert {b.title: b.author for b in db_session.query(Book)} == {
        "Plague": "John Green", "Halley": "John Green", "No Tag": "John Green", "Else": "Complexly"}
    assert apply_series_authors(db_session) == 0


def test_an_empty_picture_is_not_a_cover(tmp_path, monkeypatch):
    from audiplex.scanners import spoken_word_import
    monkeypatch.setattr(spoken_word_import, "extract_embedded_cover", lambda p: (b"", "jpg"))
    folder = tmp_path / "Book"
    folder.mkdir()
    assert spoken_word_import.read_cover([folder / "1.mp3"], str(tmp_path), {}) is None
    (folder / "cover.jpg").write_bytes(b"real")
    assert spoken_word_import.read_cover([folder / "1.mp3"], str(tmp_path), {}) == (b"real", "jpg")


def test_whats_new_names_only_what_the_inventory_never_saw(tmp_path):
    root = tmp_path / "Spoken"
    root.mkdir()
    (root / "Old.mp3").touch()
    (root / "New Find").mkdir()
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"titles": [{"name": "old.mp3"}]}), encoding="utf-8")
    assert runner.whats_new(str(root), inventory) == ["New Find"]
