"""Audiplex DJ — dedicated MCP server.

Exposes the Audiplex playback command bus as agent ("DJ") tools. Kept as a
standalone package (NOT folded into pantheon_mcp_server) so other Pantheon
adopters can run it independently against their own Audiplex instance.

Config via environment:
  AUDIPLEX_URL    base URL of the Audiplex server (default http://localhost:8100, the production port)
  AUDIPLEX_TOKEN  service-account JWT — mint via:
                    cd server && python -m audiplex.create_service_token
                  When unset/empty, falls back to reading a `.dj_token` file
                  at the repo root (single source: rotation = re-mint +
                  overwrite that one file instead of editing every agent's
                  MCP config).

  DJ_TTS_URL      OpenAI-compatible speech endpoint for voice breaks — see
                  tts_backend.py for the full TTS config surface. Only
                  dj_announce needs it; the other tools work without it.

Tools: the full catalog, one line each and grouped, is audiplex_mcp/TOOLS.md
(#ride0928). server/tests/test_ride0928_tools_catalog.py fails if a registered
tool is missing from it, so add the line when you add a tool.

dj_bed_play/dj_bed_stop/dj_bed_volume/dj_sleep_timer/dj_cancel_sleep_timer/
dj_sleep_start are the sleep-engine lane (item #1728): a continuously-looping
ambient "bed" layer that runs on a second, independent device player
alongside whatever dj_play_now/dj_play_stream is doing on the main one, plus
a sleep-timer fade-out for the main layer. Two fixed layers (bed + main), not
a general mixer — see the section comment above dj_bed_play.

dj_recommend/dj_rate/dj_taste are the discovery + taste lane (item #2945): the
DJ proposes music the library DOESN'T have, Todd's spoken reaction is relayed
back through dj_rate, and dj_taste feeds the accumulated signal into later
picks. State lives in a local SQLite file (DJ_TASTE_DB, default
data/dj/taste.db) rather than audiplex.db — see the section comment above
dj_recommend for why the existing tables can't carry it.

dj_library/dj_tracks/dj_search are the catalog-browse lane (item #2943): they
let the agent survey the library and pick tracks UNPROMPTED instead of only
taking requests. They matter more than they look, because the live library is
a flat yt-dlp dump with no embedded tags — every track scanned into one album
under a nameless artist with no genres — so the artist/album/genre axes are
degenerate and only the track TITLES carry real information. dj_library says
so explicitly rather than letting an agent conclude the library is empty.
Browse is resolved MCP-side over the existing library-global catalog REST
(/api/music/folders, /folders/tracks, /artists, /albums, /genres, /roots);
there is still no server-side /search endpoint and none was added.

dj_break_brief and dj_announce are the DJ-persona lane (item #431):
dj_break_brief hands the agent a dayparted brief, the agent writes the copy,
dj_announce synthesizes and queues it as a voice break. The agent can pass
explicit track IDs or let dj_queue_by resolve an artist/album/genre/folder/
playlist/favorites NAME to tracks MCP-side. Playlist and favorites resolution go through /api/playback/
(owner-resolved reads), NOT /api/music/ — the latter is scoped to the
caller and dj-agent has none. dj_play_stream routes an external HTTP audio
stream (e.g. Radio Free Luna's /stream.mp3) to the device — see the
token-leak guard in the Android AuthInterceptor before assuming this is
safe to extend to other stream-carrying commands.
"""

import asyncio
import contextvars  # #8430
import contextlib
import datetime
import functools  # #3924
import inspect  # #3924
import json
import os
import re
import shutil
import sqlite3
import sys
import time  # #2843
from pathlib import Path
from urllib.parse import quote, urlencode  # #8026

import httpx
from mcp.server.fastmcp import FastMCP

from audiplex_mcp import dj_bridge_watcher, dj_clip_bank, dj_persona, tts_backend  # #2858 dj_patter, #3917 bank
import audiplex_paths  # #5457 machine-local roots (repo root is on sys.path for audiplex_mcp)
from audiplex_mcp import song_context  # #3984 song memory: sourced notes, plays-well-after, theme search
from audiplex_mcp.mix_balance import balance_order, describe_head  # #5463

AUDIPLEX_URL = os.environ.get("AUDIPLEX_URL", "http://localhost:8100").rstrip("/")  # #3886 prod port; :8000 was the dev default


def _load_token() -> str:
    """Env wins; otherwise fall back to the .dj_token file at the repo root."""
    token = os.environ.get("AUDIPLEX_TOKEN", "")
    if token:
        return token
    token_file = Path(__file__).resolve().parent.parent / ".dj_token"
    try:
        return token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


AUDIPLEX_TOKEN = _load_token()

mcp = FastMCP("audiplex-dj")

# #3924: on the 10/6 ride dj_pool_set and dj_search hung past Claude Code's 120 s
# background move and Todd rode in silence. Every tool now answers within its
# deadline, saying it timed out, so the persona can start music another way.
TOOL_DEADLINE_S = 45.0  # #3924
TOOL_DEADLINES = {  # #3924: tools that legitimately run longer; None = no deadline
    "dj_ingest": None,  # yt-dlp download, 180 s HTTP
    "dj_add_file": None,  # #7243: big copy + rescan + catalog poll
    "dj_announce": 110.0,  # 20 s speech gate + TTS render
    "dj_outro": 110.0,
    "dj_spec_note": 110.0,
}


def _with_deadline(fn):  # #3924
    limit = TOOL_DEADLINES.get(fn.__name__, TOOL_DEADLINE_S)
    if limit is None or not inspect.iscoroutinefunction(fn):
        return fn

    @functools.wraps(fn)
    async def guarded(*args, **kwargs):
        try:
            return await asyncio.wait_for(fn(*args, **kwargs), limit)
        except asyncio.TimeoutError:
            return (f"TIMED OUT after {limit:g}s in {fn.__name__} (#3924): Audiplex is slow or "
                    "stalled, and whatever this call was doing may be half done. To get music "
                    "going now, dj_play_now a bucket's track ids (dj_bucket_show) instead of retrying.")
    return guarded


_mcp_tool = mcp.tool  # #3924


def _tool_with_deadline(*args, **kwargs):  # #3924: every @mcp.tool() gets the deadline
    register = _mcp_tool(*args, **kwargs)
    return lambda fn: register(_with_deadline(fn))


mcp.tool = _tool_with_deadline  # #3924


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {AUDIPLEX_TOKEN}"}


@mcp.tool()
async def dj_play_now(track_ids: list[int], replace_reason: str = "") -> str:
    """Immediately play the given music tracks on the Audiplex device,
    replacing the current queue.

    track_ids are Audiplex music track IDs — resolve names/albums/artists to
    IDs first via the catalog REST API (GET /api/music/albums, /artists, etc.).
    Tracks play in the order given.

    First one there wins (#7408): if ANOTHER persona started music or a book in
    the last 60 s, this refuses and sends nothing. Leave it, or ask Todd. Only if
    Todd asked for the change, pass replace_reason quoting his words or citing his
    msg id ('Todd msg 72801: "play Knopfler instead"'); it is logged.
    """
    if not track_ids:
        return "No track_ids given; nothing to play."
    claim_id, refused = await _claim_start("music", f"{len(track_ids)} track(s)", replace_reason)  # #7408
    if refused:
        return refused

    # Stop any active pool (#5495, item 4) - via server HTTP DELETE
    pool_msg = ""
    try:
        pool_result = await _delete("/api/playback/pool")
        if pool_result.get("stopped"):
            pool_msg = " Stopped the rolling pool."
    except Exception:
        pass  # No pool running, or error communicating

    try:  # #7408 a start that sent nothing gives its claim back
        data = await _enqueue("play_now", {"track_ids": track_ids})  # #3249: gated
    except BaseException:
        await _release_start(claim_id)
        raise
    if not _was_sent(data):
        await _release_start(claim_id)  # #7408
    if isinstance(data, str):
        return _held_result(data)  # #ride0928
    result = await _result(data, len(track_ids))  # #ride0928
    try:
        device = await _get("/api/playback/device")  # #ride0928: one HTTP path (stubbable)
    except Exception:
        device = {}
    head = (_missing_note(data) + (  # #3249
        f" Queued play_now for {_sent_count(data, len(track_ids))} track(s) "
        f"(command #{data.get('id')}, {data.get('pending')} pending). "
        f"Confirm with dj_command_status({data.get('id')}) — it reports whether "
        f"the device acked, which is the difference between 'sent' and 'played'. "
    )).lstrip()  # #3249
    head = result + head  # #ride0928
    # Never claim "it's playing" — say whether anything is listening, so a dead
    # player reads as a failure instead of a success (#2961).
    note = await _repeat_note(track_ids) + await _song_context_note(data, track_ids)  # #3984
    if not _is_yes(result):  # #2843: no "should pick this up" over a NO/UNCONFIRMED
        return head + pool_msg + (" " + _describe_device(device) if device else "") + note
    if not device:
        return head + pool_msg + " The device plays when it next polls (immediately if awake)." + note
    if device.get("connected"):
        return (
            head
            + pool_msg
            + " A player is connected, so it should pick this up within seconds."
            + note
        )
    return (
        head
        + pool_msg
        + " " + _describe_device(device)
        + " It will play whenever a player next starts."
        + note
    )


@mcp.tool()
async def dj_command_status(command_id: int = 0, limit: int = 10) -> str:
    """Did the device actually take a DJ command, and what did it do with it?

    Pass a command_id for one command, or nothing for the recent few. This is
    the delivery receipt the 2026-08-14 test did not have: back then a command
    was destroyed by the poll that delivered it, so "queued" was the last thing
    anyone could say about it, and a command silently dropped by the app looked
    exactly like one still in flight.

    Statuses: queued (nobody has taken it), delivered (handed over, no answer
    yet — it is re-offered after 60s), acked (the device carried it out),
    failed (the device explicitly could not — see ack_detail).
    """
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/commands?limit={max(limit, 1)}",
            headers=_headers(),
        )
        if resp.status_code == 401:
            return "Auth failed (401). Check AUDIPLEX_TOKEN."
        resp.raise_for_status()
    rows = resp.json()
    if command_id:
        rows = [r for r in rows if r.get("id") == command_id]
        if not rows:
            return (
                f"No command #{command_id} on the server. Either it was never "
                f"queued, or it has aged out of the registry."
            )
    if not rows:
        return "No commands have been issued since the server started."

    lines = []
    for r in rows:
        line = f"#{r.get('id')} {r.get('type')}: {r.get('status')}"
        if r.get("delivery_count", 0) > 1:
            line += f" (delivered {r['delivery_count']}x)"
        if r.get("ack_status") and r.get("ack_status") != "ok":
            line += f" — device said '{r['ack_status']}'"
            if r.get("ack_detail"):
                line += f": {r['ack_detail']}"
        elif r.get("status") == "delivered":
            line += " — handed over, no ack yet"
        lines.append(line)
    lines += await _player_error_lines()  # #3249
    return "\n".join(lines)


PLAYER_ERROR_WINDOW_S = 900  # #3249


