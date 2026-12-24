"""#990: where a DJ line may sit without covering anyone singing (dj_vocal_window).

Radio Free Luna's two modules are stubbed; one test runs the real ones when that checkout is there.
"""

import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import audiplex_paths  # noqa: E402
from audiplex import dj_vocal_window as vw  # noqa: E402

STORE = '''
import re
def norm_artist(a): return re.sub(r"[^a-z0-9]", "", (a or "").lower())
def song_key(a, t): return norm_artist(a) + "|" + norm_artist(re.sub(r"[(\\[].*?[)\\]]", "", t or ""))
'''
TALK = '''
import re
def parse_lrc(text):
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"\\[(\\d+):([\\d.]+)\\](.*)", line)
        if m: out.append((int(m[1]) * 60 + float(m[2]), m[3].strip()))
    return sorted(out)
def check_timing(stamps, lyric_dur, track_dur):
    if sum(bool(t) for _, t in stamps) < 4: return "too_few_lines"
    if stamps[-1][0] > track_dur - 1: return "stamps_past_end"
    return None
'''


def lrc(times, blank=None, end="la la"):
    rows = [f"[{int(t // 60):02d}:{t % 60:05.2f}] {end if t == times[-1] else 'la la'}" for t in times]
    if blank is not None:
        rows.append(f"[{int(blank // 60):02d}:{blank % 60:05.2f}]")
    return "\n".join(rows)


class World:
    def __init__(self, tmp):
        self.lib, self.notes, self.src = tmp / "lib.db", tmp / "notes.db", tmp / "sources.db"
        self.dev = tmp / "dev"
        for parts, body in ((("notes", "store.py"), STORE), (("mixdown", "talk_windows.py"), TALK)):
            path = self.dev / "radio_free_luna" / "src" / parts[0] / parts[1]
            path.parent.mkdir(parents=True)
            path.write_text(body, encoding="utf-8")
        self.run(self.lib, "CREATE TABLE tracks (id INTEGER PRIMARY KEY, title, artist_id, album_id,"
                           " duration_seconds, end_trim_seconds)")
        self.run(self.lib, "CREATE TABLE artists (id INTEGER PRIMARY KEY, name)")
        self.run(self.lib, "CREATE TABLE albums (id INTEGER PRIMARY KEY, title)")
        self.run(self.lib, "CREATE TABLE track_audio_profile (track_id INTEGER PRIMARY KEY, intro_quiet_s, outro_fade_s)")
        self.run(self.notes, "CREATE TABLE lyrics (song_key PRIMARY KEY, status, synced, duration, instrumental, lrclib_id, plain)")
        self.run(self.src, "CREATE TABLE recordings (lrclib_id INTEGER PRIMARY KEY, artist, title, album, duration)")

    @staticmethod
    def run(path, sql, args=()):
        db = sqlite3.connect(path)
        db.execute(sql, args)
        db.commit()
        db.close()

    def add(self, tid=1, title=None, artist="Band", album="Album", length=200.0, trim=None,
            times=(20, 60, 64, 68, 150), blank=None, status="ok", synced=True, instrumental=0, rec_len=None,
            rec_title=None, rec_artist=None, rec_album="Album", quiet=(30.0, 30.0), lyrics=True, source=True,
            end="la la", plain=None):
        title = title or f"Song {tid}"
        self.run(self.lib, "INSERT INTO tracks VALUES (?,?,?,?,?,?)", (tid, title, tid, tid, length, trim))
        self.run(self.lib, "INSERT INTO artists VALUES (?,?)", (tid, artist))
        self.run(self.lib, "INSERT INTO albums VALUES (?,?)", (tid, album))
        if quiet:
            self.run(self.lib, "INSERT INTO track_audio_profile VALUES (?,?,?)", (tid, *quiet))
        key = f"{artist.lower()}|" + "".join(c for c in title.split("(")[0].lower() if c.isalnum())
        if lyrics:  # lyrics.duration is always OUR length, as in the real store
            self.run(self.notes, "INSERT INTO lyrics VALUES (?,?,?,?,?,?,?)",
                     (key, status, lrc(times, blank, end) if synced else None, length, instrumental, 900 + tid, plain))
        if source:
            self.run(self.src, "INSERT INTO recordings VALUES (?,?,?,?,?)",
                     (900 + tid, rec_artist or artist, rec_title or title, rec_album, rec_len or length))


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World(tmp_path)
    for name, value in (("AUDIPLEX_DB_PATH", world.lib), ("RFL_DJ_NOTES_DB", world.notes),
                        ("AUDIPLEX_LYRIC_SOURCES", world.src), ("AUDIPLEX_DEV_ROOT", world.dev)):
        monkeypatch.setenv(name, str(value))
    vw._modules.clear()
    yield world
    vw._modules.clear()


