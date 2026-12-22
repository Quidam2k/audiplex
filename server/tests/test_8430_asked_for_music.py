"""#8430: Todd's own request for music is the heads-up, once.

2026-12-21 msg 80693: he asked for the PT set, the announce-first rule refused the start, and he
waited (80697 "I don't understand why it's taking you so long"). A plain request in the last two
minutes now lets ONE start through; a later stop cancels it; music he didn't ask for is still
announced first; and if the check itself breaks, the announcement is required.
"""

import asyncio
import datetime
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex_mcp import server as mcp_server  # noqa: E402

PT = ("Jarvis, would you do me the kindness of turning on the PT set list? I don't know if I'll have time for all of "
      "it this evening. It's something I like to listen to when I write, and at some point I might want to add some "
      "more albums to that set list. So now I'm writing that down so that I do not forget it. I may wait for the tea "
      "before I stop.")


@pytest.fixture
def chat(monkeypatch, tmp_path):
    db = tmp_path / "pantheon.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, sender TEXT, content TEXT, timestamp TEXT, "
                "room TEXT, status TEXT)")
    con.commit()
    monkeypatch.setenv("DJ_PANTHEON_DB", str(db))
    monkeypatch.setitem(mcp_server._last_dj_announce, "at", 0.0)

    def say(sender, content, ago=20, room="main", status="final"):
        t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=ago)
        con.execute("INSERT INTO messages (sender, content, timestamp, room, status) VALUES (?,?,?,?,?)",
                    (sender, content, t.strftime("%Y-%m-%dT%H:%M:%S.000Z"), room, status))
        con.commit()

    yield say
    con.close()


@pytest.fixture
def wire(monkeypatch):
    sent, st = [], {"reply": {"id": 1, "pending": 1}, "state": {"playing": False, "queue": []}}

    async def fake_get(path):
        return st["state"]

    async def fake_post(path, body):
        return {"playable": body.get("track_ids", []), "missing": []}

    async def fake_raw(cmd_type, payload):
        sent.append(cmd_type)
        return st["reply"]

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    monkeypatch.setattr(mcp_server, "_post", fake_post)
    monkeypatch.setattr(mcp_server, "_enqueue_raw", fake_raw)
    return sent, st


def _start(cmd="play_now", payload=None):
    return asyncio.run(mcp_server._enqueue(cmd, payload or {"track_ids": [1]}))


def _refused(out):
    return isinstance(out, str) and out.startswith("REFUSED (announce first)")


@pytest.mark.parametrize("text", [
    PT,
    "Jarvis, could I get you to please turn on the... the PT setlist.",
    "And turn on the set list for PT, please. All right. I have to get a new notebook.",
    "I would love to hear. The bike set start up.",
    "Oh, and Jarvis, could you please turn on the PT music set? While we do this, thank you.",
    "Jarvis, if you'd be so kind as to start up the PT set list for me, I'd be grateful",
    "start playing the bike set, please",
    "Could I get you to pause the book and put on some music?",
    "Please play some songs by Paul Simon",
    "Jarvis, turn the music back on please",
    "Could you put the bike set on?",
    "Could you switch to the PT playlist?",
    "If you could turn on the PT set, that would be lovely",
])
def test_plain_requests_count(text):
    assert mcp_server._music_request_at(text) >= 0


@pytest.mark.parametrize("text", [
    "once you started it playing, I adjusted the volume, and it appeared to adjust the global volume",
    "Yeah, I just tried to start the PT mix by tapping the little play button",
    "I was going to turn on the PT set list, but I couldn't find it.",
    "I never asked for PT to automatically start the tunes. So cut it out.",
    "So don't start the PT music, I've got other music going",
    "I'm just about to turn on the PT timer.",
    "Find out why it takes you way too long to start playing music when I leave",
    "i would rather you first start compiling ideas for songs rather than starting in with a mix",
    "Could you start a new playlist project for the Ritz?",
    "Please turn on the music ducking",
    "Turn on the PT set list. Actually, never mind.",
    "Also, playing two tracks at once was odd",
    "When I get on the bike, start the music",
    "Turn on the bike set in twenty minutes",
    "Tomorrow morning, start the PT set at seven",
    "Would you start the music if I asked?",
    "once you know it's the bike, start playing music",
    "",
])
def test_everything_else_does_not(text):
    assert mcp_server._music_request_at(text) < 0