async def _player_error_lines(window_s: float = PLAYER_ERROR_WINDOW_S) -> list[str]:  # #3249
    """Recent phone player_error entries, loudly worded, newest last.

    An acked command only means the phone TOOK it. 2026-09-28 13:17 play_now
    acked, then the stream 404'd and nothing played; the DJ said "it accepted".
    """
    import time
    try:
        entries = await _get("/api/playback/client-log?limit=50")
    except Exception:
        return []
    cutoff = time.time() - window_s
    out = []
    for e in entries or []:
        when = e.get("received_at") or e.get("at") or 0  # server clock first
        if e.get("event") != "player_error" or when < cutoff:
            continue
        d = e.get("detail") or {}
        mins = max(0, int((time.time() - when) // 60))
        out.append(
            f"PHONE COULD NOT PLAY track {d.get('trackId', '?')} "
            f"({d.get('trackTitle', '?')}): {d.get('causeMessage') or e.get('message')} "
            f"[{mins} min ago]. An ack does not mean it played."
        )
    return out


async def _missing_on_phone(window_s: float = PLAYER_ERROR_WINDOW_S) -> str:  # #ride0928
    """'missing_on_phone: ...' from the newest recent player_error, else ''.

    A phone with the #ride0928 build skips past a file it can't play and says
    skipped=true; an older build just stops on it.
    """
    import time
    try:
        entries = await _get("/api/playback/client-log?limit=50")
    except Exception:
        return ""
    cutoff = time.time() - window_s
    errs = [e for e in entries or []
            if e.get("event") == "player_error" and (e.get("received_at") or e.get("at") or 0) >= cutoff]
    if not errs:
        return ""
    d = errs[-1].get("detail") or {}
    skipped = str(d.get("skipped")).lower() == "true"
    return (f"missing_on_phone: track {d.get('trackId', '?')} ({d.get('trackTitle', '?')}) "
            f"skipped={'yes' if skipped else 'no'}"
            + ("" if skipped else " - the player may be stuck on it; dj_skip moves on."))


@mcp.tool()
async def dj_link_history(limit: int = 25) -> str:
    """When the DJ link to the phone dropped, and when it came back.

    Durable across server restarts, unlike dj_device_status, which only ever
    knows about right now. This exists because on 2026-08-18 nobody could
    answer "did the link actually hold overnight?" — the only record was a
    single in-memory timestamp, so a continuous beat and a night full of gaps
    looked identical.

    A 'resumed (after server restart)' line means WE restarted; it is not a
    device fault and is deliberately not counted as a gap.
    """
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/link-history?limit={max(limit, 1)}",
            headers=_headers(),
        )
        if resp.status_code == 401:
            return "Auth failed (401). Check AUDIPLEX_TOKEN."
        resp.raise_for_status()
    rows = resp.json()
    if not rows:
        return (
            "No link history recorded yet. Expect the first entry as soon as a "
            "player polls; gaps are only written when one actually happens."
        )
    lines = []
    for r in rows:
        if r.get("event") == "resumed":
            when = _fmt_time(r.get("at"))
            suffix = " (after server restart)" if r.get("after_restart") else ""
            lines.append(f"{when}: link resumed{suffix}")
        else:
            lines.append(
                f"{_fmt_time(r.get('from'))} → {_fmt_time(r.get('to'))}: "
                f"GAP of {_fmt_duration(r.get('seconds', 0))}"
            )
    return "\n".join(lines)


@mcp.tool()
async def dj_skip(todd_asked: bool = False) -> str:
    """Skip to the next track in the Audiplex device's current queue.

    todd_asked: True ONLY when Todd himself asked to skip this song ("skip
    this", "next"). That skip counts against the song when the DJ learns from
    the ride (#4057). Your own DJ skips stay False and never count.

    No-op if nothing is queued after the current track. Use dj_now_playing
    afterward to confirm what's playing.
    """
    payload = {"by": "todd"} if todd_asked else {}  # #4057
    data = await _enqueue("skip", payload)  # #ride0928: one send path for every command
    return await _acked(data, "skip")  # #3505


# --- #3249: announce before music starts, and never send a dead file -------
#
# Todd's rule (2026-09-28 13:20): a persona ANNOUNCES before music starts, so he
# can pause his audiobook first. Any command that could start playback on an
# idle player is refused unless a persona said something about the music in
# Pantheon chat in the last ANNOUNCE_WINDOW_S. The refusal says what to say.
# #8430: Todd's own request in the last two minutes counts too, for one start.

START_CMDS = {"play_now", "resume", "play_stream", "queue", "play_next"}  # #3249
ANNOUNCE_WINDOW_S = 180  # #3249
_PERSONA_SENDERS = ("claude", "gemini", "orolo", "bosley")  # #3249
_MUSIC_WORDS = re.compile(  # #3249
    r"\b(music|tunes?|songs?|tracks?|mix|set|first up|audiplex|dj|playlist|album|"
    r"pause your|playing|starting)\b",
    re.IGNORECASE,
)
ANNOUNCE_REFUSAL = (  # #3249
    "REFUSED (announce first): Todd's rule is that a persona announces before any "
    "music starts, so he can pause YouTube or anything else. Nothing was sent. Do "
    "this now: say() one line such as \"Starting the music in ten seconds, Boss: "
    "first up <title> by <artist>.\" (An Audiplex book pauses and bookmarks itself; "
    "don't tell him to pause it, #4052.) Wait about ten seconds, then "
    "call this tool again. Keep it to ten seconds; he notices when it runs long."
)


def _pantheon_db_path() -> Path:  # #3249
    return Path(os.environ.get("DJ_PANTHEON_DB") or audiplex_paths.pantheon("data", "pantheon.db"))  # #5457


ANNOUNCE_HELD_REFUSAL = (  # #5451 starts with the #3249 prefix so _held_kind still reads announce_first
    "REFUSED (announce first): your intro was HELD, not heard: Pantheon has no device that "
    "can play speech right now (seat on a muted or paused device), so this music would "
    "start unannounced. Nothing was sent. Do this now, in this turn: voice the same line "
    "with dj_announce(text=<your intro>, mode='now'), which plays through the music "
    "player he can hear, then call this tool again. (A say() retry also works once the "
    "seat has moved to his phone.)"
)
_HELD_STATUSES = ("muted", "swept")  # #5451 speech_queue rows that will never play on their own
_PENDING_STATUSES = ("pending", "processing", "ready", "playing")  # #5451 'playing' = served, not yet started (Codex)
_last_dj_announce = {"at": 0.0}  # #5451 epoch secs of this process's last queued dj_announce
PLAYBACK_STATE_STALE_S = 30.0  # #5451 same staleness Pantheon's own reader uses


def _pantheon_seat_cannot_play(db_path: Path, now_epoch: float) -> bool:  # #5451
    """True only when Pantheon's FRESH playback_state says nothing can play. Unknown = False."""
    try:
        raw = json.loads((db_path.parent / "runtime" / "playback_state.json").read_text(encoding="utf-8"))
        age = now_epoch - float(raw.get("written_at_monotonic") or 0)
        return (-1.0 <= age <= PLAYBACK_STATE_STALE_S) and raw.get("eligible") is False  # #5451 datetime vs time.time can read ~0.2us apart
    except Exception:
        return False


def _heard_or_will_be(con, msg_ids: list[int], seat_dead: bool) -> set[int]:  # #5451
    """The music-word messages that are (or can still be) HEARD. A message with no
    speech rows, or an unreadable speech table, counts (fail-open, as before)."""
    try:
        q = ",".join("?" * len(msg_ids))
        # Continuation chunks carry parent_message_id, not message_id (Codex P2).
        rows = con.execute(f"SELECT id, COALESCE(parent_message_id, message_id), status FROM speech_queue "
                           f"WHERE message_id IN ({q}) OR parent_message_id IN ({q})",
                           [*msg_ids, *msg_ids]).fetchall()
        sids = [r[0] for r in rows]
        started = set()
        if sids:
            started = {r[0] for r in con.execute(
                f"SELECT DISTINCT speech_id FROM audio_events WHERE event_type IN ('play_start','play_ack') "
                f"AND speech_id IN ({','.join('?' * len(sids))})", sids).fetchall()}
    except sqlite3.Error:
        return set(msg_ids)
    by_msg: dict[int, list] = {}
    for sid, mid, status in rows:
        by_msg.setdefault(mid, []).append((sid, status))
    heard = set()
    for mid in msg_ids:
        clips = by_msg.get(mid)
        if not clips or any(sid in started for sid, _ in clips):
            heard.add(mid)
            continue
        statuses = {st for _, st in clips}
        if statuses <= set(_HELD_STATUSES):
            continue  # every clip held, none started: never heard
        if seat_dead and statuses <= set(_HELD_STATUSES + _PENDING_STATUSES):
            continue  # #5451 still queued, but onto a seat that cannot play: it will be held
        heard.add(mid)
    return heard


def _announcement_state(now: "datetime.datetime | None" = None) -> str | None:  # #3249 #5451
    """'heard' | 'held' (an intro exists but nobody can hear it) | 'none'; None if unreadable."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.timestamp() - _last_dj_announce["at"] <= ANNOUNCE_WINDOW_S:  # #5451 media-path intro
        return "heard"
    path = _pantheon_db_path()
    if not path.exists():
        return None
    cutoff = (now - datetime.timedelta(seconds=ANNOUNCE_WINDOW_S)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute(
                "SELECT id, content FROM messages WHERE timestamp >= ? AND sender IN "
                f"({','.join('?' * len(_PERSONA_SENDERS))})",
                (cutoff, *_PERSONA_SENDERS),
            ).fetchall()
            ids = [r[0] for r in rows if _MUSIC_WORDS.search(r[1] or "")]
            if not ids:
                return "none"
            heard = _heard_or_will_be(con, ids, _pantheon_seat_cannot_play(path, now.timestamp()))
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return "heard" if heard else "held"


def _recent_announcement(now: "datetime.datetime | None" = None) -> bool | None:  # #3249
    """True if a persona's music announcement was (or can be) heard recently; None if unreadable."""
    st = _announcement_state(now)
    return None if st is None else st == "heard"


# --- #8430: Todd's own request is the heads-up ------------------------------
#
# Todd msg 80697 (2026-12-21), after asking for the PT set: "I don't understand why
# it's taking you so long." The announce rule exists so music never surprises him; when
# he just asked for it, it can't. One request covers ONE start (Karen), a later "stop"
# from him cancels it, and any failure here falls back to the announcement rule.

REQUEST_WINDOW_S = 120  # #8430
REQUEST_APPEND_S = 30  # #8430 a queue/play_next right after the start it belongs to is not a second start
_REQ_LEAD = (  # #8430 the clause IS a request: an imperative at its start, or a polite form
    r"(?:^|[.?!,;:]\s*)(?:(?:and|oh|ok(?:ay)?|all ?right|also|hey|so|now|yes|yeah|please|jarvis|karen|orolo|chris|"
    r"thanks|then|let'?s)[\s,]+){0,6}"  # bounded: an unbounded repeat went quartic on a stuck-word transcript
    r"|\b(?:could|can|would|will) (?:you|i (?:get|ask|have) (?:you|one of you)(?: to)?)[\s,]+"
    r"|\bif you(?: (?:could|would|can)|'d be so kind as to| would be so kind as to)[\s,]+"
    r"|\byou can go ahead and\s+|\bi'm (?:just )?(?:going to|gonna) ask you to\s+|\bi(?:'d| would) (?:like|love) you to\s+"
    r"|\b(?:kindness|favou?r) (?:of|and)\s+"
)
_REQ_SOFT = r"(?:(?:please|just|also|maybe|kindly|now|go ahead and|do me (?:a|the) (?:favou?r|kindness) (?:of|and))[\s,]+){0,4}"  # #8430
_REQ_FIRST = r"(?:(?:pause|stop|turn off|kill|skip)\b[^.?!]{0,50}?\b(?:and|then)\s+)?"  # #8430 "pause the book and put on ..."
_REQ_NOT_MUSIC = (r"(?![\s-]+(?:tab|app|button|duck\w*|player|settings?|videos?|library|folder|box|lessons?|theory|"  # #8430
                  r"project|review|card|page|timer|editor|list for)\b)")
_REQ_NAMED_SET = (r"(?:set ?-?lists?|playlists?|(?:pt|bike|ride|morning|sleep|chill|quiet|music|dj|journal\w*) "  # #8430
                  r"(?:music )?(?:set|mix))")
_REQ_NOUN = rf"\b(?:music|tunes|{_REQ_NAMED_SET})\b"  # #8430
_MUSIC_REQUEST = re.compile(  # #8430
    rf"(?:{_REQ_LEAD}){_REQ_SOFT}{_REQ_FIRST}{_REQ_SOFT}(?:"
    rf"(?:turn(?:ing)? on|put(?:ting)? on|throw(?:ing)? on|start(?:ing)?(?: up| playing)?|fir(?:e|ing) up|resum(?:e|ing)|unpaus(?:e|ing)|switch(?:ing)? (?:over )?to)\b"
    rf"(?! (?:a|an|another|new)\b)[^.?!]{{0,40}}?{_REQ_NOUN}{_REQ_NOT_MUSIC}"
    rf"|(?:turn|put|switch)(?:ing)? [^.?!,]{{0,25}}?{_REQ_NOUN}[^.?!,]{{0,12}}? on\b"  # "turn the music back on"
    rf"|(?:play|queue)(?: up)?\b[^.?!]{{0,60}}?(?:{_REQ_NOUN}|\b(?:songs?|tracks?|albums?|mix)\b){_REQ_NOT_MUSIC}"
    rf")|\bi(?:'d| would) (?:like|love) to (?:hear|listen to)\b[^?!]{{0,40}}?{_REQ_NOUN}{_REQ_NOT_MUSIC}",
    re.IGNORECASE,
)
_REQ_NOT_NOW = re.compile(  # #8430 a rule, a plan or a what-if is not "start it now"
    r"\b(?:when(?:ever)?|once|every ?time|any ?time|next time|as soon as|after|before|until|unless|if (?:i|we|he|it|there)|"
    r"tomorrow|tonight|later|in (?:a|an|\d+|one|two|five|ten|fifteen|twenty|thirty|half)\b[^.?!]{0,12}\b"
    r"(?:min(?:ute)?s?|hours?|while|bit)|at (?:\d|noon|midnight|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve))\b",
    re.IGNORECASE,
)
_REQUEST_CANCEL = re.compile(  # #8430
    r"\b(?:stop|never ?mind|cancel|hold off|not (?:now|yet)|hang on|wait|(?<!not )(?<!n't )(?<!never )(?<!to )forget (?:it|that)|no music|changed my mind"
    r"|(?:kill|cut) (?:it|that|the)|shut (?:it|that) down|be quiet|quiet,? please"
    r"|don'?t (?:play|start|turn|put|queue|bother)|do not (?:play|start|turn|put|queue)"
    r"|(?:turn|shut|switch) (?:it|that|this|the music|the set|everything) off|turn off|pause|shut up)\b",
    re.IGNORECASE,
)


def _music_request_at(text: str) -> int:  # #8430
    """End offset of the last plain request for music in one message of Todd's, or -1.
    A request he takes back later in the same message is no request."""
    text = re.sub(r"\s+", " ", re.sub(r"\.{2,}|\u2026", " ", (text or "").replace("\u2019", "'")))
    text = re.sub(r"\b(\w+)(?:[\s,]+\1\b)+", r"\1", text, flags=re.IGNORECASE)  # "the the", or a stuck transcript
    end = -1
    for m in _MUSIC_REQUEST.finditer(text):
        first = max(text.rfind(c, 0, m.start() + 1) for c in ".?!") + 1
        last = min((i for i in (text.find(c, m.end()) for c in ".?!") if i >= 0), default=len(text))
        if not _REQ_NOT_NOW.search(text, first, last):
            end = m.end()
    return -1 if end < 0 or _REQUEST_CANCEL.search(text, end, end + 120) else end  # a takeback comes right after it


def _request_used_path() -> Path:  # #8430 shared by every persona's MCP process
    return _pantheon_db_path().parent / "runtime" / "dj_music_request_used.json"


def _open_music_request(now: float | None = None) -> int | None:  # #8430
    """Id of Todd's newest main-room message (last REQUEST_WINDOW_S) that asks for music and
    that he has not since called off; None when there is none. Raises when chat can't be read.
    A live draft counts like a final line; a discarded one never does."""
    now = time.time() if now is None else now
    since = datetime.datetime.fromtimestamp(now - REQUEST_WINDOW_S, datetime.timezone.utc)
    con = sqlite3.connect(f"file:{_pantheon_db_path().as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
        where = ""
        if "room" in cols:
            where += " AND COALESCE(room, 'main') = 'main'"
        if "status" in cols:
            where += " AND COALESCE(status, '') != 'discarded'"
        rows = con.execute("SELECT id, content FROM messages WHERE timestamp >= ? AND sender = 'user'"
                           + where + " ORDER BY id DESC",
                           (since.strftime("%Y-%m-%dT%H:%M:%S"),)).fetchall()
    finally:
        con.close()
    for mid, content in rows:  # newest first
        if _music_request_at(content) >= 0:
            return int(mid)
        if _REQUEST_CANCEL.search((content or "").replace("\u2019", "'")):
            return None
    return None


def _request_used() -> tuple[int, float]:  # #8430
    """(newest message id a start already went out on, when). (0, 0.0) = none yet; raises if unreadable."""
    try:
        raw = json.loads(_request_used_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0, 0.0
    return int(raw["message_id"]), float(raw["at"])


def _todd_asked_for_music(cmd_type: str) -> bool:  # #8430
    """Does an unused request of his cover this start? Any failure = no (announce as before)."""
    try:
        now = time.time()
        mid = _open_music_request(now)
        if mid is None:
            return False
        used, at = _request_used()
        return mid > used or (mid == used and cmd_type in ("queue", "play_next")
                              and 0 <= now - at <= REQUEST_APPEND_S)
    except Exception as exc:
        print(f"[dj] request check failed, announcement required: {exc!r}", file=sys.stderr, flush=True)
        return False


def _spend_music_request() -> None:  # #8430 music went out: the request behind it can't start another
    try:
        mid = _open_music_request()
        if mid is None:
            return
        try:
            if mid <= _request_used()[0]:
                return
        except (ValueError, KeyError, TypeError):
            pass  # a damaged file is replaced here, or the rule would stay off for good
        path = _request_used_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"message_id": mid, "at": time.time(), "by": _caller_source()}), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: another persona is reading it this instant
                if attempt == 4:
                    raise
                time.sleep(0.02)
    except Exception as exc:
        print(f"[dj] could not mark the music request as used: {exc!r}", file=sys.stderr, flush=True)


_idle_start: contextvars.ContextVar[bool] = contextvars.ContextVar("dj_idle_start", default=False)  # #8430


async def _announce_gate(cmd_type: str) -> str | None:  # #3249
    """The refusal text if this command would start music unannounced, else None."""
    _idle_start.set(False)  # #8430
    if cmd_type not in START_CMDS:
        return None
    try:
        state = await _get("/api/playback/state")
    except Exception:
        state = {}
    if state.get("playing"):
        return None  # already playing: nothing new starts
    if cmd_type in ("queue", "play_next") and state.get("queue"):
        return None  # appending to a loaded (paused) queue doesn't start it
    _idle_start.set(True)  # #8430 this command itself starts the player
    if _todd_asked_for_music(cmd_type):  # #8430 he asked: that is the heads-up
        return None
    announced = _announcement_state()  # #5451
    if announced is None:
        return None  # can't read chat: don't block music on our own blindness
    if announced == "held":  # #5451 a held intro is not an announcement
        return ANNOUNCE_HELD_REFUSAL
    return None if announced == "heard" else ANNOUNCE_REFUSAL


async def _playable_split(track_ids: list[int]) -> tuple[list[int], list[int]]:  # #3249
    """(playable, missing). A server without /tracks/playable passes all through."""
    # Fail-open on purpose: a server not yet restarted onto /tracks/playable must
    # not stop all music. The stream still 404s a dead file; this is the guard.
    try:
        verdict = await _post("/api/playback/tracks/playable", {"track_ids": track_ids})
    except Exception:
        return list(track_ids), []
    return list(verdict.get("playable") or []), list(verdict.get("missing") or [])


def _missing_note(data) -> str:  # #3249
    n = len(data.get("dropped_missing") or []) if isinstance(data, dict) else 0
    if not n:
        return ""
    return (f" Skipped {n} track(s) whose file isn't on disk (they would 404 on the "
            "phone and play nothing).")


def _guard_dropped_all(data, asked: int) -> bool:  # #6854
    """True when the queue guard dropped every track, so nothing went out."""
    return isinstance(data, dict) and bool(data.get("guard_notes")) and _sent_count(data, asked) == 0


NOTHING_SENT = "Nothing was sent: the queue guard dropped every track (reasons above)."  # #6854


def _sent_count(data, asked: int) -> int:  # #3249: count what was SENT, not asked
    return int(data.get("sent_count", asked)) if isinstance(data, dict) else asked


async def _titles(ids: list[int], cap: int = 10) -> list[str]:  # #ride0928
    """'Title - Artist' for up to `cap` ids (a dead file still has its DB row)."""
    out = []
    for i in ids[:cap]:
        try:
            t = await _get(f"/api/music/tracks/{i}")
            out.append(f"{t.get('title') or '?'} - {t.get('artist_name') or '?'}".strip(" -"))
        except Exception:
            out.append(f"track {i}")
    if len(ids) > cap:
        out.append(f"+{len(ids) - cap} more")
    return out


ACK_WAIT_S = 8.0  # #ride0928


def _held_kind(text: str) -> str:  # #ride0928
    if text.startswith("HELD (todd_talking)"):
        return "todd_talking"
    if text.startswith("REFUSED (muted)"):  # #3493
        return "muted"
    if text.startswith("REFUSED (announce first)"):
        return "announce_first"
    if text.startswith("STOPPED"):  # #3505
        return "stopped"
    return "not_sent"


class _Refused(str):  # #6854: a refusal that also names the files it found missing
    """Pass it straight to _held_result: any str operation (+, slicing) drops .skipped."""
    skipped: tuple[str, ...] | list[str] = ()


def _held_result(text: str) -> str:  # #ride0928: same shape as _result, for a refusal
    skipped = json.dumps(list(getattr(text, "skipped", [])), ensure_ascii=False)  # #6854
    return f"RESULT sent=0 held={_held_kind(text)} skipped_missing={skipped} phone_ack=none\n{text}"


async def _ack_row(command_id: int, timeout: float) -> dict | None:  # #3505
    """The registry row once the device has answered `command_id`, else None."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            for row in await _get("/api/playback/commands?limit=50") or []:
                if isinstance(row, dict) and row.get("id") == command_id and row.get("ack_status"):
                    return row
        except Exception:
            pass
        if loop.time() >= deadline:
            return None
        await asyncio.sleep(min(0.25, max(0.01, deadline - loop.time())))


async def _acked(data, did: str) -> str:  # #3505 (Karen rider b)
    """Honest result for a command that doesn't start audio: DONE only when the
    device acked ok. A refusal, a failed ack or silence all say NOT DONE, so a
    persona can never read "queued" as "it happened"."""
    if isinstance(data, str):
        return f"NOT DONE: {did} was not sent. {data}"
    cid = data.get("id")
    ack = await _ack_row(int(cid), ACK_WAIT_S) if cid is not None else None
    if ack is None:
        return (f"NOT DONE (unconfirmed): {did} was sent (command #{cid}) but the device "
                f"did not answer in {ACK_WAIT_S:g}s. Do NOT tell Todd it happened; check "
                f"dj_command_status({cid}) or dj_now_playing.")
    if ack.get("ack_status") != "ok":
        detail = f": {ack['ack_detail']}" if ack.get("ack_detail") else ""
        hint = (" The phone's Audiplex app is too old for this command; Todd needs to "
                "install the current build." if ack.get("ack_status") == "unknown_type" else "")
        return (f"NOT DONE: {did} - the device answered {ack.get('ack_status')}{detail} "
                f"(command #{cid}).{hint} Do NOT tell Todd it happened.")
    return f"DONE: {did} (command #{cid}, device acked ok)."


# #2843: "the DJ says your phone took the play command, but no music plays."
# An ack is not a sound: an old phone build acks on receipt, and the new one's
# honest "failed: not playing 8s after load" lands AFTER the old 8 s MCP wait.
# So a start is only YES when the device acked ok AND then reported playing the
# thing we asked for; a failed ack is NO; anything else is UNCONFIRMED.
START_VERIFY_S = 15.0  # #2843: total cap; phone START_TIMEOUT 8 s + poll latency
DEFERRED_VERIFY_S = 30.0  # #5614: a start the phone holds until a persona's speech ends
VERIFY_POLL_S = 1.0  # #2843
ALREADY_PLAYING_FRESH_S = 90.0  # #2843: queue/play_next on a live player
VERIFY_CMDS = {"play_now", "resume", "play_stream", "play_book", "queue", "play_next"}  # #2843
NOT_YES_TEXT = {  # #2843: what the persona must (not) say
    "NO": "DID NOT START. Do NOT tell Todd it's playing; tell him it didn't start and why.",
    "UNCONFIRMED": ("NOT CONFIRMED. Do NOT tell Todd it's playing; say you sent it but "
                    "can't confirm it started (check dj_now_playing)."),
}


def _state_says(state, cmd: str, payload: dict) -> str | None:  # #2843
    """'match' if `state` shows the asked-for thing playing, 'idle' if it shows
    nothing playing, 'other: <title>' if something else plays, None if unreadable."""
    if not isinstance(state, dict):
        return None
    track, book = state.get("track"), state.get("book")
    if not state.get("playing"):
        return "idle"
    title = (track or {}).get("title") or (book or {}).get("title") or "?"
    if cmd == "play_now":
        ok = isinstance(track, dict) and track.get("id") in (payload.get("track_ids") or [])
    elif cmd == "play_stream":  # a stream item is id -1 on both renderers
        ok = isinstance(track, dict) and (track.get("id") or 0) < 0 and (
            not payload.get("title") or track.get("title") in (None, payload.get("title")))
    elif cmd == "play_book":
        ok = isinstance(book, dict) and book.get("id") == payload.get("book_id")
    else:  # resume / queue / play_next / activate: anything audible counts
        ok = bool(track or book)
    return "match" if ok else f"other: {title}"


async def _verify_start(command_id: int | None, cmd: str, payload: dict,
                        state_path: str = "/api/playback/state",
                        since: float | None = None) -> tuple[str, str, dict | None]:  # #2843
    """(YES|NO|UNCONFIRMED, why, ack row). Returns the moment the verdict is
    known; never waits longer than START_VERIFY_S in total."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + START_VERIFY_S
    deferred = False  # #5614
    ack: dict | None = None
    says, fresh = None, False
    while True:
        if command_id is not None and ack is None:
            try:
                for row in await _get("/api/playback/commands?limit=50") or []:
                    if isinstance(row, dict) and row.get("id") == command_id:
                        since = row.get("created_at") or since
                        if row.get("ack_status"):
                            ack = row
            except Exception:
                pass
        if ack is not None and ack.get("ack_status") == "deferred" and not deferred:  # #5614
            deferred = True
            deadline = max(deadline, started + DEFERRED_VERIFY_S)
        if ack is not None and ack.get("ack_status") not in ("ok", "deferred"):
            detail = f": {ack['ack_detail']}" if ack.get("ack_detail") else ""
            return "NO", f"the device answered {ack.get('ack_status')}{detail}", ack
        try:
            state = await _get(state_path)
        except Exception:
            state = None
        says = _state_says(state, cmd, payload)
        at = state.get("updated_at") if isinstance(state, dict) else None
        age = (time.time() - float(at)) if at else None
        fresh = bool(at) and since is not None and float(at) >= float(since)
        acked_ok = ack is not None or command_id is None
        if acked_ok and says == "match" and (
                fresh or (cmd in ("queue", "play_next") and age is not None
                          and age < ALREADY_PLAYING_FRESH_S)):
            return "YES", "the device reports it playing", ack
        if loop.time() >= deadline:
            break
        await asyncio.sleep(VERIFY_POLL_S)
    if command_id is not None and ack is None:
        return "UNCONFIRMED", f"no answer from the device in {START_VERIFY_S:g}s", None
    if deferred:  # #5614: never NO; it plays once the speech holding focus ends
        return ("UNCONFIRMED", "the device is holding it until the speech that has audio focus ends "
                f"(not playing {DEFERRED_VERIFY_S:g}s later); check dj_now_playing", ack)
    if fresh and says == "idle":
        return "NO", f"the device reports it is NOT playing {START_VERIFY_S:g}s later", ack
    if fresh and says and says.startswith("other"):
        return "NO", f"the device is playing something else ({says[7:]})", ack
    return ("UNCONFIRMED", "the device accepted it but never reported playing it "
            "(an older phone build acks on receipt, not on sound)", ack)


def _is_yes(result: str) -> bool:  # #2843: may a tool's prose say it's playing?
    return " playing=YES" in result.split("\n", 1)[0]


def _guard_text(data) -> str:  # #7335: queue_guard drops and moves, named for the caller
    notes = data.get("guard_notes") if isinstance(data, dict) else None  # #7335
    text = "".join(f"\nQueue guard: {note}" for note in notes or [])  # #7335
    book = data.get("book_paused") if isinstance(data, dict) else None  # #4052
    if book:  # #4052
        b = book.get("book") or {}  # #4052
        text += (f"\nBook paused and bookmarked: {b.get('title') or 'his audiobook'}, chapter "  # #4052
                 f"{int(book.get('chapter_index') or 0) + 1}. Don't tell him to pause it.")  # #4052
    return text + "\n" if text else text  # #6854: the tool's own line starts on a fresh line


async def _result(data: dict, asked: int, wait_ack: bool = True) -> str:  # #ride0928
    # One machine-readable line every start-type tool leads with (#7335: plus  # #7335
    # the queue guard's notes, and no ack wait when the guard dropped everything).  # #7335
    if isinstance(data, dict) and not data.get("id"):  # #7335: nothing was queued
        wait_ack = False  # #7335
    return await _result_line(data, asked, wait_ack) + _guard_text(data)  # #7335


async def _result_line(data: dict, asked: int, wait_ack: bool = True) -> str:  # #ride0928 #7335
    """One machine-readable line every start-type tool leads with:
    sent / held / skipped_missing (titles) / phone_ack (status: detail) /
    playing (#2843: YES only when the device reported it playing)."""
    sent = _sent_count(data, asked)
    titles = await _titles(list(data.get("dropped_missing") or []))
    cmd = data.get("_cmd") or data.get("type")  # #2843
    if wait_ack and cmd in VERIFY_CMDS and data.get("id") is not None:
        verdict, why, ack = await _verify_start(int(data["id"]), cmd, data.get("_payload") or {})
        phone = "none" if ack is None else str(ack.get("ack_status")) + (
            f": {ack['ack_detail']}" if ack.get("ack_detail") else "")
        line = (f"RESULT sent={sent} held=no skipped_missing={json.dumps(titles, ensure_ascii=False)} "
                f"phone_ack={phone} playing={verdict}\n")
        if verdict != "YES":
            line += f"PLAYING={verdict}: {why}. {NOT_YES_TEXT[verdict]}\n"
        return line
    phone = "not_waited"
    if wait_ack and data.get("id") is not None:
        ack = await _await_ack(int(data["id"]), timeout=ACK_WAIT_S)
        if ack is None:
            phone = f"none_yet (no answer in {ACK_WAIT_S:g}s; see dj_command_status({data['id']}))"
        else:
            phone = str(ack.get("ack_status"))
            if ack.get("ack_detail"):
                phone += f": {ack['ack_detail']}"
    return (f"RESULT sent={sent} held=no skipped_missing={json.dumps(titles, ensure_ascii=False)} "
            f"phone_ack={phone}\n")


# The phone resolves a queued list with one GET per track, in sequence, and its
# command loop stops polling meanwhile: a 990-track queue went dark ~3 min on
# 2026-09-28 (13:17 and 13:37) and read as "no player connected". Big lists go
# out as several small commands so the first lands fast and polling continues.
QUEUE_CHUNK = 40  # #3249
_CHUNKABLE = {"play_now", "queue"}  # #3249


TALK_GUARDED = START_CMDS | {"activate", "play_book"}  # #ride0928 (+ #2680): anything that can start audio on an idle player
TALK_HELD = (  # #ride0928
    "HELD (todd_talking): Todd is talking or typing right now, so nothing was sent. "
    "Music never starts over him. Wait until he's done, then call this again."
)
TALK_UNREADABLE = (  # #ride0928
    "HELD (todd_talking): Pantheon's speech state exists but can't be read, so it "
    "isn't safe to assume Todd is quiet. Nothing was sent. Try again in a moment."
)


MUTE_GUARDED = TALK_GUARDED | {"bed_play", "announce"}  # #3493: muted means nothing audible
REFILL_CMDS = {"queue", "play_next"}  # #3493
def _default_pantheon_src() -> str:  # #3493 #5457 resolved per call from the Pantheon root
    return audiplex_paths.pantheon("src")


def _pantheon_src() -> Path:  # #3493
    return Path(os.environ.get("DJ_PANTHEON_SRC") or _default_pantheon_src())  # #5457


def _global_mute() -> tuple[bool, str] | None:  # #3493
    """(muted, why) from Pantheon's quiet window / phone DND, or None when there
    is no Pantheon on this box. The GLOBAL mutes only: a muted desk speaker
    never blocks the phone (#1729). Anything but a missing directory that goes
    wrong reads as muted (fail closed)."""
    src = _pantheon_src()
    if not src.is_dir():
        return None
    try:
        if str(src) not in sys.path:
            sys.path.append(str(src))  # append: Pantheon names must not shadow ours
        from device_mute_tell import global_mute_active
        return global_mute_active(fail_closed=True)
    except Exception as e:
        return True, f"mute read failed ({type(e).__name__}: {e}) - failing closed"


def _mute_hold(cmd_type: str) -> str | None:  # #3493 (#5971 contract, event 24162)
    """The refusal text if `cmd_type` would make sound under quiet time/DND, else None.
    Stop-type commands (pause, skip, volume...) are never gated: music already
    playing is never stopped by this."""
    if cmd_type not in MUTE_GUARDED:
        return None
    verdict = _global_mute()
    if verdict is None:
        print(f"[mute guard] no Pantheon at {_pantheon_src()}; {cmd_type} sent unguarded",
              file=sys.stderr, flush=True)
        return None
    muted, why = verdict
    if not muted:
        return None
    text = (f"REFUSED (muted): Nothing was sent: Todd is in quiet time/DND ({why}). "
            "If he asked for this, offer to end quiet time, then retry. "
            "Do not tell him it is playing.")
    if cmd_type in REFILL_CMDS:  # Karen rider (a): a running set is no longer fed
        text += (" Any DJ set already playing was NOT refilled: it will stop when its "
                 "current queue runs out. Tell Todd that; do not assume it keeps going.")
    return text


def _talk_hold(cmd_type: str) -> str | None:  # #ride0928
    """The hold text if `cmd_type` would put audio on while Todd talks (or is
    muted, #3493), else None."""
    muted = _mute_hold(cmd_type)  # #3493: checked first, sends nothing
    if muted:
        return muted
    if cmd_type not in TALK_GUARDED:
        return None
    verdict = _todd_talking()
    if verdict == "talking":
        return TALK_HELD
    if verdict == "unreadable":
        return TALK_UNREADABLE
    if verdict == "missing":
        print(f"[talk guard] no speech state at {_speech_state_path()}; {cmd_type} sent unguarded",
              file=sys.stderr, flush=True)
    return None


async def _enqueue(cmd_type: str, payload: dict) -> str:
    held = _talk_hold(cmd_type)  # #ride0928: before anything else, incl. the announce gate
    if held:
        return held
    refusal = await _announce_gate(cmd_type)  # #3249
    if refusal:
        return refusal
    dropped: list[int] = []  # #3249
    kept: list[int] = []
    if payload.get("track_ids"):
        kept, dropped = await _playable_split(payload["track_ids"])
        if not kept:
            refusal = _Refused(f"None of those {len(dropped)} track(s) has a file on disk, so "
                               "nothing was sent: it would ack and play silence. (#3249)")
            refusal.skipped = await _titles(dropped)  # #6854
            return refusal
        payload = {**payload, "track_ids": kept}
    rest: list[int] = []  # #3249
    if cmd_type in _CHUNKABLE and len(kept) > QUEUE_CHUNK:
        payload = {**payload, "track_ids": kept[:QUEUE_CHUNK]}
        rest = kept[QUEUE_CHUNK:]
    claim_id = None  # #7408 every start command claims, whichever tool sent it (dj_queue_by now, dj_mix, ...)
    if cmd_type in CLAIM_KINDS:
        claim_id, refused = await _claim_start(CLAIM_KINDS[cmd_type], _start_label(cmd_type, payload))
        if refused:
            return refused
    try:
        book = await _pause_book_first(cmd_type)  # #4052
        data = await _enqueue_raw(cmd_type, payload)
    except BaseException:
        await _release_start(claim_id)  # #7408
        raise
    if not isinstance(data, dict):
        await _release_start(claim_id)  # #7408 a start that sent nothing gives its claim back
        return data
    any_sent = _was_sent(data)  # #7408 released below only if no chunk went out
    if book:  # #4052
        data["book_paused"] = book
    chunks, sent = 1, len(payload.get("track_ids") or [])
    guard_notes = list(data.get("notes") or [])  # #7335: queue_guard, per chunk
    sent = data.get("kept", sent) if data.get("kept") is not None else sent  # #7335: what the server kept
    for i in range(0, len(rest), QUEUE_CHUNK):  # #3249: FIFO bus keeps order
        piece = rest[i:i + QUEUE_CHUNK]
        more = await _enqueue_raw("queue", {"track_ids": piece})
        if not isinstance(more, dict):
            break
        any_sent = any_sent or _was_sent(more)  # #7408
        guard_notes += list(more.get("notes") or [])  # #7335
        kept_more = more.get("kept")  # #7335
        chunks, sent = chunks + 1, sent + (len(piece) if kept_more is None else kept_more)  # #7335
    if not any_sent:
        await _release_start(claim_id)  # #7408
    elif cmd_type in START_CMDS and (cmd_type not in ("queue", "play_next") or _idle_start.get()):
        # #8430 one request, one start; an append to a loaded queue starts nothing and spends nothing
        _spend_music_request()
    if kept:
        data["sent_count"], data["chunks"] = sent, chunks
    data["guard_notes"] = guard_notes  # #7335
    data["_cmd"] = cmd_type  # #2843: _result verifies against what was asked
    data["_payload"] = {**payload, "track_ids": kept} if kept else payload
    if dropped:
        data["dropped_missing"] = dropped
    return data


MUSIC_REPLACES_BOOK = {"play_now", "play_stream"}  # #4052


async def _pause_book_first(cmd_type: str) -> dict | None:  # #4052
    """Pause + bookmark a playing audiobook before music replaces it. The server
    call is a no-op without a book. Fail-open: a failed bookmark never blocks music."""
    if cmd_type not in MUSIC_REPLACES_BOOK:
        return None
    try:
        res = await _post("/api/playback/pause-book", {"source": _caller_source()})
    except Exception:
        return None
    return res if isinstance(res, dict) and res.get("paused") else None


async def _paused_book_line() -> str:  # #4052
    """A set end's offer line when OUR music start paused his book (never a resume, #5892).
    Fail-open: '' on any error, so a set end never fails over it."""
    try:
        data = await _get("/api/playback/dj-paused-book")
    except Exception:
        return ""
    return f"\n{data['line']}" if isinstance(data, dict) and data.get("pending") and data.get("line") else ""


async def _device_lacks_replace_upcoming() -> bool:  # #3249
    """True if the phone's latest answer to replace_upcoming was unknown_type.

    Read from the server's command history, so every persona's MCP process
    learns it from one failure instead of each re-sending it (13:37:21 failed,
    13:37:32 was sent again).
    """
    try:
        rows = await _get("/api/playback/commands?limit=50")
    except Exception:
        return False
    latest = [r for r in rows or [] if r.get("type") == "replace_upcoming" and r.get("ack_status")]
    return bool(latest) and latest[-1].get("ack_status") == "unknown_type"


_SEAT_PIPES = (("pantheon-jarvis-inbox", "jarvis"), ("pantheon-gemini-inbox", "karen"),  # #7491
               ("pantheon-orolo-inbox", "orolo"))  # #7491


def _seat_persona() -> str:  # #7491
    """The persona seat this MCP runs under, from its Pantheon wrapper's inbox pipe ('' if none).
    No persona config sets DJ_PERSONA_NAME, so every seat used to report 'mcp' and the #7408
    start gate read Jarvis and Karen as ONE persona retrying: both starts passed (12/04, 12/06)."""  # #7491
    pipe = (os.environ.get("WRAPPER_PIPE") or "").lower()  # #7491
    return next((name for suffix, name in _SEAT_PIPES if pipe.endswith(suffix)), "")  # #7491


def _pantheon_action_claim(kind: str) -> str:  # #7491
    """Pantheon's one-ask-one-actor lock (src/action_lock.py): '' to go ahead, else the refusal
    text. Shared with Pantheon's back_to_music / radio_to_phone, so a pool and a resume can't
    both start on one ask. No Pantheon here, or any error: fails open ('')."""  # #7491
    src = _pantheon_src()  # #7491
    if not src.is_dir():  # #7491
        return ""  # #7491
    try:  # #7491
        if str(src) not in sys.path:  # #7491
            sys.path.append(str(src))  # #7491 append: Pantheon names must not shadow ours
        import action_lock  # #7491
        who = action_lock.caller_from_env()  # #7491
        refusal = action_lock.claim(who, kind)  # #7491
        if refusal:  # #7491
            return refusal.get("error", "")  # #7491
        action_lock.done(who, kind, note="audiplex start")  # #7491 _release_start flips it back if nothing is sent
        return ""  # #7491
    except Exception:  # #7491
        return ""  # #7491


_PANTHEON_HELD = [False]  # #7491 this process holds a Pantheon music_start claim from its last _claim_start


def _pantheon_action_release(kind: str) -> None:  # #7491
    try:  # #7491
        if str(_pantheon_src()) in sys.path:  # #7491
            import action_lock  # #7491
            action_lock.release(action_lock.caller_from_env(), kind, "start not sent")  # #7491
    except Exception:  # #7491
        pass  # #7491


def _caller_source() -> str:  # #3552
    """"<persona>:<tool>" for the server's command log: the outermost dj_* tool
    on the stack, else the outermost function of this package (a background
    task such as the boundary swap)."""
    tool = fallback = None
    f = sys._getframe(1)
    while f is not None:
        if "audiplex_mcp" in f.f_code.co_filename:
            name = f.f_code.co_name
            if name.startswith("dj_"):
                tool = name
            elif not name.startswith("<"):
                fallback = name
        f = f.f_back
    persona = os.environ.get("DJ_PERSONA_NAME") or _seat_persona() or "mcp"  # #7491
    return f"{persona}:{tool or fallback or 'unknown'}"


START_CLAIM_REFUSED = "NOT started, nothing was sent: "  # #7408
CLAIM_KINDS = {"play_now": "music", "play_stream": "music", "play_book": "book", "resume": "music"}  # #7408 (not START_CMDS: that is the announce gate's set)


def _start_label(cmd_type: str, payload: dict) -> str:  # #7408 the refusal names what was started
    if payload.get("track_ids"):
        return f"{len(payload['track_ids'])} track(s)"
    return str(payload.get("title") or payload.get("book_id") or cmd_type)


def _was_sent(data) -> bool:  # #7408 a refusal string, or id 0 (the queue guard dropped every track), sent nothing
    return isinstance(data, dict) and bool(data.get("id"))


async def _claim_start(kind: str, what: str, replace_reason: str = "") -> tuple[int | None, str]:  # #7408
    """#7408 first one there wins (Todd msg 72763): take the server's start claim BEFORE the
    first command. Returns (claim_id, refusal); refusal is '' when this persona may start.
    Another persona's start inside 60 s is a 409 naming who and when. A server without the
    route (404) fails open. #5848 A1: any other gate failure (down, timeout, 5xx) fails CLOSED
    for a persona seat, so a persona can tell Todd why; a seat with no persona ('mcp') fails open."""
    _PANTHEON_HELD[0] = False  # #7491 scoped to this start
    locked = kind == "music" and not (replace_reason or "").strip()  # #7491 a replace_reason is judged by the server gate below
    if locked:  # #7491
        refusal = _pantheon_action_claim("music_start")  # #7491
        if refusal:  # #7491
            return None, START_CLAIM_REFUSED + refusal  # #7491
        _PANTHEON_HELD[0] = True  # #7491
    body = {"kind": kind, "what": what[:80], "source": _caller_source(),
            "replace_reason": (replace_reason or "").strip()}
    try:
        res = await _post("/api/playback/start-claim", body)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            try:
                body = exc.response.json()
            except ValueError:
                body = None
            detail = body.get("detail") if isinstance(body, dict) else None
            await _release_start(None)  # #7491 give back the Pantheon claim taken above
            return None, START_CLAIM_REFUSED + (detail if isinstance(detail, str) and detail
                                                else "another agent started something seconds ago.")
        if exc.response.status_code == 404:  # an old server without the gate
            return None, ""
        return await _gate_unreachable(kind)  # #5848 A1
    except Exception:
        return await _gate_unreachable(kind)  # #5848 A1
    return (res.get("claim_id") if isinstance(res, dict) else None), ""


GATE_UNREACHABLE = "{kind} not started: Audiplex start gate unreachable"  # #5848 A1 (Jarvis 16875)


async def _gate_unreachable(kind: str = "music") -> tuple[None, str]:  # #5848 A1
    """A persona seat fails closed when the start gate cannot answer; a seat with no persona
    ('mcp', a script or a test harness) fails open as before."""
    if _caller_source().split(":", 1)[0] == "mcp":
        return None, ""
    await _release_start(None)  # give back the Pantheon claim taken above
    return None, START_CLAIM_REFUSED + GATE_UNREACHABLE.format(kind=kind)


async def _release_start(claim_id: int | None) -> None:  # #7408
    """#7408 (Karen): a start whose first command was not sent gives its claim back at once."""
    if _PANTHEON_HELD[0]:  # #7491 and Pantheon's one-ask claim with it
        _PANTHEON_HELD[0] = False  # #7491
        _pantheon_action_release("music_start")  # #7491
    if claim_id is None:
        return
    try:
        await _delete(f"/api/playback/start-claim/{int(claim_id)}"
                      f"?source={quote(_caller_source(), safe='')}")
    except Exception:
        pass


async def _enqueue_raw(cmd_type: str, payload: dict) -> str:  # #3249: pre-gate send
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            f"{AUDIPLEX_URL}/api/playback/command",
            headers=_headers(),
            json={"type": cmd_type, "payload": payload, "source": _caller_source()},  # #3552
        )
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    if resp.status_code == 409:  # #3505: the stop latch refused a refill
        try:
            return resp.json().get("detail") or "STOPPED: the server refused it (409)."
        except ValueError:
            return "STOPPED: the server refused it (409)."
    resp.raise_for_status()
    return resp.json()


@mcp.tool()
async def dj_queue(track_ids: list[int]) -> str:
    """Append the given music tracks to the END of the device's current queue.

    If nothing is currently playing, this starts playback (same as dj_play_now).
    track_ids are Audiplex music track IDs, played in the order given.
    """
    if not track_ids:
        return "No track_ids given; nothing to queue."
    data = await _enqueue("queue", {"track_ids": track_ids})
    if isinstance(data, str):
        return _held_result(data)  # #ride0928
    if _guard_dropped_all(data, len(track_ids)):  # #6854
        return await _result(data, len(track_ids)) + NOTHING_SENT
    return await _result(data, len(track_ids)) + (  # #ride0928
        f"Queued {_sent_count(data, len(track_ids))} track(s) to the end "
        f"(command #{data.get('id')}, {data.get('pending')} pending). "
        "Appended when the device next polls."
    ) + _missing_note(data) + await _repeat_note(track_ids) + await _song_context_note(data, track_ids)  # #3249 #3984


@mcp.tool()
async def dj_play_next(track_ids: list[int]) -> str:
    """Insert the given music tracks immediately AFTER the currently-playing
    track, so they play next without disturbing the rest of the queue.

    If nothing is currently playing, this starts playback (same as dj_play_now).
    """
    if not track_ids:
        return "No track_ids given; nothing to insert."
    data = await _enqueue("play_next", {"track_ids": track_ids})
    if isinstance(data, str):
        return _held_result(data)  # #ride0928
    if _guard_dropped_all(data, len(track_ids)):  # #6854
        return await _result(data, len(track_ids)) + NOTHING_SENT
    return await _result(data, len(track_ids)) + (  # #ride0928
        f"Inserted {_sent_count(data, len(track_ids))} track(s) to play next "
        f"(command #{data.get('id')}, {data.get('pending')} pending)."
    ) + _missing_note(data) + await _repeat_note(track_ids) + await _song_context_note(data, track_ids)  # #3249 #3984


@mcp.tool()
async def dj_reorder(from_index: int, to_index: int) -> str:
    """Move a queued track from one position to another. Indices are 0-based
    positions in the current queue — read them from dj_now_playing, which lists
    the queue with its indices.
    """
    data = await _enqueue("reorder", {"from_index": from_index, "to_index": to_index})
    return await _acked(data, f"reorder {from_index} -> {to_index}")  # #3505


@mcp.tool()
async def dj_pause() -> str:
    """Pause playback on the Audiplex device.

    #5892: the way back is dj_resume (music only; a book needs book_ok=True).
    To START music, use dj_pool_set(<lane>, start_now=True): it pauses and bookmarks a book first."""
    data = await _enqueue("pause", {})
    return await _acked(data, "pause")  # #3505


# #5892: dj_resume lives in dj_toolkit. A second one here shadowed it: FastMCP keeps the FIRST
# tool registered under a name, so the #3601 restore was never reachable and this raw
# "resume" unpaused Todd's audiobook when a DJ meant to start music (failure 1133).


@mcp.tool()
async def dj_previous() -> str:
    """Go back to the previous track in the Audiplex device's current queue."""
    data = await _enqueue("previous", {})
    return await _acked(data, "previous")  # #3505


@mcp.tool()
async def dj_seek(position_seconds: int) -> str:
    """Seek to an absolute position (in seconds) in the current track."""
    data = await _enqueue("seek", {"position_ms": position_seconds * 1000})
    return await _acked(data, f"seek to {position_seconds}s")  # #3505


@mcp.tool()
async def dj_volume(level: int, todd_quote: str = "") -> str:
    """Set the Audiplex app's player volume, 0-100, ONLY when Todd asks.

    Music volume is Todd's (#3504, Todd msg 42748: "you let me fuck with the
    volume"); per-song normalization keeps music level with your voice, so a
    DJ never adjusts it on its own. todd_quote is REQUIRED: his exact words
    asking for the change. This is Media3 player volume, which multiplies with
    the phone's device volume; until the phone build that persists it, it lasts
    one song (the next song's normalization resets it)."""
    if not (todd_quote or "").strip():  # #3504
        return "REFUSED: music volume is Todd's. Pass todd_quote=<his words> only when he asks."  # #3504
    if not 0 <= level <= 100:
        return f"level must be 0-100 (got {level})."
    data = await _enqueue("volume", {"volume": level / 100.0})
    return await _acked(data, f"volume {level}%")  # #3505


@mcp.tool()
async def dj_play_stream(url: str, title: str = "Live stream", replace_reason: str = "") -> str:
    """Play an external HTTP audio stream on the Audiplex device, replacing
    the current queue — this is how agents route Radio Free Luna (or any
    other HTTP audio stream) to the phone, e.g.
    url='http://<rfl-host>:8080/stream.mp3'. Use dj_play_now afterward to
    switch back to music. Play/stop/switch-source only — the queue-ops
    tools (dj_queue/dj_reorder/etc.) don't apply to a stream item.
    First one there wins (#7408): refused if another persona started something
    in the last 60 s; replace_reason as on dj_play_now.
    """
    claim_id, refused = await _claim_start("music", title, replace_reason)  # #7408
    if refused:
        return refused
    try:  # #7408
        data = await _enqueue("play_stream", {"url": url, "title": title})
    except BaseException:
        await _release_start(claim_id)
        raise
    if not _was_sent(data):
        await _release_start(claim_id)  # #7408
    if isinstance(data, str):
        return _held_result(data)  # #ride0928
    return await _result(data, 1) + (
        f"Sent stream '{title}' from {url} "  # #2843
        f"(command #{data.get('id')}, {data.get('pending')} pending)."
    )


async def _match_book(book: str) -> dict | str:
    """One book from its title, part of its title, or its id, or a message saying why not.

    Order: a library book with that title (a subtitle after ":" or "(" doesn't count against it), then
    one of his own Spoken Word recordings (#8345), then an id, then part of a title. A number can be a
    title ("1984") as well as an id, so when both fit it asks; "#1984" always means the id."""
    key = book.strip()
    low = key.lower()
    try:
        library = await _get("/api/library/books")
    except Exception as exc:
        return f"Couldn't list books: {exc!r}"[:300]

    def title(b: dict) -> str:
        return str(b.get("title", "")).lower()

    def named(books: list[dict]) -> list[dict]:
        return [b for b in books if title(b) == low] or [
            b for b in books if re.split(r"[:(\[]", title(b))[0].strip() == low]

    wanted_id = int(key.lstrip("#")) if re.fullmatch(r"#?\d+", key) else None  # #8345
    matches = [] if key.startswith("#") else named(library)
    if not matches or wanted_id is not None:
        try:
            spoken = await _get("/api/library/books?shelf=spoken_word")
        except Exception:
            spoken = []
        spoken = spoken if isinstance(spoken, list) else []  # anything but a list = no such shelf
        if not matches and not key.startswith("#"):
            matches = named(spoken)
        if wanted_id is not None:
            matches = matches + [b for b in {b.get("id"): b for b in library + spoken}.values()
                                 if b.get("id") == wanted_id and b not in matches]
        elif not matches:
            matches = [b for b in library if low in title(b)] or [b for b in spoken if low in title(b)]
    if not matches:
        return f"No book matches '{book}'."
    if len(matches) > 1:
        names = "; ".join(f"#{b['id']}: {b.get('title')}" + (f" ({b['author']})" if b.get("author") else "")
                          for b in matches[:8])
        return f"'{book}' matches {len(matches)} books, pick one by id, as in '#{matches[0]['id']}': {names}"
    return matches[0]


