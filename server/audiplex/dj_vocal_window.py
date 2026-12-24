"""#990: where a DJ line may sit between two songs without covering anyone singing.

window(out_id, in_id) answers in seconds: how much of the outgoing song's END and of the
incoming song's START is free of singing, and why (the source, or the reason it is 0).
It is the ONE placement rule: dj_overlay uses it in the server, and Pantheon's
dj_callout_overlay loads this same file by path, so the two can't disagree.

A song counts only when its timed lyrics can be tied to this very recording:
  1. Radio Free Luna's dj_notes.db has a row for the same normalised artist + title;
  2. the lyric's OWN recording (lyric_sources.db, copied from the LRCLIB dump by
     scripts/build_lyric_sources.py) has the same artist and is within LENGTH_SLACK_S of
     the track. dj_notes' `duration` column is NOT that length: it is our own library's;
  3. neither side is marked as another take (live, remix, demo, cover...);
  4. RFL's talk_windows.check_timing accepts the stamps.
What is left of a length difference is taken off both sides: the extra may be before the first
line. An "instrumental" mark is no proof (LRCLIB has it on sung songs), a lyric that ends in a
repeat note doesn't say when the singing stops, and one whose last stamp is over MAX_SILENT_END_S
before the end may just be cut short: nothing in it tells a long instrumental ending from missing words.
The same goes for one whose plain text has words after the last timed line.
Anything else, including a missing or locked database, is 0 s for that song: no line on it.
A voice over a vocal is the failure; a missed break is not.

public=True (the DJ in a room, msg 57242) also needs the music itself to be quiet there,
because it is not dipped. Every database is opened read-only. Stdlib only, apart from what
RFL's own module imports; no audiplex import, so Pantheon can load it.
"""

from __future__ import annotations

import importlib.util
import math
import os
import re
import sqlite3
import statistics
import sys
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
LENGTH_SLACK_S = 2.0   # the lyric's recording against the track that plays
HEAD_MARGIN_S = 1.0    # quiet kept before the first sung line
LINE_HOLD_S = 6.0      # a stamp marks where a line STARTS: the last one is still sung this long
MAX_SILENT_END_S = 60.0  # the lyric's last stamp may be this far before the stream stops, no further
MAX_HEAD_S = 30.0      # more room than any break needs
MAX_TAIL_S = 20.0      # a line is handed over 25-30 s before the end: one that starts earlier would start late
DB_TIMEOUT_S = 0.2     # a locked database is "no line", never a wait
WORDS_PER_S = 2.4      # what the writer is told; a clip is still measured before it airs
MIN_LINE_S = 4.0       # less room than this is not worth a line
_TAKE = (r"live|unplugged|acoustic|demo|remix|re-?mix(?:ed)?|mix|karaoke|cover|tribute|rehearsal|sessions?"
         r"|alternate|alt\.? take|outtake|re-?recorded|instrumental|a ?cappella|extended")
_TITLE_TAKE = re.compile(rf"(?:[\(\[][^\)\]]*|\s-\s.*)\b(?:{_TAKE})\b", re.I)
# "(Repeat to fade)", "(Chorus)", "(x3)": the singing goes on after this stamp, nobody knows how long
_SUNG_ON = re.compile(r"\b(?:repeats?|repeated|rpt|chorus|refrain|fades?|ad[- ]?lib|etc|twice|(?:two|three|four|\d+|more) times)\b"
                      r"|\bx ?\d+\b|\b\d+ ?x\b", re.I)
# Players disagree on which way an [offset:] shifts the words, so a lyric that has one is not used.
_OFFSET = re.compile(r"\[\s*offset\s*:\s*([^\]]*)\]", re.I)
_ALBUM_TAKE = re.compile(r"\blive (?:at|in|from|on)\b|[\(\[][^\)\]]*\blive\b|\bunplugged\b|\bkaraoke\b"
                         r"|\btribute\b|\bin concert\b|^\s*live\s*$", re.I)

_modules: dict[str, Any] = {}
_modules_lock = threading.Lock()


class _Refused(Exception):
    """This song gets no line; str() is the reason that is logged."""


def _load(name: str, path: Path):
    """A module from a file, once per process. Never writes bytecode into another repo."""
    key = str(path)
    with _modules_lock:
        if key in _modules:
            return _modules[key]
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(key)
        module = importlib.util.module_from_spec(spec)
        previous, old = sys.modules.get(name), sys.dont_write_bytecode
        sys.modules[name] = module
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
            raise
        finally:
            sys.dont_write_bytecode = old
        _modules[key] = module
        return module


