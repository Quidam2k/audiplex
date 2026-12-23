"""#8345: the owner's spoken-word collection - grouping files into books, the importer, and a shelf
that stays apart from Audible, owner-only, and out of every list that doesn't ask for it."""

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).resolve().parents[2])]
import build_spoken_word_list as build  # noqa: E402
import import_spoken_word as runner  # noqa: E402
from audiplex.config import LibraryRoot  # noqa: E402
from audiplex.models import Album, Book, Chapter, PlaybackPosition, Track, User  # noqa: E402
from audiplex.scanner import scan_library  # noqa: E402
from audiplex.scanners.spoken_word_import import import_entry, settle_rows  # noqa: E402
from audiplex.shelves import SPOKEN, apply_shelves  # noqa: E402

# ---- grouping ---------------------------------------------------------------


def _row(i, name, status="candidate", author="A. Writer", title="A Book", kind="fiction", series=""):
    return {"index": str(i), "name": name, "status": status, "author": author, "title": title, "kind": kind,
            "series": series, "hours": "1", "archives": "0"}


def _build(entries, names=None, library=(), bitrate=lambda u: 1.0, size_of=lambda rel: 0, **hand):
    titles = [{"name": r["name"], "files": files} for r, files in entries]
    rows = {i: {**r, "index": str(i)} for i, (r, _) in enumerate(entries)}
    units, left = build.build_units(titles, rows, **hand)
    books, more = build.make_list(units, names or {}, list(library), bitrate, size_of)
    return books, left + more


def test_numbered_loose_files_become_one_book_in_number_order():
    parts = [_row(0, f"Tale {n} of 3.mp3", "dupe_in_spoken_word" if n > 1 else "candidate") for n in (1, 2, 3)]
    books, left = _build([(p, [[p["name"], 1000.0]]) for p in (parts[2], parts[0], parts[1])])
    assert [[f[0] for f in b["files"]] for b in books] == [["Tale 1 of 3.mp3", "Tale 2 of 3.mp3", "Tale 3 of 3.mp3"]]
    assert left == [] and "incomplete" not in books[0]["title"]


def test_missing_parts_are_said_in_the_title():
    books, _ = _build([(_row(0, f"Tale {n} of 5.mp3"), [[f"Tale {n} of 5.mp3", 1000.0]]) for n in (1, 2, 5)])
    assert books[0]["title"] == "A Book (incomplete)"
    folder = _row(0, "Tale")
    books, _ = _build([(folder, [[f"Tale\\{n:02d} of 04.mp3", 900.0] for n in (1, 2, 4)])])
    assert books[0]["title"] == "A Book (incomplete)"


def test_same_named_files_without_an_order_stay_apart():
    a, b = _row(0, "Tale one.mp3"), _row(1, "Tale two.mp3")
    books, _ = _build([(a, [["Tale one.mp3", 500.0]]), (b, [["Tale two.mp3", 900.0]])])
    assert len(books) == 2 and all("not joined: order unclear" in x["flags"] for x in books)


def test_disc_folders_fold_into_one_book_in_order():
    files = [[f"Tale\\Tale\\Disc {d}\\{t:02d}.mp3", 100.0 + d + t / 10] for d in (10, 2, 1) for t in (2, 1)]
    books, _ = _build([(_row(0, "Tale"), files)])
    assert len(books) == 1
    assert [f[0].split("\\")[2:] for f in books[0]["files"]] == [
        [f"Disc {d}", f"{t:02d}.mp3"] for d in (1, 2, 10) for t in (1, 2)]


def test_a_collection_folder_splits_into_named_books_and_parts_rejoin():
    row = _row(0, "Writer", "collection_review", title="Collected works")
    files = [["Writer\\First\\1.mp3", 4000.0], ["Writer\\Second - Volume 1\\1.mp3", 3000.0],
             ["Writer\\Second - Volume 2\\1.mp3", 3500.0]]
    base = dict(author="A. Writer", series="", seq="", kind="fiction")
    names = {files[0][0]: {**base, "title": "First", "part": ""},
             files[1][0]: {**base, "title": "Second", "part": "1"},
             files[2][0]: {**base, "title": "Second", "part": "2"}}
    books, _ = _build([(row, files)], names)
    assert {b["title"]: len(b["files"]) for b in books} == {"First": 1, "Second": 2}
    more = [["Writer\\A New Find\\1.mp3", 500.0], *files]  # a file that could not be read before now can
    books, _ = _build([(row, more)], names)
    assert {b["title"]: len(b["files"]) for b in books} == {"Collected works": 1, "First": 1, "Second": 2}  # no name slides over


def test_disc_numbers_that_restart_mean_several_books():
    files = [[f"Saga {b} disk {d:02d}.mp3", 100.0] for b in (2, 3) for d in (1, 2, 3)]
    assert [len(x) for x in build.split_by_book_number(files)] == [3, 3]
    assert len(build.split_by_book_number(files[:3])) == 1