def _book_start(target: dict, position_seconds: float, from_end_seconds: float) -> float | str:
    """#3713: the requested start in book seconds, -1 for "saved position",
    or a refusal. from_end_seconds is Audible's "17h10m left" read-out."""
    if position_seconds >= 0 and from_end_seconds >= 0:
        return "Give position_seconds OR from_end_seconds, not both."
    if from_end_seconds < 0:
        return position_seconds if position_seconds >= 0 else -1
    duration = float(target.get("duration_seconds") or 0)
    if from_end_seconds > duration:
        return (f"from_end_seconds={from_end_seconds:.0f} is longer than the book "
                f"({duration:.0f} s).")
    return duration - from_end_seconds


_LAST_POSITION_READBACK: dict[int, dict] = {}  # #7836 book id -> owner's row read back after a save


async def _save_book_position(book_id: int, seconds: float) -> str | None:
    """Write the OWNER's saved position (what the phone's Continue resumes
    from). Returns an error message, or None when it saved and the read-back
    matched; the read-back row is kept in _LAST_POSITION_READBACK (#7836)."""
    # #7836: write the OWNER's row (PUT /api/progress saved dj-agent's own row, so Todd's
    # Continue never moved), then read the owner's row back and refuse to claim a save
    # that did not land there. The server derives the chapter from the position.
    from datetime import datetime, timezone  # #7836
    body: dict = {"position_seconds": seconds,  # #7836
                  "client_updated_at": datetime.now(timezone.utc).isoformat()}  # #7836
    try:
        wrote = await _put(f"/api/playback/book-position/{book_id}", body)  # #7836
    except Exception as exc:
        return f"Couldn't save the position: {exc!r}"[:300]
    try:  # #7836
        back = await _get(f"/api/playback/book-position/{book_id}")  # #7836
    except Exception as exc:  # #7836
        return f"Position written but NOT confirmed (the owner's row couldn't be read back): {exc!r}"[:300]  # #7836
    _LAST_POSITION_READBACK[book_id] = back  # #7836 (asg 17205) what the owner's row says now
    landed = back.get("position_seconds")  # #7836
    if type(landed) not in (int, float) or abs(landed - seconds) > 1e-3:  # #7836 exact, not "close"
        return (f"NOT saved for the owner: their position for book {book_id} reads "  # #7836
                f"{landed!r} s, not {seconds:.3f} s.")  # #7836
    if isinstance(wrote, dict) and wrote.get("updated_at") and back.get("updated_at") != wrote.get("updated_at"):  # #7836
        return (f"NOT confirmed: the owner's row for book {book_id} changed after this save "  # #7836
                f"(now {landed!r} s, updated {back.get('updated_at')}).")  # #7836
    return None


def _hms(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{s % 3600 // 60:02d}m{s % 60:02d}s"


@mcp.tool()
async def dj_play_book(book: str, position_seconds: float = -1, from_end_seconds: float = -1,
                       replace_reason: str = "") -> str:
    """Play an audiobook on the active renderer, phone or PC (#2680, #3713),
    resuming where Todd left off on ANY device (the server's saved position,
    which the phone also reads and writes). `book` is a book id or part of its
    title. position_seconds >= 0 starts there instead; from_end_seconds >= 0
    starts that far from the end (Audible's "17h10m left" = 61800). Never both.
    An explicit start is also saved as the book's position first, so a phone
    too old for this command still resumes there when Todd taps Continue.
    Talk-guarded. First one there wins (#7408): refused if another persona
    started something in the last 60 s; replace_reason as on dj_play_now.
    """
    target = await _match_book(book)
    if isinstance(target, str):
        return target
    start = _book_start(target, position_seconds, from_end_seconds)
    if isinstance(start, str):
        return start
    claim_id, refused = await _claim_start("book", str(target.get("title") or target["id"]), replace_reason)  # #7408
    if refused:
        return refused
    payload: dict = {"book_id": target["id"], "playing": True}
    try:  # #7408 a start that sent nothing gives its claim back
        if start >= 0:
            err = await _save_book_position(target["id"], start)
            if err:
                await _release_start(claim_id)
                return err
            payload["position_ms"] = int(start * 1000)
        data = await _enqueue("play_book", payload)
    except BaseException:
        await _release_start(claim_id)
        raise
    if not _was_sent(data):
        await _release_start(claim_id)  # #7408
    if isinstance(data, str):
        return _held_result(data)
    head = await _result(data, 1)
    where = "from the saved position" if start < 0 else f"from {_hms(start)} ({start:.0f} s)"
    out = head + f"Sent '{target.get('title')}' (book {target['id']}) {where} (command #{data.get('id')})."
    if "unknown_type" in head:
        out += (" The player's app is too old for play_book"
                + ("; the position is saved, so Continue on the phone resumes there." if start >= 0
                   else "; Todd can tap Continue on the phone."))
    return out


@mcp.tool()
async def dj_set_book_position(book: str, position_seconds: float = -1, from_end_seconds: float = -1) -> str:
    """Set an audiobook's saved position without playing anything (#3713), so
    the next Continue (phone or PC) or dj_play_book resumes there. `book` is a
    book id or part of its title. Give position_seconds, or from_end_seconds
    (Audible's "time left" read-out), not both.
    """
    target = await _match_book(book)
    if isinstance(target, str):
        return target
    if position_seconds < 0 and from_end_seconds < 0:
        return "Give position_seconds or from_end_seconds."
    start = _book_start(target, position_seconds, from_end_seconds)
    if isinstance(start, str):
        return start
    err = await _save_book_position(target["id"], start)
    if err:
        return err
    back = _LAST_POSITION_READBACK.get(target["id"]) or {}  # #7836 (asg 17205) cite the owner's row, not the write
    return (f"Saved '{target.get('title')}' (book {target['id']}). Read back from {back.get('owner')}'s row: "  # #7836
            f"{_hms(back.get('position_seconds') or 0)} ({(back.get('position_seconds') or 0):.0f} s), "  # #7836
            f"chapter index {back.get('chapter_index')}, updated {back.get('updated_at')} UTC. Nothing is playing.")  # #7836


def _episode_lines(hits: list[dict]) -> str:  # #8026
    out = []
    for i, h in enumerate(hits, 1):
        mins = round(float(h.get("duration_seconds") or 0) / 60)
        length = f"{mins} min" if mins else "length unknown"
        out.append(f"{i}. [{h.get('channel')}] {h.get('title')} ({length}; book {h.get('book_id')}, "
                   f"starts {_hms(float(h.get('start_seconds') or 0))})")
    return "\n".join(out)


@mcp.tool()
async def dj_find_episode(query: str, channel: str = "", play: bool = False, pick: int = 0) -> str:
    """Find (and optionally play) one Scrape-list episode by title words (#8026, #4047).
    Every word of `query` must be in the episode title; `channel` narrows to a channel
    whose name contains it ("rational animations"). Newest first. Lists the hits (1-based).
    play=True starts the episode when exactly one matches, or the one you name with
    pick=N from that list; several matches without a pick are listed and nothing plays.
    Playing goes through dj_play_book at the episode's start, so it is talk-guarded,
    first-one-wins, and honours dj_stop like any other book start.
    """
    q = (query or "").strip()
    if not q:
        return "Give some words from the episode title."
    try:
        hits = await _get("/api/library/scrape/search?" + urlencode({"q": q, "limit": 200}))
    except Exception as exc:
        return f"Couldn't search the Scrape list: {exc!r}"[:300]
    words = (channel or "").lower().split()
    hits = [h for h in hits if all(w in str(h.get("channel", "")).lower() for w in words)]
    if not hits:
        return f"No Scrape-list episode matches '{q}'" + (f" on '{channel}'." if words else ".")
    shown = hits[:10]
    listing = _episode_lines(shown) + (f"\n(+{len(hits) - 10} more, narrow the words)" if len(hits) > 10 else "")
    if not play:
        return f"{len(hits)} episode(s):\n{listing}"
    if pick:
        if not 1 <= pick <= len(shown):
            return f"pick must be 1-{len(shown)}:\n{listing}"
        chosen = shown[pick - 1]
    elif len(hits) == 1:
        chosen = hits[0]
    else:
        return f"{len(hits)} episodes match, so nothing started. Pick one with pick=N:\n{listing}"
    out = await dj_play_book(str(chosen["book_id"]), position_seconds=float(chosen["start_seconds"]))
    return f"Episode: [{chosen.get('channel')}] {chosen.get('title')}\n{out}"


@mcp.tool()
async def dj_scrape_new(max_minutes: float = 0, channel: str = "", limit: int = 10) -> str:
    """Scrape-list episodes the owner has probably not heard, newest first, for an OFFER (#8026).
    max_minutes > 0 keeps only episodes of known length that fit ("40 minutes of laundry");
    `channel` narrows by name. Read-only: this plays and says nothing. To make the offer,
    say it yourself in conversation ("a new Rational Animations, 12 minutes, want it while
    you fold?"); on a yes, dj_find_episode(title words, channel, play=True) starts it.
    'Unheard' is APPROXIMATE: Audiplex keeps one saved spot per channel, not one per
    episode, so jumping around a channel can mislabel episodes either way.
    """
    params = {"limit": max(1, min(int(limit), 100))}
    if max_minutes > 0:
        params["max_minutes"] = max_minutes
    if (channel or "").strip():
        params["channel"] = channel.strip()
    try:
        hits = await _get("/api/library/scrape/new?" + urlencode(params))
    except Exception as exc:
        return f"Couldn't read the Scrape list: {exc!r}"[:300]
    if not hits:
        return "Nothing new on the Scrape list" + (f" that fits {max_minutes:g} minutes." if max_minutes > 0 else ".")
    return (f"{len(hits)} episode(s) past each channel's saved spot (approximate; one spot per channel):\n"
            + _episode_lines(hits))


# ----- Sleep engine (#1728): a second, independent looping layer plus a -----
# ----- fade-out timer on the main player.                               -----
#
# The "bed" is a SEPARATE player on the device (not the queue/session the
# tools above control) so it can loop forever underneath whatever else is
# playing, with its own volume. The "fade" layer is just the EXISTING main
# player (dj_play_now/dj_play_stream) plus a timer that ramps dj_volume to 0
# and pauses it — the bed keeps going. Two fixed layers, matching the actual
# want (a drone bed + one timed thing on top), not a general N-layer mixer.


@mcp.tool()
async def dj_bed_play(url: str, title: str = "Sleep bed", volume: int = 50) -> str:
    """Start (or replace) the continuously-LOOPING sleep-bed layer — a second,
    independent audio stream that plays underneath normal playback and repeats
    forever until dj_bed_stop is called. Does not touch or interrupt the main
    player (audiobook/music/stream) — the two run at once with independent
    volume. url is any HTTP audio URL the device can reach (a catalog stream
    URL, or an external one like Radio Free Luna). volume is 0-100,
    independent of dj_volume (which only affects the main player).
    """
    if not 0 <= volume <= 100:
        return f"volume must be 0-100 (got {volume})."
    data = await _enqueue("bed_play", {"url": url, "title": title, "volume": volume / 100.0})
    return await _acked(data, f"sleep-bed loop '{title}' from {url} at {volume}%")  # #3505


@mcp.tool()
async def dj_bed_stop() -> str:
    """Stop the sleep-bed loop layer started by dj_bed_play. Leaves the main
    player (audiobook/music/stream) untouched."""
    data = await _enqueue("bed_stop", {})
    return await _acked(data, "sleep-bed stop")  # #3505


@mcp.tool()
async def dj_bed_volume(level: int) -> str:
    """Set the sleep-bed loop layer's volume, 0-100 — independent of
    dj_volume, which only affects the main player."""
    if not 0 <= level <= 100:
        return f"level must be 0-100 (got {level})."
    data = await _enqueue("bed_volume", {"volume": level / 100.0})
    return await _acked(data, f"sleep-bed volume {level}%")  # #3505


# #5876: Todd's order is one short eased fade for every sleep entry point. Mirrors
# SleepFade.DEFAULT_FADE_SECONDS in the Android app; the MCP always sends fade_seconds,
# so a 120 here overrode the app's 5 s on every voice-started sleep.
SLEEP_FADE_SECONDS = 5


@mcp.tool()
async def dj_sleep_timer(minutes: float, fade_seconds: int = SLEEP_FADE_SECONDS, bed_fade_to: int | None = None) -> str:
    """Fade out and pause the MAIN player (music, audiobook or stream: whatever
    dj_play_now/dj_play_book/dj_play_stream started) after `minutes`, ramping
    its volume to 0 over the last `fade_seconds`. The sleep-bed loop
    (dj_bed_play) keeps playing underneath, unless bed_fade_to (0-100) is
    given: then the bed ramps UP to that volume over the same window (#3367).

    #3505: this is checked, not fire-and-forget. If the phone's app doesn't
    know sleep_timer (builds before 2026-09-07 answer unknown_type) or doesn't
    answer, the SERVER runs the fade itself (volume steps, then pause, then it
    verifies playing=no); bed_fade_to is not available on that path. Read the
    first line: it says which path is armed. dj_stop_status reports the
    server path's verdict. To stop DJ music at the end of the current song,
    use dj_stop_after_current instead. Cancel with dj_cancel_sleep_timer.
    """
    if minutes <= 0:
        return "minutes must be > 0."
    payload = {"minutes": minutes, "fade_seconds": fade_seconds}
    if bed_fade_to is not None:
        if not 0 <= bed_fade_to <= 100:
            return f"bed_fade_to must be 0-100 (got {bed_fade_to})."
        payload["bed_fade_to"] = bed_fade_to / 100.0
    data = await _enqueue("sleep_timer", payload)
    if isinstance(data, str):
        return f"NOT ARMED: {data}"
    cid = data.get("id")
    ack = await _ack_row(int(cid), ACK_WAIT_S) if cid is not None else None
    if ack is not None and ack.get("ack_status") == "ok":
        into = f", crossfading the bed up to {bed_fade_to}%" if bed_fade_to is not None else ""
        return (f"ARMED on the phone (command #{cid} acked ok): fade out over the last "
                f"{fade_seconds}s of {minutes} min{into}.")
    why = ("no answer in " + f"{ACK_WAIT_S:g}s" if ack is None else
           f"the phone answered {ack.get('ack_status')}"
           + (f": {ack['ack_detail']}" if ack.get("ack_detail") else ""))
    try:
        armed = await _post("/api/playback/scheduled-stop",
                            {"mode": "fade", "minutes": minutes, "fade_seconds": fade_seconds})
    except Exception as e:
        return (f"NOT ARMED: the phone did not take the sleep timer ({why}) and the server "
                f"fallback failed too ({e}). Nothing will stop the music; use dj_pause or "
                "dj_stop_after_current, and tell Todd.")
    old = (" The phone's Audiplex app is too old for sleep_timer; Todd should install "
           "the current build." if ack is not None and ack.get("ack_status") == "unknown_type" else "")
    lost = " bed_fade_to is ignored on this path." if bed_fade_to is not None else ""
    return (f"ARMED on the SERVER (fallback): the phone did not take the sleep timer ({why}).{old} "
            f"The server will fade the main player over the last {fade_seconds}s of {minutes} min, "
            f"pause it and verify it stopped.{lost} Check dj_stop_status afterwards; "
            f"until it says verdict YES, do not tell Todd the music stopped. (job: {armed.get('job')})")


@mcp.tool()
async def dj_cancel_sleep_timer() -> str:
    """Cancel a pending dj_sleep_timer fade-out on the phone AND any server-run
    fallback (#3505), restoring the configured volume. Does not affect the
    sleep-bed loop. Also lifts a stop latch."""
    data = await _enqueue("cancel_sleep_timer", {})
    phone = await _acked(data, "phone sleep-timer cancel")
    try:
        cleared = await _delete("/api/playback/scheduled-stop")
        server = "Server stop cleared." if cleared.get("cleared") else "No server stop was armed."
    except Exception as e:
        server = f"Server stop NOT cleared: {e}"
    return f"{phone}\n{server}"


# ----- #3505: stop after the current song, verified -----


def _describe_stop(stop: dict | None) -> str:
    if not isinstance(stop, dict) or not (stop.get("job") or stop.get("latched")):
        return "No DJ stop is armed and nothing is latched."
    lines = []
    job = stop.get("job") or {}
    if job:
        state = "ARMED" if stop.get("active") else "FINISHED"
        verdict = job.get("verdict")
        head = f"{state} {job.get('mode')} stop"
        if job.get("track_title"):
            head += f" after '{job['track_title']}'"
        if job.get("ends_in_s") is not None:
            head += f", song ends in ~{int(job['ends_in_s'])}s"
        if job.get("fires_in_s") is not None:
            head += f", fade finishes in ~{int(job['fires_in_s'])}s"
        if job.get("trim"):
            head += f" (queue trim: {job['trim']})"
        lines.append(head + ".")
        if verdict == "YES":
            lines.append(f"VERIFIED stopped: {job.get('reason')}.")
        elif verdict == "NO":
            lines.append(f"NOT VERIFIED - the music may still be playing: {job.get('reason')}. "
                         "Tell Todd plainly; try dj_pause.")
        elif verdict == "CANCELLED":
            lines.append(f"Cancelled: {job.get('reason')}.")
        else:
            lines.append("Not done yet: NOT verified. Do not tell Todd it stopped until "
                         "dj_stop_status says VERIFIED.")
    if stop.get("latched"):
        mins = int((stop.get("latch_expires_in_s") or 0) // 60)
        lines.append(f"STOP LATCH ON ({stop.get('latch_reason')}): dj_queue/dj_play_next are "
                     f"refused for ~{mins} more min. This is deliberate, not a broken queue. "
                     "If Todd asks for music, dj_play_now lifts it (or dj_stop_cancel).")
    return "\n".join(lines)


@mcp.tool()
async def dj_stop_after_current() -> str:
    """Stop the DJ music at the END of the song playing now, and prove it.

    The server trims the rest of the queue, stops the DJ pool, latches against
    refills (dj_queue/dj_play_next are refused until dj_play_now,
    dj_resume or dj_stop_cancel, or 3 h pass), and makes sure the phone
    stops when the song ends: if the phone can't trim (old app build), it
    pauses ~1 s before the end. It then waits for the phone to report
    playing=no. Returns right away with the ETA; call dj_stop_status after the
    song ends for the verdict. Works on every phone build."""
    try:
        armed = await _post("/api/playback/scheduled-stop", {"mode": "after_current"})
    except httpx.HTTPStatusError as e:
        try:
            detail = e.response.json().get("detail")
        except ValueError:
            detail = e.response.text
        return f"NOT ARMED: {detail}"
    except Exception as e:
        return f"NOT ARMED: {e}"
    return "ARMED (not yet verified).\n" + _describe_stop(armed)


@mcp.tool()
async def dj_stop_status() -> str:
    """The verdict of the latest dj_stop_after_current / server sleep-timer
    stop, and whether the stop latch is on. VERIFIED means the phone reported
    playing=no after the stop; anything else is NOT verified."""
    try:
        return _describe_stop(await _get("/api/playback/scheduled-stop"))
    except Exception as e:
        return f"Could not read the stop status: {e}. NOT verified."


@mcp.tool()
async def dj_stop_cancel() -> str:
    """Cancel an armed dj_stop_after_current / server sleep-timer stop and lift
    the stop latch, so dj_queue/dj_play_next work again."""
    try:
        cleared = await _delete("/api/playback/scheduled-stop")
    except Exception as e:
        return f"NOT cancelled: {e}"
    return ("Stop cancelled and latch lifted." if cleared.get("cleared")
            else "Nothing was armed or latched.")


@mcp.tool()
async def dj_stop(reason: str, todd_quote: str) -> str:  # #4011
    """Todd said stop the music. Pauses playback, stops the DJ pool, refuses every
    queued or unacked start, and sets a PERSISTED latch that no persona can clear.
    Only Todd lifts it, with dj_stop_lift and his own words.

    Use this when Todd tells you to stop the DJ or the music, in any words.
    todd_quote is REQUIRED: his exact words. reason is a short note of why.
    A resume, play_now, dj_stop_cancel or a DELETE of the scheduled stop does NOT
    lift it. Nothing else in the Audiplex lifts it either."""
    if not (todd_quote or "").strip():  # #4011
        return "REFUSED: todd_quote is required (Todd's own words)."  # #4011
    try:  # #4011
        data = await _post("/api/playback/stop-latch", {"reason": reason, "todd_quote": todd_quote})  # #4011
    except Exception as e:  # #4011
        return f"NOT STOPPED: {e}. Nothing was latched; tell Todd the stop did not go through."  # #4011
    return (f"Stopped and latched. Refused {data.get('cancelled_starts', 0)} pending start(s). "  # #4011
            "Starts stay refused until Todd lifts it with dj_stop_lift and his words."  # #4011
            + await _paused_book_line())  # #4052


@mcp.tool()
async def dj_stop_lift(todd_quote: str) -> str:  # #4011
    """Lift Todd's DJ stop (dj_stop). Only call this with Todd's OWN words about
    the music, quoted exactly. A stop is never lifted by a timer, a resume, a
    Bluetooth reconnect or a phone auto-play, or because someone else asked."""
    if not (todd_quote or "").strip():  # #4011
        return "REFUSED: todd_quote is required (Todd's own words about the music)."  # #4011
    try:  # #4011
        async with httpx.AsyncClient(timeout=20) as client:  # #4011
            resp = await client.delete(  # #4011
                f"{AUDIPLEX_URL}/api/playback/stop-latch",  # #4011
                headers=_headers(), params={"todd_quote": todd_quote})  # #4011
        resp.raise_for_status()  # #4011
    except Exception as e:  # #4011
        return f"NOT lifted: {e}"  # #4011
    data = resp.json()  # #4011
    return ("Lifted. The DJ may play again on Todd's request." if data.get("lifted")  # #4011
            else "Nothing was latched.")  # #4011


# #3367: the default bed, found by title in the library (any category) so
# dropping Todd's own track into a library root and rescanning switches it over
# with no config edit. First match wins; the generated loop is the fallback.
# AUDIPLEX_SLEEP_BED_URL overrides the lookup outright.
SLEEP_BED_TITLES = (
    "Star Ship Sleeping Quarters",
    "Starship Sleeping Quarters",
    "Sleeping Quarters",
    "Brown Noise - Sleep Loop",
)


async def _default_sleep_bed() -> tuple[str, str] | None:
    """(url, title) of the default sleep bed, or None if none is in the library."""
    env = os.environ.get("AUDIPLEX_SLEEP_BED_URL")
    if env:
        return env, "Sleep bed"
    books = await _get("/api/library/books") or []
    for want in SLEEP_BED_TITLES:
        for b in books:
            if want.lower() in (b.get("title") or "").lower():
                return f"/api/stream/{b['id']}", b["title"]
    return None


@mcp.tool()
async def dj_sleep_start(
    bed_url: str | None = None,
    fade_track_ids: list[int] | None = None,
    fade_stream_url: str | None = None,
    fade_after_minutes: float = 30,
    fade_seconds: int = SLEEP_FADE_SECONDS,  # #5876
    bed_volume: int = 50,
    bed_title: str | None = None,
    bed_mode: str = "crossfade",
) -> str:
    """Sleep mode, in one call. With NO arguments while a book is playing:
    the book keeps playing untouched for 30 min, then fades out over 5 s
    while Todd's brown-noise bed fades in on the same device (phone or PC), and the bed loops
    on all night. That is what "Jarvis, sleep mode" means.

    bed_url: defaults to the brown-noise track found in the library.
    bed_mode: "crossfade" (bed silent until the book fades, then rises) or
    "under" (bed at bed_volume from the start, underneath the book).
    fade_track_ids / fade_stream_url: optionally START something new to fade;
    leave both None to fade whatever is already playing (never restarted or
    re-queued). If nothing is playing and nothing is passed, just the bed
    starts, at bed_volume.
    """
    if bed_mode not in ("crossfade", "under"):
        return f"bed_mode must be 'crossfade' or 'under' (got {bed_mode!r})."
    if not bed_url:
        found = await _default_sleep_bed()
        if not found:
            return ("No sleep bed found: nothing titled like "
                    f"{', '.join(SLEEP_BED_TITLES)} is in the library. Pass bed_url.")
        bed_url, found_title = found
        bed_title = bed_title or found_title
    bed_title = bed_title or "Sleep bed"

    starting = bool(fade_track_ids or fade_stream_url)
    if not starting:
        state = await _get("/api/playback/state") or {}
        # An audiobook reports track=None (it isn't a music track), so a loaded
        # player shows up as playing or as having a duration (#3367).
        fading = bool(state.get("track") or state.get("playing") or state.get("duration_ms"))
    else:
        fading = True
    crossfade = fading and bed_mode == "crossfade"

    notes = [await dj_bed_play(bed_url, bed_title, 0 if crossfade else bed_volume)]
    if fade_track_ids:
        notes.append(await dj_play_now(fade_track_ids))
    elif fade_stream_url:
        notes.append(await dj_play_stream(fade_stream_url))
    if notes[-1].startswith(START_CLAIM_REFUSED):  # #7408 never fade out the start that won
        notes.append("No sleep timer: another agent started something seconds ago.")
        return "\n".join(notes)
    if fading:
        notes.append(await dj_sleep_timer(fade_after_minutes, fade_seconds,
                                          bed_volume if crossfade else None))
    else:
        notes.append("Nothing is playing, so there's no timer: just the bed.")
    return "\n".join(notes)


@mcp.tool()
async def dj_break_brief() -> str:
    """Get everything you need to WRITE a DJ voice break: the current daypart's
    persona directive, the local time, optional weather, and what's playing.

    Read-only — this queues nothing. Use it, write 2-4 sentences of on-air copy
    in the register it describes, then pass that copy to dj_announce. Roughly
    one break per 3-5 songs.
    """
    now = datetime.datetime.now()
    part = dj_persona.time_of_day(now)
    persona = dj_persona.DAYPART_PERSONAS[part]

    lines = [
        f"You are {dj_persona.persona_name()}, on air.",
        f"Daypart: {part} ({persona['name']}) — local time "
        f"{now.strftime('%I:%M %p').lstrip('0')}, {now.strftime('%A')}.",
        "",
        f"Directive: {persona['directive']}",
        "",
        f"Style: {dj_persona.STYLE_RULES}",
    ]

    weather = await dj_persona.weather_line()
    if weather:
        lines += ["", f"Outside right now: {weather}."]

    try:
        state = await _get("/api/playback/state")
    except (PermissionError, httpx.HTTPError):
        state = None
    if state and state.get("track"):
        t = state["track"]
        prev, nxt, later = await _prev_next(state)  # #ride0928: same prev/now/next as the bridge watcher
        lines.append("")
        if prev:
            lines.append(f"Previous: {prev.get('title')} - {prev.get('artist')}")
        lines.append(f"Now playing: {t.get('title')} - {t.get('artist')}")
        if nxt:
            lines.append(f"Next: {nxt.get('title')} - {nxt.get('artist')}")
        if later:
            lines.append("After that: " + "; ".join(f"{i.get('title')} - {i.get('artist')}" for i in later))
        lines += await _pair_note_lines(prev, t, nxt)  # #ride0928
        lines += await dj_toolkit.todd_lines([prev, t, nxt])  # #7230: his stars + loves
        for role, tr in (('Previous', prev), ('Now', t), ('Next', nxt)):  # #3981
            if tr and (tr.get('id') or 0) > 0:  # #3981
                lines.append(f'  {role} loudness: {await _profile_line(tr["id"])}')  # #3981
        ids = [tr["id"] for tr in (t, nxt) if tr and (tr.get("id") or 0) > 0]  # #8201 top facts + lyric hook
        note = await _song_memory(song_context.queue_context, ids, 2, 2) if ids else ""  # #8201
        if note:  # #8201
            lines.append(note.lstrip("\n"))  # #8201
    else:
        lines += ["", "Nothing is playing right now."]

    if not tts_backend.is_configured():
        lines += [
            "",
            "WARNING: no TTS backend is configured, so dj_announce will fail. "
            "Set DJ_TTS_URL to an OpenAI-compatible speech endpoint.",
        ]
    return "\n".join(lines)


def _mmss(seconds: float) -> str:  # #3981
    minutes, secs = divmod(int(round(float(seconds))), 60)  # #3981
    return f"{minutes}:{secs:02d}"  # #3981


async def _profile_line(track_id) -> str:  # #3981
    """One compact line: intro quiet, fade and dips from scripts/measure_profile.py (#7335)."""  # #3981
    try:  # #3981
        data = await _get(f"/api/playback/track-profile/{int(track_id)}")  # #3981
    except Exception:  # #3981
        return "loudness profile: unavailable"  # #3981
    if not data or not data.get("measured"):  # #3981
        return "loudness profile: not measured yet"  # #3981
    prof = data.get("profile") or {}  # #3981
    bits = []  # #3981
    intro, outro = prof.get("intro_quiet_s"), prof.get("outro_fade_s")  # #3981
    if intro is not None and intro >= 1:  # #3981
        bits.append(f"intro quiet {intro:.0f}s")  # #3981
    if outro is not None and outro >= 1:  # #3981
        bits.append(f"fade {outro:.0f}s")  # #3981
    dips = [f"{_mmss(d['start_s'])}-{_mmss(d['end_s'])} (-{d['depth_db']:.0f} dB, {d['kind']}"  # #3981
            + (f", sounds like {d['texture'].replace('_', ' ')}?" if d.get("texture") else "") + ")"  # #3981 heuristic hint
            for d in (data.get("dips") or [])[:2]]  # #3981
    if dips:  # #3981
        bits.append("dips " + "; ".join(dips))  # #3981
    return " · ".join(bits) if bits else "loudness profile: measured, no quiet intro, fade or dips"  # #3981


async def _prev_next(state: dict) -> tuple[dict | None, dict | None, list[dict]]:  # #ride0928
    """(previous, next, the two after next) around the current track.

    Previous = the music item before the current one in the phone's queue,
    else the owner's last play of a different track (/history). DJ voice
    breaks (negative ids) are skipped on both sides.
    """
    queue = [q for q in state.get("queue") or [] if (q.get("id") or 0) > 0]
    idx = state.get("queue_index") or 0
    cur_id = (state.get("track") or {}).get("id")
    before = [q for q in queue if q.get("index", 0) < idx]
    after = [q for q in queue if q.get("index", 0) > idx]
    prev = before[-1] if before else None
    if prev is None:
        try:
            for h in await _get("/api/playback/history?limit=5"):
                if h.get("track_id") != cur_id:
                    prev = {"id": h["track_id"], "title": h.get("title"), "artist": h.get("artist_name")}
                    break
        except Exception:
            pass
    return prev, (after[0] if after else None), after[1:3]


async def _pair_note_lines(prev: dict | None, now: dict | None, nxt: dict | None) -> list[str]:  # #ride0928
    """DJ pair notes for prev->now and now->next (and each track's own notes)."""
    out: list[str] = []
    seen: set[int] = set()
    for a, b in ((prev, now), (now, nxt)):
        if not a or not b or (a.get("id") or 0) <= 0 or (b.get("id") or 0) <= 0:
            continue
        try:
            notes = await _get(f"/api/playback/pair-notes?track_a={a['id']}&track_b={b['id']}&limit=5")
        except Exception:
            continue
        for n in notes:
            if n["id"] in seen or n["note"].startswith(dj_toolkit.LOVE_PREFIX):  # #7230: todd_lines shows it
                continue
            seen.add(n["id"])
            who = f" ({n['persona']})" if n.get("persona") else ""
            about = "this pairing" if n.get("track_b") else f"track {n['track_a']}"
            out.append(f"DJ note on {about}{who}: {n['note']}")
    return ([""] + out) if out else []


@mcp.tool()
async def dj_history(limit: int = 15, since_minutes: float = 0) -> str:
    """What Todd actually PLAYED, newest first (#ride0928): one line per track
    start, from the owner's listening history (not the queue). since_minutes
    limits it to the last N minutes (0 = no limit)."""
    import time
    path = f"/api/playback/history?limit={max(1, min(limit, 200))}"
    if since_minutes > 0:
        path += f"&since={time.time() - since_minutes * 60:.0f}"
    rows = await _get(path)
    if not rows:
        return "No plays on record for that window."
    return "\n".join(
        f"{_fmt_time(r.get('at'))}  {r['track_id']} | {r.get('artist_name') or '?'} - {r.get('title')}"
        for r in rows
    )


@mcp.tool()
async def dj_pair_note(track_a: int, note: str, track_b: int = 0, persona: str = "") -> str:
    """Remember something about a track, or about playing track_a INTO track_b
    (#ride0928). Kept in audiplex.db, so it's there on the next ride, and
    dj_break_brief shows it when that pairing comes up. track_b=0 = a note
    about track_a alone. Examples: "great lift into the climb", "never after
    a ballad", "Todd skips this one past minute 3"."""
    body = {"track_a": track_a, "note": note, "persona": persona or None}
    if track_b:
        body["track_b"] = track_b
    try:
        r = await _post("/api/playback/pair-notes", body)
    except httpx.HTTPStatusError as e:
        return f"Not saved: {e.response.status_code} {e.response.text[:200]}"
    what = f"{track_a} -> {track_b}" if track_b else f"track {track_a}"
    return f"Saved note #{r['id']} on {what}."


@mcp.tool()
async def dj_pair_notes(track_a: int = 0, track_b: int = 0, limit: int = 20) -> str:
    """Read DJ notes (#ride0928). Both ids = that pairing plus each track's own
    notes; track_a alone = every note touching it; neither = the latest."""
    q = [f"limit={max(1, min(limit, 200))}"]
    if track_a:
        q.append(f"track_a={track_a}")
    if track_b:
        q.append(f"track_b={track_b}")
    rows = await _get("/api/playback/pair-notes?" + "&".join(q))
    if not rows:
        return "No DJ notes match."
    return "\n".join(
        f"#{r['id']} {r['track_a']}" + (f" -> {r['track_b']}" if r.get("track_b") else "")
        + f": {r['note']}" + (f" ({r['persona']})" if r.get("persona") else "")
        for r in rows
    )


SONG_TOOL_TIMEOUT_S = 10  # #3984


async def _song_memory(fn, *args, **kw):  # #3984 read-only lookups off the event loop, bounded
    try:  # #3984
        return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kw), SONG_TOOL_TIMEOUT_S)  # #3984
    except Exception as e:  # #3984
        print(f"[song memory] {getattr(fn, '__name__', fn)}: {e!r}", file=sys.stderr, flush=True)  # #3984
        return None  # #3984


@mcp.tool()
async def dj_song_context(track_id: int) -> str:
    """Everything stored about one song, as JSON (#3984): sourced facts (story,
    history, theme, writers, samples - verbatim, each with its source), measured
    bpm/key/energy, Todd's stars / loved / tags, and DJ pair notes. Weave facts
    in; never add to them. His love words are private and never included."""
    ctx = await _song_memory(song_context.context, track_id)  # #3984
    if not ctx:  # #3984
        return f"No song memory for track {track_id} (unknown id, or the notes are unreachable)."  # #3984
    return json.dumps(ctx, ensure_ascii=False, indent=1)  # #3984


@mcp.tool()
async def dj_lyrics(track_id: int, verse: str = "") -> str:
    """Stored lyrics for one song, ON DEMAND only (#8201): answer a question like
    'the verse where they sing about X' (pass verse='X' for just the matching
    stanzas). For your own understanding: on air, quote at most one short line
    (dj_song_context's lyric_hook), never sing or read the lyrics."""
    got = await _song_memory(song_context.lyrics, track_id, verse)  # #8201
    if not got:  # #8201
        return f"No lyrics lookup for track {track_id} (unknown id, or the notes are unreachable)."  # #8201
    if not got.get("found"):  # #8201
        return f"No stored lyrics for {got['title']} - {got['artist']} yet."  # #8201
    return json.dumps(got, ensure_ascii=False, indent=1)  # #8201


@mcp.tool()
async def dj_plays_well_after(track_id: int, n: int = 8, exclude_ids: list[int] | None = None) -> str:
    """'What plays well after this, and why' (#3984): up to n library songs as
    JSON [{track_id, title, artist, score, reasons: [{kind, text, source, url}]}].
    Every reason is stored evidence, never a guess: a DJ pair note, a shared
    songwriter, a sample/cover link, a shared theme (with the matched phrase),
    a shared tag or bucket, compatible measured key+tempo, close energy, or the
    same release year. A pair note like 'never after X' vetoes the pairing.
    Banned songs, repeats from the last 12 h, and exclude_ids are left out.
    Empty = no stored link (then pick by ear, not by invention)."""
    picks = await _song_memory(song_context.after, track_id, max(1, min(n, 25)), exclude_ids or ())  # #3984
    if not picks:  # #3984
        return f"No stored links from track {track_id}."  # #3984
    return json.dumps(picks, ensure_ascii=False, indent=1)  # #3984


@mcp.tool()
async def dj_theme_songs(query: str, n: int = 25) -> str:
    """Songs in the library about a theme (#3984): 'war', 'hope', 'robots',
    'trains'... JSON [{track_id, title, artist, why: {kind, text, source, url}}].
    Matches Todd's tags first, then bucket names, then the sourced song notes,
    then the stored lyrics (whole-word; why quotes one short line, #10124).
    THE tool for a theme mix (Halloween, rain...): dj_search reads titles only.
    One entry per song; banned songs left out."""
    hits = await _song_memory(song_context.theme, query, max(1, min(n, 100)))  # #3984
    if not hits:  # #3984
        return f"No library songs found for theme {query!r}."  # #3984
    return json.dumps(hits, ensure_ascii=False, indent=1)  # #3984


WHAT_WAS_THAT_RECENT_S = 45  # #3912: this early into a song, "what was that?" means the last one


@mcp.tool()
async def dj_what_was_that(which: str = "auto", scope: str = "track") -> str:
    """Todd asked "what was that?" (#3912). Names the song and makes the DJ
    call it out (artist + title) the next 3 times it plays, until he knows it.
    which: 'last' (the song before this one), 'now', or 'auto' (= last if the
    current song started under 45 s ago, else now). scope: 'track' or 'artist'
    (name every song by that artist for the next 3 plays). Say the answer to Todd."""
    state = await _get("/api/playback/state")
    now = state.get("track") if (state.get("track") or {}).get("id", 0) > 0 else None
    prev, _, _ = await _prev_next(state)
    if which == "auto":
        which = "last" if prev and ((state.get("position_ms") or 0) / 1000 < WHAT_WAS_THAT_RECENT_S or not now) else "now"
    pick = prev if which == "last" else now
    if not pick or not pick.get("id"):
        return f"Nothing to name: no {'previous' if which == 'last' else 'current'} song."
    try:
        r = await _post("/api/playback/callouts/exception", {"track_id": pick["id"], "scope": scope})
    except httpx.HTTPStatusError as e:
        return f"Couldn't record it: {e.response.status_code} {e.response.text[:200]}"
    t = r["track"]
    said = f"'{t['title']}' by {t['artist']}" if t.get("artist") else f"'{t['title']}'"
    who = f"every {t['artist']} song" if scope == "artist" else "it"
    out = [f"{'That was' if which == 'last' else 'This is'} {said} (track {t['id']}).",
           f"The DJ will name {who} the next {r['exception']['remaining']} times it plays."]
    if which == "last" and now:
        out.append(f"Playing now: '{now.get('title')}' by {now.get('artist')}.")
    return "\n".join(out)


@mcp.tool()
async def dj_callouts(source: str = "", mode: str = "") -> str:
    """Which songs the DJ names on a bridge (#3912). Whole-album folders are
    called out (deep cuts); Todd's faster/slower picks, hit countdowns and
    compilations stay quiet. No args = show the current pool lanes with their
    setting and any "what was that?" exceptions. source + mode sets one lane:
    source = part of a lane label from dj_pool_status, mode = 'callout',
    'silent' or 'auto' (back to the folder default)."""
    info = await _get("/api/playback/callouts")
    pool = await _get("/api/playback/pool")
    lanes = [ln["label"] for ln in pool.get("lanes") or []]
    if not source:
        out = ["DJ call-outs (#3912): whole albums are named, Todd's picks/hits stay quiet."]
        for ln in lanes:
            out.append(f"- {ln}: {info['sources'].get(ln, 'auto (by folder)')}")
        for ln, m in info["sources"].items():
            if ln not in lanes:
                out.append(f"- {ln}: {m} (not in the current pool)")
        if not lanes and not info["sources"]:
            out.append("No pool lanes and no per-source settings.")
        for ex in info["exceptions"]:
            out.append(f"Asked about ({ex['scope']}): {ex['label']} - named {ex['remaining']} more time(s).")
        return "\n".join(out)
    known = list(dict.fromkeys(lanes + list(info["sources"])))
    hits = [ln for ln in known if ln.lower() == source.lower()] or [ln for ln in known if source.lower() in ln.lower()]
    if len(hits) != 1:
        return (f"REFUSED: '{source}' matches {len(hits)} lane(s)"
                + (": " + "; ".join(hits) if hits else "") + ". Lanes: " + ("; ".join(known) or "none"))
    try:
        r = await _put("/api/playback/callouts/source", {"source": hits[0], "mode": mode})
    except httpx.HTTPStatusError as e:
        return f"REFUSED: {e.response.text[:200]}"
    return f"{hits[0]}: {r['mode']}."


@mcp.tool()
async def dj_set_kind(kind: str, track_ids: list[int] | None = None, folder: str = "") -> str:
    """Mark tracks as music | podcast | clip | ambient (#ride0928). Only 'music'
    goes into dj_mix and the rolling pool, so a podcast or a rain-sounds bed
    never lands mid-ride. folder = every track under that path."""
    body: dict = {"kind": kind}
    if track_ids:
        body["track_ids"] = track_ids
    if folder:
        body["folder"] = folder
    try:
        r = await _put("/api/playback/content-kind", body)
    except httpx.HTTPStatusError as e:
        return f"Not changed: {e.response.status_code} {e.response.text[:200]}"
    return f"Set {r['updated']} track(s) to {r['kind']}."


@mcp.tool()
async def dj_folder(path: str, action: str = "shuffle", recursive: bool = True, name: str = "") -> str:
    """Do something with a whole folder in one call (#ride0928).

    path:      a folder path as dj_library shows it.
    action:    'shuffle' = a balanced dj_mix of the folder (re-plans what's to
               come, never interrupts the current song); 'queue' = append in
               folder order; 'playlist' = save it as a playlist in Todd's
               library (name defaults to the folder name).
    recursive: include subfolders (default) or only the folder's own files.
    """
    if action == "shuffle":
        return await dj_mix(sources=[{"kind": "folder", "query": path, "recursive": recursive}])
    try:
        label, tracks = await _resolve_source("folder", path, recursive=recursive)
    except (PermissionError, LookupError, httpx.HTTPStatusError) as e:
        return f"Couldn't read folder '{path}': {e}"
    ids = [int(t["id"]) for t in tracks]
    if not ids:
        return f"{label} has no tracks."
    if action == "queue":
        data = await _enqueue("queue", {"track_ids": ids})
        if isinstance(data, str):
            return _held_result(data)
        return await _result(data, len(ids)) + f"Queued {_sent_count(data, len(ids))} track(s) from {label}." + _missing_note(data)
    if action == "playlist":
        title = name or path.replace("\\", "/").rstrip("/").split("/")[-1] or "Folder"
        pl = await _post("/api/playback/playlists", {"name": title, "track_ids": ids})
        return f"Saved playlist '{pl['name']}' (#{pl['id']}) with {pl['track_count']} track(s) from {label}."
    return f"Unknown action '{action}'. Use 'shuffle', 'queue' or 'playlist'."


@mcp.tool()
async def dj_outro(text: str, agent: str = "") -> str:
    """End the ride well (#ride0928, server half #5515): after the CURRENT song
    ends, play your spoken outro, then pause. Never cuts a song. Write the copy
    like a break (no markdown; every character is spoken). Needs music playing.
    Cancel with dj_outro_cancel."""
    text = (text or "").strip()
    if not text:
        return "No text given; nothing armed."
    title = f"Ride outro · {agent}" if agent else "Ride outro"
    clip = await _render_clip(text, title)
    if isinstance(clip, str):
        return clip
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{AUDIPLEX_URL}/api/playback/pool/outro", headers=_headers(),
            json={"clip_id": clip["clip_id"], "duration_seconds": clip.get("duration_seconds"),
                  "title": title, "agent": agent or None, "say": text},
        )
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code >= 400 or not body.get("armed"):
        return f"Outro NOT armed: {body.get('reason') or body.get('detail') or resp.status_code}."
    return (f"Outro armed: plays after the current song (clip #{clip['clip_id']}), then the player "
            "pauses. dj_pool_status shows it; dj_outro_cancel disarms."
            + await _paused_book_line())  # #4052