def test_trusted_timing_gives_both_sides(w):
    w.add(1)  # gaps 40, 4, 4, 82: median 22, so the last line is held 33 s
    w.add(2, times=(20, 24, 28, 32, 150))  # gaps 4, 4, 4, 118: median 4, the 6 s floor
    assert vw.window(1, 2) == {"tail_s": 17.0, "head_s": 19.0, "room_s": 36.0, "tail_why": "timed_lyrics",
                               "head_why": "timed_lyrics", "public": False, "tail_free_s": 17.0, "head_free_s": 19.0}
    got = vw.window(2, 1)
    assert (got["tail_s"], got["tail_free_s"]) == (20.0, 44.0)  # a placed line can't start before the hand-off


def test_an_intro_can_be_clear_for_a_live_line(w):
    """A line spoken "now" needs 33 s after the seam: the cap for a placed line must not decide that."""
    w.add(1, times=(20, 24, 28, 32, 150))
    w.add(2, times=(60, 64, 68, 72, 150))
    got = vw.window(1, 2)
    assert (got["head_s"], got["head_free_s"]) == (30.0, 59.0)
    assert vw.live_line_clear(got, 0.0) and vw.live_line_clear(got, -20.0) and not vw.live_line_clear(got, -30.0)
    assert vw.live_line_clear(got, 25.0)


def test_a_closing_blank_stamp_counts_only_when_it_is_later(w):
    w.add(1, times=(20, 24, 28, 32, 180), blank=190)
    w.add(2, times=(20, 24, 28, 32, 180), blank=182)
    assert vw.window(1, None)["tail_s"] == 10.0
    assert vw.window(2, None)["tail_s"] == 14.0


@pytest.mark.parametrize("kw,why", [
    (dict(lyrics=False), "no_lyrics"),
    (dict(status="nomatch"), "no_lyrics"),
    (dict(synced=False), "no_timed_lyrics"),
    (dict(source=False), "recording_unknown"),
    (dict(rec_len=203.0), "other_length"),  # lyrics.duration still equals the track: it proves nothing
    (dict(rec_artist="Tribute Act"), "other_artist"),
    (dict(title="Song (Live)", rec_title="Song"), "other_take"),
    (dict(title="Song - Acoustic Version", rec_title="Song"), "other_take"),
    (dict(rec_title="Song (Club Remix)"), "other_take"),
    (dict(rec_album="Live at Leeds"), "other_take"),
    (dict(times=(20, 60, 64)), "timing_too_few_lines"),
    (dict(times=(20, 60, 64, 68, 199.5)), "timing_stamps_past_end"),
])
def test_every_doubt_is_no_room_with_a_reason(w, kw, why):
    w.add(1, **kw)
    got = vw.window(1, 1)
    assert (got["tail_s"], got["head_s"]) == (0.0, 0.0)
    assert got["tail_why"] == got["head_why"] == why


@pytest.mark.parametrize("title", ["Live and Let Die", "Cover Me", "Mix Tape", "Alive (Remastered 2009)"])
def test_names_that_only_look_like_another_take_are_kept(w, title):
    assert not vw.other_take(title, "Deliver Us")


@pytest.mark.parametrize("gone,why", [("lib", "library_unreadable"), ("notes", "lyrics_unreadable"),
                                      ("src", "lyrics_unreadable")])
def test_a_missing_database_is_no_room_and_is_not_created(w, gone, why):
    w.add(1)
    path = getattr(w, gone)
    path.unlink()
    got = vw.window(1, 1)
    assert got["room_s"] == 0.0 and got["tail_why"].startswith(why)
    assert not path.exists()