def _names(books, i=0):
    return [f[0].split("\\")[-1] for f in books[i]["files"]]


@pytest.mark.parametrize("given, want", [
    (["(Roadl Dahl) Tale (Part 3) - 01.mp3", "(Roald Dahl) Tale (Part 1) - 01.mp3", "(Roald Dahl) Tale (Part 2) - 01.mp3"], [1, 2, 0]),
    (["Tale 10 of 11).mp3", "Tale 11 of 11).mp3", "Tale (9 of 11).mp3"], [2, 0, 1]),
    (["Chapter 01 - Go.mp3", "Chapter 02 - Come.mp3", "Prologue - Before.mp3", "Epilogue.mp3"], [2, 0, 1, 3]),
    (["1A.mp3", "10A.mp3", "2A.mp3", "1B.mp3"], [0, 3, 2, 1]),
    (["Track 2.mp3", "Track 10.mp3", "Track 1.mp3"], [2, 0, 1]),
])
def test_playing_order_follows_the_numbers_not_the_spelling(given, want):
    got = build.in_order([[f"Tale\\{n}", 60.0] for n in given])
    assert [f[0].split("\\")[-1] for f in got] == [given[i] for i in want]


def test_discs_spelled_two_ways_still_play_in_order():
    books, _ = _build([(_row(0, "Tale"), [["Tale\\Disc 2\\01 b.mp3", 900.0], ["Tale\\Disk 1\\01 a.mp3", 900.0]])])
    assert _names(books) == ["01 a.mp3", "01 b.mp3"]


@pytest.mark.parametrize("folders", [
    ["Saga vol 1 disc 1", "Saga vol 1 disc 2", "Saga vol 2 disc 1", "Saga vol 2 disc 2"],
    ["fever", "fever disc 2", "fever disc 3"],  # the first disc carries no number
])
def test_volumes_then_discs(folders):
    files = [[f"Top\\{f}\\01.mp3", 60.0] for f in folders]
    assert build.in_order(files[::-1]) == files


def test_one_unnumbered_extra_does_not_undo_the_numbers():
    names = [f"Dave - Side 1 Track {n}.mp3" for n in (1, 2)] + [f"David - Side 2 Track {n}.mp3" for n in (1, 2)] + ["Dave - Side 3 Track 1.mp3"]
    got = build.in_order([[f"T\\{n}", 60.0] for n in ["Aside.mp3", *names[::-1]]])
    assert [f[0][2:] for f in got] == [*names, "Aside.mp3"]


def test_two_full_copies_in_one_folder_become_one():
    files = [[f"Tale\\Tale {n:02d}.mp3", 1000.0] for n in range(1, 11)] + [[f"Tale\\talebook part{n}.mp3", 3340.0] for n in (1, 2, 3)]
    books, left = _build([(_row(0, "Tale"), files)])
    assert len(books) == 1 and len({n[:8] for n in _names(books)}) == 1
    assert [x["reason"] for x in left] == ["same recording twice"]


def test_chapter_halves_are_not_two_copies():
    files = [[f"Tale\\1.{2 * n - (h == 'a'):02d} - Chapter {n} - {h}.mp3", 600.0] for n in (1, 2, 3, 4) for h in "ab"]
    books, _ = _build([(_row(0, "Tale"), files)])
    assert len(books) == 1 and len(books[0]["files"]) == 8


def test_a_split_file_claiming_the_whole_books_length_is_corrected():
    files = [["Tale\\Tale 01.mp3", 6000.0]] + [[f"Tale\\Tale {n:02d}.mp3", 600.0] for n in range(2, 11)]
    books, _ = _build([(_row(0, "Tale"), files)], size_of=lambda rel: 5_000_000)
    assert books[0]["files"][0][1] == 600.0 and any("corrected" in f for f in books[0]["flags"])
    whole = [*files[1:], ["Tale\\Tale.mp3", 5400.0]]  # really that long: the whole book beside its parts
    books, _ = _build([(_row(0, "Tale"), whole)], size_of=lambda rel: 45_000_000 if rel.endswith("Tale.mp3") else 5_000_000)
    assert "Tale.mp3" not in _names(books)


def test_a_long_file_at_a_lower_bitrate_keeps_its_length():
    files = [["Mix\\Long talk.mp3", 12000.0], ["Mix\\a.mp3", 4000.0], ["Mix\\b.mp3", 4000.0], ["Mix\\c.mp3", 3500.0]]
    books, _ = _build([(_row(0, "Mix"), files)], size_of=lambda rel: 15_000_000 if "Long" in rel else 16_000_000)
    assert max(f[1] for f in books[0]["files"]) == 12000.0