@mcp.tool()
async def dj_outro_cancel() -> str:
    """Disarm a pending ride-end outro (#ride0928). Music keeps going."""
    r = await _delete("/api/playback/pool/outro")
    return "Outro disarmed." if r.get("disarmed") else "No outro was armed."


@mcp.tool()
async def dj_cooldown() -> str:
    """What Todd heard recently enough that a pick would repeat it (#ride0928:
    the /cooldown read had no tool). Same windows dj_check_picks uses."""
    c = await _get("/api/playback/cooldown")
    plays = c.get("recent_plays") or c.get("recent") or []
    head = (f"Cooldown: same recording {c.get('recording_cooldown_minutes', '?')} min, "
            f"same song {c.get('work_cooldown_minutes', '?')} min.")
    if not plays:
        return head + " Nothing inside the window."
    return head + "\n" + "\n".join(
        f"  {p.get('track_id')} | {p.get('artist_name') or ''} - {p.get('title') or ''}".rstrip(" -")
        for p in plays[:30])


async def _put(path: str, body: dict):  # #ride0928
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.put(f"{AUDIPLEX_URL}{path}", headers=_headers(), json=body)
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()


SPEECH_GATE_WAIT_SECONDS = 20  # #2858
def _default_speech_state_file() -> str:  # #ride0928 #5457
    return audiplex_paths.pantheon("data", "runtime", "speech_state.json")


def _speech_state_path() -> Path:  # #ride0928
    return Path(os.environ.get("DJ_SPEECH_STATE_FILE") or _default_speech_state_file())  # #5457


def _todd_talking(claim: bool = False) -> str:  # #ride0928: one guard for every audio start
    """'talking', 'clear', 'missing' or 'unreadable', from Pantheon's speech state.

    Merges #2858's _someone_talking and #5463's _speech_busy. Any truthy
    stt_active / composing is Todd talking or typing; claim=True
    also counts a persona holding the speaking claim (a clip playing).
    'missing' = no Pantheon on this box, so no talk signal exists; 'unreadable'
    = the file is there but broken, which callers treat as talking (fail closed).
    """
    path = _speech_state_path()
    if not path.exists():
        return "missing"
    for attempt in range(2):  # a read can land mid-write; one retry
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            if attempt:
                return "unreadable"
            import time
            time.sleep(0.05)
    if not isinstance(state, dict):
        return "unreadable"
    # #7028: talk_active is the Talk latch, not speech; #7029: Pantheon's one verdict
    # (todd_talking key) decides, via talk_verdict, with a stale file never talking.
    import talk_verdict  # #7029 repo root, on sys.path beside audiplex_paths
    if talk_verdict.is_talking(state):  # #7029
        return "talking"
    if claim and talk_verdict.is_fresh(state) and state.get("current_claim_holder"):  # #5463 a clip on air; #7029 never from a dead writer
        return "talking"
    return "clear"


def _someone_talking() -> bool:  # #2858
    """True while Todd is talking or typing (or the state can't be read)."""
    return _todd_talking() in ("talking", "unreadable")


async def _render_clip(
    text: str, title: str, fallback_kind: str | None = None, fallback_key: str | None = None
) -> dict | str:
    """Synthesize `text` in the DJ voice and upload it to /api/dj/clips.
    The one render path for dj_announce and pre-rendered cue patter (#5480).
    Returns the upload's JSON ({clip_id, url, duration_seconds}) or an error string.

    #3917: with a fallback_kind, a FAILED render (not an unconfigured one) uploads
    the matching pre-rendered bank clip instead; the result then carries
    "fallback": <bank clip id>. A bank miss returns today's failure string."""
    try:
        clip_path = await tts_backend.synthesize(text)
    except tts_backend.TtsNotConfigured as e:
        return f"TTS is not configured: {e}"
    except tts_backend.TtsFailed as e:
        failure = f"Speech synthesis failed: {e}"
        bank = dj_clip_bank.fallback_clip(fallback_kind, fallback_key) if fallback_kind else None
        if bank is None:
            return failure
        clip = await _upload_clip(Path(bank[1]), title, delete=False)
        if isinstance(clip, dict):
            clip["fallback"] = bank[0]
        return clip
    return await _upload_clip(clip_path, title, delete=True)


async def _upload_clip(clip_path: Path, title: str, delete: bool) -> dict | str:
    """POST an audio file to /api/dj/clips. A bank clip (#3917) is never deleted."""
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            with open(clip_path, "rb") as fh:
                resp = await client.post(
                    f"{AUDIPLEX_URL}/api/dj/clips",
                    headers=_headers(),
                    files={"file": (clip_path.name, fh, "application/octet-stream")},
                    data={"title": title},
                )
        if resp.status_code == 401:
            return "Auth failed (401) uploading the clip. Check AUDIPLEX_TOKEN."
        if resp.status_code >= 400:
            return f"Clip upload failed ({resp.status_code}): {resp.text[:300]}"
        return resp.json()
    except httpx.HTTPError as e:
        return f"Clip upload failed: {e}"
    finally:
        if delete:
            clip_path.unlink(missing_ok=True)


@mcp.tool()
async def dj_announce(
    text: str,
    mode: str = "next",
    title: str = "DJ break",
    fallback_kind: str = dj_clip_bank.DEFAULT_KIND,
    artist: str | None = None,
    for_track: int | None = None,  # #5648 at_end only
    expect_next: int | None = None,  # #5648
    agent: str | None = None,  # #5648
    delivery: str = "insert",  # #5648 at_end only: 'insert' (gap clip) or 'over' (over-music hook)
) -> str:
    """Speak a DJ voice break on the device: synthesizes YOUR copy to audio,
    uploads it, and drops it into the queue.

    text:  the on-air copy to speak. Write it yourself with dj_break_brief
           first — every character is synthesized, so no markdown, emoji, or
           bracketed stage directions.
    mode:  'next' (default — plays after the current song finishes, which is
           how a real DJ break lands), 'now' (interrupt and speak
           immediately), or 'at_end' (#5648: the server renders it AHEAD,
           retries a failed render while the song plays, and slots it in
           ~15 s before the end; call it early in the song). at_end returns
           at once; the render happens on the server.
    title: label shown in the queue (default "DJ break").
    fallback_kind: if live TTS fails, the pre-rendered bank clip to play
           instead (#3917): dj_next (default), dj_back, dj_station, dj_more,
           ride_warmup / ride_climb / ride_cooldown, bucket_<slug>, or
           that_was with artist=. Your copy is never approximated: the bank
           clip is a stock line, and if there is none, nothing is queued.
    artist: the artist for fallback_kind='that_was' (unknown -> generic line).
    for_track / expect_next / agent: at_end only (#5648). for_track is the song the
           break follows (default: the one playing; refused if it is not);
           expect_next is the song it leads into (default: the queued next
           one) and a change by the end drops the break.
    delivery: at_end only (#5648). 'insert' (default) drops the clip into the queue
           at the song's end; 'over' hands it to the over-music hook at T-30 s
           (with a live say fallback, never a pause).
    """
    if mode not in ("next", "now", "at_end"):  # #5648
        return f"Unknown mode '{mode}'. Use 'next', 'now' or 'at_end'."
    text = (text or "").strip()
    if not text:
        return "No text given; nothing to announce."
    muted = _mute_hold("announce")  # #3493: before the talk wait and the TTS render
    if muted:
        return muted
    if mode == "at_end":  # #5648: the server gates each try on speech, so no talk wait here
        if delivery not in ("insert", "over"):  # #5648
            return f"Unknown delivery '{delivery}'. Use 'insert' or 'over'."
        return await _prepare_at_end(text, title, fallback_kind, artist, for_track, expect_next, agent, delivery)

    # #2858: never start a break while Todd is talking. Checked at queue
    # time only; a 'next' break still plays whenever the current song ends.
    for _ in range(SPEECH_GATE_WAIT_SECONDS):
        if not _someone_talking():
            break
        await asyncio.sleep(1)
    else:
        return "Todd is talking, so no break was queued. Try again in a moment."

    clip = await _render_clip(text, title, fallback_kind, artist)  # #3917: gates above run first
    if isinstance(clip, str):
        return clip

    data = await _enqueue(
        "announce",
        {
            "clip_id": clip["clip_id"],
            "clip_url": clip["url"],
            "title": title,
            "duration_seconds": clip.get("duration_seconds"),
            "mode": mode,
        },
    )
    if isinstance(data, str):
        return data
    if mode == "now":  # #5451 only an intro that plays BEFORE the music counts; 'next' waits behind a loaded song (Codex)
        _last_dj_announce["at"] = time.time()  # #5451 an intro on the music path counts for the #3249 gate
    secs = clip.get("duration_seconds")
    length = f"{secs:.1f}s" if isinstance(secs, (int, float)) else "unknown length"
    when = "after the current track" if mode == "next" else "immediately"
    return (
        f"Queued a {length} voice break to play {when} "
        f"(clip #{clip['clip_id']}, command #{data.get('id')}, "
        f"{data.get('pending')} pending)"
        + (f" (pre-rendered fallback: {clip['fallback']}, Athena voice unavailable)." if clip.get("fallback") else ".")
    )


async def _prepare_at_end(text, title, fallback_kind, artist, for_track, expect_next, agent,
                          delivery="insert") -> str:  # #5648
    """#5648: hand the line to the server's ahead-of-time render (dj_prepare)."""
    body = {"say": text, "title": title, "fallback_kind": fallback_kind, "artist": artist,  # #5648
            "for_track": for_track, "expect_next": expect_next, "agent": agent, "delivery": delivery}  # #5648
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(f"{AUDIPLEX_URL}/api/playback/pool/prepared", headers=_headers(),
                                     json={k: v for k, v in body.items() if v is not None})
    except httpx.HTTPError as e:
        return f"Could not reach Audiplex to prepare the break: {e}"
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code == 409:
        return f"No break prepared: {data.get('reason') or resp.text[:200]}"
    if resp.status_code >= 400:
        return f"Prepare failed ({resp.status_code}): {resp.text[:300]}"
    ends = data.get("song_ends_in_s")
    when = f"about {ends:.0f}s from now" if isinstance(ends, (int, float)) else "at the song's end"
    return (f"Prepared break {data.get('id')} for track {data.get('for_track')}: rendering now, "
            f"retrying if it fails, slotting in {when}"
            + (f" (replaced {', '.join(data['replaced'])})" if data.get("replaced") else "") + ".")


@mcp.tool()
async def dj_patter(
    on: bool | None = None, every_min: int | None = None, every_max: int | None = None,
    public: bool | None = None, until: str | None = None,
) -> str:
    """Turn DJ patter on or off ("DJ patter on/off"). #2858

    While on, the dj_bridge_watcher invites a persona (Jarvis, Karen, Orolo in
    rotation) to speak a short bridge early in the new song, on every
    every_min-every_max music track changes (default 2-3). Takes effect on
    the watcher's next 2 s tick; nothing is restarted and no music is touched.
    on=None keeps the current on/off.

    public / until (#5762): public (party) DJ mode, where only the DJ voice's fixed
    "That was X. Cheers." callout plays, never a persona. It ends by itself at
    `until` ("HH:MM" today, or an ISO time; default 23:59 tonight), or when the
    pool stops. public=False ends it now.
    """
    settings = dj_bridge_watcher.load_settings()
    if on is not None:
        settings["on"] = bool(on)
    if public is False:  # #5762
        settings.pop("public", None)
        settings.pop("public_until", None)
    elif public or until:  # #5762
        try:
            ends = _public_until(until)
        except ValueError:
            return f"ERROR: until must be HH:MM or an ISO time, not {until!r}. Nothing changed."
        raw = _patter_raw()
        settings.update(public=True, public_until=ends.isoformat(timespec="minutes"),
                        voice=settings.get("voice") or raw.get("voice") or "chris")
    if every_min is not None:
        settings["every_min"] = max(1, int(every_min))
    if every_max is not None:
        settings["every_max"] = int(every_max)
    settings["every_max"] = max(settings["every_min"], settings["every_max"])
    dj_bridge_watcher.write_settings(settings)
    state = "on" if settings["on"] else "off"
    mode = (f"public until {settings['public_until'][11:16]}" if settings.get("public")
            else "private")  # #5762
    return (
        f"DJ patter {state} (a bridge every {settings['every_min']}-"
        f"{settings['every_max']} track changes), mode: {mode}. The watcher process must be "
        "running (launch-dj-bridge-hidden.vbs)."
    )


def _patter_raw() -> dict:  # #5762 the file as written (load_settings drops a private voice)
    try:
        raw = json.loads(dj_bridge_watcher.patter_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _public_until(until: str | None, now: datetime.datetime | None = None) -> datetime.datetime:  # #5762
    now = now or datetime.datetime.now().astimezone()
    if not until:
        return dj_bridge_watcher.end_of_today(now)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", until.strip())
    if m:
        ends = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        return ends if ends > now else ends + datetime.timedelta(days=1)
    ends = datetime.datetime.fromisoformat(until.strip())
    return ends if ends.tzinfo else ends.astimezone()


async def _get(path: str):
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(f"{AUDIPLEX_URL}{path}", headers=_headers())
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()


async def _post(path: str, body: dict):
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{AUDIPLEX_URL}{path}", headers=_headers(), json=body
        )
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()


async def _delete(path: str):
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.delete(
            f"{AUDIPLEX_URL}{path}", headers=_headers()
        )
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()


async def _delete_json(path: str, body: dict):  # #2806: DELETE with a body
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.request(
            "DELETE", f"{AUDIPLEX_URL}{path}", headers=_headers(), json=body
        )
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()


async def _patch(path: str, body: dict):  # #5495
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.patch(
            f"{AUDIPLEX_URL}{path}", headers=_headers(), json=body
        )
    if resp.status_code == 401:
        raise PermissionError("Auth failed (401). Check AUDIPLEX_TOKEN.")
    resp.raise_for_status()
    return resp.json()

def _describe_suppression(item: dict) -> str:
    label = f"{item.get('artist_name') or ''} - {item.get('title') or ''}".strip(" -")
    return f"    {label or ('track ' + str(item['track_id']))} — {item['detail']}"


SONG_CONTEXT_TIMEOUT_S = 1.5  # #3984 a slow notes DB can never delay a queue call by more than this


async def _song_context_note(data, track_ids) -> str:  # #3984
    """The queue-time hook: sourced notes for what was ACTUALLY queued, so the DJ
    gets each song's story without having to ask. '' when nothing was queued,
    the queue guard dropped any of it (we can't tell which), or anything is slow
    or wrong - this never blocks or breaks the queue call it rides on."""
    try:  # #3984
        if not isinstance(data, dict) or not data.get("id"):  # #3984 held/stopped/refused: nothing queued
            return ""  # #3984
        dropped = {int(t) for t in data.get("dropped_missing") or []}  # #3984
        ids = [int(t) for t in track_ids if int(t) not in dropped]  # #3984
        kept = data.get("kept")  # #3984
        if not ids or (kept is not None and kept != len(ids)):  # #3984
            return ""  # #3984
        return await asyncio.wait_for(asyncio.to_thread(song_context.queue_context, ids),  # #3984
                                      SONG_CONTEXT_TIMEOUT_S)  # #3984
    except Exception as e:  # #3984 includes the timeout
        print(f"[song context] skipped: {e!r}", file=sys.stderr, flush=True)  # #3984
        return ""  # #3984


async def _repeat_note(track_ids: list[int]) -> str:
    """Advisory line for a queueing command: did this just play? (#948)

    Deliberately does NOT filter. An explicit request is an explicit request —
    when Todd asks for a song by name he gets that song. This only appends a
    note, so a repeat is visible rather than silent, and a failure to reach the
    cooldown read can never stop a command from being sent.
    """
    try:
        verdict = await _post("/api/playback/candidates/filter", {"track_ids": track_ids})
    except Exception:
        return ""
    suppressed = verdict.get("suppressed") or []
    if not suppressed:
        return ""
    lines = [
        "",
        f"  Heads-up: {len(suppressed)} of these played recently (queued anyway):",
    ]
    lines.extend(_describe_suppression(s) for s in suppressed)
    return "\n".join(lines)


def _best_match(items: list[dict], name_key: str, q: str) -> dict | None:
    """Pick the best name match: exact > startswith > substring (all
    case-insensitive). Returns None if nothing contains the query."""
    ql = q.strip().lower()
    exact = [x for x in items if (x.get(name_key) or "").lower() == ql]
    if exact:
        return exact[0]
    starts = [x for x in items if (x.get(name_key) or "").lower().startswith(ql)]
    if starts:
        return starts[0]
    contains = [x for x in items if ql in (x.get(name_key) or "").lower()]
    return contains[0] if contains else None


_MODE_CMD = {"now": "play_now", "queue": "queue", "next": "play_next"}