def _rfl(*parts: str) -> Path:
    paths = _load("_dj_window_audiplex_paths", REPO_ROOT / "audiplex_paths.py")
    return Path(paths.dev("radio_free_luna", *parts))


def _notes_db() -> Path:
    return Path(os.environ.get("RFL_DJ_NOTES_DB") or _rfl("data", "dj_notes.db"))


def sources_db() -> Path:
    return Path(os.environ.get("AUDIPLEX_LYRIC_SOURCES") or REPO_ROOT / "server" / "data" / "lyric_sources.db")


def _library_db() -> Path:
    return Path(os.environ.get("AUDIPLEX_DB_PATH") or REPO_ROOT / "server" / "audiplex.db")


def _one(path: Path, sql: str, args: tuple) -> Optional[sqlite3.Row]:
    with closing(sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=DB_TIMEOUT_S)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(sql, args).fetchone()


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def other_take(title: Optional[str], album: Optional[str]) -> bool:
    """True when the names say this is a live take, remix, demo, cover..."""
    return bool(_TITLE_TAKE.search(title or "") or _ALBUM_TAKE.search(album or ""))


def _track(track_id: int, db_path: Optional[Path]) -> sqlite3.Row:
    try:
        row = _one(db_path or _library_db(), """
            SELECT t.title, t.duration_seconds, t.end_trim_seconds, ar.name AS artist, al.title AS album,
                   p.intro_quiet_s, p.outro_fade_s
              FROM tracks t
              LEFT JOIN artists ar ON ar.id = t.artist_id
              LEFT JOIN albums al ON al.id = t.album_id
              LEFT JOIN track_audio_profile p ON p.track_id = t.id
             WHERE t.id = ?""", (int(track_id),))
    except (sqlite3.Error, OSError) as exc:
        raise _Refused(f"library_unreadable ({type(exc).__name__})") from None
    if row is None:
        raise _Refused("unknown_track")
    return row


def _has_offset(synced: str) -> bool:
    """True for any [offset:] tag that isn't plainly zero."""
    return any(not re.fullmatch(r"[+-]?0+", value.strip()) for value in _OFFSET.findall(synced))


def _last_words(lines) -> str:
    """The last line that has letters or digits in it, reduced to those."""
    return next((bare for bare in (re.sub(r"[\W_]+", "", line.lower()) for line in reversed(lines)) if bare), "")


def _sung_span(track: sqlite3.Row) -> tuple[float, float, float, str]:
    """(first sung second, last sung second, last stamp) in the FULL file, and why the last sung
    second can't be believed ("" = it can)."""
    length = _num(track["duration_seconds"])
    if not length:
        raise _Refused("no_length")
    if other_take(track["title"], track["album"]):
        raise _Refused("other_take")
    try:
        store = _load("_dj_window_rfl_store", _rfl("src", "notes", "store.py"))
        talk = _load("_dj_window_rfl_talk", _rfl("src", "mixdown", "talk_windows.py"))
    except Exception as exc:
        raise _Refused(f"timing_check_unavailable ({type(exc).__name__})") from None
    try:
        lyric = _one(_notes_db(), "SELECT status, synced, plain, instrumental, lrclib_id FROM lyrics WHERE song_key = ?",
                     (store.song_key(track["artist"], track["title"]),))
        if lyric is None or lyric["status"] not in ("ok", "instrumental"):
            raise _Refused("no_lyrics")
        if lyric["status"] == "ok" and not lyric["synced"]:
            raise _Refused("no_timed_lyrics")
        source = _one(sources_db(), "SELECT artist, title, album, duration FROM recordings WHERE lrclib_id = ?",
                      (lyric["lrclib_id"],))
    except (sqlite3.Error, OSError) as exc:
        raise _Refused(f"lyrics_unreadable ({type(exc).__name__})") from None
    if source is None or not _num(source["duration"]):
        raise _Refused("recording_unknown")
    if store.norm_artist(source["artist"]) != store.norm_artist(track["artist"]):
        raise _Refused("other_artist")
    if other_take(source["title"], source["album"]):
        raise _Refused("other_take")
    off = abs(source["duration"] - length)
    if off > LENGTH_SLACK_S:
        raise _Refused("other_length")
    if lyric["status"] == "instrumental" or lyric["instrumental"]:
        raise _Refused("instrumental_unproven")
    if _has_offset(lyric["synced"]):
        raise _Refused("timing_offset")
    stamps = talk.parse_lrc(lyric["synced"])
    bad = talk.check_timing(stamps, source["duration"], length)
    if bad:
        raise _Refused(f"timing_{bad}")
    lines = [(t, line) for t, line in stamps if line.strip()]
    first, final = lines[0][0], lines[-1][0]
    timed, plain = _last_words([line for _, line in lines]), _last_words((lyric["plain"] or "").splitlines())
    doubt = ""
    if any(_SUNG_ON.search(line) for _, line in lines[-2:]):
        doubt = "repeats_to_the_end"
    elif plain and plain not in timed and timed not in plain:
        doubt = "words_after_the_timing"
    gaps = [b - a for (a, _), (b, _) in zip(lines, lines[1:]) if b > a]
    hold = max(LINE_HOLD_S, 1.5 * statistics.median(gaps)) if gaps else LINE_HOLD_S
    # A closing blank stamp says where the singing stops; believe it only when it is later.
    return first - off, max(final + hold, stamps[-1][0]) + off, stamps[-1][0], doubt