def test_a_longer_partial_copy_is_not_dropped_for_a_shorter_one():
    part = _row(0, "x"), [["x\\tale 3.mp3", 2900.0], ["x\\tale 4.mp3", 2900.0]]
    books, _ = _build([part, (_row(1, "y"), [["y\\only.mp3", 2900.0]])])
    assert sorted(len(b["files"]) for b in books) == [1, 2]


def test_a_copy_with_holes_goes_when_a_full_one_is_there():
    full = _row(0, "x"), [[f"x\\{n:02d}.mp3", 1000.0] for n in range(1, 17)]
    holes = _row(1, "y"), [[f"y\\{n:02d}.mp3", 1000.0] for n in range(1, 17) if n not in (11, 12, 13)]
    of84 = _row(2, "z"), [[f"z\\tale {n:02d}-84.mp3", 190.0] for n in range(3, 85)]
    books, left = _build([full, holes, of84])
    assert [b["key"] for b in books] == ["x"] and {x["reason"] for x in left} == {"incomplete copy"}


def test_different_readers_are_never_the_same_recording():
    books, _ = _build([_copy(0, "Tale (read by Dick Hill)", 10), _copy(1, "Tale (read by Pat Fraley)", 10.1),
                       _copy(2, "Tale (read by Ann Lee)", 6), _copy(3, "Tale (read by Dick Hill) again", 10)])
    assert sorted(b["narrator"] for b in books) == ["Ann Lee", "Dick Hill", "Pat Fraley"]


@pytest.mark.parametrize("length, kept", [(10180.0, 2), (10030.0, 1)])
def test_a_reader_only_one_copy_names_keeps_both_unless_the_lengths_are_equal(length, kept):
    books, _ = _build([(_row(0, "a"), [["a (read by Ann Lee)\\1.mp3", 10000.0]]), (_row(1, "b"), [["b\\1.mp3", length]])])
    assert len(books) == kept