async def _match_folders(query: str, max_depth: int = 8) -> list[str]:  # #5473
    """Topmost indexed folders whose path contains `query` (case-insensitive).

    Walks the folder tree from the music roots; a match's subfolders are not
    listed separately (the recursive folder read already includes them).
    """
    try:  # #3910: one server-side pass; the walk below is for a pre-#3910 server
        return await _get(f"/api/music/folders/match?q={quote(query.strip(), safe='')}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404:
            raise
    ql = query.strip().lower().replace("\\", "/")
    found: list[str] = []
    frontier = [n["path"] for n in (await _get("/api/music/folders")).get("folders") or []]
    for _ in range(max_depth):
        nxt: list[str] = []
        for path in frontier:
            if ql and ql in path.lower():
                found.append(path)
                continue
            try:
                listing = await _get(f"/api/music/folders?path={quote(path, safe='')}")
            except httpx.HTTPStatusError:
                continue
            nxt.extend(n["path"] for n in listing.get("folders") or [])
        if not nxt:
            break
        frontier = nxt
    return found


async def _resolve_source(kind: str, query: str, recursive: bool = True) -> tuple[str, list[dict]]:
    """Resolve one (kind, query) to (label, tracks) over the catalog API.

    Shared by dj_queue_by and dj_mix. Raises LookupError with a sayable
    message when nothing matches, PermissionError on a 401.
    """
    if kind == "artist":
        artists = await _get("/api/music/artists")
        m = _best_match(artists, "name", query)
        if not m:
            raise LookupError(f"No artist matching '{query}'.")
        label = f"artist '{m['name']}'"
        tracks = await _get(f"/api/music/artists/{m['id']}/tracks")
    elif kind == "album":
        albums = await _get("/api/music/albums")
        m = _best_match(albums, "title", query)
        if not m:
            raise LookupError(f"No album matching '{query}'.")
        artist = m.get("artist_name")
        label = f"album '{m['title']}'" + (f" by {artist}" if artist else "")
        detail = await _get(f"/api/music/albums/{m['id']}")
        tracks = detail.get("tracks", [])
    elif kind == "genre":
        genres = await _get("/api/music/genres")
        m = _best_match(genres, "name", query)
        if not m:
            raise LookupError(f"No genre matching '{query}'.")
        label = f"genre '{m['name']}'"
        tracks = await _get(f"/api/music/genres/{quote(m['name'], safe='')}/tracks")
    elif kind == "playlist":
        playlists = await _get("/api/playback/playlists")
        m = _best_match(playlists, "name", query)
        if not m:
            raise LookupError(f"No playlist matching '{query}'.")
        label = f"playlist '{m['name']}'"
        detail = await _get(f"/api/playback/playlists/{m['id']}")
        tracks = detail.get("tracks", [])
    elif kind == "folder" and not recursive:  # #5473: loose files only, no subfolders
        try:
            listing = await _get(f"/api/music/folders?path={quote(query, safe='')}")
        except httpx.HTTPStatusError:
            listing = {}
        tracks = []
        for album in listing.get("albums") or []:
            tracks.extend((await _get(f"/api/music/albums/{album['id']}")).get("tracks", []))
        label = f"loose files in '{query}'"
    elif kind == "folder":
        tracks = await _get(f"/api/music/folders/tracks?path={quote(query, safe='')}")
        label = f"folder '{query}'"
    elif kind == "folder_match":  # #5473: every indexed folder whose path contains query
        paths = await _match_folders(query)
        tracks, seen = [], set()
        for path in paths:
            for t in await _get(f"/api/music/folders/tracks?path={quote(path, safe='')}"):
                if t["id"] not in seen:
                    seen.add(t["id"])
                    tracks.append(t)
        label = f"folders matching '{query}' ({len(paths)} folder(s))"
    elif kind == "favorites":
        favorites = await _get("/api/playback/favorites?entity_type=track")
        label = "favorite tracks"
        track_ids_str = [f["entity_key"] for f in favorites]
        tracks = [{"id": int(tid)} for tid in track_ids_str if tid.isdigit()]
    elif kind == "bucket":  # #5518: a themed bucket (audiplex_mcp/buckets.py) as a source
        from audiplex_mcp import buckets  # #5518
        try:  # #5518
            b = buckets.find_bucket(query)  # #5518
        except ValueError as e:  # #5518: ambiguous name
            raise LookupError(str(e)) from None  # #5518
        if not b:  # #5518
            raise LookupError(f"No bucket matching '{query}'.")  # #5518
        label = f"bucket '{b['name']}'"  # #5518
        tracks = [{"id": t["track_id"], "path": t["path"]} for t in b["tracks"]]  # #5518
    elif kind == "search":  # #2806: every music track whose title/artist has all the words
        terms = query.lower().split()
        if not terms:
            raise LookupError("A 'search' source needs words to match.")
        tracks = [t for t in await _all_music_tracks() if not _is_longform(t) and all(
            w in f"{t.get('title') or ''} {t.get('artist_name') or ''}".lower() for w in terms)]
        label = f"search '{query}'"
    elif kind == "tag":  # #2806: every track a DJ tagged with this mood/vibe
        rows = await _get(f"/api/playback/tags/{quote(query.strip(), safe='')}")
        if not rows:
            raise LookupError(f"No tracks tagged '{query}'. dj_tags() lists the tags.")
        label, tracks = f"tag '{query}'", [{"id": r["track_id"]} for r in rows]
    elif kind == "rated":  # #3576: Todd's own stars, at least N (default 4)
        try:
            floor = float(query.strip() or 4)
        except ValueError:
            raise LookupError("A 'rated' source needs a minimum star count, e.g. '4'.") from None
        rows = [r for r in await _get("/api/playback/ratings") if r.get("stars", r["rating"]) >= floor]  # #6117
        if not rows:
            raise LookupError(f"Nothing rated {floor:g}+ stars yet. dj_star() sets them.")
        import random  # #7335: ratings order would lay five-stars back to back
        random.shuffle(rows)  # #7335: queue_guard spaces them; the shuffle keeps the lanes honest
        label, tracks = f"rated {floor:g}+ stars", [{"id": r["track_id"]} for r in rows]
    elif kind == "tracks":  # #2806: explicit ids, "12, 34 56"
        ids = [int(x) for x in re.findall(r"\d+", query)]
        if not ids:
            raise LookupError("A 'tracks' source needs track ids in query, e.g. '12, 34'.")
        label, tracks = f"{len(ids)} track id(s)", [{"id": i} for i in ids]
    else:
        raise LookupError(
            f"Unknown kind '{kind}'. Use 'artist', 'album', 'genre', 'folder', "  # #5473 #5518 #2806
            "'folder_match', 'playlist', 'favorites', 'bucket', 'search', 'tag', 'rated', or 'tracks'."  # #3576
        )
    return label, tracks


@mcp.tool()
async def dj_queue_by(
    query: str,
    kind: str = "artist",
    mode: str = "queue",
    limit: int = 100,
) -> str:
    """Resolve a NAME to tracks and play/queue them — no need to look up IDs.

    query: the name to match (case-insensitive: exact > prefix > substring).
           Ignored for kind='favorites' (there's exactly one favorites list).
    kind:  'artist' | 'album' | 'genre' | 'folder' | 'playlist' | 'favorites'.
           For 'folder', query is a folder PATH as returned by dj_library —
           this is the one that works on an untagged library, where the
           artist/genre axes are empty. playlist/favorites resolve against the
           configured DJ owner's library (dj_owner_username), not the caller's
           own — the dj-agent service account has none of its own.
    mode:  'now' (replace current & play), 'queue' (append to end, default),
           'next' (insert after the current track).
    limit: max tracks to enqueue (default 100).

    Resolution is done here in the MCP server over the catalog REST API
    (there is no dedicated /search endpoint). Reports which entity it matched.
    """
    cmd_type = _MODE_CMD.get(mode)
    if cmd_type is None:
        return f"Unknown mode '{mode}'. Use 'now', 'queue', or 'next'."
    try:
        label, tracks = await _resolve_source(kind, query)
    except (PermissionError, LookupError) as e:
        return str(e)

    track_ids = [t["id"] for t in tracks][: max(0, limit)]
    if not track_ids:
        return f"Matched {label} but it has no tracks."
    data = await _enqueue(cmd_type, {"track_ids": track_ids})
    if isinstance(data, str):
        return _held_result(data)  # #ride0928
    if _guard_dropped_all(data, len(track_ids)):  # #6854
        return await _result(data, len(track_ids)) + NOTHING_SENT
    verb = {"now": "Sent to play now", "queue": "Queued", "next": "Sent to play next"}[mode]  # #2843
    return await _result(data, len(track_ids)) + (  # #ride0928
        f"{verb} {_sent_count(data, len(track_ids))} track(s) from {label} "
        f"(command #{data.get('id')}, {data.get('pending')} pending)."
    ) + _missing_note(data) + await _song_context_note(data, track_ids)  # #3249 #3984



_TAIL: dict = {"task": None, "status": "none", "detail": ""}  # #6913


async def _send_tail_after_ack(command_id: int, tail: list[int], wait_s: float = 600.0) -> None:  # #6913
    """Append a mix/pool tail once its replace_upcoming is acked ok. Before this
    a slow ack (>12 s) meant the tail was never sent at all."""
    ack = await _await_ack(command_id, timeout=wait_s)
    if ack is None:
        _TAIL.update(status="aborted", detail=f"no ack for #{command_id} in {wait_s:g}s; {len(tail)} not sent")
    elif ack.get("ack_status") != "ok":
        _TAIL.update(status="aborted", detail=f"#{command_id} acked {ack.get('ack_status')}; {len(tail)} not sent")
    else:
        more = await _enqueue("queue", {"track_ids": tail})
        if isinstance(more, str):
            _TAIL.update(status="failed", detail=more)
        else:
            _TAIL.update(status="sent", detail=f"{_sent_count(more, len(tail))} track(s) appended after #{command_id}")
    print(f"[tail] {_TAIL['status']}: {_TAIL['detail']}", file=sys.stderr, flush=True)


async def _replace_upcoming_chunked(ids: list[int]) -> tuple[dict | str, dict | None, str]:  # #6913
    """replace_upcoming with the first chunk; the rest is appended once the
    phone says ok (an unknown_type must not leave stray appends). Returns
    (data, ack, note). A slow ack hands the tail to a background task."""
    first, tail = ids[:QUEUE_CHUNK], ids[QUEUE_CHUNK:]
    data = await _enqueue("replace_upcoming", {"track_ids": first})
    if isinstance(data, str):
        return data, None, ""
    ack = await _await_ack(int(data["id"]))
    if not tail:
        return data, ack, ""
    if ack is None:
        old = _TAIL.get("task")
        if old is not None and not old.done():
            old.cancel()
        _TAIL["task"] = asyncio.create_task(_send_tail_after_ack(int(data["id"]), tail))
        _TAIL.update(status="pending", detail=f"{len(tail)} track(s) wait for #{data['id']}'s ack")
        return data, ack, f" The other {len(tail)} track(s) follow automatically once the phone acks (dj_mix_status)."
    if ack.get("ack_status") == "ok":
        more = await _enqueue("queue", {"track_ids": tail})
        return data, ack, (f" plus {_sent_count(more, len(tail))} appended" if isinstance(more, dict) else "")
    return data, ack, ""


async def _await_ack(command_id: int, timeout: float = 12.0) -> dict | None:
    """The registry row for one command once the device acks it, else None."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            for row in await _get("/api/playback/commands"):
                if row.get("id") == command_id and row.get("ack_status"):
                    return row
        except Exception:
            pass
        await asyncio.sleep(1.0)
    return None


# ----- #5463: balanced mixes, recent-play exclusion, old-APK boundary swap -----
#
# 2026-09-28: Jarvis called dj_mix once per source. The phone build lacked
# replace_upcoming, so each call APPENDED that source after the old tail: 992
# Ren Faire tracks, then 277 YouTube, i.e. hours of one folder. Now every add
# re-plans the WHOLE upcoming list, interleaves sources, drops recent plays,
# and on an old build swaps the queue in at a song boundary instead.

SWAP_NEAR_END_MS = 1500  # #5463: fire when the current song has this little left
SWAP_START_GRACE_MS = 3000  # #5463: or within this far into the next song
SWAP_MIN_WAIT_S = 20 * 60  # #5463
SWAP_POLL_S = 1.0  # #5463
_SWAP: dict = {"task": None, "status": "none", "detail": "", "ids": []}  # #5463


def _mix_sources_path() -> Path:  # #5463
    default = Path(__file__).resolve().parent.parent / "data" / "dj_mix_sources.json"
    return Path(os.environ.get("DJ_MIX_SOURCES_FILE") or default)


def _load_source_map() -> dict[int, str]:  # #5463
    """Which source each queued track came from, shared by every persona's MCP."""
    try:
        raw = json.loads(_mix_sources_path().read_text(encoding="utf-8"))
        return {int(k): str(v) for k, v in raw.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_source_map(source_of: dict[int, str], keep: list[int]) -> None:  # #5463
    path = _mix_sources_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({str(i): source_of[i] for i in keep if i in source_of}),
                        encoding="utf-8")
    except OSError:
        pass  # labels are a nicety; a mix must not fail over them


def _source_label(src: dict) -> str:  # #5463: short, sayable
    q = str(src.get("query", "")).rstrip("/\\")
    return str(src.get("label") or q.replace("\\", "/").split("/")[-1] or src.get("kind", "source"))


async def _recent_split(ids: list[int], hours: float) -> tuple[list[int], int]:  # #5463
    """(ids not played in the last `hours`, how many were dropped). Fail-open."""
    if hours <= 0 or not ids:
        return list(ids), 0
    minutes = hours * 60
    try:
        verdict = await _post("/api/playback/candidates/filter", {
            "track_ids": ids,
            "recording_cooldown_minutes": minutes,
            "work_cooldown_minutes": minutes,
        })
    except Exception:
        return list(ids), 0
    gone = {int(s["track_id"]) for s in verdict.get("suppressed") or []}
    return [i for i in ids if i not in gone], len(gone)


def _speech_busy() -> bool:  # #5463: never swap audio over Todd or a persona clip (#2845)
    """Todd talking/typing, or a persona holds the speaking claim."""
    return _todd_talking(claim=True) in ("talking", "unreadable")  # #ride0928


def _remaining_ms(state: dict) -> int | None:  # #5463
    dur = int(state.get("duration_ms") or 0)
    if dur <= 0:
        return None
    pos = int(state.get("position_ms") or 0)
    if state.get("playing") and state.get("updated_at"):
        import time
        pos += max(0, int((time.time() - float(state["updated_at"])) * 1000))
    return dur - pos


def _swap_set(status: str, detail: str) -> None:  # #5463
    _SWAP["status"], _SWAP["detail"] = status, detail
    print(f"[dj_mix swap] {status}: {detail}", file=sys.stderr, flush=True)


async def _boundary_swap(ids: list[int], start_id: int, max_wait_s: float) -> None:  # #5463
    """Replace the queue with `ids` at the next song boundary, never mid-song.

    Fires when the current song is about to end, or just after it changed (a
    skip is a boundary too). Defers past any boundary where Todd is talking or
    a persona clip / DJ break is playing: that boundary is let go and it waits
    for the next one.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_wait_s
    failures = 0
    while loop.time() < deadline:
        await asyncio.sleep(SWAP_POLL_S)
        try:
            state = await _get("/api/playback/state")
            failures = 0
        except Exception as e:
            failures += 1
            if failures >= 30:
                return _swap_set("aborted", f"lost the player state ({e})")
            continue
        if (state.get("stop") or {}).get("latched"):  # #6913: Todd asked it to stop
            return _swap_set("aborted", "a stop is latched; nothing sent")
        track = state.get("track") or {}
        cur = track.get("id")
        if cur is None:
            return _swap_set("aborted", "the player stopped; nothing sent")
        if cur == -1:
            return _swap_set("aborted", "a live stream started; nothing sent")
        rem = _remaining_ms(state)
        near_end = bool(state.get("playing")) and rem is not None and rem <= SWAP_NEAR_END_MS
        just_changed = cur != start_id and int(state.get("position_ms") or 0) <= SWAP_START_GRACE_MS
        if cur != start_id and not just_changed:
            start_id = cur  # missed that boundary (poll gap); wait for the next
            continue
        if not (near_end or just_changed):
            continue
        if cur < 0 or _speech_busy():
            start_id = cur  # #2845: never over talk or a persona clip; next boundary
            _swap_set("pending", "deferred a boundary: Todd talking or a persona clip playing")
            continue
        send = [i for i in ids if i != cur]
        data = await _enqueue("play_now", {"track_ids": send})
        if isinstance(data, str):
            return _swap_set("failed", data)
        return _swap_set("fired", f"play_now command #{data.get('id')}, "
                                  f"{_sent_count(data, len(send))} track(s) in {data.get('chunks', 1)} chunk(s)")
    _swap_set("aborted", "no song boundary within the wait window; nothing sent")


@mcp.tool()
async def dj_mix_status() -> str:
    """Did dj_mix's pending queue swap (old phone builds) fire yet? (#5463)"""
    task = _SWAP.get("task")
    live = task is not None and not task.done()
    return (f"Swap {_SWAP['status']}{' (waiting for the song to end)' if live else ''}: "
            f"{_SWAP['detail'] or 'nothing scheduled'}. {len(_SWAP['ids'])} track(s) in the planned mix."
            f" Tail {_TAIL['status']}: {_TAIL['detail'] or 'nothing pending'}.")  # #6913


@mcp.tool()
async def dj_mix(
    sources: list[dict] | None = None,
    track_ids: list[int] | None = None,
    track_ids_file: str = "",
    shuffle: bool = True,
    seed: int | None = None,
    balance: str = "even",
    exclude_recent_hours: float = 12,
    allow_empty: bool = False,
    keep_upcoming: bool = True,  # #2806
) -> str:
    """Build or extend a shuffled mix from several sources — Todd's standing order.

    On every add: trim what already played, dedupe across folders (same
    recording = one entry), reshuffle everything still to come, and NEVER
    interrupt the current song — the new mix goes in after it.

    Pass all sources in one call when you can. Either way the whole upcoming
    list is re-planned each call, so a second call re-mixes rather than
    appending a block (#5463).

    sources:        [{"kind": "folder", "query": "<path>"}, {"kind": "artist",
                    "query": "Heart"}, ...] — same kinds as dj_queue_by. An
                    optional "label" names the source in the reply.
    track_ids:      explicit Audiplex track ids to add as well.
    track_ids_file: path to a JSON list of track ids (e.g. a saved shuffle).
    shuffle:        reshuffle the whole upcoming tail (default True).
    seed:           make the shuffle repeatable.
    balance:        how sources share the queue (#5463). "even" (DEFAULT) =
                    round-robin, one track per source in turn, so a 1006-track
                    folder and a 277-track folder alternate 1:1 until the small
                    one runs out — Todd asked for a broad mix. "proportional" =
                    spread evenly by pool size (~80/20 for those two).
                    "none" = one-pot shuffle. Tracks already queued keep their
                    source; unknown ones count as one "already queued" source.
    allow_empty:    by default a named source that resolves to 0 tracks makes
                    the whole call REFUSE (nothing sent), naming the empty
                    source (#5473: faster/slower silently missing on a ride).
                    Sources may also carry "recursive": false (loose files in
                    that folder only) or use kind "folder_match" (every indexed
                    folder whose path contains the query).
    keep_upcoming:  False = the new tracks REPLACE what's queued after the
                    current song instead of mixing into it (#2806; dj_energy_set).
    exclude_recent_hours: drop tracks Todd heard in the last N hours
                    (default 12; 0 = off). Explicit dj_play_now/dj_queue never
                    filter — a song asked for by name plays.

    Nothing loaded on the phone → starts the mix with play_now. A live stream
    playing → refuses (a stream has no queue to add after). An old phone build
    without replace_upcoming → the full mix replaces the queue via play_now at
    the NEXT SONG BOUNDARY (never mid-song, never over Todd talking or a
    persona clip); dj_mix_status() says when it fired. Paused on an old build
    → nothing is sent (play_now would start music).
    """
    if balance not in ("even", "proportional", "none"):  # #5463
        return f"Unknown balance '{balance}'. Use 'even', 'proportional', or 'none'."
    new_ids: list[int] = list(track_ids or [])
    labels: list[str] = []
    source_of = _load_source_map()  # #5463
    empty: list[str] = []  # #5473
    try:
        for src in sources or []:
            try:
                label, tracks = await _resolve_source(
                    str(src.get("kind", "folder")), str(src.get("query", "")),
                    recursive=bool(src.get("recursive", True)),  # #5473
                )
            except LookupError as e:  # #5473: a no-match is an empty source, named
                label, tracks = f"{src.get('kind', 'folder')} '{src.get('query', '')}' ({e})", []
            except httpx.HTTPStatusError:  # #5473: unknown folder path
                label, tracks = f"{src.get('kind', 'folder')} '{src.get('query', '')}'", []
            labels.append(f"{label} ({len(tracks)})")
            if not tracks:
                empty.append(label)
            short = _source_label(src)  # #5463
            for t in tracks:
                new_ids.append(int(t["id"]))
                source_of[int(t["id"])] = short
    except (PermissionError, LookupError) as e:
        return str(e)
    if track_ids_file:
        try:
            loaded = json.loads(Path(track_ids_file).read_text(encoding="utf-8"))
            new_ids.extend(int(i) for i in loaded)
            labels.append(f"{Path(track_ids_file).name} ({len(loaded)})")
            for i in loaded:  # #5463
                source_of.setdefault(int(i), Path(track_ids_file).stem)
        except (OSError, ValueError, TypeError) as e:
            return f"Couldn't read track_ids_file: {e}"
    if track_ids:
        labels.append(f"{len(track_ids)} explicit id(s)")
        for i in track_ids:  # #5463
            source_of.setdefault(int(i), "requested")
    if empty and not allow_empty:  # #5473: never report success with a source missing
        return ("REFUSED, nothing sent: " + "; ".join(f"{e}: 0 tracks" for e in empty)
                + " (not in the library index, or the name/path is wrong). Per source: "
                + ", ".join(labels) + ". Fix the source, or pass allow_empty=True to mix without it.")
    if not new_ids:
        return "Nothing to mix: no sources, track_ids or track_ids_file resolved to tracks."
    try:  # #7408 a mix onto an idle player is a start: claim BEFORE stopping anyone's pool
        st0 = await _get("/api/playback/state") or {}
    except Exception:
        st0 = {}
    if isinstance(st0, dict) and ((st0.get("track") or {}).get("id") is None or not st0.get("queue")):
        _claim_id, refused = await _claim_start("music", "mix")
        if refused:
            return refused
    # #5495 item 4: a hand-built mix replaces the rolling pool (server-owned, so over HTTP)
    pool_stopped = ""
    try:
        if (await _delete("/api/playback/pool")).get("stopped"):
            pool_stopped = " (stopped the rolling pool)."
    except Exception:
        pass  # server unreachable: the mix itself still goes out

    try:
        state = await _get("/api/playback/state")
    except PermissionError as e:
        return str(e)
    track = state.get("track") or {}
    if track.get("id") == -1:
        return "A live stream is playing; dj_mix works on the music queue. Nothing sent."
    # "Loaded" is judged on the raw queue: a DJ voice break (negative id) is
    # still the current item and must not be interrupted by a play_now.
    raw_queue = state.get("queue") or []
    loaded_now = track.get("id") is not None and bool(raw_queue)
    queue = [q for q in raw_queue if (q.get("id") or 0) > 0]
    idx = state.get("queue_index") or 0
    upcoming_ids = [q["id"] for q in queue if q.get("index", 0) > idx] if loaded_now and keep_upcoming else []  # #5463 #2806
    pending = _SWAP.get("task")
    if loaded_now and keep_upcoming and pending is not None and not pending.done():  # #2806
        upcoming_ids = list(_SWAP["ids"])  # #5463: a not-yet-fired swap IS the queue to come
    recent_note = ""  # #5463
    kept_new, dropped_new = await _recent_split(new_ids, exclude_recent_hours)
    kept_tail, dropped_tail = await _recent_split(upcoming_ids, exclude_recent_hours)
    if kept_new or kept_tail:
        new_ids, upcoming_ids = kept_new, kept_tail
        if dropped_new + dropped_tail:
            recent_note = f" Left out {dropped_new + dropped_tail} track(s) heard in the last {exclude_recent_hours:g}h."
    elif dropped_new:
        recent_note = f" Everything was heard in the last {exclude_recent_hours:g}h, so the recent filter was skipped."
    body = {"new_ids": new_ids, "shuffle": shuffle, "seed": seed}
    if loaded_now:
        body |= {
            "current_id": track["id"],
            "played_ids": [q["id"] for q in queue if q.get("index", 0) < idx],
            "upcoming_ids": upcoming_ids,  # #5463
        }
    try:
        plan = await _post("/api/playback/mix/plan", body)
    except PermissionError as e:
        return str(e)
    upcoming = plan.get("upcoming") or []
    if shuffle and balance != "none":  # #5463
        upcoming = balance_order(upcoming, source_of, balance, seed)
    _save_source_map(source_of, upcoming)  # #5463
    _SWAP["ids"] = list(upcoming)
    mixed = f" {balance.capitalize()} balance, {describe_head(upcoming, source_of)}." if upcoming else ""  # #5463
    head = f"Mix from {', '.join(labels)}: {plan.get('summary')}.{recent_note}{mixed}{pool_stopped}"  # #5463, #5495 item 4
    if plan.get("skipped_long"):  # #3249: say so, so a wanted long track isn't silently gone
        head += (f" Left out {len(plan['skipped_long'])} track(s) over 20 min"
                 f" (ids {plan['skipped_long'][:5]}); dj_play_next them by id if wanted.")
    if loaded_now and not state.get("playing"):  # #3249: 13:17 mixed into a stopped player
        head += (" NOTE: the player is loaded but NOT playing, so this mix will sit"
                 " there silently until you dj_resume (announce first).")

    if not loaded_now:
        if not upcoming:
            return head + " Nothing left to play."
        data = await _enqueue("play_now", {"track_ids": upcoming})
        if isinstance(data, str):
            return _held_result(data)  # #ride0928
        return (await _result(data, len(upcoming))  # #ride0928
                + head + f" Nothing was loaded, so it was sent to start now (command #{data.get('id')})." + _missing_note(data)  # #3249 #2843
                + await _song_context_note(data, upcoming))  # #3984

    if not await _device_lacks_replace_upcoming():  # #3249: don't re-send a known failure
        # Only the first chunk rides replace_upcoming; the rest is appended once
        # the phone has said yes (an unknown_type must not leave stray appends).
        first = upcoming[:QUEUE_CHUNK]  # #3249
        data, ack, tail_note = await _replace_upcoming_chunked(upcoming)  # #6913
        if isinstance(data, str):
            return _held_result(data)  # #ride0928
        titles = json.dumps(await _titles(list(data.get("dropped_missing") or [])), ensure_ascii=False)  # #ride0928
        ack_txt = "none_yet" if ack is None else f"{ack.get('ack_status')}" + (f": {ack['ack_detail']}" if ack.get("ack_detail") else "")
        head = f"RESULT sent={_sent_count(data, len(first))} held=no skipped_missing={titles} phone_ack={ack_txt}\n" + head + _missing_note(data)  # #ride0928
        if ack is None:
            return head + (
                f" Sent replace_upcoming (command #{data['id']}) after the current song;"
                " no ack yet — check dj_command_status." + tail_note
            ) + await _song_context_note(data, first)  # #3984
        if ack.get("ack_status") == "ok":
            return head + f" Queued after the current song (command #{data['id']}){tail_note}." + await _song_context_note(data, first)  # #3984
        if ack.get("ack_status") != "unknown_type":
            return head + f" The phone refused it: {ack.get('ack_status')} {ack.get('ack_detail') or ''}".rstrip()

    # #5463: older phone build without replace_upcoming. Appending only the new
    # tracks is what segregated the sources, so the WHOLE planned list replaces
    # the queue via play_now — at the next song boundary, never mid-song.
    old = _SWAP.get("task")
    if old is not None and not old.done():
        old.cancel()  # a newer mix supersedes a pending swap
    if not upcoming:
        return head + " (Old phone build: nothing left to swap in; queue left as it is.)"
    if not state.get("playing"):
        return head + (" Old phone build can't reshuffle in place and the player is paused;"
                       " swapping the queue would start music, so NOTHING was sent. Announce,"
                       " dj_resume, then call dj_mix again.")
    rem = _remaining_ms(state)
    wait = max(SWAP_MIN_WAIT_S, (rem or 0) / 1000 + 60)
    _SWAP["task"] = asyncio.create_task(_boundary_swap(list(upcoming), int(track["id"]), wait))
    _swap_set("pending", f"{len(upcoming)} track(s) replace the queue when the current song ends")
    when = f" (~{max(0, rem) // 1000}s)" if rem is not None else ""
    return head + (
        f" Old phone build can't reshuffle in place, so the full mix of {len(upcoming)} track(s)"
        f" replaces the queue when the current song ends{when}, never over Todd talking or a"
        " persona clip. Check dj_mix_status()."
    )


def _describe_age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    return f"{seconds / 3600:.1f}h ago"


def _describe_device(d: dict) -> str:
    """One line on whether a player is actually out there (#2961)."""
    if not d.get("connected"):
        last = _describe_age(d.get("last_poll_age_seconds"))
        pending = d.get("pending", 0)
        tail = f" {pending} command(s) waiting for it." if pending else ""
        if d.get("last_poll_at") is None:
            return f"NO PLAYER CONNECTED (none has ever polled this server).{tail}"
        return f"NO PLAYER CONNECTED (last poll {last}).{tail}"
    return f"Player connected (last poll {_describe_age(d.get('last_poll_age_seconds'))})."


@mcp.tool()
async def dj_device_status() -> str:
    """Is an Audiplex player actually alive and listening right now?

    Answers the question dj_now_playing cannot: a device that is connected but
    idle and a device that is dead both report nothing playing. Use this before
    concluding a play command failed.
    """
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/device", headers=_headers()
        )
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    resp.raise_for_status()
    d = resp.json()
    lines = [_describe_device(d)]
    if d.get("last_command_id"):
        lines.append(
            f"Last command taken: #{d['last_command_id']} ({d.get('last_command_type')}) "
            f"{_describe_age(d.get('last_command_delivered_age_seconds'))}."
        )
    if d.get("ever_reported_state"):
        lines.append(
            f"Last now-playing report: {_describe_age(d.get('last_state_age_seconds'))}."
        )
    else:
        lines.append("Last now-playing report: never (no state has ever been reported).")
    if d.get("pending"):
        lines.append(f"{d['pending']} command(s) still queued.")
    return "\n".join(lines)


def _describe_devices(payload: dict) -> list[str]:
    active = payload.get("active_device_id")
    devices = payload.get("devices") or []
    if not devices:
        return ["No renderers registered (no device has polled this server)."]
    lines = []
    for d in devices:
        mark = "* " if d.get("active") else "  "
        live = "live" if d.get("connected") else f"stale {_describe_age(d.get('last_seen_age_seconds'))}"
        lines.append(f"{mark}{d.get('id')} ({d.get('name')}, {d.get('type')}) — {live}")
    if active is None:
        lines.append("Active: none (any live renderer receives commands — the phone).")
    return lines


@mcp.tool()
async def dj_devices() -> str:
    """List the renderers registered on the bus and which one is ACTIVE.

    The active device is the one dj_play_now / dj_queue / etc. currently drive.
    A '*' marks it. Use dj_transfer to hand playback to a different device
    (the phone, or a Windows PC running the follow-me client)."""
    payload = await _get("/api/playback/devices")
    return "\n".join(_describe_devices(payload))


@mcp.tool()
async def dj_transfer(device: str) -> str:
    """Transfer playback to a device — Spotify-Connect-style handoff.

    `device` matches a device id or friendly name (case-insensitive), e.g.
    'phone', 'pc-solace', 'Solace'. The music moves with it: the previous
    device pauses and reports its position, then the new one resumes the same
    queue from that exact spot (voice clips and streams don't carry over), and
    DJ commands drive the new device from then on. If the target goes stale
    (PC asleep/closed), playback falls back to the phone.
    """
    payload = await _get("/api/playback/devices")
    devices = payload.get("devices") or []
    key = device.strip().lower()
    match = None
    for d in devices:
        if key in (str(d.get("id", "")).lower(), str(d.get("name", "")).lower()):
            match = d
            break
    # 'phone' is always a valid target even if it has not polled yet.
    target_id = match["id"] if match else ("phone" if key == "phone" else None)
    if target_id is None:
        known = ", ".join(f"{d.get('id')} ({d.get('name')})" for d in devices) or "none"
        return f"No device matches '{device}'. Registered: {known}."
    held = _talk_hold("activate")  # #ride0928: the target resumes the queue = music starts
    if held:
        return held
    try:  # #2843: only a transfer of something PLAYING should end up playing
        was_playing = bool((await _get("/api/playback/state") or {}).get("playing"))
    except Exception:
        was_playing = False
    since = time.time()
    result = await _post(f"/api/playback/devices/{target_id}/activate", {})
    lines = [f"Transferred playback to '{target_id}'."]
    if was_playing:  # #2843
        verdict, why, _ = await _verify_start(
            None, "activate", {}, state_path=f"/api/playback/state?device_id={quote(target_id)}",
            since=since)
        head = f"RESULT playing={verdict} on '{target_id}'"
        lines.insert(0, head if verdict == "YES"
                     else f"{head}\nPLAYING={verdict}: {why}. {NOT_YES_TEXT[verdict]}")
    lines.extend(_describe_devices(result))
    return "\n".join(lines)


@mcp.tool()
async def dj_client_log(limit: int = 25) -> str:
    """Recent diagnostics shipped up by the Android player — playback errors and
    process-exit reasons. This is how you find out WHY audio stopped or the app
    died; the phone is not reachable from the server host any other way."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/client-log",
            headers=_headers(),
            params={"limit": max(1, min(limit, 200))},
        )
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    resp.raise_for_status()
    entries = resp.json()
    if not entries:
        return "No client diagnostics reported."
    return _render_client_log(entries)


def _render_client_log(entries: list) -> str:
    """One line per entry, except a stack trace, which gets its own block.

    A trace inlined into the comma-joined detail dict is unreadable — which is
    part of why traces were not being shipped at all before #3021. Pull it out
    and indent it instead.
    """
    lines = []
    for e in entries:
        when = datetime.datetime.fromtimestamp(e.get("received_at", 0)).strftime("%H:%M:%S")
        line = f"[{when}] {e.get('level', 'info').upper()} {e.get('event')}: {e.get('message', '')}"
        detail = dict(e.get("detail") or {})
        trace = detail.pop("trace", "")
        if detail:
            line += " " + ", ".join(f"{k}={v}" for k, v in detail.items())
        lines.append(line.rstrip())
        if trace:
            lines.extend("    " + t for t in str(trace).splitlines())
    return "\n".join(lines)


@mcp.tool()
async def dj_client_exits(limit: int = 25) -> str:
    """Process-exit reports that SURVIVED a server restart.

    dj_client_log reads an in-memory ring buffer, so a restart wipes it — and
    the phone advances its own report watermark the moment the server accepts
    an entry, so it never re-sends one. That makes a death report the one
    diagnostic that can be lost for good, which is why it is also written to
    disk (#3021). Reach for this when dj_client_log looks emptier than it
    should, or when you need history older than the buffer holds."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/client-exits",
            headers=_headers(),
            params={"limit": max(1, min(limit, 200))},
        )
    if resp.status_code == 401:
        return "Auth failed (401). Check AUDIPLEX_TOKEN."
    resp.raise_for_status()
    entries = resp.json()
    if not entries:
        return "No process exits on record."
    return _render_client_log(entries)