def test_a_locked_database_is_no_room_and_never_a_wait(w):
    w.add(1)
    holder = sqlite3.connect(w.notes, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        t = time.monotonic()
        got = vw.window(1, 1)
        assert time.monotonic() - t < 1.5
    finally:
        holder.close()
    assert got["room_s"] == 0.0 and got["tail_why"].startswith("lyrics_unreadable")


def test_no_timing_check_is_no_room(w):
    w.add(1)
    (w.dev / "radio_free_luna" / "src" / "mixdown" / "talk_windows.py").unlink()
    assert vw.window(1, 1)["tail_why"].startswith("timing_check_unavailable")


def test_an_instrumental_mark_is_no_proof(w):  # LRCLIB has it on sung songs too
    w.add(1, status="instrumental", synced=False, instrumental=1)
    w.add(2, instrumental=1)
    for track in (1, 2):
        got = vw.window(track, track)
        assert (got["room_s"], got["tail_why"], got["head_why"]) == (0.0, "instrumental_unproven", "instrumental_unproven")


@pytest.mark.parametrize("end", ["(Repeat to fade)", "CHORUS", "la la (3x)", "(x4)", "[Etc. to fade]", "(Chorus three times)"])
@pytest.mark.parametrize("blank", [None, 160])
def test_a_repeat_note_at_the_end_is_no_tail_but_keeps_the_start(w, end, blank):
    w.add(1, times=(20, 24, 28, 32, 150), end=end, blank=blank)
    got = vw.window(1, 1)
    assert (got["tail_s"], got["tail_why"], got["head_s"]) == (0.0, "repeats_to_the_end", 19.0)


def test_a_lyric_that_stops_long_before_the_end_is_no_tail_but_keeps_the_start(w):
    """A cut-short lyric looks just like a long instrumental ending (The Lady of Shalott: 694 s, last stamp 414 s)."""
    early = (20, 24, 28, 32, 130)
    w.add(1, times=early)                    # 70 s of nothing: maybe the words are just missing
    w.add(2, times=early, blank=135)         # a closing blank 65 s before the end proves no more
    w.add(3, times=early, blank=145)         # ... one 55 s before the end is believed
    w.add(4, times=(20, 24, 28, 32, 140))    # 60 s exactly is still allowed
    w.add(5, times=early, trim=170.0)        # the stream stops 40 s after the last stamp
    for track in (1, 2):
        got = vw.window(track, track)
        assert (got["tail_s"], got["tail_why"], got["head_s"]) == (0.0, "lyrics_stop_early", 19.0)
        assert vw.window(track, None, public=True)["tail_why"] == "lyrics_stop_early"
    for track in (3, 4, 5):
        got = vw.window(track, None)
        assert (got["tail_s"], got["tail_why"]) == (20.0, "timed_lyrics")


@pytest.mark.parametrize("plain,why", [
    ("one\nla la\nand four more lines\nnobody timed", "words_after_the_timing"),
    ("one\nLa, la!\n\n", "timed_lyrics"), ("one\nla la la la\n(\u266a)", "timed_lyrics"),
    ("", "timed_lyrics"), (None, "timed_lyrics")])
def test_plain_words_after_the_last_timed_line_are_no_tail(w, plain, why):
    """Track 18164: timing ends 45 s before the song does, and the plain text has four more lines."""
    w.add(1, times=(20, 24, 28, 32, 150), plain=plain)
    got = vw.window(1, 1)
    assert (got["tail_why"], got["tail_s"], got["head_s"]) == (why, 0.0 if why.startswith("words") else 20.0, 19.0)


@pytest.mark.parametrize("tag,why", [("[offset:500]", "timing_offset"), ("[Offset: -250 ]", "timing_offset"),
                                     ("[offset:+1.5]", "timing_offset"), ("[offset:0]", "timed_lyrics"),
                                     ("[offset:+0]", "timed_lyrics")])
def test_a_lyric_with_an_offset_is_not_used(w, tag, why):
    w.add(1)
    w.run(w.notes, "UPDATE lyrics SET synced = ? || char(10) || synced", (tag,))
    got = vw.window(1, 1)
    assert got["tail_why"] == got["head_why"] == why
    assert (got["room_s"] == 0.0) is (why == "timing_offset")


@pytest.mark.parametrize("rec_len", [198.5, 201.5])
def test_what_is_left_of_a_length_difference_comes_off_both_sides(w, rec_len):
    w.add(1, times=(20, 24, 28, 32, 180), rec_len=rec_len)
    got = vw.window(1, 1)
    assert (got["tail_s"], got["head_s"]) == (12.5, 17.5)


try:
    RFL = Path(audiplex_paths.dev("radio_free_luna"))
except audiplex_paths.LocalPathsError:
    RFL = Path("no-checkout-configured")


@pytest.mark.skipif(not (RFL / "src/mixdown/talk_windows.py").is_file(), reason="no Radio Free Luna checkout")
def test_with_the_real_parser_and_timing_check(w):
    for part in ("notes/store.py", "mixdown/talk_windows.py"):
        (w.dev / "radio_free_luna" / "src" / part).write_bytes((RFL / "src" / part).read_bytes())
    vw._modules.clear()
    from audiplex.dj_vocal_window import _load
    key = _load("_dj_window_rfl_store", w.dev / "radio_free_luna/src/notes/store.py").song_key
    lines = ["[00:20.00] one", "[00:24.00][02:20.00] a line they come back to", "[00:28.00] three", "[00:32.00] four",
             "[00:36.00] five", "[00:40.00] six", "[02:00.00] seven"]
    for tid, length in ((1, 200.0), (2, 140.5)):
        w.add(tid, length=length, lyrics=False)
        w.run(w.notes, "INSERT INTO lyrics VALUES (?,?,?,?,?,?,?)",
              (key("Band", f"Song {tid}"), "ok", "\n".join(lines), length, 0, 900 + tid, None))
    got = vw.window(1, 1)
    assert got["tail_why"] == "timed_lyrics" and got["head_s"] == 19.0
    assert 0 < got["tail_free_s"] <= 54.0 and got["tail_s"] == 20.0  # the last line is the 2:20 repeat, not 2:00
    assert vw.window(2, 2)["tail_why"].startswith("timing_")  # that repeat runs into the end


def test_a_trimmed_song_ends_at_the_trim(w):
    w.add(1, trim=170.0, times=(20, 24, 28, 32, 150))
    w.add(2, trim=100.0, times=(20, 24, 28, 32, 150))
    assert vw.window(1, None)["tail_s"] == 14.0
    assert vw.window(2, None)["tail_s"] == 0.0  # cut while still singing


def test_public_also_needs_quiet(w):
    w.add(1, times=(20, 24, 28, 32, 150), quiet=(3.0, 12.0))
    w.add(2, times=(20, 24, 28, 32, 150), quiet=(3.0, 12.0), trim=195.0)
    w.add(3, quiet=None)
    got = vw.window(1, 1, public=True)
    assert (got["tail_s"], got["head_s"], got["tail_why"]) == (12.0, 3.0, "timed_lyrics+quiet")
    assert vw.window(2, None, public=True)["tail_s"] == 7.0  # the fade was measured on the full file
    assert vw.window(3, 3, public=True)["tail_why"] == "quiet_not_measured"
    assert vw.window(3, 3)["room_s"] > 0


def test_a_player_reporting_another_length_is_not_our_file(w):
    w.add(1)
    got = vw.window(1, 1, out_len_s=205.0)
    assert (got["tail_s"], got["tail_why"], got["head_s"]) == (0.0, "playing_length_differs", 19.0)
    assert vw.window(1, 1, out_len_s=0.0)["tail_why"] == "playing_length_differs"  # it reports no length at all


def test_no_song_is_no_room(w):
    got = vw.window(None, -5)
    assert (got["room_s"], got["tail_why"], got["head_why"]) == (0.0, "no_song", "no_song")


@pytest.mark.parametrize("tail,head,to_end,clear", [
    (20, 40, 15, True), (20, 40, 25, False), (20, 10, 15, False), (0, 40, -5, True), (0, 37, -5, False)])
def test_live_line_clear(tail, head, to_end, clear):
    assert vw.live_line_clear({"tail_free_s": tail, "head_free_s": head}, to_end) is clear


def test_nothing_is_written(w):
    w.add(1)
    before = [p.read_bytes() for p in (w.lib, w.notes, w.src)]
    vw.window(1, 1)
    assert [p.read_bytes() for p in (w.lib, w.notes, w.src)] == before


def test_the_source_builder_copies_only_what_is_timed(w, tmp_path):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "build_lyric_sources", Path(__file__).resolve().parents[1] / "scripts" / "build_lyric_sources.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    w.add(1)
    w.add(2, synced=False)
    w.add(3)
    dump, out = tmp_path / "dump.db", tmp_path / "new" / "out.db"
    w.run(dump, "CREATE TABLE tracks (id INTEGER PRIMARY KEY, name, artist_name, album_name, duration)")
    w.run(dump, "INSERT INTO tracks VALUES (901, 'Song 1', 'Band', 'Album', 199.0)")
    w.run(dump, "INSERT INTO tracks VALUES (902, 'Song 2', 'Band', 'Album', 199.0)")
    assert b.build(dump, w.notes, out) == (1, 1)  # 902 has no timing, 903 is not in the dump
    db = sqlite3.connect(out)
    assert db.execute("SELECT * FROM recordings").fetchall() == [(901, "Band", "Song 1", "Album", 199.0)]
    db.close()
    assert b.build(dump, w.notes, out) == (0, 1)  # a second run copies nothing twice