def _mp3(*kbps):  # MPEG 1 layer 3, 44.1 kHz frames
    index = {32: 1, 64: 5, 128: 9, 320: 14}
    return b"".join(bytes([0xFF, 0xFB, index[k] << 4, 0]) + bytes(144 * k * 1000 // 44100 - 4) for k in kbps)


def test_an_mp3_whose_rate_changes_is_measured_and_a_constant_one_is_not(tmp_path):
    steady, varied = tmp_path / "steady.mp3", tmp_path / "varied.mp3"
    steady.write_bytes(b"junk\xff\xfb" + _mp3(*[64] * 900))
    varied.write_bytes(_mp3(*([32] * 200 + [128] * 200 + [64] * 200)))
    assert build.sampled_kbps(str(steady)) == {64}
    assert len(build.sampled_kbps(str(varied))) > 1

    mb = 1_000_000
    size = {"a\\1.mp3": 24 * mb, "a\\2.mp3": 24 * mb, "b\\1.mp3": 24 * mb, "c\\1.mp3": 740 * mb, "d\\1.mp3": 24 * mb, "e\\1.mp3": 3 * mb}
    listed = [["a\\1.mp3", 6000.0], ["a\\2.mp3", 6000.0],  # both 32 kbps by their first frame
              ["b\\1.mp3", 3000.0], ["c\\1.mp3", 240.0], ["d\\1.mp3", 3300.0], ["e\\1.mp3", 157.0]]  # 64 kbps, a bad header, a true average, a header that lies
    rates = {"a": {32, 64}, "b": {64}, "d": {48, 64}, "e": {32}}
    assert build.doubtful_lengths(listed, size.get, lambda rel: rates[rel[0]]) == ["a\\1.mp3", "a\\2.mp3", "c\\1.mp3", "e\\1.mp3"]


def test_a_damaged_file_is_said_in_the_title_and_the_left_out_list():
    books, left = _build([(_row(0, "x"), [["x\\1.mp3", 600.0], ["x\\2.mp3", 0], ["x\\3.mp3", 600.0]])])
    assert books[0]["title"] == "A Book (incomplete)" and len(books[0]["files"]) == 2
    assert [(x["path"], x["detail"]) for x in left if "damaged" in x["reason"]] == [("x", "x\\2.mp3")]


def test_a_date_in_a_name_is_not_a_part_number():
    books, _ = _build([(_row(0, "Talk"), [["Talk\\the talk 10-97.mp3", 4000.0]])])
    assert books[0]["title"] == "A Book"


def test_loose_parts_can_be_joined_by_hand():
    entries = [(_row(0, "Pan 1of3.1.mp3"), [["Pan 1of3.1.mp3", 900.0]])] + [
        (_row(0, f"Pan {n}of3.mp3"), [[f"Pan {n}of3.mp3", 900.0]]) for n in (2, 3)]
    name = lambda part: dict(author="A. Writer", title="Pan", series="", seq="", part=part, kind="radio")  # noqa: E731
    books, _ = _build(entries, {"Pan 1of3.1.mp3": name("1"), "Pan 2of3.mp3": name("2")})
    assert [(b["title"], len(b["files"])) for b in books] == [("Pan", 3)]


def test_a_redownloaded_twin_is_dropped():
    kept, gone = build.drop_numbered_twins([["a.mp3", 60.0], ["a (2).mp3", 60.5], ["b (2).mp3", 60.0]])
    assert [f[0] for f in kept] == ["a.mp3", "b (2).mp3"] and gone == 1


def _copy(i, name, hours, **kw):  # two files
    return _row(i, name, **kw), [[f"{name}\\1.mp3", hours * 1800.0], [f"{name}\\2.mp3", hours * 1800.0 + 1]]


def test_copies_the_full_one_wins_and_plausible_ones_both_stay():
    books, left = _build([_copy(0, "x", 10), _copy(1, "y", 10.05), _copy(2, "z", 3), _copy(3, "w", 9)])
    assert sorted(b["key"] for b in books) == ["w", "y"]  # 9 h may be another reading: both stay, flagged
    assert {x["path"]: x["reason"] for x in left} == {
        "x": "same recording twice", "z": "shorter (abridged or partial) copy"}


def test_better_audio_wins_between_equal_copies():
    books, _ = _build([_copy(0, "x", 10), _copy(1, "y", 10)], bitrate=lambda u: 128 if u["path_key"] == "y" else 32)
    assert [b["key"] for b in books] == ["y"]


def test_owned_on_audible_is_left_out_but_a_sequel_is_not():
    library = [{"id": 97, "title": "Dune", "author": "Frank Herbert", "duration": 36000.0}]
    books, left = _build([_copy(0, "Dune", 10, author="Frank Herbert", title="Dune"),
                          _copy(1, "Dune Messiah", 9, author="Frank Herbert", title="Dune Messiah")], library=library)
    assert [b["title"] for b in books] == ["Dune Messiah"]
    assert left[0]["reason"] == "already on Audible" and left[0]["detail"] == "97 Dune"


def test_co_authors_in_either_order_are_the_same_pair():
    library = [{"id": 5, "title": "Good Signs", "author": "Ann Gray, Bo Pratt", "duration": 36000.0}]
    books, _ = _build([_copy(0, "x", 8, author="Bo Pratt; Ann Gray", title="Good Signs"),
                       _copy(1, "y", 8, author="Bo Pratt; Ann Gray", title="Other"),
                       _copy(2, "z", 8, author="Ann Gray", title="Other")], library=library)
    assert [b["title"] for b in books] == ["Other"]


def test_only_the_tail_of_a_book_is_called_incomplete():
    books, _ = _build([(_row(0, "Tale", kind="nonfiction"), [[f"Tale\\Tale - {n}-Bit.mp3", 300.0] for n in (42, 43, 44)])])
    assert books[0]["title"] == "A Book (incomplete)"


def test_files_the_app_cannot_play_are_listed_not_imported():
    books, left = _build([(_row(0, "x"), [["x\\1.wma", 600.0]])])
    assert books == [] and "can't play" in left[0]["reason"]


def test_what_is_set_aside_or_empty_is_still_accounted_for():
    books, left = _build([(_row(0, "copy.mp3"), [["copy.mp3", 600.0]]), (_row(1, "packed") | {"archives": "1"}, []),
                          (_row(2, "Tale - Side 2.mp3", title="Tale"), [["Tale - Side 2.mp3", 1800.0]])], stray=frozenset(["copy.mp3"]))
    assert [b["title"] for b in books] == ["Tale (incomplete)"]
    assert [x["reason"].split(" ")[0] for x in left] == ["set", "archive"]


def test_a_hand_marked_incomplete_title_is_still_the_same_title():
    assert build.title_key("The Tale (incomplete)") == build.title_key("Tale") != build.title_key("Tale Two")


def test_a_nameless_recording_is_unknown_never_invented():
    books, _ = _build([(_row(0, "HeightOfIt.mp3", author="", title="Height of It", kind="other"), [["HeightOfIt.mp3", 40.0]]),
                       (_row(1, "ep1.mp3", author="", title="Pilot", kind="otr", series="Night Show"), [["ep1.mp3", 1700.0]])])
    assert {b["title"]: b["author"] for b in books} == {"Height of It": "Unknown", "Pilot": "Night Show"}


# ---- importer ---------------------------------------------------------------


@pytest.fixture
def drive(tmp_path):
    root = tmp_path / "Spoken"
    for rel in ("Tale/01_Start.mp3", "Tale/02 End.mp3", "Loose.mp3"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x" * 10)
    return root


def _entry(**kw):
    return {"key": "Tale", "title": "A Tale", "author": "A. Writer", "series": None, "series_sequence": None,
            "collection": "Books", "narrator": None, "files": [["Tale/01_Start.mp3", 100.0], ["Tale/02 End.mp3", 50.0]], "flags": [], **kw}


def _import(db, drive, tmp_path, entry):
    return import_entry(db, str(drive), entry, str(tmp_path / "covers"))


def _run(db, drive, tmp_path, *entries):
    """A whole run over a new list: rows settle first, then each entry goes in."""
    settle_rows(db, str(drive), list(entries))
    return [_import(db, drive, tmp_path, e)[0] for e in entries]


def _tracks(drive, *numbers, length=100.0):
    for n in numbers:
        (drive / "T").mkdir(exist_ok=True)
        (drive / f"T/{n}.mp3").write_bytes(b"x")
    return [[f"T/{n}.mp3", length] for n in numbers]


def _place(db, book_id, seconds, chapter=0, **kw):
    db.add(PlaybackPosition(**{"book_id": book_id, "user_id": db.query(User).first().id, "position_seconds": seconds,
                               "chapter_index": chapter, "updated_at": datetime(2026, 12, 1), **kw}))
    db.commit()


def _places(db):
    db.expire_all()
    return {b.title: (p.position_seconds, p.chapter_index) for b, p in
            db.query(Book, PlaybackPosition).join(PlaybackPosition, PlaybackPosition.book_id == Book.id)}


def test_import_adds_a_book_with_timed_chapters(db_session, drive, tmp_path):
    assert _import(db_session, drive, tmp_path, _entry())[0] == "added"
    b = db_session.query(Book).one()
    assert (b.title, b.author, b.shelf, b.category, b.duration_seconds, b.file_size) == (
        "A Tale", "A. Writer", SPOKEN, "audiobook_misc", 150.0, 20)
    assert [(c.title, c.start_seconds, c.end_seconds) for c in b.chapters] == [("01 Start", 0, 100), ("02 End", 100, 150)]
    assert _import(db_session, drive, tmp_path, _entry())[0] == "unchanged"


def test_a_changed_book_keeps_its_id_and_his_place(db_session, drive, tmp_path):
    _import(db_session, drive, tmp_path, _entry())
    book_id = db_session.query(Book.id).scalar()
    _place(db_session, book_id, 77.0)
    assert _import(db_session, drive, tmp_path, _entry(files=[["Tale/01_Start.mp3", 100.0]], title="Tale"))[0] == "updated"
    assert db_session.query(Book.id, Book.title).one() == (book_id, "Tale")
    assert db_session.query(Chapter).count() == 1
    assert db_session.query(PlaybackPosition.position_seconds).scalar() == 77.0


def test_a_regrouped_list_moves_the_row_instead_of_adding_one(db_session, drive, tmp_path):
    _run(db_session, drive, tmp_path, _entry())
    book_id = db_session.query(Book.id).scalar()
    assert _run(db_session, drive, tmp_path, _entry(key="Tale/01_Start.mp3")) == ["unchanged"]  # same files, new key
    assert _run(db_session, drive, tmp_path, _entry(files=[["Tale/01_Start.mp3", 100.0]])) == ["updated"]  # and back, fewer
    assert db_session.query(Book.id, Book.file_path).all() == [(book_id, str(drive / "Tale"))]


def test_a_stray_file_made_its_own_book_never_takes_the_old_row_or_his_place(db_session, drive, tmp_path):
    big = _entry(key="T/1.mp3", title="Big", files=_tracks(drive, 1, 2, 3, 4, 5))
    _run(db_session, drive, tmp_path, big)
    book_id = db_session.query(Book.id).scalar()
    _place(db_session, book_id, 450.0, 4)
    stray = _entry(key="T/1.mp3", title="Stray", files=_tracks(drive, 1))
    rest = _entry(key="T/2.mp3", title="Big", files=_tracks(drive, 2, 3, 4, 5))
    assert _run(db_session, drive, tmp_path, stray, rest) == ["added", "updated"]
    assert dict(db_session.query(Book.title, Book.id).all())["Big"] == book_id
    assert _places(db_session) == {"Big": (350.0, 3)}  # still 50 s into track 5
    assert _run(db_session, drive, tmp_path, stray, rest) == ["unchanged", "unchanged"]


def test_two_books_that_swap_keys_keep_their_own_places(db_session, drive, tmp_path):
    one, two = _tracks(drive, 1, 2), _tracks(drive, 3, 4)
    _run(db_session, drive, tmp_path, _entry(key="A", title="One", files=one), _entry(key="B", title="Two", files=two))
    ids = dict(db_session.query(Book.title, Book.id).all())
    _place(db_session, ids["One"], 120.0, 1)
    _run(db_session, drive, tmp_path, _entry(key="B", title="One", files=one), _entry(key="A", title="Two", files=two))
    assert dict(db_session.query(Book.title, Book.id).all()) == ids
    assert _places(db_session) == {"One": (120.0, 1)}


def test_a_book_no_longer_in_the_list_steps_aside_with_his_place(db_session, drive, tmp_path):
    _run(db_session, drive, tmp_path, _entry(key="T", title="Old", files=_tracks(drive, 1, 2, 3)))
    _place(db_session, db_session.query(Book.id).scalar(), 250.0, 2)
    assert _run(db_session, drive, tmp_path, _entry(key="T", title="New", files=_tracks(drive, 7, 8))) == ["added"]
    assert _places(db_session) == {"Old": (250.0, 2)}
    assert db_session.query(Chapter).join(Book).filter(Book.title == "Old").count() == 3


def test_renamed_files_in_the_same_folder_are_the_same_book(db_session, drive, tmp_path):
    _run(db_session, drive, tmp_path, _entry(key="T", files=_tracks(drive, 1, 2, 3)))
    book_id = db_session.query(Book.id).scalar()
    _place(db_session, book_id, 250.0, 2)
    assert _run(db_session, drive, tmp_path, _entry(key="T", files=_tracks(drive, 7, 8))) == ["updated"]
    assert db_session.query(Book.id).all() == [(book_id,)]
    assert _places(db_session) == {"A Tale": (200.0, 1)}  # never past the end


@pytest.mark.parametrize("now, want", [
    ((9, 1, 2, 3), (350.0, 3)),   # one more in front: still 50 s into track 3
    ((3, 2, 1), (50.0, 0)),       # put in another order
    ((1, 2, 4), (200.0, 2)),      # finished, and that track is gone: the start of the next one still there
    ((1, 2), (100.0, 1)),         # finished, nothing after it is left: the last one that is
])
def test_his_place_stays_in_the_same_track_when_the_files_change(db_session, drive, tmp_path, now, want):
    first = (1, 2, 3, 4) if 4 in now else (1, 2, 3)
    _run(db_session, drive, tmp_path, _entry(key="T", files=_tracks(drive, *first)))
    _place(db_session, db_session.query(Book.id).scalar(), 250.0, 2, is_finished=3 not in now)
    heard = db_session.query(PlaybackPosition.updated_at).scalar()
    assert _run(db_session, drive, tmp_path, _entry(key="T", files=_tracks(drive, *now))) == ["updated"]
    assert _places(db_session) == {"A Tale": want}
    assert db_session.query(PlaybackPosition.updated_at).scalar() == heard  # not "just listened to"


@pytest.mark.parametrize("at, track", [(750.0, 7), (1003.5, 9)])  # the second: a file a little longer than listed
def test_a_split_never_moves_his_place_out_of_its_track(db_session, drive, tmp_path, at, track):
    files = _tracks(drive, *range(1, 11))
    _run(db_session, drive, tmp_path, _entry(key="T", files=files))
    _place(db_session, db_session.query(Book.id).scalar(), at, track)
    first = _entry(key="T/1.mp3", title="First", files=files[:5])
    assert _run(db_session, drive, tmp_path, first, _entry(key="T/6.mp3", title="Second", files=files[5:])) == ["held", "added"]
    assert _places(db_session) == {"A Tale": (at, track)}
    assert db_session.query(Chapter).join(Book).filter(Book.title == "A Tale").count() == 10


def test_a_book_he_is_playing_waits_for_the_next_run(db_session, drive, tmp_path):
    _run(db_session, drive, tmp_path, _entry(key="T", files=_tracks(drive, 1, 2, 3)))
    _place(db_session, db_session.query(Book.id).scalar(), 250.0, 2, updated_at=datetime.now(timezone.utc).replace(tzinfo=None))
    more = _entry(key="T", files=_tracks(drive, 9, 1, 2, 3))
    assert _run(db_session, drive, tmp_path, more) == ["held"]
    assert _places(db_session) == {"A Tale": (250.0, 2)}
    db_session.query(PlaybackPosition).update({"updated_at": datetime(2026, 12, 1)})
    db_session.commit()
    assert _run(db_session, drive, tmp_path, more) == ["updated"]
    assert _places(db_session) == {"A Tale": (350.0, 3)}


def test_a_reordered_book_keyed_by_its_first_file_keeps_its_id(db_session, drive, tmp_path):
    _run(db_session, drive, tmp_path, _entry(key="Tale/02 End.mp3", files=[["Tale/02 End.mp3", 50.0], ["Tale/01_Start.mp3", 100.0]]))
    book_id = db_session.query(Book.id).scalar()
    assert _run(db_session, drive, tmp_path, _entry(key="Tale/01_Start.mp3")) == ["updated"]
    assert db_session.query(Book.id).all() == [(book_id,)]


def test_missing_files_and_other_shelves_are_left_alone(db_session, drive, tmp_path):
    assert _import(db_session, drive, tmp_path, _entry(files=[["Tale/gone.mp3", 1.0]]))[0] == "missing"
    assert db_session.query(Book).count() == 0
    db_session.add(Book(title="Lecture", file_path=str(drive / "Loose.mp3"), category="audiobook_misc"))
    db_session.commit()
    assert _import(db_session, drive, tmp_path, _entry(key="Loose.mp3"))[0] == "conflict"
    assert db_session.query(Book).one().title == "Lecture"


def test_cover_beside_the_files_but_never_from_the_shared_top_folder(db_session, drive, tmp_path):
    for folder in (drive, drive / "Tale"):
        (folder / "Folder.jpg").write_bytes(b"\xff\xd8pic")
    _import(db_session, drive, tmp_path, _entry())
    _import(db_session, drive, tmp_path, _entry(key="Loose.mp3", title="Loose", files=[["Loose.mp3", 30.0]]))
    assert dict(db_session.query(Book.title, Book.has_cover).all()) == {"A Tale": True, "Loose": False}
    assert len(list((tmp_path / "covers").iterdir())) == 1


def test_no_transaction_is_open_while_files_are_read(db_session, drive, tmp_path, monkeypatch):
    """A position save must never wait on a slow drive."""
    from audiplex.scanners import spoken_word_import as mod
    seen = []
    monkeypatch.setattr(mod, "read_cover", lambda *a: seen.append(db_session.in_transaction()))
    _import(db_session, drive, tmp_path, _entry())
    assert seen == [False]


def test_a_library_scan_neither_sweeps_nor_reshelves_them(db_session, drive, tmp_path):
    _import(db_session, drive, tmp_path, _entry())
    other = tmp_path / "books"
    other.mkdir()
    scan_library(db_session, [LibraryRoot(path=str(other), category="audiobook_misc")], str(tmp_path / "covers"))
    apply_shelves(db_session, {})
    assert db_session.query(Book).one().shelf == SPOKEN


def test_nothing_becomes_music(db_session, drive, tmp_path):
    _import(db_session, drive, tmp_path, _entry())
    assert db_session.query(Track).count() == 0 and db_session.query(Album).count() == 0


# ---- the shelf over the API -------------------------------------------------


@pytest.fixture
def shelves(db_session, sample_book, tmp_path, monkeypatch):
    lectures = tmp_path / "Alan_Watts"  # an underscore must not act as a wildcard
    db_session.add_all([
        Book(title="Mine", author="A. Writer", series="S", shelf=SPOKEN, category="audiobook_misc", file_path="/spoken/mine"),
        Book(title="Zen", author="Alan Watts", category="audiobook_misc", file_path=str(lectures / "Zen.mp3")),
        Book(title="Other", author="X", category="audiobook_misc", file_path=str(tmp_path / "AlanxWatts" / "o.mp3"))])
    db_session.commit()
    from audiplex.routers import library
    real = library.get_settings()
    monkeypatch.setattr(library, "get_settings", lambda: real.model_copy(
        update={"library_roots": [LibraryRoot(path=str(lectures), category="spoken_word")]}))


def _titles(client, **params):
    return {b["title"] for b in client.get("/api/library/books", params=params).json()}


def test_only_a_caller_that_asks_gets_the_shelf(client, shelves):
    # The phone's book list sends no shelf at all.
    assert _titles(client) == {"Test Book", "Zen", "Other"}
    assert _titles(client, shelf="books") == {"Test Book", "Other"}  # #8514 the lectures are spoken word, not Audible
    assert _titles(client, author="A. Writer") == set()
    assert _titles(client, shelf="spoken_word") == {"Mine", "Zen"}
    for route in ("authors", "series"):
        assert not {"A. Writer", "S"} & {x["name"] for x in client.get(f"/api/library/{route}").json()}


def test_a_shared_user_never_sees_or_opens_it(client, db_session, shelves):
    mine = db_session.query(Book.id).filter(Book.title == "Mine").scalar()
    assert client.get(f"/api/library/books/{mine}").status_code == 200
    db_session.query(User).first().is_admin = False
    db_session.commit()
    assert _titles(client, shelf="spoken_word") == {"Zen"}  # the lectures stay as visible as they were
    assert client.get(f"/api/library/books/{mine}").status_code == 404
    assert client.get(f"/api/library/books/{mine}/cover").status_code == 404
    assert client.get(f"/api/stream/{mine}/track/0").status_code == 404
    assert client.put(f"/api/progress/{mine}", json={"position_seconds": 5.0, "chapter_index": 0}).status_code == 404


@pytest.mark.parametrize("on_device", [True, False])
def test_a_shared_user_is_not_told_what_he_is_listening_to(client, db_session, shelves, monkeypatch, on_device):
    from audiplex.routers import playback
    mine = db_session.query(Book.id).filter(Book.title == "Mine").scalar()
    user = db_session.query(User).first()
    db_session.add(PlaybackPosition(book_id=mine, user_id=user.id, position_seconds=9.0))
    db_session.commit()
    state = {"playing": False, "book": {"id": mine, "title": "Mine", "chapter_index": 0}} if on_device else {}
    monkeypatch.setattr(playback, "_resolve_owner", lambda db: user)
    monkeypatch.setattr(playback.bus, "get_state", lambda *a: state)
    monkeypatch.setattr(playback.dj_paused_book, "pending", lambda s: {"book_id": mine, "title": "Mine", "line": "Mine"})

    def told():
        calls = [client.get("/api/playback/book-position"), client.get("/api/playback/state"),
                 client.get("/api/playback/dj-paused-book"), client.post("/api/playback/pause-book")]
        return ["Mine" in r.text for r in calls]

    assert told() == [True, on_device, True, on_device]
    user.is_admin = False
    db_session.commit()
    assert told() == [False] * 4
    user.username = "dj-agent"  # his own DJ still knows
    db_session.commit()
    assert told() == [True, on_device, True, on_device]


def test_a_missing_drive_is_a_retry_not_a_lost_file(monkeypatch):
    from audiplex.routers import streaming
    monkeypatch.setattr(streaming, "get_settings", lambda: type("S", (), {"library_roots": []}))
    monkeypatch.setattr("audiplex.utils.streaming.os.path.exists", lambda p: False)
    assert streaming._missing_file_error(str(Path(__file__).resolve())).status_code == 503
    monkeypatch.undo()
    assert streaming._missing_file_error(str(Path(__file__).resolve().parent / "gone.mp3")).status_code == 404


# ---- the runner and the DJ's lookup -----------------------------------------


def test_the_run_stops_when_he_is_here_and_carries_on_later(tmp_path, drive, monkeypatch, capsys):
    from audiplex.database import Base, get_engine
    db = tmp_path / "copy.db"
    Base.metadata.create_all(get_engine(f"sqlite:///{db.as_posix()}"))
    listing = tmp_path / "list.json"
    listing.write_text(json.dumps({"root": str(drive), "books": [
        _entry(), _entry(key="Loose.mp3", title="Loose", files=[["Loose.mp3", 30.0]])]}), encoding="utf-8")
    monkeypatch.setattr(runner, "DATA", tmp_path / "state")
    args = ["--list", str(listing), "--db", str(db), "--covers", str(tmp_path / "c"), "--pace", "0"]
    monkeypatch.setattr(runner, "owner_present", lambda: "typing")
    assert runner.main(args) == 3
    monkeypatch.setattr(runner, "owner_present", lambda: "")
    assert runner.main([*args, "--limit", "1", "--backup"]) == 0
    assert len(list(tmp_path.glob("copy.db.bak-spoken-*"))) == 1
    assert runner.main(args) == 0
    assert "'unchanged': 1, 'added': 1" in capsys.readouterr().out


def test_play_by_name_prefers_his_audible_book(monkeypatch):
    from audiplex_mcp import server as mcp_server
    library = [{"id": 1, "title": "Dune"}, {"id": 2, "title": "The Art of War Games"},
               {"id": 3, "title": "World War Z: The Complete Edition"}, {"id": 1984, "title": "Inferno"}]
    spoken = [{"id": 9, "title": "Dune"}, {"id": 10, "title": "The Art of War"}, {"id": 11, "title": "Ubik"},
              {"id": 12, "title": "World War Z"}, {"id": 13, "title": "1984"}, {"id": 14, "title": "2312"}]

    async def fake_get(path):
        return spoken if path.endswith("shelf=spoken_word") else library

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    pick = lambda name: asyncio.run(mcp_server._match_book(name))  # noqa: E731
    assert pick("dune")["id"] == 1
    assert pick("world war z")["id"] == 3  # a subtitle doesn't make his copy a worse match
    assert pick("the art of war")["id"] == 10  # an exact title beats a partial one
    assert pick("war games")["id"] == 2
    assert pick("ubik")["id"] == 11 and pick("11")["id"] == 11 and pick("2")["id"] == 2
    assert pick("2312")["id"] == 14  # a number is a title first
    assert "#13: 1984" in pick("1984") and "#1984: Inferno" in pick("1984")  # both fit: ask
    assert pick("#1984")["id"] == 1984
    assert pick("nothing") == "No book matches 'nothing'."


@pytest.mark.parametrize("spoken, ready", [([1, 2, 3], False), ([2], True), (None, False)])
def test_the_live_run_waits_for_a_server_that_knows_the_shelf(monkeypatch, spoken, ready, capsys):
    """An old server ignores the filter and answers with everything; a dead one can't answer at all."""
    import io

    class Opener:
        def open(self, request, timeout):
            if spoken is None:
                raise OSError("refused")
            body = {"token": "t"} if request.full_url.endswith("/auth/local") else [
                {"id": i} for i in (spoken if "shelf=" in request.full_url else [1, 2, 3])]
            return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(runner.urllib.request, "build_opener", lambda *a: Opener())
    assert (runner.server_unready() == "") is ready
    if not ready:
        monkeypatch.setattr(runner.Path, "exists", lambda self: True)
        assert runner.main([]) == 2 and "nothing imported" in capsys.readouterr().out