def test_his_request_starts_music_without_an_announcement(chat, wire):
    chat("user", PT)
    assert isinstance(_start(), dict)
    assert wire[0] == ["play_now"]


def test_one_request_starts_music_once(chat, wire):  # Karen
    chat("user", PT)
    assert isinstance(_start(), dict)
    assert _refused(_start())
    assert isinstance(_start("queue"), dict)  # the rest of the same start, not a second one
    chat("user", "Could you put on the bike set?", ago=1)
    assert isinstance(_start(), dict)  # a new request is a new permission


def test_a_queue_long_after_the_start_is_not_covered(chat, wire):
    chat("user", PT)
    _start()
    path = mcp_server._request_used_path()
    used = json.loads(path.read_text(encoding="utf-8"))
    used["at"] -= mcp_server.REQUEST_APPEND_S + 5
    path.write_text(json.dumps(used), encoding="utf-8")
    assert _refused(_start("queue"))


def test_filling_a_paused_queue_does_not_spend_the_request(chat, wire):
    # dj_pool_set on a paused, loaded player: a queue tail goes out first, then the resume that starts it.
    chat("user", PT)
    wire[1]["state"] = {"playing": False, "queue": [{"index": 0, "id": 9}]}
    assert isinstance(_start("queue"), dict)
    assert isinstance(_start("resume", {}), dict)
    assert wire[0] == ["queue", "resume"]
    assert _refused(_start("resume", {}))


def test_a_start_while_something_plays_spends_the_request(chat, wire):
    chat("user", PT)
    wire[1]["state"] = {"playing": True, "queue": []}
    _start()
    wire[1]["state"] = {"playing": False, "queue": []}
    assert _refused(_start())


def test_a_stuck_transcript_is_quick():
    import time
    t0 = time.perf_counter()
    for word in ("now, ", "please also now ", "and please, "):
        mcp_server._music_request_at(word * 400 + "turn on")
    assert time.perf_counter() - t0 < 2


def test_a_start_that_sent_nothing_does_not_spend_the_request(chat, wire):
    chat("user", PT)
    wire[1]["reply"] = {"id": 0, "pending": 0}
    _start()
    wire[1]["reply"] = {"id": 2, "pending": 1}
    assert isinstance(_start(), dict)


def test_an_announced_start_spends_the_request_too(chat, wire):
    chat("user", PT, ago=60)
    chat("claude", "Starting your PT set in ten seconds.", ago=40)
    _start()
    assert mcp_server._request_used()[0] == 1


@pytest.mark.parametrize("later", ["Stop.", "Actually never mind", "pause that", "don't play it now",
                                   "kill the music", "forget it", "I changed my mind", "quiet, please"])
def test_a_later_stop_cancels_it(chat, wire, later):  # Karen
    chat("user", PT, ago=30)
    chat("user", later, ago=10)
    assert _refused(_start())
    assert wire[0] == []


def test_a_later_unrelated_line_does_not_cancel_it(chat, wire):  # msg 80697
    chat("user", PT, ago=80)
    chat("user", "I know that you heard me. I don't understand why it's taking you so long.", ago=5)
    assert isinstance(_start(), dict)


@pytest.mark.parametrize("line", [
    dict(sender="user", content=PT, ago=180),
    dict(sender="claude", content="Could you turn on the PT set list?", ago=400),
    dict(sender="system", content="Please turn on the PT set list"),
    dict(sender="user", content=PT, room="game"),
    dict(sender="user", content=PT, status="discarded"),
    dict(sender="user", content="Good morning, everybody."),
])
def test_no_request_still_needs_the_announcement(chat, wire, line):
    chat(**line)
    assert _refused(_start())
    assert wire[0] == []


def test_a_live_draft_counts(chat, wire):  # Jarvis condition 6
    chat("user", PT, status="streaming")
    assert isinstance(_start(), dict)


def test_a_broken_check_falls_back_to_the_announcement(chat, wire):  # Jarvis condition 6
    chat("user", PT)
    path = mcp_server._request_used_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert _refused(_start())
    chat("claude", "Starting the music in ten seconds.", ago=5)
    assert isinstance(_start(), dict)
    assert mcp_server._request_used()[0] == 1  # and the damaged file is good again