@mcp.tool()
async def dj_track_ratings(limit: int = 30) -> str:
    """Todd's OWN star ratings for tracks in the library, best first (#3024).

    Distinct from dj_taste: that tracks how your RECOMMENDATIONS landed
    (good/meh on things not in the library). This is Todd rating tracks he is
    listening to, 1-5 stars, from the now-playing screen in the app. Read it
    before building a set — a 5 is the strongest "play this again" signal
    available, and a 1 is the clearest "don't"."""
    ratings = await _get("/api/playback/ratings")
    if not ratings:
        return (
            "No tracks rated yet. The star control is on the now-playing screen "
            "in the app; nothing to weight picks with until he uses it."
        )
    lines = ["Todd's track ratings (his own stars, best first):"]
    by_id = {r["track_id"]: r for r in ratings[:limit]}
    for track_id, r in by_id.items():
        stars = f"{r.get('stars', r['rating']):g}*"  # #6117: halves
        label = f"track {track_id}"
        try:
            t = await _get(f"/api/music/tracks/{track_id}")
            label = f"{t.get('artist_name', '')} - {t.get('title', '')}".strip(" -") or label
        except Exception:
            pass
        line = f"  [{stars:<4}] {label}"  # #6117
        if r.get("note"):
            line += f'  — "{r["note"]}"'
        lines.append(line)
    return "\n".join(lines)


@mcp.tool()
async def dj_check_picks(track_ids: list[int], min_rating: int = 0) -> str:
    """Before you queue a set: which of these would repeat something Todd just
    heard, and why (#948).

    Two windows, both 20 minutes by default. The first is the same RECORDING —
    he just heard this exact track. The second is the same SONG in any version:
    a live cut, a remaster, the same tune off a different album still counts as
    hearing it twice.

    ADVISORY ONLY. Nothing here blocks playback and nothing is removed from a
    queue behind your back — if Todd asked for a song by name, play it. This
    exists so YOUR OWN picks don't repeat themselves, and so you can say why
    you passed something over instead of silently narrowing his library.

    min_rating: optionally also flag tracks rated below N stars (1-5). 0 = off.
    """
    if not track_ids:
        return "No track_ids given; nothing to check."
    body: dict = {"track_ids": track_ids}
    if min_rating:
        body["min_rating"] = min_rating
    verdict = await _post("/api/playback/candidates/filter", body)

    allowed = verdict.get("allowed") or []
    suppressed = verdict.get("suppressed") or []
    lines = [
        f"Checked {len(track_ids)} pick(s) against a "
        f"{verdict.get('recording_cooldown_minutes')}-min recording / "
        f"{verdict.get('work_cooldown_minutes')}-min song cooldown."
    ]
    lines.append(f"  Clear to play ({len(allowed)}): {allowed if allowed else 'none'}")
    if suppressed:
        lines.append(f"  Would repeat ({len(suppressed)}):")
        lines.extend(_describe_suppression(s) for s in suppressed)
        lines.append(
            "  Swap those out if you're free-picking. If Todd asked for one by "
            "name, play it anyway and just say you know he heard it recently."
        )
    return "\n".join(lines)


@mcp.tool()
async def dj_track_stats(limit: int = 25, min_starts: int = 2) -> str:
    """How Todd actually listens to tracks he has played: completion RATE and
    where the skips land (#947).

    Sharper than dj_most_played's raw counts. "Played eight times, finished
    twice" and "played twice, finished twice" have identical play counts and
    opposite meanings — the rate separates them. The mean/median skip position
    tells you the other half: bailing at 4 seconds is "wrong song", bailing at
    four minutes is "good song, too long for right now".

    One honest limit: a 'complete' is posted with the track's full duration, so
    it means REACHED THE END, not heard every second of it. Treat it as taste,
    not as proof of attention.

    Statistics pool across every copy of a recording, so a track that exists
    both on the server and on the phone doesn't look half-listened-to twice.
    """
    stats = await _get(f"/api/playback/track-stats?limit={limit}&min_starts={min_starts}")
    if not stats:
        return (
            "No listening history yet. Play stats accumulate as Todd listens; "
            "until then, dj_track_ratings (his stars) is the signal to use."
        )
    lines = ["How Todd listens (completion rate, then where he bails):"]
    for entry in stats:
        track = entry.get("track") or {}
        label = f"{track.get('artist_name') or ''} - {track.get('title') or ''}".strip(" -")
        rate = entry.get("completion_rate")
        rate_text = "no starts yet" if rate is None else f"{rate * 100:.0f}% finished"
        line = (
            f"  {label or 'track ' + str(track.get('id'))}: {rate_text} "
            f"({entry.get('completes')}/{entry.get('starts')} plays)"
        )
        if entry.get("abandons"):
            line += (
                f", {entry['abandons']} bail(s) around "
                f"{entry.get('median_skip_seconds')}s"
            )
            if entry.get("early_skips"):
                line += f", {entry['early_skips']} of them in the first 10s"
        if len(entry.get("track_ids") or []) > 1:
            line += f"  [{len(entry['track_ids'])} copies pooled]"
        lines.append(line)
        if track.get('id'):  # #3981
            lines.append('      ' + await _profile_line(track['id']))  # #3981
    return "\n".join(lines)