def _side(track_id: Optional[int], end: bool, public: bool, playing_len_s: Optional[float],
          db_path: Optional[Path]) -> tuple[float, str]:
    """(free seconds, source or reason) for one song: its end, or its start. Not capped."""
    if not track_id or int(track_id) <= 0:
        return 0.0, "no_song"
    try:
        track = _track(track_id, db_path)
        span = _sung_span(track)
        length = float(track["duration_seconds"])
        stop = min(length, _num(track["end_trim_seconds"]) or length)  # the stream is cut here
        if playing_len_s is not None and abs(playing_len_s - stop) > LENGTH_SLACK_S:
            raise _Refused("playing_length_differs")  # the phone is not playing the file we know
        source = "timed_lyrics"
        if end:
            if span[3]:
                raise _Refused(span[3])
            if stop - span[2] > MAX_SILENT_END_S:
                raise _Refused("lyrics_stop_early")
            free = stop - span[1]
        else:
            free = span[0] - HEAD_MARGIN_S
        if public:  # not dipped, so the music has to be quiet there too
            quiet = _num(track["outro_fade_s"] if end else track["intro_quiet_s"])
            if quiet is None:
                raise _Refused("quiet_not_measured")
            if end:
                quiet -= length - stop  # measured on the full file, before the trim
            free, source = min(free, quiet), source + "+quiet"
        return round(max(0.0, free), 2), source
    except _Refused as exc:
        return 0.0, str(exc)
    except Exception as exc:  # any doubt = no line on this song
        return 0.0, f"error ({type(exc).__name__})"


def window(out_id: Optional[int], in_id: Optional[int], *, public: bool = False,
           out_len_s: Optional[float] = None, db_path: Optional[Path] = None) -> dict:
    """{tail_s, head_s, room_s, tail_why, head_why, public, tail_free_s, head_free_s}. tail_s and head_s
    are the room a placed line may use; the _free_ pair is all there is, for live_line_clear.
    out_len_s = the length the player reports for the outgoing song (0 = it reports none, so no
    tail). Never raises."""
    tail_free, tail_why = _side(out_id, True, public, out_len_s, db_path)
    head_free, head_why = _side(in_id, False, public, None, db_path)
    tail, head = min(tail_free, MAX_TAIL_S), min(head_free, MAX_HEAD_S)
    return {"tail_s": tail, "head_s": head, "room_s": round(tail + head, 2),
            "tail_why": tail_why, "head_why": head_why, "public": public,
            "tail_free_s": tail_free, "head_free_s": head_free}


def word_limit(room_s: float) -> int:
    return int(room_s * WORDS_PER_S)


def live_line_clear(win: dict, to_end_s: float, latest_start_s: float = 25.0, speech_s: float = 8.0) -> bool:
    """A line a persona speaks "now" starts at some unknown moment up to latest_start_s from
    now. True only when the whole stretch it could cover is free. to_end_s is the time until
    the seam; negative = that far into the incoming song."""
    if to_end_s > win["tail_free_s"]:
        return False  # someone may still be singing right now
    return latest_start_s + speech_s - to_end_s <= win["head_free_s"]