@mcp.tool()
async def dj_now_playing() -> str:
    """Report what the Audiplex device is currently playing — track, artist,
    play/pause state, position — plus the full current queue (with indices,
    for dj_reorder), as last reported by the client.

    Also reports device liveness, so 'nothing playing' can be told apart from
    'nothing listening' (#2961)."""
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/state", headers=_headers()
        )
        if resp.status_code == 401:
            return "Auth failed (401). Check AUDIPLEX_TOKEN."
        resp.raise_for_status()
        device_resp = await client.get(
            f"{AUDIPLEX_URL}/api/playback/device", headers=_headers()
        )
    s = resp.json()
    device = device_resp.json() if device_resp.status_code == 200 else {}
    device_line = _describe_device(device) if device else ""
    track = s.get("track")
    book_now = dj_toolkit.book_line(s)  # #5892
    if book_now:  # #5892: a book wins, same as dj_resume (the phone only names one while it is loaded)
        state = "Playing" if s.get("playing") else "Paused"
        return (f"{state} BOOK (not music): {book_now}.\n"
                "dj_resume refuses a book unless Todd asked for it (book_ok=True). "
                "To start music, use dj_pool_set(<lane>, start_now=True): it pauses and bookmarks the book.\n"
                f"{device_line}").rstrip()
    if not track:
        why = (
            "The player is connected and idle — nothing is loaded."
            if device.get("connected")
            else "No player has reported state."
        )
        errs = "\n".join(await _player_error_lines())  # #3249
        stop = s.get("stop") or {}
        if stop.get("job") or stop.get("latched"):  # #3505
            errs = _describe_stop(stop) + "\n" + errs
        return f"Nothing is playing. {why}\n{device_line}\n{errs}".rstrip()
    age = device.get("last_state_age_seconds")
    if age is None and s.get("updated_at"):  # #3249: age from the snapshot itself
        import time
        age = time.time() - float(s["updated_at"])
    if age is not None and age > 60:
        # Stale state is worse than no state: it reads as live and isn't.
        device_line += (
            f"\nWARNING: this snapshot is {_describe_age(age)} — "
            "the player may have stopped or died since."
        )
    state = "playing" if s.get("playing") else "paused"
    pos = int(s.get("position_ms", 0) // 1000)
    dur = int(s.get("duration_ms", 0) // 1000)
    idx = s.get("queue_index", 0)
    lines = [
        f"{state}: {track.get('title')} - {track.get('artist')} "
        f"[{pos // 60}:{pos % 60:02d}/{dur // 60}:{dur % 60:02d}] "
        f"(queue {idx + 1}/{s.get('queue_length', 0)})"
    ]
    if s.get("volume") is not None:
        lines.append(f"volume: {round(s['volume'] * 100)}%")
    queue = s.get("queue") or []
    if queue:
        lines.append("Queue:")
        for item in queue:
            marker = "> " if item.get("index") == idx else "  "
            lines.append(
                f"{marker}{item.get('index')}: {item.get('title')} - {item.get('artist')}"
            )
    if device_line:
        lines.append(device_line)
    if s.get("app_version_name"):  # #3505
        lines.append(f"Phone app: {s['app_version_name']}")
    stop = s.get("stop") or {}
    if stop.get("job") or stop.get("latched"):  # #3505 (Jarvis rider 3)
        lines.append(_describe_stop(stop))
    lines += await _player_error_lines()  # #3249
    miss = await _missing_on_phone()  # #ride0928
    if miss:
        lines.append(miss)
    active = device.get("active_device_id")
    effective = device.get("effective_target_device_id")
    if active is not None:
        note = f"Active device: {active}"
        if effective is None:
            note += " (STALE — playback has fallen back to any live renderer, i.e. the phone)"
        lines.append(note)
    return "\n".join(lines)


# --- Catalog browsing (item #2943) -----------------------------------------
#
# Why these are title-first rather than artist/album-first: the live library is
# a flat yt-dlp dump. All 206 tracks scanned into ONE album ("music", q:/music)
# under one artist whose name is the EMPTY STRING, with no genres at all — the
# files carry no embedded tags. So /artists, /albums and /genres are degenerate
# and a DJ browsing them alone learns nothing. The real metadata lives in the
# track TITLE strings, which is why dj_tracks + dj_search carry the weight and
# dj_library's job is partly to say "this axis is empty because the files are
# untagged" instead of letting the agent conclude the library is empty.

LONGFORM_SECONDS = 15 * 60

# yt-dlp leaves the encoding tag and the "official video" family in filenames.
# Stripped for DISPLAY ONLY — track IDs and the server's stored titles are
# untouched, so anything shown here can be passed straight back as an ID.
_CRUFT = re.compile(
    r"""\s*(?:
        \(\s*\d+\s*kbit_[A-Za-z0-9]+\s*\)      # (128kbit_AAC), (152kbit_Opus)
      | [\(\[]\s*(?:official\s+)?
          (?:music\s+video|lyric\s+video|lyrics?\s+video|video|audio|
             visuali[sz]er|hd\s+video|lyrics?)
        \s*[\)\]]
      | [\(\[]\s*official\s*[\)\]]
    )""",
    re.IGNORECASE | re.VERBOSE,
)


def _clean_title(title: str) -> str:
    """Strip yt-dlp noise for readability. Cosmetic only."""
    cleaned = _CRUFT.sub("", title or "")
    return re.sub(r"\s{2,}", " ", cleaned).strip(" -–—") or (title or "")


def _fmt_time(epoch) -> str:
    """Epoch seconds as local wall-clock, for humans reading a timeline."""
    if not isinstance(epoch, (int, float)) or epoch <= 0:
        return "unknown"
    return datetime.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_duration(seconds) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return "?:??"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _is_longform(track: dict) -> bool:
    dur = track.get("duration_seconds")
    return isinstance(dur, (int, float)) and dur >= LONGFORM_SECONDS


def _track_line(track: dict) -> str:
    """`id | title | m:ss` (+ artist when known, + LONG-FORM warning)."""
    artist = (track.get("artist_name") or "").strip()
    title = _clean_title(track.get("title") or "(untitled)")
    label = f"{artist} - {title}" if artist else title
    flag = "  [LONG-FORM — not a song, do not put in a music set]" if _is_longform(track) else ""
    return f"{track.get('id')} | {label} | {_fmt_duration(track.get('duration_seconds'))}{flag}"


_ALL_TRACKS_TTL_S = 300  # #3910: a library rescan shows up within 5 minutes
_all_tracks_cache: tuple[float, list[dict]] | None = None


async def _all_music_tracks() -> list[dict]:
    """Every track under every music root, de-duplicated by id (cached, #3910)."""
    global _all_tracks_cache
    if _all_tracks_cache and time.monotonic() - _all_tracks_cache[0] < _ALL_TRACKS_TTL_S:
        return _all_tracks_cache[1]
    tracks = await _fetch_all_music_tracks()
    _all_tracks_cache = (time.monotonic(), tracks)
    return tracks


async def _fetch_all_music_tracks() -> list[dict]:
    listing = await _get("/api/music/folders")
    seen: dict[int, dict] = {}
    for folder in listing.get("folders") or []:
        path = folder.get("path")
        if not path:
            continue
        for t in await _get(f"/api/music/folders/tracks?path={quote(path, safe='')}"):
            seen[t["id"]] = t
    return list(seen.values())


@mcp.tool()
async def dj_library(kind: str = "overview", path: str | None = None) -> str:
    """Survey what's actually IN the library, so you can pick music yourself
    instead of waiting to be told what to play. Read-only; queues nothing.

    kind: 'overview'  (default) — one-shot orientation: music folders with
                       track counts, plus how much each browse axis is worth.
          'folders'   — browse the folder tree; pass `path` to descend.
          'artists' | 'albums' | 'genres' | 'playlists' — list that axis.

    START HERE, then use dj_search / dj_tracks to get the track IDs you feed to
    dj_play_now / dj_queue / dj_play_next.
    """
    try:
        if kind == "overview":
            roots, artists, albums, genres = (
                await _get("/api/music/roots"),
                await _get("/api/music/artists"),
                await _get("/api/music/albums"),
                await _get("/api/music/genres"),
            )
            try:
                playlists = await _get("/api/playback/playlists")
            except httpx.HTTPError:
                playlists = []
            listing = await _get("/api/music/folders")
            folders = listing.get("folders") or []
            total = sum(f.get("track_count", 0) for f in folders)

            lines = [f"MUSIC LIBRARY — {total} track(s) across {len(folders)} folder(s)."]
            for f in folders:
                lines.append(
                    f"  {f.get('name')}  ({f.get('track_count')} tracks, "
                    f"{f.get('album_count')} album(s))  path={f.get('path')}"
                )
            missing = [r["path"] for r in roots.get("roots", []) if not r.get("exists")]
            if missing:
                lines.append(f"  (configured but not on disk right now: {', '.join(missing)})")

            named_artists = [a for a in artists if (a.get("name") or "").strip()]
            tagged_albums = [a for a in albums if (a.get("artist_name") or "").strip()]
            lines += [
                "",
                "Browse axes:",
                f"  artists:   {len(artists)} ({len(named_artists)} actually named)",
                f"  albums:    {len(albums)} ({len(tagged_albums)} with an artist tag)",
                f"  genres:    {len(genres)}",
                f"  playlists: {len(playlists)}"
                + (
                    "  -> " + ", ".join(
                        f"{p.get('name')} ({p.get('track_count', 0)} tracks)" for p in playlists
                    )
                    if playlists
                    else ""
                ),
            ]
            if len(named_artists) < len(artists) or not genres or not tagged_albums:
                lines += [
                    "",
                    "NOTE: the artist/album/genre axes are mostly EMPTY because these files "
                    "carry no embedded tags (a flat yt-dlp dump) — NOT because the library is "
                    "empty. There are real tracks here; the artist and song names live in the "
                    "TRACK TITLES. Use dj_search('<artist or song>') or dj_tracks(folder=...) "
                    "to see them, and don't rely on dj_queue_by(kind='artist'/'genre').",
                ]
            if not playlists or all(p.get("track_count", 0) == 0 for p in playlists):
                lines.append(
                    "NOTE: no non-empty playlists and no favorites exist yet, so "
                    "dj_queue_by(kind='playlist'/'favorites') has nothing to resolve."
                )
            lines += ["", "Next: dj_tracks(folder=...) to page the list, or dj_search('...') to find something."]
            return "\n".join(lines)

        if kind == "folders":
            listing = await _get(
                "/api/music/folders" + (f"?path={quote(path, safe='')}" if path else "")
            )
            lines = [f"Folder: {listing.get('path') or '(music roots)'}"]
            if listing.get("parent"):
                lines.append(f"Parent: {listing['parent']}")
            for f in listing.get("folders") or []:
                lines.append(
                    f"  [dir] {f.get('name')}  ({f.get('track_count')} tracks)  "
                    f"path={f.get('path')}"
                )
            for a in listing.get("albums") or []:
                lines.append(
                    f"  [album] {a.get('title')}  ({a.get('track_count')} tracks)  "
                    f"id={a.get('id')}"
                )
            if len(lines) == 1:
                lines.append("  (nothing here)")
            lines.append("Use dj_tracks(folder='<path>') to list the tracks.")
            return "\n".join(lines)

        if kind == "artists":
            artists = await _get("/api/music/artists")
            if not artists:
                return "No artists. Try dj_tracks/dj_search — the files may be untagged."
            lines = [f"{len(artists)} artist(s):"]
            for a in artists:
                name = (a.get("name") or "").strip()
                lines.append(
                    f"  {a.get('id')} | {name}" if name
                    else f"  {a.get('id')} | (NO NAME — untagged files; use dj_search instead)"
                )
            return "\n".join(lines)

        if kind == "albums":
            albums = await _get("/api/music/albums")
            if not albums:
                return "No albums in the library."
            lines = [f"{len(albums)} album(s):"]
            for a in albums:
                artist = (a.get("artist_name") or "").strip() or "unknown artist"
                lines.append(
                    f"  {a.get('id')} | {a.get('title')} — {artist} "
                    f"({a.get('track_count')} tracks)"
                )
            return "\n".join(lines)

        if kind == "genres":
            genres = await _get("/api/music/genres")
            if not genres:
                return (
                    "No genres — these files carry no genre tags. This does NOT mean the "
                    "library is empty; use dj_library() or dj_search() instead."
                )
            return f"{len(genres)} genre(s):\n" + "\n".join(
                f"  {g.get('name')} ({g.get('track_count', '?')} tracks)" for g in genres
            )

        if kind == "playlists":
            playlists = await _get("/api/playback/playlists")
            if not playlists:
                return "No playlists in the owner's library."
            return f"{len(playlists)} playlist(s):\n" + "\n".join(
                f"  {p.get('id')} | {p.get('name')} ({p.get('track_count', 0)} tracks)"
                for p in playlists
            )

        return (
            f"Unknown kind '{kind}'. Use 'overview', 'folders', 'artists', "
            "'albums', 'genres', or 'playlists'."
        )
    except PermissionError as e:
        return str(e)


@mcp.tool()
async def dj_tracks(
    folder: str | None = None,
    album: str | None = None,
    artist: str | None = None,
    playlist: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> str:
    """List actual tracks with their IDs, so you can choose what to play.

    Give exactly one of folder (path from dj_library), album, artist or
    playlist (names, matched loosely) — or none, to page the whole library.
    Paged via offset/limit; the footer tells you how to get the next page.

    Each line is `id | title | length`. Long items (podcasts, hours-long focus
    loops) are flagged LONG-FORM — never drop those into a music set.
    """
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    try:
        if folder:
            tracks = await _get(f"/api/music/folders/tracks?path={quote(folder, safe='')}")
            label = f"folder '{folder}'"
        elif album:
            albums = await _get("/api/music/albums")
            m = _best_match(albums, "title", album)
            if not m:
                return f"No album matching '{album}'."
            tracks = (await _get(f"/api/music/albums/{m['id']}")).get("tracks", [])
            label = f"album '{m['title']}'"
        elif artist:
            artists = await _get("/api/music/artists")
            m = _best_match(artists, "name", artist)
            if not m:
                return f"No artist matching '{artist}'. These files are largely untagged — try dj_search('{artist}')."
            tracks = await _get(f"/api/music/artists/{m['id']}/tracks")
            label = f"artist '{m['name'] or '(unnamed)'}'"
        elif playlist:
            playlists = await _get("/api/playback/playlists")
            m = _best_match(playlists, "name", playlist)
            if not m:
                return f"No playlist matching '{playlist}'."
            tracks = (await _get(f"/api/playback/playlists/{m['id']}")).get("tracks", [])
            label = f"playlist '{m['name']}'"
        else:
            tracks = await _all_music_tracks()
            label = "the whole music library"
    except PermissionError as e:
        return str(e)

    if not tracks:
        return f"{label} has no tracks."

    page = tracks[offset : offset + limit]
    if not page:
        return f"{label} has {len(tracks)} track(s); offset {offset} is past the end."

    shown_end = offset + len(page)
    lines = [f"{label} — {len(tracks)} track(s), showing {offset + 1}-{shown_end}:"]
    lines += [f"  {_track_line(t)}" for t in page]
    long_here = sum(1 for t in page if _is_longform(t))
    if long_here:
        lines.append(f"({long_here} flagged LONG-FORM above — keep them out of music sets.)")
    if shown_end < len(tracks):
        lines.append(f"More: repeat with offset={shown_end}.")
    lines.append("Pass any of these IDs to dj_play_now / dj_queue / dj_play_next.")
    return "\n".join(lines)


@mcp.tool()
async def dj_search(query: str, limit: int = 30, include_longform: bool = False) -> str:
    """Find tracks by name — the fastest way to turn an idea into track IDs.

    Matches every whitespace-separated term in `query` against the track title
    and artist (case-insensitive, in any order), so 'ashnikko daisy' works.
    Exact and prefix matches sort first. Titles/artists only: for a theme
    mix use dj_theme_songs, which also reads song notes and lyrics (#10124).

    include_longform: False by default, which hides hours-long podcasts and
    focus loops so a music search returns music. Set True to find those on
    purpose (it reports how many it hid).
    """
    q = (query or "").strip()
    if not q:
        return "Give a search query — e.g. dj_search('ashnikko')."
    terms = q.lower().split()
    try:
        tracks = await _all_music_tracks()
    except PermissionError as e:
        return str(e)

    def haystack(t: dict) -> str:
        return f"{t.get('title') or ''} {t.get('artist_name') or ''}".lower()

    matches = [t for t in tracks if all(term in haystack(t) for term in terms)]
    hidden = 0
    if not include_longform:
        kept = [t for t in matches if not _is_longform(t)]
        hidden = len(matches) - len(kept)
        matches = kept

    if not matches:
        msg = f"No tracks matching '{q}'."
        if hidden:
            msg += f" ({hidden} long-form item(s) matched but were hidden — retry with include_longform=True.)"
        else:
            msg += " Try fewer or different words, or dj_library() to see what's there."
        return msg

    ql = q.lower()
    matches.sort(
        key=lambda t: (
            0 if _clean_title(t.get("title") or "").lower() == ql
            else 1 if haystack(t).strip().startswith(ql)
            else 2,
            (t.get("title") or "").lower(),
        )
    )
    page = matches[: max(1, limit)]
    lines = [f"{len(matches)} match(es) for '{q}'" + (f", showing {len(page)}" if len(page) < len(matches) else "") + ":"]
    lines += [f"  {_track_line(t)}" for t in page]
    if hidden:
        lines.append(f"({hidden} long-form item(s) hidden — include_longform=True to see them.)")
    lines.append("Pass these IDs to dj_play_now / dj_queue / dj_play_next.")
    return "\n".join(lines)


# --- Discovery + taste loop (item #2945, phase A) ---------------------------
#
# Lets the DJ propose music that ISN'T in the library yet and learn from how
# those proposals land. Three reasons this is MCP-side SQLite rather than a
# server table: a recommendation has no track row to hang off (play_stats.
# track_id is a FK to tracks, and the whole point is that the track isn't
# there yet); Favorite is binary with no room for a verdict or set context;
# and keeping it out of audiplex.db means no migration and no :8100 restart
# while Todd is listening.
#
# Feedback arrives VOICE-RELAYED through the agent — Todd says "yeah, that one
# was good" out loud and the agent calls dj_rate. There is deliberately no app
# UI for this yet; thumbs in the Android client cost a build, a versionCode
# bump and an in-app update round-trip, which is a lot to spend before we know
# the signal is worth anything.

TASTE_DB = Path(
    os.environ.get("DJ_TASTE_DB")
    or Path(__file__).resolve().parent.parent / "data" / "dj" / "taste.db"
)

# Feedback is dictated and relayed, so it arrives as whatever Todd actually
# said. Anything not recognised as praise is treated as 'meh' — the failure we
# care about is a lukewarm reaction being logged as a win.
_GOOD_WORDS = {
    "good", "great", "yes", "yeah", "yep", "love", "loved", "like", "liked",
    "nice", "banger", "keep", "more", "up", "1", "true",
}
_MEH_WORDS = {
    "meh", "no", "nope", "nah", "not", "bad", "skip", "pass", "down", "0",
    "false", "not-as-good", "notasgood", "worse",
}


@contextlib.contextmanager
def _taste_db():
    """Open (creating on first use) the taste store; commit and close on exit.

    Closing matters: this process is long-lived, and sqlite3's own connection
    context manager commits the transaction but leaves the handle open.
    """
    TASTE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(TASTE_DB)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS recs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT NOT NULL,
            title        TEXT NOT NULL,
            artist       TEXT NOT NULL DEFAULT '',
            why          TEXT NOT NULL DEFAULT '',
            set_context  TEXT NOT NULL DEFAULT '',
            now_playing  TEXT NOT NULL DEFAULT '',
            verdict      TEXT,
            note         TEXT NOT NULL DEFAULT '',
            rated_at     TEXT
        )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS candidates (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at    TEXT NOT NULL,
            query         TEXT NOT NULL DEFAULT '',
            url           TEXT NOT NULL,
            title         TEXT NOT NULL DEFAULT '',
            artist        TEXT NOT NULL DEFAULT '',
            duration      REAL,
            rec_id        INTEGER,
            approval      TEXT NOT NULL DEFAULT '',
            ingested_at   TEXT,
            ingested_path TEXT NOT NULL DEFAULT ''
        )"""
        )
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _normalize_verdict(verdict: str) -> str:
    """'good' if it reads as praise, else 'meh'. Never guesses in favour of good."""
    words = re.findall(r"[a-z0-9]+", (verdict or "").lower())
    if any(w in _MEH_WORDS for w in words):
        return "meh"
    return "good" if any(w in _GOOD_WORDS for w in words) else "meh"


def _rec_label(row: sqlite3.Row) -> str:
    artist = (row["artist"] or "").strip()
    return f"{artist} - {row['title']}" if artist else row["title"]


async def _current_context() -> str:
    """What's playing right now, best-effort — the context a rec was made in."""
    try:
        state = await _get("/api/playback/state")
    except Exception:
        return ""
    track = state.get("track") or {}
    if not track.get("title"):
        return ""
    artist = (track.get("artist") or "").strip()
    title = _clean_title(track.get("title"))
    return f"{artist} - {title}" if artist else title


@mcp.tool()
async def dj_recommend(
    title: str,
    artist: str = "",
    why: str = "",
    set_context: str = "",
) -> str:
    """Propose a track that is NOT in the library yet, and log the proposal.

    Use this when you want to suggest something new — a track that would fit
    the set but that dj_search can't find because Audiplex doesn't have it.
    Logging it is what makes the suggestion learnable: dj_rate records how it
    landed and dj_taste feeds that back into your later picks.

    This QUEUES NOTHING and DOWNLOADS NOTHING. It records the idea and returns
    a short rec id to quote out loud ("that's rec 7") so Todd's reaction can be
    tied back to it.

    why: one line on why it fits — the reasoning is the part worth learning
         from, so say "same era as what's playing", not "good song".
    set_context: what you're going for right now (e.g. "late-night wind-down").
         What's actually playing is captured automatically.
    """
    name = (title or "").strip()
    if not name:
        return "Give a track title to recommend."
    playing = await _current_context()
    with _taste_db() as conn:
        cur = conn.execute(
            "INSERT INTO recs (created_at, title, artist, why, set_context, now_playing)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_now(), name, (artist or "").strip(), (why or "").strip(),
             (set_context or "").strip(), playing),
        )
        rec_id = cur.lastrowid
    label = f"{artist.strip()} - {name}" if artist.strip() else name
    lines = [f"Logged rec {rec_id}: {label}"]
    if playing:
        lines.append(f"  (proposed over: {playing})")
    lines.append(
        f'Say the id out loud so it can be rated — then dj_rate({rec_id}, "good"|"meh"). '
        "Nothing was queued or downloaded."
    )
    return "\n".join(lines)


@mcp.tool()
async def dj_rate(rec_id: int = 0, verdict: str = "", note: str = "") -> str:
    """Record how a recommendation landed. This is the human half of the loop.

    rec_id: the id from dj_recommend. Leave it out (or pass 0) to rate the most
        recent UNRATED rec — which is the normal case, because Todd reacts to
        the thing you just suggested ("yeah, that one was good") without
        quoting a number.
    verdict: 'good' or 'meh'. Relay what he actually said; common phrasings are
        understood. Anything not clearly positive is recorded as 'meh' — a
        lukewarm reaction must not be banked as a win.
    note: his own words, if he gave a reason. This is the most useful column in
        the table — "too slow for a workout" teaches more than a bare 'meh'.
    """
    with _taste_db() as conn:
        if rec_id:
            row = conn.execute("SELECT * FROM recs WHERE id = ?", (rec_id,)).fetchone()
            if not row:
                return f"No rec {rec_id}. dj_taste() lists the recent ones."
        else:
            row = conn.execute(
                "SELECT * FROM recs WHERE verdict IS NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return (
                    "No unrated recommendation to rate. Pass an explicit rec_id, "
                    "or dj_taste() to see what's been logged."
                )
        v = _normalize_verdict(verdict)
        # Keep the old note when this call doesn't carry one: correcting a
        # verdict must not wipe the reason he gave the first time, which is the
        # highest-signal thing in the table.
        new_note = (note or "").strip() or row["note"]
        conn.execute(
            "UPDATE recs SET verdict = ?, note = ?, rated_at = ? WHERE id = ?",
            (v, new_note, _now(), row["id"]),
        )
    was = f" (was already rated '{row['verdict']}')" if row["verdict"] else ""
    tail = f' — "{note.strip()}"' if (note or "").strip() else ""
    return (
        f"Rec {row['id']} ({_rec_label(row)}) rated {v}{tail}.{was}\n"
        "dj_taste() folds this into your next picks."
    )


@mcp.tool()
async def dj_taste(limit: int = 20) -> str:
    """Read back what's been learned about Todd's taste — check this BEFORE
    recommending, so picks improve instead of repeating.

    Three things: the verdicts on your past recommendations (with his own
    words, which carry the most signal), recs still awaiting a reaction, and
    the library-side play history.
    """
    limit = max(1, min(limit, 200))
    with _taste_db() as conn:
        rated = conn.execute(
            "SELECT * FROM recs WHERE verdict IS NOT NULL ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        unrated = conn.execute(
            "SELECT * FROM recs WHERE verdict IS NULL ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        totals = dict(
            conn.execute(
                "SELECT verdict, COUNT(*) FROM recs WHERE verdict IS NOT NULL"
                " GROUP BY verdict"
            ).fetchall()
        )

    lines: list[str] = []
    if not rated and not unrated:
        lines.append(
            "No recommendations logged yet — nothing learned. Use dj_recommend() "
            "when you suggest something that isn't in the library, then dj_rate() "
            "when Todd reacts."
        )
    else:
        lines.append(
            f"Rated recs: {totals.get('good', 0)} good / {totals.get('meh', 0)} meh."
        )
    for row in rated:
        bits = [f"  [{row['verdict']}] {row['id']}: {_rec_label(row)}"]
        if row["note"]:
            bits.append(f'      he said: "{row["note"]}"')
        if row["why"]:
            bits.append(f"      your reasoning: {row['why']}")
        ctx = row["set_context"] or row["now_playing"]
        if ctx:
            bits.append(f"      context: {ctx}")
        lines += bits
    if unrated:
        lines.append(f"Awaiting a reaction ({len(unrated)}) — ask about these:")
        lines += [f"  {row['id']}: {_rec_label(row)}" for row in unrated]

    # Todd's own stars (#3024) — the most direct taste signal there is, and
    # unlike the play-history reads below it is owner-scoped server-side, so
    # the DJ genuinely sees his ratings rather than its own empty account.
    try:
        stars = await _get("/api/playback/ratings")
    except Exception:
        stars = []
    if stars:
        # #3576: the shape of his taste at a glance, then the top with names.
        counts = {n: sum(1 for r in stars if r["rating"] == n) for n in range(5, 0, -1)}  # whole-star buckets
        lines.append(
            f"Todd's rated tracks ({len(stars)}): "
            + ", ".join(f"{n}*: {c}" for n, c in counts.items() if c)
            + ' — pool/mix source {"kind": "rated", "query": "4"}; dj_star() when he says one.'
        )
        for r in stars[:10]:
            label = f"track {r['track_id']}"
            try:
                t = await _get(f"/api/music/tracks/{r['track_id']}")
                label = f"{r['track_id']} | {t.get('artist_name', '')} - {t.get('title', '')}".strip(" -")
            except Exception:
                pass
            bit = f"  [{r.get('stars', r['rating']):g}*] {label}"  # #6117: halves
            if r.get("note"):
                bit += f'  — "{r["note"]}"'
            lines.append(bit)

    # Library-side signal, read OWNER-scoped (#3028). These used to point at
    # /api/music/*, which filters by the CALLING user — and the DJ calls as
    # dj-agent, which has never played anything, so the lists were always empty
    # and the DJ would conclude Todd has no history rather than that it was
    # asking as the wrong account. The playback-router copies resolve
    # settings.dj_owner_username instead, the same fix /api/playback/ratings got.
    try:
        played = await _get("/api/playback/most-played?limit=10")
        skipped = await _get("/api/playback/likely-skips?limit=10")
    except Exception as e:
        lines.append(f"(Library play history unavailable: {e})")
        return "\n".join(lines)

    if played:
        lines.append("Most-played in the library:")
        lines += [f"  {_track_line(t)}" for t in played]
    if skipped:
        lines.append("Often skipped early — avoid these:")
        lines += [
            f"  {_track_line(t.get('track', t))}"
            f"  ({t.get('early_skip_count')} early skips of {t.get('total_starts')} starts)"
            for t in skipped
        ]
    if not played and not skipped:
        lines.append(
            "No library play history for the configured DJ owner. These reads "
            "are owner-scoped now (#3028), so unlike before this is a real "
            "answer and not an artefact of asking as dj-agent — the owner "
            "genuinely has no completed plays or early skips recorded yet. "
            "Still treat it as no data, not as dislike."
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Ingest (#2945 phase B) — find a track, get Todd's yes, download it TAGGED.
#
# Two tools on purpose. dj_find_candidates SEARCHES and downloads nothing;
# dj_ingest only accepts a candidate id that search produced, plus what Todd
# actually said when he approved it. So the DJ cannot go from "I like this
# song" to a file on disk without a candidate having been read out loud first,
# and every download carries an audit row saying who approved it and how.
#
# WHERE the file lands is the whole ballgame, and it is not where you'd guess.
# The music scanner is PATH-FIRST (server/audiplex/scanners/music.py): album
# title is the folder name and artist is the folder's PARENT — tags only supply
# per-track title and year. That is exactly why the existing dump is degenerate:
# 206 files sitting loose in q:\music make one album called "music" whose
# artist is the parent of the root, i.e. the empty string. Writing perfect tags
# on a file dropped in beside them would change NOTHING about the browse axes.
# So ingest builds <root>/<Artist>/<Album>/ (or the scanner's genre layout,
# <root>/Artists & Albums/<Genre>/<Artist>/<Album>/, when a genre is given) and
# writes the tags as well, since title/year still come from them.

FFMPEG_FALLBACK = r"C:\ProgramData\chocolatey\bin\ffmpeg.exe"
GENRE_PARENT = "Artists & Albums"

# Downloads land here first and are only moved into the library once they are
# a real, tagged .m4a. A half-written file inside a music root would otherwise
# be visible to the very rescan we fire at the end.
STAGING_DIR = TASTE_DB.parent / "staging"

_ARTIST_TITLE_SEP = re.compile(r"\s+[-–—]\s+")
_ILLEGAL_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _split_artist_title(raw_title: str, uploader: str = "") -> tuple[str, str]:
    """Best-effort "Artist - Title" split off a YouTube title.

    Falls back to the channel name with the " - Topic" suffix that YouTube's
    auto-generated artist channels carry stripped off.
    """
    cleaned = _clean_title(raw_title or "")
    parts = _ARTIST_TITLE_SEP.split(cleaned, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    channel = re.sub(r"\s*-\s*Topic\s*$", "", uploader or "", flags=re.IGNORECASE)
    return channel.strip(), cleaned


def _plain(err: Exception) -> str:
    """yt-dlp colours its errors; ANSI escapes are noise in a relayed message."""
    return re.sub(r"\x1b\[[0-9;]*m", "", str(err)).strip()


def _safe_name(name: str, fallback: str = "Unknown") -> str:
    """A path segment Windows will actually accept."""
    cleaned = _ILLEGAL_FILENAME.sub("", name or "").strip().rstrip(". ")
    return cleaned[:120] or fallback


def _match_key(*parts: str) -> str:
    """Order-insensitive word key, for spotting a track we already have."""
    words = re.findall(r"[a-z0-9]+", _clean_title(" ".join(parts)).lower())
    return " ".join(sorted(words))


def _require(module: str, package: str):
    try:
        return __import__(module)
    except ImportError:
        raise RuntimeError(
            f"{module} is not installed for this interpreter "
            f"({sys.executable}). Install it with: pip install --user {package}"
        ) from None


def _search_youtube(query: str, limit: int) -> list[dict]:
    """Metadata-only search. Downloads nothing (`extract_flat` + no download)."""
    _require("yt_dlp", "yt-dlp")
    from yt_dlp import YoutubeDL

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # This process speaks JSON-RPC over stdout. yt-dlp's progress output
        # goes there by default and would corrupt the MCP transport mid-set,
        # so force every byte it emits onto stderr.
        "logtostderr": True,
        "noprogress": True,
        "skip_download": True,
        "extract_flat": True,
        "socket_timeout": 20,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    return [e for e in (info or {}).get("entries") or [] if e]


def _download_audio(url: str, dest_dir: Path) -> tuple[Path, dict]:
    """Download `url` as audio into an EMPTY `dest_dir`; return (file, info)."""
    _require("yt_dlp", "yt-dlp")
    from yt_dlp import YoutubeDL

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "logtostderr": True,  # keep yt-dlp off stdout — see _search_youtube
        "noprogress": True,
        "socket_timeout": 30,
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": str(dest_dir / "dl.%(ext)s"),
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": "0"}
        ],
    }
    ffmpeg = shutil.which("ffmpeg") or (
        FFMPEG_FALLBACK if Path(FFMPEG_FALLBACK).exists() else None
    )
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg

    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True) or {}

    produced = sorted(dest_dir.glob("dl.*"))
    m4a = [p for p in produced if p.suffix.lower() == ".m4a"]
    if not m4a:
        got = ", ".join(p.name for p in produced) or "nothing"
        raise RuntimeError(
            f"Download produced {got}, not an .m4a — ffmpeg conversion likely "
            "failed. Left in staging rather than putting an untaggable file in "
            "the library."
        )
    return m4a[0], info


def _write_tags(path: Path, title: str, artist: str, album: str, year=None) -> None:
    """Write the APPROVED metadata over whatever the source file carried.

    Deliberately not "keep the source tags if present": the existing library
    shows where that leads — Marillion's tracks all claim "Various Artists"
    and Barracuda carries no artist at all.
    """
    _require("mutagen", "mutagen")
    from mutagen.mp4 import MP4

    audio = MP4(str(path))
    audio["\xa9nam"] = [title]
    audio["\xa9ART"] = [artist]
    audio["aART"] = [artist]
    audio["\xa9alb"] = [album]
    if year:
        audio["\xa9day"] = [str(year)]
    audio.save()


async def _music_root() -> Path:
    roots = (await _get("/api/music/roots")).get("roots") or []
    usable = [r for r in roots if r.get("exists") and r.get("path")]
    if not usable:
        raise RuntimeError("No readable music root is configured on the server.")
    return Path(usable[0]["path"])


_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")  # #7825
_YT_URL_ID = re.compile(  # #7825 watch?v=, youtu.be/, shorts/, embed/, music.youtube
    r"^https?://(?:(?:www|m|music)\.)?(?:youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
)


def _yt_video_id(value: str) -> str:
    """#7825: the 11-char YouTube video id of a bare id or a YouTube url, else ''."""
    v = (value or "").strip()
    if _YT_ID.match(v):
        return v
    m = _YT_URL_ID.match(v)
    return m.group(1) if m else ""


def _reuse_candidate(conn, vid: str):
    """#7825: the LOWEST-id not-yet-ingested candidate row for this video, or None.

    Never renumbers, merges, edits or deletes a row (Karen's condition): old ids
    on a filed card stay ingestible; only a new search for the same video gets
    the existing id instead of a fresh one. An ingested video gets a new row, so
    dj_ingest's "already ingested" path is unchanged.
    """
    if not vid:
        return None
    for row in conn.execute(
        "SELECT id, url FROM candidates WHERE ingested_at IS NULL AND url LIKE ? ORDER BY id",
        (f"%{vid}%",),
    ):
        if _yt_video_id(row["url"]) == vid:
            return row["id"]
    return None


@mcp.tool()
async def dj_find_candidates(query: str, limit: int = 5, rec_id: int = 0) -> str:
    """Find real, downloadable sources for a track the library does NOT have —
    so a recommendation can become something Todd can actually play.

    THIS DOWNLOADS NOTHING. It searches and returns candidates with a candidate
    id each, and the exact YouTube link of each (#7825: put that link on a Review
    pick card so Todd hears the very upload he approves). Searching again for the
    same video returns the SAME id until it is ingested. Read the best one out to Todd; if he says yes, and only then, call
    dj_ingest with that id. That two-step is the approval gate — dj_ingest will
    not take a bare URL.

    query: what to search for — "artist track name" works best.
    rec_id: the dj_recommend id this came from, if any, so the taste loop and
        the download stay connected.
    """
    q = (query or "").strip()
    if not q:
        return "Give something to search for — 'artist track name'."
    limit = max(1, min(limit, 10))

    try:
        entries = await asyncio.to_thread(_search_youtube, q, limit)
    except Exception as e:
        return f"Search failed: {_plain(e)}"
    if not entries:
        return f"No results for '{q}'."

    try:
        library = await _all_music_tracks()
        have = {_match_key(t.get("title") or "") for t in library}
    except Exception:
        have = set()

    lines = [f"Candidates for '{q}' — nothing downloaded:"]
    with _taste_db() as conn:
        if conn.in_transaction:  # #7825 the select-or-insert below is one write transaction
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")  # #7825 two persona sessions searching at once can't both insert
        for e in entries:
            url = e.get("url") or e.get("webpage_url") or (
                f"https://www.youtube.com/watch?v={e['id']}" if e.get("id") else ""
            )
            if not url:
                continue
            raw = e.get("title") or "(untitled)"
            artist, title = _split_artist_title(
                raw, e.get("channel") or e.get("uploader") or ""
            )
            dur = e.get("duration")
            vid = _yt_video_id(e.get("id") or "") or _yt_video_id(url)  # #7825
            if vid:  # #7825 one exact link per video, so Todd's card links what he approves
                url = f"https://www.youtube.com/watch?v={vid}"  # #7825
            cand_id = _reuse_candidate(conn, vid)  # #7825 same video, not yet ingested = same id
            if cand_id is None:
                cand_id = conn.execute(
                    "INSERT INTO candidates (created_at, query, url, title, artist,"
                    " duration, rec_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_now(), q, url, title, artist, dur, rec_id or None),
                ).lastrowid
            label = f"{artist} - {title}" if artist else title
            flags = []
            if isinstance(dur, (int, float)) and dur >= LONGFORM_SECONDS:
                flags.append("LONG-FORM — almost certainly not the song")
            if _match_key(artist, title) in have or _match_key(title) in have:
                flags.append("library already has something matching this")
            tail = f"  [{'; '.join(flags)}]" if flags else ""
            lines.append(f"  {cand_id} | {label} | {_fmt_duration(dur)}{tail} | {url}")  # #7825 the exact upload, for Todd's card

    lines.append(
        "Say the one you mean out loud and get Todd's yes, then "
        'dj_ingest(<id>, approval="<what he said>").'
    )
    return "\n".join(lines)


@mcp.tool()
async def dj_ingest(
    candidate_id: int,
    approval: str,
    artist: str = "",
    title: str = "",
    album: str = "",
    genre: str = "",
    allow_longform: bool = False,
    allow_duplicate: bool = False,
) -> str:
    """Download an APPROVED candidate into the library, properly tagged, and
    rescan so it's immediately playable.

    ONLY call this after Todd has said yes to a specific candidate from
    dj_find_candidates. `approval` is what he actually said — it is required,
    recorded, and it is the only evidence that a human authorised the download.
    Never fill it in on his behalf.

    artist/title/album/genre: override the search metadata when it's wrong —
        and check it, because YouTube titles are frequently wrong. These become
        the FOLDER LAYOUT as well as the tags, which is what makes the track
        browsable by artist instead of joining the untagged pile: with a genre
        it lands in `Artists & Albums/<Genre>/<Artist>/<Album>/`, without one in
        `<Artist>/<Album>/`. Album defaults to "Singles".
    allow_longform: required to ingest anything 15+ minutes — normally a sign
        the candidate is a mix or a full album upload, not the song.
    allow_duplicate: required if the library already looks to have this track.
    """
    said = (approval or "").strip()
    if not said:
        return (
            "Refusing: `approval` is empty. Ask Todd first and pass what he "
            "said — this tool downloads a file and adds it to his library."
        )
    with _taste_db() as conn:
        row = conn.execute(
            "SELECT * FROM candidates WHERE id = ?", (candidate_id,)
        ).fetchone()
    if not row:
        return (
            f"No candidate {candidate_id}. Run dj_find_candidates first and use "
            "an id it returned — this tool won't take a bare URL."
        )
    if row["ingested_at"]:
        return (
            f"Candidate {candidate_id} was already ingested on {row['ingested_at']}"
            f" → {row['ingested_path']}"
        )

    dur = row["duration"]
    if (
        not allow_longform
        and isinstance(dur, (int, float))
        and dur >= LONGFORM_SECONDS
    ):
        return (
            f"Refusing: that candidate is {_fmt_duration(dur)} — long enough to "
            "be a mix or a full-album upload rather than the track. Check it's "
            "really what you want, then pass allow_longform=True."
        )

    final_artist = (artist or row["artist"] or "").strip()
    final_title = (title or row["title"] or "").strip()
    if not final_title:
        return "Refusing: no title to tag this with. Pass title=..."
    if not final_artist:
        return (
            "Refusing: no artist. The artist is the folder name the scanner "
            "reads, so a blank one lands this in the untagged pile — the exact "
            "thing this is meant to stop. Pass artist=..."
        )
    final_album = (album or "").strip() or "Singles"

    if not allow_duplicate:
        try:
            have = {_match_key(t.get("title") or "") for t in await _all_music_tracks()}
        except Exception:
            have = set()
        if _match_key(final_artist, final_title) in have or _match_key(final_title) in have:
            return (
                f"Refusing: the library already looks to have '{final_artist} - "
                f"{final_title}'. dj_search to check; pass allow_duplicate=True "
                "if it really is a different recording."
            )

    try:
        root = await _music_root()
    except Exception as e:
        return f"Can't resolve the music root: {e}"

    parts = [_safe_name(final_artist), _safe_name(final_album)]
    if genre.strip():
        parts = [GENRE_PARENT, _safe_name(genre.strip())] + parts
    dest_dir = root.joinpath(*parts)
    dest = dest_dir / f"{_safe_name(final_title, 'track')}.m4a"
    if dest.exists():
        return f"Refusing: {dest} already exists. Nothing downloaded."

    staging = STAGING_DIR / f"c{candidate_id}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    try:
        downloaded, info = await asyncio.to_thread(_download_audio, row["url"], staging)
    except Exception as e:
        # Nothing here is worth keeping — partial fragments only. (Tagging and
        # move failures below deliberately DO keep the file.)
        shutil.rmtree(staging, ignore_errors=True)
        return f"Download failed, nothing added to the library: {_plain(e)}"

    # Duration is only trustworthy now — search gave a flat estimate, and the
    # long-form guard is worth nothing if the real file turns out to be an hour.
    real_dur = info.get("duration")
    if (
        not allow_longform
        and isinstance(real_dur, (int, float))
        and real_dur >= LONGFORM_SECONDS
    ):
        shutil.rmtree(staging, ignore_errors=True)
        return (
            f"Discarded: the downloaded file is {_fmt_duration(real_dur)}, not "
            "the short track the search suggested. Nothing was added. Pass "
            "allow_longform=True if you really want it."
        )

    try:
        await asyncio.to_thread(
            _write_tags, downloaded, final_title, final_artist, final_album,
            info.get("release_year"),
        )
    except Exception as e:
        return (
            f"Tagging failed: {e}. File left in {staging} and NOT added — an "
            "untagged file is what we're trying to stop shipping."
        )

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(downloaded), str(dest))
    except OSError as e:
        return f"Could not move into the library: {e}. File is still in {staging}."
    shutil.rmtree(staging, ignore_errors=True)

    with _taste_db() as conn:
        conn.execute(
            "UPDATE candidates SET approval = ?, ingested_at = ?, ingested_path = ?"
            " WHERE id = ?",
            (said, _now(), str(dest), candidate_id),
        )

    lines = [
        f"Ingested: {final_artist} - {final_title}"
        f" ({_fmt_duration(real_dur or dur)})",
        f"  {dest}",
        f'  tagged artist/title/album, approved by Todd: "{said}"',
    ]

    # Music-roots-only rescan: this is the endpoint the DJ token is allowed to
    # call (#2947). Without it the file is on disk but invisible to the catalog.
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            resp = await client.post(
                f"{AUDIPLEX_URL}/api/library/scan/music", headers=_headers()
            )
        resp.raise_for_status()
        scan = resp.json()
        lines.append(
            f"  rescan: added={scan.get('added')} updated={scan.get('updated')}"
            f" removed={scan.get('removed')}"
        )
        for err in (scan.get("errors") or [])[:3]:
            lines.append(f"  scan warning: {err}")
    except Exception as e:
        lines.append(
            f"  RESCAN FAILED ({e}) — the file is in place but the catalog "
            "hasn't picked it up, so it isn't playable yet."
        )
        return "\n".join(lines)

    found = []
    try:
        found = [
            t for t in await _all_music_tracks()
            if _match_key(t.get("title") or "") == _match_key(final_title)
        ]
    except Exception:
        pass
    if found:
        lines.append(f"  now playable: {_track_line(found[0])}")
    else:
        lines.append(
            "  NOTE: rescan ran but the track isn't showing in the catalog yet."
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Add a LOCAL file (#7243, Todd msg 71013): "just figure out a way to add
# something to Audiplex ... if ever I want you to play something that's not
# already in the library." Same layout/tag/rescan path as dj_ingest, with a file
# on disk as the source instead of a YouTube candidate. The source is COPIED
# (never moved or changed): the scanner is path-first, so a link or an extra
# root would pull the source folder's other files (a .wav master, layout.json)
# into the catalog. The audit row lives in `candidates` like every ingest.

ADD_FILE_EXTENSIONS = {".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".opus", ".wav"}
LOCAL_ADD_QUERY = "local file"
ADD_POLL_SECONDS = 120  # a full music rescan (~10 min, 37k tracks) outlasts the 180 s client timeout (#6705); then the retry finishes (#7243)
ADD_POLL_INTERVAL = 10
_COPY_CHUNK = 4 * 1024 * 1024


def _audio_duration(path: Path) -> float | None:
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path))
        length = getattr(getattr(audio, "info", None), "length", None)
        return float(length) if length else None
    except Exception:
        return None


def _write_tags_any(path: Path, ext: str, title: str, artist: str, album: str) -> None:
    """Tag by the format the file IS (`ext`), not by its name: we tag the
    `.partial` copy, so mutagen's filename sniffing can't be trusted. WAV is
    skipped on purpose: the folder layout and filename already carry it."""
    _require("mutagen", "mutagen")
    if ext in (".m4a", ".m4b"):
        _write_tags(path, title, artist, album)
        return
    if ext == ".wav":
        return
    if ext == ".mp3":
        from mutagen.mp3 import EasyMP3 as Kind
    elif ext == ".flac":
        from mutagen.flac import FLAC as Kind
    elif ext == ".opus":
        from mutagen.oggopus import OggOpus as Kind
    else:  # .ogg
        from mutagen.oggvorbis import OggVorbis as Kind
    audio = Kind(str(path))
    if audio.tags is None:
        audio.add_tags()
    audio["title"] = [title]
    audio["artist"] = [artist]
    audio["albumartist"] = [artist]
    audio["album"] = [album]
    audio.save()


def _copy_background(src: Path, dst: Path) -> None:
    """Chunked copy at background I/O priority, so a 300 MB mixtape doesn't
    stall Todd's foreground. No transcoding, nothing CPU-heavy."""
    kernel32 = thread = None
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            thread = kernel32.GetCurrentThread()
            kernel32.SetThreadPriority(thread, 0x00010000)  # THREAD_MODE_BACKGROUND_BEGIN
        except Exception:
            kernel32 = None
    try:
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            while chunk := fin.read(_COPY_CHUNK):
                fout.write(chunk)
    finally:
        if kernel32 is not None:
            try:
                kernel32.SetThreadPriority(thread, 0x00020000)  # THREAD_MODE_BACKGROUND_END
            except Exception:
                pass


def _on_disk_dir(root: Path, parts: list[str]) -> Path:
    """root/parts, reusing an existing folder's on-disk spelling at each level.
    Windows would happily put us inside `pumpkin spice\\`, but the catalog keeps
    that spelling and its folder lookup is case-sensitive, so asking for
    `Pumpkin Spice` would never find the track."""
    here = root
    for part in parts:
        match = None
        if here.is_dir():
            low = part.lower()
            match = next((c.name for c in here.iterdir()
                          if c.is_dir() and c.name.lower() == low), None)
        here = here / (match or part)
    return here


async def _scan_music() -> dict:
    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(f"{AUDIPLEX_URL}/api/library/scan/music", headers=_headers())
    resp.raise_for_status()
    return resp.json()


async def _set_kind(track_ids: list[int], kind: str) -> dict:
    return await _put("/api/playback/content-kind", {"kind": kind, "track_ids": track_ids})


async def _find_added(folder: Path, size: int, title: str) -> dict | None:
    try:
        tracks = await _get(f"/api/music/folders/tracks?path={quote(str(folder), safe='')}"
                            "&include_clips=true")  # #7768: an add can be kind 'clip'
    except Exception:
        return None
    for t in tracks or []:
        if t.get("file_size") == size:
            return t
    key = _match_key(title)
    return next((t for t in tracks or [] if _match_key(t.get("title") or "") == key), None)


_RETRY_HINT = "The file is in place; call dj_add_file again with the same path to finish."


async def _land_in_catalog(dest: Path, title: str, kind: str, lines: list[str]) -> str:
    """Rescan, find the track by its folder + size, set its kind. Shared by a
    fresh add and by a retry of one whose rescan or lookup didn't finish."""
    global _all_tracks_cache
    timed_out = False
    try:
        scan = await _scan_music()
        lines.append(f"  rescan: added={scan.get('added')} updated={scan.get('updated')}"
                     f" removed={scan.get('removed')}")
    except httpx.ConnectTimeout as e:  # never reached the server: not "still running"
        lines.append(f"  RESCAN FAILED (connect timeout {e}). {_RETRY_HINT}")
        return "\n".join(lines)
    except httpx.TimeoutException:
        timed_out = True
        lines.append("  rescan still running server-side; waiting for the track")
    except Exception as e:
        lines.append(f"  RESCAN FAILED ({e}). {_RETRY_HINT}")
        return "\n".join(lines)
    finally:
        _all_tracks_cache = None

    size = dest.stat().st_size
    deadline = time.monotonic() + (ADD_POLL_SECONDS if timed_out else 0)
    track = await _find_added(dest.parent, size, title)
    while track is None and time.monotonic() < deadline:
        await asyncio.sleep(ADD_POLL_INTERVAL)
        track = await _find_added(dest.parent, size, title)
    if track is None:
        unset = f" and kind {kind} is NOT set yet" if kind else ""
        lines.append(f"  NOT IN THE CATALOG YET{unset}: a full music rescan takes ~10 min (#7243). "
                     "Call dj_add_file again with the same path in 10 minutes; it won't "
                     "copy again, it finds the track and finishes the kind.")
        return "\n".join(lines)
    return await _finish_track(track, kind, lines)


async def _finish_track(track: dict, kind: str, lines: list[str]) -> str:  # #7243
    if kind:
        try:
            await _set_kind([int(track["id"])], kind)
            lines.append(f"  kind: {kind}")
        except Exception as e:
            lines.append(f"  WARNING: couldn't set kind {kind}: {e}. Run "
                         f"dj_set_kind('{kind}', [{track['id']}]) before it reaches a mix.")
    lines.append(f"  now playable: {_track_line(track)}  ->  dj_play_now([{track['id']}])")
    return "\n".join(lines)


@mcp.tool()
async def dj_add_file(
    path: str,
    approval: str,
    title: str,
    artist: str,
    album: str = "Singles",
    genre: str = "",
    kind: str = "",
    allow_longform: bool = False,
    allow_duplicate: bool = False,
) -> str:
    """Add ANY local audio file (a rendered mixtape, a recording, a download) to
    the Audiplex music library so it can be played: copies it (the source is
    never moved or changed), tags it, rescans, and returns the track id. Then
    dj_play_now([id]).

    approval: who asked and how, e.g. "Todd msg 71013: add it". Required and
        recorded; never fill it in on his behalf.
    artist/album/genre: the folder layout, as in dj_ingest (`<Artist>/<Album>/`,
        or `Artists & Albums/<Genre>/<Artist>/<Album>/`).
    kind: music|podcast|clip|ambient. Length never picks it: clips are the short
        passages, and only the scanner's Clips folder or this argument make one
        (#7768). Mixes and pools already skip music over 20 min. Mixtapes: artist
        "Pumpkin Spice", album "Mixtapes". Find one later with
        dj_search(..., include_longform=True) (#7243).
    allow_longform: required for anything 15+ minutes.
    allow_duplicate: required if the library already looks to have this title.
    Calling it again with the same path never copies twice: it reports the track,
    or finishes a rescan/lookup that didn't complete the first time.
    """
    said = (approval or "").strip()
    if not said:
        return ("Refusing: `approval` is empty. Ask Todd first and pass what he "
                "said — this copies a file into his library.")
    src = Path((path or "").strip().strip('"'))
    if not src.is_file():
        return f"Refusing: no file at {src}."
    suffix = src.suffix.lower()
    if suffix not in ADD_FILE_EXTENSIONS:
        return (f"Refusing: {suffix or 'no extension'} isn't a format the library "
                f"plays. Allowed: {', '.join(sorted(ADD_FILE_EXTENSIONS))}.")
    final_title, final_artist = (title or "").strip(), (artist or "").strip()
    if not final_title:
        return "Refusing: no title. Pass title=..."
    if not final_artist:
        return ("Refusing: no artist. The artist is the folder name the scanner "
                "reads, so a blank one lands this in the untagged pile. Pass artist=...")
    kind = (kind or "").strip().lower()
    if kind and kind not in ("music", "podcast", "clip", "ambient"):
        return f"Refusing: kind '{kind}' isn't one of music, podcast, clip, ambient."
    final_album = (album or "").strip() or "Singles"
    source_uri = src.resolve().as_uri()

    with _taste_db() as conn:
        prior = conn.execute(
            "SELECT * FROM candidates WHERE query = ? AND url = ? AND ingested_at IS NOT NULL"
            " ORDER BY id DESC LIMIT 1",
            (LOCAL_ADD_QUERY, source_uri),
        ).fetchone()
    if prior and Path(prior["ingested_path"]).is_file():
        prior_dest = Path(prior["ingested_path"])
        lines = [f"Already added on {prior['ingested_at']} → {prior_dest}. Nothing copied."]
        track = await _find_added(prior_dest.parent, prior_dest.stat().st_size, prior["title"])
        if track:  # #7243: the first call may have given up before the scan landed it: finish the kind
            return await _finish_track(track, kind, lines)  # #7768
        return await _land_in_catalog(prior_dest, prior["title"], kind, lines)  # #7768

    dur = await asyncio.to_thread(_audio_duration, src)
    if dur and dur >= LONGFORM_SECONDS and not allow_longform:
        return (f"Refusing: that file is {_fmt_duration(dur)}. Check it's really what "
                "Todd wants in the library, then pass allow_longform=True.")

    if not allow_duplicate:
        try:
            have = {_match_key(t.get("title") or "") for t in await _all_music_tracks()}
        except Exception:
            have = set()
        if _match_key(final_artist, final_title) in have or _match_key(final_title) in have:
            return (f"Refusing: the library already looks to have '{final_artist} - "
                    f"{final_title}'. dj_search to check; pass allow_duplicate=True "
                    "if it really is a different recording.")

    try:
        root = await _music_root()
    except Exception as e:
        return f"Can't resolve the music root: {e}"
    parts = [_safe_name(final_artist), _safe_name(final_album)]
    if genre.strip():
        parts = [GENRE_PARENT, _safe_name(genre.strip())] + parts
    dest_dir = _on_disk_dir(root, parts)
    dest = dest_dir / f"{_safe_name(final_title, 'track')}{suffix}"
    if dest.exists():
        return f"Refusing: {dest} already exists. Nothing copied."

    # One copy, straight into the album folder as .partial (an extension the
    # scanner ignores), tagged there, then renamed in place: atomic, so no
    # rescan ever sees half a file, and no second copy across drives.
    partial = dest.with_name(dest.name + ".partial")
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_copy_background, src, partial)
        await asyncio.to_thread(_write_tags_any, partial, suffix, final_title,
                                final_artist, final_album)
        os.replace(partial, dest)
    except Exception as e:
        partial.unlink(missing_ok=True)
        return f"Nothing added: {e}"

    with _taste_db() as conn:
        conn.execute(
            "INSERT INTO candidates (created_at, query, url, title, artist, duration,"
            " approval, ingested_at, ingested_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), LOCAL_ADD_QUERY, source_uri, final_title, final_artist, dur,
             said, _now(), str(dest)),
        )

    lines = [
        f"Added: {final_artist} - {final_title} ({_fmt_duration(dur)})",
        f"  {dest}",
        f'  approved: "{said}"',
    ]
    return await _land_in_catalog(dest, final_title, kind, lines)  # #7768


# ----- DJ Pool & Specs: persistent mix configuration (#5470, #5473, #5477, #5495) -----
#
# #5495: the pool is owned by the Audiplex SERVER process (its bus hook tops it
# up on every track change). This MCP server is a different process, so every
# pool/spec tool goes over HTTP; importing the pool module here would mutate a
# private copy the server never sees. Source resolution stays here (it is the
# same catalog walk dj_mix uses); the server only ever receives track ids.


async def _resolve_lanes(
    sources: list[dict],
    budget_s: float | None = None,
    timed_out: list[str] | None = None,
) -> tuple[dict[str, list[int]], list[str]]:
    """Resolve spec sources into lanes {label: [track_ids]} plus the empty labels.

    A source may be {"kind": "tracks", "ids": [...]} (explicit ids, from
    dj_spec_add add_tracks). A no-match or an unknown folder path is an empty
    lane, never an exception; a 401 still raises PermissionError.

    budget_s (#3910): total seconds for the whole resolve. A source still
    unresolved when it runs out gets no lane at all and its label is appended
    to `timed_out`, so the caller can start from what did resolve.
    """
    lanes: dict[str, list[int]] = {}
    empty: list[str] = []
    deadline = time.monotonic() + budget_s if budget_s is not None else None
    for src in sources:
        kind = str(src.get("kind", "folder"))
        query = str(src.get("query", ""))
        label = str(src.get("label") or query or kind)
        why = ""  # #2806: an unknown kind says which kinds exist, not just "0 tracks"
        if kind == "tracks" and src.get("ids"):
            ids = [int(i) for i in src.get("ids") or []]
        else:
            try:
                resolve = _resolve_source(kind, query, recursive=bool(src.get("recursive", True)))
                if deadline is not None:  # #3910
                    resolve = asyncio.wait_for(resolve, max(0.0, deadline - time.monotonic()))
                _, tracks = await resolve
            except asyncio.TimeoutError:  # #3910
                if timed_out is not None:
                    timed_out.append(label)
                continue
            except LookupError as e:  # #2806
                tracks, why = [], f" ({e})"
            except httpx.HTTPStatusError:
                tracks = []
            ids = [int(t["id"]) for t in tracks]
        lanes.setdefault(label, [])
        lanes[label].extend(i for i in ids if i not in lanes[label])
        if not ids:
            empty.append(label + why)  # #2806
    return lanes, empty


def _counts(lanes: dict[str, list[int]]) -> str:
    return ", ".join(f"{label}: {len(ids)}" for label, ids in lanes.items())


async def _get_spec(spec: str) -> dict | str:
    """The saved spec, or a sayable error string."""
    try:
        return await _get(f"/api/playback/mix-specs/{quote(spec, safe='')}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return f"ERROR: Spec '{spec}' not found"
        return f"ERROR reading spec '{spec}': {e}"


async def _pool_owns_spec(spec_id) -> bool:
    """Is the running pool the one started from this spec?"""
    try:
        status = await _get("/api/playback/pool")
    except Exception:
        return False
    return bool(status.get("active")) and status.get("spec_id") == spec_id


@mcp.tool()
async def dj_spec_save(
    name: str,
    request_text: str,
    sources: list[dict],
    balance: str = "even",
    ahead: int = 4,
    exclude_recent_hours: float = 12,
    allow_empty: bool = False,
    priority_lane: bool | None = None,  # #1006
) -> str:
    """Save a DJ mix spec on the server.

    Resolves each source and returns per-source track counts. Refuses (returns
    error, no save) if any named source resolves to 0 tracks unless
    allow_empty=True (#5473).

    name:                 unique spec name
    request_text:         Todd's request verbatim (for reference)
    sources:              [{kind, query, recursive?, label}, ...]
    balance:              "even", "proportional", or "none"
    ahead:                how many tracks to keep queued (default 4)
    exclude_recent_hours: hours to exclude recently-played tracks (default 12)
    allow_empty:          allow sources that resolve to 0 tracks
    priority_lane:        True = this spec's pool also gets the "priorities" lane (Todd's
                          YouTube folder + Cirque, #1006). Leave it unset for rides, PT,
                          sleep and any set Todd hand-picked; None keeps the saved value.
    """
    try:
        lanes, empty = await _resolve_lanes(sources)
    except PermissionError as e:
        return str(e)
    if empty and not allow_empty:
        return f"REFUSED: empty source(s): {', '.join(empty)}. Nothing saved."
    saved = await _post("/api/playback/mix-specs", {
        "name": name,
        # #5530: the seed spec keeps Todd's verbatim messages as a list; the
        # TEXT column needs a string, so structured request text goes as JSON.
        "request_text": request_text if isinstance(request_text, str)
        else json.dumps(request_text, ensure_ascii=False),
        "sources": sources,
        "balance": balance,
        "ahead": ahead,
        "exclude_recent_hours": exclude_recent_hours,
        "last_counts": {label: len(ids) for label, ids in lanes.items()},
        **({"priority_lane": bool(priority_lane)} if priority_lane is not None else {}),  # #1006
    })
    return f"Saved spec '{name}' (id {saved.get('id')}): {_counts(lanes)}"


POOL_DEPTH = 300  # #3644: tracks queued after the current song by a pool
POOL_REFILL_AT = 20  # #3644
POOL_RESOLVE_BUDGET_S = 30.0  # #3910: dj_pool_set starts from what resolved by then


def _zero_lane_note(result: dict) -> str:
    """Why a lane ran dry in the initial picks, from the server's per-lane why_empty (#7108)."""
    zero = [d for d in result.get("per_lane_details") or [] if d.get("why_empty")]
    if not zero:
        return ""
    return " Lanes that ran dry: " + "; ".join(f"{d['label']}: {d['why_empty']}" for d in zero) + "."


def _pool_start_kept_ids(state: dict) -> list[int]:
    """#4051: the queue a starting pool must not re-pick = what stays: everything up to
    and including the current song. The tail after it is about to be REPLACED by
    _trim_to_pool, so excluding it starved any lane whose tracks were all in it
    (10/8: a one-lane 'whole albums' pool queued its 220 eligible tracks, the ride-set
    re-pool skipped all 220 and that lane picked zero; a re-sync, which already
    forgets the replaced tail, fixed it)."""
    queue = state.get("queue") or []
    ids = [q.get("id") for q in queue]
    idx = state.get("queue_index")
    cur = (state.get("track") or {}).get("id")
    if not isinstance(idx, int) or not (0 <= idx < len(ids)) or ids[idx] != cur:
        idx = ids.index(cur) if cur in ids else len(ids) - 1
    return [t for t in ids[: idx + 1] if isinstance(t, int)]


TRIM_OK = " The queue after the current song is now the pool's"  # #4114: start_now keys on it
START_NOW_LATE_ACK_S = 12.0  # #5579: extra wait for a slow skip ack before start_now resumes


async def _start_pool_now(trim: str, state: dict) -> str:  # #4114
    """start_now: jump to the pool's first pick and play it in THIS call. On 10/9 an
    LLM turn between dj_pool_set, dj_skip and dj_resume cost 38 s of a ride start.
    Only after the trim landed: a failed or unconfirmed replace sends nothing."""
    if not trim.startswith(TRIM_OK):
        return "\nstart_now: the queue trim did not land, so NO skip or resume was sent."
    sent = await _enqueue("skip", {})
    skip = await _acked(sent, "skip to the pool's first pick")
    if skip.startswith("NOT DONE (unconfirmed)") and isinstance(sent, dict) and sent.get("id") is not None:
        # #5579: 11/05 the skip acked just after the 8 s wait and the player sat paused. Wait a
        # little longer for THAT ack and resume only on ok: a blind resume could sit queued (no
        # expiry) on an unreachable phone and start music hours later, or resume the old song
        # after a skip that failed.
        late = await _ack_row(int(sent["id"]), START_NOW_LATE_ACK_S)
        if late is not None and late.get("ack_status") == "ok":
            skip = (f"DONE: skip to the pool's first pick (command #{sent['id']}, device acked ok"
                    f" after the {ACK_WAIT_S:g}s wait).")
    if not skip.startswith("DONE"):
        return f"\nstart_now: {skip} No resume was sent."
    if state.get("playing"):
        return f"\nstart_now: {skip}"
    data = await _enqueue("resume", {})
    if isinstance(data, str):
        return f"\nstart_now: {skip}\n" + _held_result(data)
    return f"\nstart_now: {skip}\n" + await _result(data, 0)


async def _trim_to_pool(picks: list[int], state: dict) -> str:
    """One-time queue trim when a pool starts (#5495): the pool's first picks
    replace whatever was queued after the current song. Same delivery as
    dj_mix: replace_upcoming, or on an old phone build a play_now swap at the
    next song boundary (never mid-song, never while paused)."""
    track = state.get("track") or {}
    if track.get("id") is None or not state.get("queue"):
        data = await _enqueue("play_now", {"track_ids": picks})
        if isinstance(data, str):
            return " " + data
        result = await _result(data, len(picks))  # #2843 (Jarvis rider 2): a verdict, not "starts now"
        return (f"\n{result}Nothing was loaded, so the pool's first picks were sent to start "
                f"now (command #{data.get('id')}).")
    if not await _device_lacks_replace_upcoming():
        data, ack, tail_note = await _replace_upcoming_chunked(picks)  # #6913
        if isinstance(data, str):
            return " " + data
        if ack is None:
            return (f" Sent replace_upcoming (command #{data['id']}) after the current song;"
                    " no ack yet - check dj_command_status." + tail_note)
        if ack.get("ack_status") == "ok":
            return (f"{TRIM_OK} {len(picks)} track(s)"  # #4114
                    f" (command #{data['id']}{tail_note}).")
        if ack.get("ack_status") != "unknown_type":
            return f" The phone refused the trim: {ack.get('ack_status')} {ack.get('ack_detail') or ''}".rstrip()
    old = _SWAP.get("task")
    if old is not None and not old.done():
        old.cancel()
    if not state.get("playing"):
        return (" Old phone build and the player is paused: swapping the queue would start"
                " music, so NOTHING was sent; the old queue plays first.")
    rem = _remaining_ms(state)
    wait = max(SWAP_MIN_WAIT_S, (rem or 0) / 1000 + 60)
    _SWAP["ids"] = list(picks)
    _SWAP["task"] = asyncio.create_task(_boundary_swap(list(picks), int(track["id"]), wait))
    _swap_set("pending", f"{len(picks)} pool track(s) replace the queue when the current song ends")
    return " Old phone build: the pool's picks replace the queue when the current song ends (dj_mix_status)."


@mcp.tool()
async def dj_pool_set(
    spec: str | None = None,
    spec_id: int | None = None,
    sources: list[dict] | None = None,
    balance: str | None = None,
    ahead: int | None = None,
    exclude_recent_hours: float | None = None,
    allow_empty: bool = False,
    refill_at: int | None = None,
    starvation_picks: int | None = None,
    starvation_minutes: float | None = None,
    no_repeat_picks: int | None = None,
    replace_set: bool = False,
    replace_reason: str = "",
    start_now: bool = False,  # #4114
    priority_lane: bool | None = None,  # #1006
) -> str:
    """Start (or replace) the rolling DJ pool from a saved spec or inline sources.

    Once running, the SERVER keeps a deep queue after the current song (#3644:
    `ahead` tracks, default 300, refilled once fewer than `refill_at` remain),
    so the phone's Now Playing shows the set like a loaded queue: round-robin across lanes (one lane per
    source) with a starvation rule, skipping recently-played recordings and
    anything already queued. Starting it replaces what was queued after the
    current song with the pool's first picks, once.

    spec / spec_id:       a saved spec (by name or id); its cues are armed too
    sources:              inline sources if no spec: [{kind, query, recursive?, label}]
    balance:              "even", "proportional", or "none" (spec value, else even)
    ahead:                how many tracks to queue after the current song (default 300;
                          a saved spec's old small value is raised to that)
    refill_at:            top up once fewer than this many are left (default 20)
    exclude_recent_hours: skip recently-played recordings (spec value, else 12)
    allow_empty:          a source that resolves to 0 tracks REFUSES unless True
    starvation_picks / starvation_minutes: a lane unpicked this long jumps the line
    no_repeat_picks:      a lane that has played everything recycles its tracks,
                          but never one picked in the last this-many picks
                          (default 30, about two hours)
    replace_set / replace_reason: a single inline source REFUSES while a saved set
                          (a spec with 2+ lanes, e.g. todd-ride-mix) exists, because
                          it replaces the whole mix with one lane (#4054, 10/8: a
                          'whole albums' bucket became the entire ride). To add a
                          bucket to the mix use dj_bucket_load / dj_spec_add instead.
                          Only a deliberate one-lane pool passes replace_set=True
                          with a reason.
    start_now:            True = play the pool's first pick NOW, in this same call
                          (skip + resume after the queue trim lands; #4114). Use it
                          for a ride start instead of separate dj_skip / dj_resume.
                          If the trim fails, nothing else is sent.
    priority_lane:        True/False overrides the spec's priority_lane flag (#1006): the
                          "priorities" lane adds Todd's YouTube folder + Cirque. Off unless
                          asked; never for a ride, PT, sleep or a set Todd hand-picked.
    Picks within a lane are shuffled.

    First one there wins (#7408): a pool that STARTS music (start_now, or nothing
    playing) is refused, with nothing sent, if another persona started music or a
    book in the last 60 s. Leave it, or ask Todd. replace_reason quoting Todd's
    words or citing his msg id overrides it, and is logged.
    """
    claim_id = None  # #7408
    try:
        saved: dict = {}
        if spec is None and spec_id is not None:
            match = [s for s in await _get("/api/playback/mix-specs") if s.get("id") == spec_id]
            if not match:
                return f"ERROR: no saved spec with id {spec_id}"
            spec = match[0]["name"]
        if spec is not None:
            got = await _get_spec(spec)
            if isinstance(got, str):
                return got
            saved = got
            spec_id = saved.get("id")
            sources = saved.get("sources") or []
        if not sources:
            return "ERROR: no sources given and no spec named."
        if spec is None and len(sources) == 1:  # #4054
            try:
                listed = await _get("/api/playback/mix-specs")
            except Exception:
                listed = []
            listed = [s for s in (listed if isinstance(listed, list) else []) if isinstance(s, dict)]
            for s in listed:  # #4054 a server older than the list-with-sources: read each spec
                if "sources" not in s and s.get("name"):
                    try:
                        got = await _get_spec(s["name"])
                    except Exception:
                        continue
                    if isinstance(got, dict):
                        s["sources"] = got.get("sources")
            sets = [s for s in listed if len(s.get("sources") or []) >= 2]
            if sets and not (replace_set and replace_reason.strip()):
                names = ", ".join(f"'{s.get('name')}'" for s in sets[:5])
                return (f"REFUSED, pool not started: one inline source would replace the whole mix, and "
                        f"saved set(s) exist: {names}. To ADD this source to the ride mix use "
                        f"dj_bucket_load(bucket, spec='todd-ride-mix') or dj_spec_add, then "
                        f"dj_pool_set(spec='todd-ride-mix'). Only if Todd asked for this source alone: "
                        f"dj_pool_set(sources=[...], replace_set=True, replace_reason='<his words>').")
        balance = balance or saved.get("balance") or "even"
        # #3644: the pool is a visible queue now. Saved specs carry the old
        # default of 4, so an unspecified ahead is never shallower than this.
        ahead = int(ahead if ahead is not None else max(int(saved.get("ahead") or 0), POOL_DEPTH))
        refill_at = int(refill_at if refill_at is not None else min(POOL_REFILL_AT, ahead))
        if exclude_recent_hours is None:
            exclude_recent_hours = saved.get("exclude_recent_hours", 12)

        slow: list[str] = []  # #3910: start from what resolved rather than hang
        lanes, empty = await _resolve_lanes(sources, budget_s=POOL_RESOLVE_BUDGET_S, timed_out=slow)
        if empty and not allow_empty:
            return (f"REFUSED, pool not started: empty source(s): {', '.join(empty)}. "
                    f"Per lane: {_counts(lanes)}. Fix the source or pass allow_empty=True.")
        if not lanes:
            return (f"ERROR: no source resolved within {POOL_RESOLVE_BUDGET_S:g}s "
                    f"({', '.join(slow)}). The pool was not started.")

        state = await _get("/api/playback/state")
        track = state.get("track") or {}
        cur = track.get("id")
        queue = state.get("queue") or []
        if (state.get("stop") or {}).get("latched"):  # #6913: the server refuses it too
            return (f"STOPPED: {(state.get('stop') or {}).get('latch_reason')}. The pool was not "
                    "started. If Todd asks for music again, dj_play_now lifts the stop.")
        if cur is None or not queue:  # #3493: this pool would START music, so refuse before saving it
            muted = _mute_hold("play_now")
            if muted:
                return _held_result(muted)
        if start_now or cur is None or not queue:  # #7408 this call starts music: claim before any send
            claim_id, refused = await _claim_start("music", f"pool {spec}" if spec else "pool", replace_reason)
            if refused:
                return refused
        body: dict = {
            "spec_id": spec_id,
            "lanes": lanes,
            "balance": balance,
            "ahead": ahead,
            "refill_at": refill_at,
            "exclude_recent_hours": exclude_recent_hours,
            "queued_ids": _pool_start_kept_ids(state),  # #4051
            "replace_reason": replace_reason.strip() or None,  # #4054 kept in pool state
        }
        starve = {}
        if starvation_picks is not None:
            starve["check_interval_picks"] = int(starvation_picks)
        if starvation_minutes is not None:
            starve["check_interval_minutes"] = float(starvation_minutes)
        if starve:
            body["starvation_config"] = starve
        if no_repeat_picks is not None:  # #7108
            body["no_repeat_picks"] = int(no_repeat_picks)
        if priority_lane is not None:  # #1006
            body["priority_lane"] = bool(priority_lane)
        if cur is None or not queue:
            body["prime_current_id"] = 0
        elif cur > 0:
            body["prime_current_id"] = cur
        result = await _post("/api/playback/pool", body)
    except PermissionError as e:
        await _release_start(claim_id)  # #7408
        return str(e)
    except BaseException:
        await _release_start(claim_id)  # #7408
        raise

    head = (f"Pool set: {len(lanes)} lane(s) ({_counts(lanes)}), balance={balance}, "
            f"ahead={ahead}" + (f", spec '{spec}'" if spec else "") + ".")
    if slow:  # #3910
        head += (f" SKIPPED (still resolving after {POOL_RESOLVE_BUDGET_S:g}s): {', '.join(slow)}; "
                 "re-run dj_pool_set to add them.")
    head += _zero_lane_note(result)  # #7108
    if "prime_current_id" not in body:
        await _release_start(claim_id)  # #7408 nothing started now
        return head + " A live stream or DJ break is on; the pool fills in after it."
    picks = result.get("initial_picks") or []
    key = _pool_key(spec, lanes)
    held = _held_picks_for(key) if body["prime_current_id"] == 0 else None
    if held:  # #5614: the retry after an intro plays the song the intro named
        await _forget_picks([t for t in picks if t not in held])
        picks = held
    if not picks:
        await _release_start(claim_id)  # #7408
        return head + " No eligible picks right now (everything recent or already queued)."
    sent_at = time.time()  # #5476 now-playing from before this cannot count as the start
    try:  # #7408
        trim = await _trim_to_pool(picks, state)
    except BaseException:
        await _release_start(claim_id)
        raise
    kind = _held_kind(trim.strip())
    if kind == "announce_first":  # #5614: keep these picks for the retry; the intro needs "First up"
        _HELD_PICKS.update(key=key, picks=list(picks), at=time.time())
        await _release_start(claim_id)  # #7408 nothing plays until the intro's retry
        return head + trim + await _first_up_notes(picks[0])
    _HELD_PICKS.clear()  # #5614 one hold at a time: any other outcome ends it
    if (kind != "not_sent" or "NOTHING was sent" in trim or "nothing was sent" in trim
            or "refused the trim" in trim):  # #4051 undelivered picks don't count
        await _forget_picks(picks)
        await _release_start(claim_id)  # #7408
        return head + trim
    if body["prime_current_id"] == 0:  # #4056 the pool starts the music: its first song's notes come with it
        trim += await _confirmed_first_up(picks, sent_at)  # #5476 the song the phone plays, not picks[0]
    elif start_now:  # #4114
        skip_at = time.time()  # #5476
        trim += await _start_pool_now(trim, state)
        if "DONE: skip" in trim:  # the first pick is up: its notes come with it, as #4056
            trim += await _confirmed_first_up(picks, skip_at)  # #5476
    return head + trim


FIRST_UP_CONFIRM_S = 5.0  # #5476 the longest the reply waits for the phone's now-playing
FIRST_UP_POLL_S = 0.5  # #5476
FIRST_UP_UNCONFIRMED = (" First up: not confirmed yet - check dj_now_playing before"
                        " naming the song.")  # #5476 never a guess


async def _confirmed_first_up(picks: list[int], sent_at: float) -> str:  # #5476
    """' First up: <song>...' for the track the PHONE reports playing, read from a
    now-playing state the server received after the start was sent (the phone
    posts one right after its ack; a state from before the command is paused or on
    a song that is not a pick, so it cannot pass). On 11/10 the
    server's five-star guard sent the pool's picks in another order, so naming
    picks[0] named the second song (Todd's third report). Only a pick counts, so a
    stale previous track is never named; no fresh state within FIRST_UP_CONFIRM_S
    gives FIRST_UP_UNCONFIRMED. Runs after the start was sent, so it never delays music."""
    deadline = time.monotonic() + FIRST_UP_CONFIRM_S
    sent = set(picks)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return FIRST_UP_UNCONFIRMED
        try:  # a slow read never stretches the budget
            st = await asyncio.wait_for(_get("/api/playback/state"), timeout=left)
        except Exception:
            st = {}
        st = st if isinstance(st, dict) else {}
        tid = (st.get("track") or {}).get("id")
        if (st.get("playing") and tid in sent
                and float(st.get("updated_at") or 0) >= sent_at):
            return (await _first_up_notes(tid)
                    or f" First up: track {tid} is confirmed playing; dj_now_playing has its title.")
        if deadline - time.monotonic() < FIRST_UP_POLL_S:
            return FIRST_UP_UNCONFIRMED
        await asyncio.sleep(FIRST_UP_POLL_S)


_HELD_PICKS: dict = {}  # #5614 {"key", "picks", "at"}: picks an announce refusal named


def _pool_key(spec, lanes: dict) -> str:  # #5614: same spec + same resolved lanes = same pool
    return json.dumps([spec, {k: sorted(v) for k, v in lanes.items()}], sort_keys=True)


def _held_picks_for(key: str, now: float | None = None) -> list[int] | None:  # #5614
    now = time.time() if now is None else now
    if _HELD_PICKS.get("key") == key and now - _HELD_PICKS.get("at", 0) <= ANNOUNCE_WINDOW_S:
        return list(_HELD_PICKS["picks"])
    return None


async def _forget_picks(track_ids: list[int]) -> None:  # #4051 undelivered picks leave history
    if not track_ids:
        return
    try:
        await _post("/api/playback/pool/forget", {"track_ids": track_ids})
    except Exception:
        pass


async def _first_up_notes(track_id: int) -> str:  # #4056
    """' First up: <song>. SOURCED FACTS: ...' for the song a pool starts with, from
    Radio Free Luna's notes store via Pantheon's song_notes (the same lookup the
    [DJ BRIDGE] uses), so the bike-start intro has facts with no extra step.
    The song alone when there are no notes; '' on any error."""
    try:
        t = await _get(f"/api/music/tracks/{track_id}")
        item = {"title": t.get("title"), "artist": t.get("artist_name")}
        src = _pantheon_src()
        if not src.is_dir():
            return ""
        if str(src) not in sys.path:
            sys.path.append(str(src))  # append: Pantheon names must not shadow ours
        import song_notes
        notes = song_notes.rfl_notes(item, max_facts=2)
        text = f" First up: {song_notes.song(item)}."
        if notes:
            text += (" SOURCED FACTS (weave in 1, nothing beyond these): "
                     + "; ".join(f"{n['text']} ({n['source']})" for n in notes) + ".")
        return text
    except Exception as e:
        print(f"[first-up notes] {track_id}: {e!r}", file=sys.stderr, flush=True)
        return ""


@mcp.tool()
async def dj_pool_status() -> str:
    """Get current DJ pool status: per-lane details and pending cues."""
    status = await _get("/api/playback/pool")
    if not status.get("active"):
        return "Pool is not running"

    n_lanes = len(status.get("lanes") or [])
    try:  # #4054 "set X, N lanes" so a one-lane ride is obvious
        name = next((s.get("name") for s in await _get("/api/playback/mix-specs")
                     if s.get("id") == status.get("spec_id")), None)
    except Exception:
        name = None
    set_label = f"set '{name}'" if name else "inline (no saved set)"
    lines = [
        f"Pool status: {set_label}, {n_lanes} lane(s)" + (" - ONE LANE" if n_lanes == 1 else "")
        + (f" (replaced the set: {status['replace_reason']})" if status.get("replace_reason") else "") + ":",
        f"  Balance: {status.get('balance_mode')}, Ahead: {status.get('ahead')}",
        f"  Total tracks: {status.get('eligible_count')}, Queued this session: {status.get('played_this_session_count')}",
        "Lanes:",
    ]
    for lane in status.get("lanes", []):
        exhausted_mark = " [EXHAUSTED]" if lane.get("exhausted") else ""
        last_played = f" (last {lane.get('minutes_since_played')}m ago)" if lane.get("minutes_since_played") else ""
        lines.append(
            f"  {lane['label']:20} {lane['remaining']:3} remaining, "
            f"{lane['played_count']:3} played{exhausted_mark}{last_played}"
        )
    cues = status.get("cues") or status.get("pending_cues") or []
    if cues:
        lines.append(f"Pending cues: {len(cues)}")
        for cue in cues[:6]:
            trig = cue.get("trigger") or {}
            held = f", held {cue.get('held_boundaries')}x" if cue.get("held_boundaries") else ""
            lines.append(
                f"  Cue #{cue.get('id')} [{cue.get('status', 'pending')}{held}] "
                f"{trig.get('kind')} {trig.get('track_id') or ''}: {cue.get('say') or 'n/a'}"
            )
    chimes = status.get("chimes") or {}
    if chimes:
        if status.get("chimes_unsupported"):
            state = "UNSUPPORTED by the phone app (disabled this session)"
        else:
            state = "on" if chimes.get("enabled") else "off"
        strikes = "on" if chimes.get("hour_strikes") else "off"
        last = f", last: {chimes.get('last_result')}" if chimes.get("last_result") else ""
        lines.append(f"Chimes: {state}, volume {chimes.get('volume')}, hour strikes {strikes}{last}")
    outro = status.get("outro")
    if outro:
        pause = f", pause {outro.get('pause_state')}" if outro.get("pause_state") else ""
        said = f": {outro.get('say')}" if outro.get("say") else ""
        lines.append(f"Outro armed: after track {outro.get('track_id')}, {outro.get('status')}{pause}{said}")
    return "\n".join(lines)


@mcp.tool()
async def dj_chimes(
    enabled: bool | None = None, volume: float | None = None, hour_strikes: bool | None = None
) -> str:
    """Westminster quarter chimes during a DJ pool (#5499): on/off, volume 0-1
    (default 0.12, under the music), and whether :00 also strikes the hour.
    Chimes ring at :15 :30 :45 :00 on the phone's bed layer only while a pool
    is running and music is playing; never while Todd is talking."""
    body = {k: v for k, v in
            {"enabled": enabled, "volume": volume, "hour_strikes": hour_strikes}.items()
            if v is not None}
    try:
        s = await _patch("/api/playback/pool/chimes", body)
    except PermissionError as e:
        return str(e)
    state = "on" if s.get("enabled") else "off"
    strikes = "on" if s.get("hour_strikes") else "off"
    return f"Chimes {state}, volume {s.get('volume')}, hour strikes {strikes}."


@mcp.tool()
async def dj_pool_stop() -> str:
    """Stop the rolling DJ pool (what is already queued keeps playing)."""
    result = await _delete("/api/playback/pool")
    ended = " Public DJ mode is off too (the set is over)." if result.get("public_ended") else ""  # #5762
    book = await _paused_book_line()  # #4052
    if result.get("stopped"):
        return "Stopped the rolling pool." + ended + book
    return "No rolling pool was running." + ended + book


# ----- DJ Mix Specs: create/manage persistent specs (#5477) -----


@mcp.tool()
async def dj_spec_add(
    spec: str,
    add_sources: list[dict] | None = None,
    add_tracks: list[int] | None = None,
    replan: bool = True,
) -> str:
    """Add sources or specific tracks to a saved mix spec; re-syncs the pool if it is running this spec.

    Refuses (nothing saved) if any new source resolves to 0 tracks.

    add_sources: [{kind, query, recursive?, label}, ...]
    add_tracks:  [track_id, ...] (stored as one "added tracks" source)
    replan:      False = the live pool only gains the lane; the queued songs stay
                 and the new lane is picked from at the next top-up (#4054)
    """
    new = list(add_sources or [])
    if add_tracks:
        new.append({"kind": "tracks", "ids": [int(i) for i in add_tracks], "label": "added tracks"})
    if not new:
        return "Nothing to add."
    saved = await _get_spec(spec)
    if isinstance(saved, str):
        return saved
    try:
        new_lanes, empty = await _resolve_lanes(new)
        if empty:
            return f"REFUSED, spec unchanged: empty source(s): {', '.join(empty)}."
        body: dict = {"add_sources": new, "replan": replan}  # #4054
        if await _pool_owns_spec(saved.get("id")):
            lanes, _ = await _resolve_lanes(saved.get("sources") or [])
            for label, ids in new_lanes.items():
                lanes.setdefault(label, []).extend(i for i in ids if i not in lanes[label])
            body["lanes"] = lanes
        result = await _patch(f"/api/playback/mix-specs/{quote(spec, safe='')}", body)
    except PermissionError as e:
        return str(e)
    synced = " (pool re-synced)" if result.get("pool_resynced") else ""
    return f"Added to spec '{spec}': {_counts(new_lanes)}{synced}"


@mcp.tool()
async def dj_spec_remove(spec: str, remove_sources: list[str] | None = None) -> str:
    """Remove sources (by query or label) from a saved mix spec; re-syncs the pool if it is running this spec."""
    if not remove_sources:
        return "Nothing to remove."
    saved = await _get_spec(spec)
    if isinstance(saved, str):
        return saved
    gone = set(remove_sources)
    before = saved.get("sources") or []
    remaining = [s for s in before if s.get("query") not in gone and s.get("label") not in gone]
    try:
        body: dict = {"remove_sources": list(remove_sources)}
        if await _pool_owns_spec(saved.get("id")):
            body["lanes"], _ = await _resolve_lanes(remaining)
        result = await _patch(f"/api/playback/mix-specs/{quote(spec, safe='')}", body)
    except PermissionError as e:
        return str(e)
    synced = " (pool re-synced)" if result.get("pool_resynced") else ""
    return f"Removed {len(before) - len(remaining)} source(s) from spec '{spec}'{synced}"


@mcp.tool()
async def dj_spec_note(
    spec: str,
    after_track_id: int | None = None,
    play_track_id: int | None = None,
    say: str | None = None,
    trigger_kind: str = "track_end",
    clip_id: str | None = None,
    agent: str | None = None,
) -> str:
    """Add a cue/note to a mix spec.

    Cues fire when a trigger matches and can play a track, speak patter, or
    both. trigger_kind 'track_end' + after_track_id: the patter plays right
    after that song ends; 'track_start': right before that song starts.
    say= is rendered to audio NOW in the DJ voice (the same synthesis
    dj_announce uses) and stored as a clip on the cue, so nothing is spoken
    live when it fires. A cue is held while Todd is talking and dropped if he
    spoke after it was rendered. agent: who wrote the patter (shown on the
    clip title, e.g. "DJ break · Jarvis"); defaults to DJ_PERSONA_NAME.
    If the running pool is this spec's, the cue is armed on it immediately.
    """
    body: dict = {
        "after_track_id": after_track_id,
        "play_track_id": play_track_id,
        "say": say,
        "trigger_kind": trigger_kind,
        "clip_id": clip_id,
    }
    say_text = (say or "").strip()
    if say_text and not clip_id:  # #5480: render ahead of time, never live at fire time
        who = agent or dj_persona.persona_name()
        title = f"DJ break · {who}"
        clip = await _render_clip(say_text, title)
        if isinstance(clip, str):
            return f"ERROR: cue not added, the patter could not be rendered: {clip}"
        body.update(
            clip_id=clip["clip_id"],
            clip_title=title,
            clip_duration=clip.get("duration_seconds"),
            rendered_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            voice=tts_backend.voice(),
            agent=who,
        )
    try:
        cue = await _post(f"/api/playback/mix-specs/{quote(spec, safe='')}/notes", body)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return f"ERROR: Spec '{spec}' not found"
        raise
    rendered = f" (patter pre-rendered as clip #{body['clip_id']})" if body.get("clip_title") else ""
    return f"Added cue to spec '{spec}': {cue.get('id')}{rendered}"


@mcp.tool()
async def dj_spec_notes(spec: str) -> str:
    """List all cues/notes for a mix spec."""
    try:
        notes = (await _get(f"/api/playback/mix-specs/{quote(spec, safe='')}/notes")).get("notes") or []
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return f"ERROR: Spec '{spec}' not found"
        raise
    if not notes:
        return f"Spec '{spec}' has no cues"
    summary = [
        f"  Cue #{n['id']}: after track {(n.get('trigger') or {}).get('track_id')}, say '{n.get('say') or ''}'"
        for n in notes
    ]
    return f"Spec '{spec}' cues:\n" + "\n".join(summary)


@mcp.tool()
async def dj_spec_list() -> str:
    """List all saved mix specs."""
    specs = await _get("/api/playback/mix-specs")
    if not specs:
        return "No mix specs saved"
    summary = [
        f"  {s['name']:20} | id={s.get('id')} balance={s.get('balance'):12} ahead={s.get('ahead')} | {(s.get('request_text') or '')[:50]}"
        for s in specs
    ]
    return f"Mix specs ({len(specs)}):\n" + "\n".join(summary)


@mcp.tool()
async def dj_spec_show(spec: str) -> str:
    """Show a specific mix spec's configuration and cues."""
    saved = await _get_spec(spec)
    if isinstance(saved, str):
        return saved
    sources = saved.get("sources") or []
    notes = saved.get("notes") or []
    lines = [
        f"Spec: {saved.get('name')} (id {saved.get('id')})",
        f"Request: {saved.get('request_text')}",
        f"Balance: {saved.get('balance')}, Ahead: {saved.get('ahead')}, Exclude recent: {saved.get('exclude_recent_hours')}h",
        f"Sources: {len(sources)}",
    ]
    for src in sources:
        kind = src.get("kind", "folder")
        query = src.get("query", "") if kind != "tracks" else f"{len(src.get('ids') or [])} track id(s)"
        label = src.get("label") or query
        lines.append(f"  - {kind:8} {label:20} ({query})")
    if notes:
        lines.append(f"Cues: {len(notes)}")
        for cue in notes:
            track_id = (cue.get("trigger") or {}).get("track_id")
            play = cue.get("play_track")
            lines.append(f"  - After track {track_id}: say '{cue.get('say') or ''}'" + (f", play {play}" if play else ""))
    return "\n".join(lines)


# #5448: dj_fetch_from_playlists lives in its own module (server runs as __main__).
from audiplex_mcp import playlist_fetch  # noqa: E402  #5448

playlist_fetch.register(mcp, globals())  # #5448

from audiplex_mcp import bucket_tools  # noqa: E402  #5518: themed music buckets

bucket_tools.register(mcp, globals())  # #5518

from audiplex_mcp import dj_toolkit  # noqa: E402  #2806: queue edits, pool lanes, bans

dj_toolkit.register(mcp, globals())  # #2806


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
