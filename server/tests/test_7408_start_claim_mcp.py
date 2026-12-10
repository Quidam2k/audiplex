"""#7408 first one there wins, MCP half: the start tools take the server's start claim
before their first send. The fake server below runs the real audiplex.start_claim, so two
personas (DJ_PERSONA_NAME) share one claim table, as two MCP processes share :8100."""

import asyncio
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex import start_claim  # noqa: E402
from audiplex_mcp import server as mcp_server  # noqa: E402
from audiplex_mcp import dj_toolkit  # noqa: E402

REAL_CLAIM = mcp_server._claim_start  # conftest stubs these per test; these tests want the real ones
REAL_RELEASE = mcp_server._release_start
TODD = 'Todd msg 72801: "play Knopfler instead"'


def _status_error(code, detail):
    req = httpx.Request("POST", "http://test/api/playback/start-claim")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, json={"detail": detail}, request=req))


@pytest.fixture
def wire(monkeypatch, tmp_path):
    start_claim.reset()
    clock = {"now": 1000.0}
    sent = []
    st = {"state": {"playing": True, "queue": [{"id": 5, "index": 0}], "track": {"id": 5}},
          "route": True, "raw": None}

    async def fake_get(path):
        if path.startswith("/api/playback/commands"):
            return []
        if path.startswith("/api/music/tracks/"):
            return {"title": "Song", "artist_name": "Band"}
        if path.startswith("/api/playback/client-log"):
            return []
        if path == "/api/library/books":
            return [{"id": 9, "title": "Dune", "author": "Herbert"}]
        return st["state"]

    async def fake_post(path, body):
        if path == "/api/playback/start-claim":
            if st.get("gate_error"):  # #5848 A1
                raise st["gate_error"]
            if not st["route"]:
                raise _status_error(404, "Not Found")
            res = start_claim.claim(body["kind"], body["what"], "admin/" + body["source"],
                                    clock["now"], body.get("replace_reason", ""))
            if not res["ok"]:
                raise _status_error(409, res["detail"])
            return res
        if path == "/api/playback/tracks/playable":
            return {"playable": body["track_ids"], "missing": []}
        if path == "/api/playback/pause-book":
            return {"paused": False}
        sent.append(("POST " + path, body))
        return {}

    async def fake_delete(path):
        if path.startswith("/api/playback/start-claim/"):
            claim_id, _, query = path.rsplit("/", 1)[1].partition("?source=")
            return {"released": start_claim.release(int(claim_id), "admin/" + httpx.QueryParams("s=" + query)["s"])}
        sent.append(("DELETE " + path, None))
        return {}

    async def fake_raw(cmd_type, payload):
        if st["raw"]:
            return st["raw"]
        sent.append((cmd_type, payload))
        return {"id": len(sent), "pending": 1}

    async def no_gate(cmd_type):
        return None

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    monkeypatch.setattr(mcp_server, "_post", fake_post)
    monkeypatch.setattr(mcp_server, "_delete", fake_delete)
    monkeypatch.setattr(mcp_server, "_enqueue_raw", fake_raw)
    monkeypatch.setattr(mcp_server, "_announce_gate", no_gate)
    monkeypatch.setattr(mcp_server, "_talk_hold", lambda cmd_type: None)
    monkeypatch.setattr(mcp_server, "ACK_WAIT_S", 0.0)
    monkeypatch.setattr(mcp_server, "_claim_start", REAL_CLAIM)
    monkeypatch.setattr(mcp_server, "_release_start", REAL_RELEASE)
    monkeypatch.setenv("DJ_SPEECH_STATE_FILE", str(tmp_path / "no-speech.json"))
    yield sent, st, clock
    start_claim.reset()


def _as(monkeypatch, persona):
    monkeypatch.setenv("DJ_PERSONA_NAME", persona)


def _starts(sent):
    return [s for s in sent if s[0] in ("play_now", "play_stream", "play_book", "resume")]


def test_second_persona_refused_and_sends_nothing(wire, monkeypatch):
    sent, _, clock = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1, 2]))
    assert len(_starts(sent)) == 1
    clock["now"] += 11
    _as(monkeypatch, "jarvis")
    before = list(sent)
    out = asyncio.run(mcp_server.dj_play_now([3]))
    assert out.startswith("NOT started, nothing was sent: Already started by karen (dj_play_now: 2 track(s)) 11 s ago")
    assert sent == before  # not even the pool stop


def test_same_persona_and_window_end_pass(wire, monkeypatch):
    sent, _, clock = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    asyncio.run(mcp_server.dj_play_now([2]))
    assert len(_starts(sent)) == 2
    clock["now"] += 61
    _as(monkeypatch, "jarvis")
    asyncio.run(mcp_server.dj_play_now([3]))
    assert len(_starts(sent)) == 3


def test_replace_reason_with_todds_words_overrides(wire, monkeypatch):
    sent, _, clock = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    _as(monkeypatch, "jarvis")
    out = asyncio.run(mcp_server.dj_play_now([3], replace_reason="I think it is better"))
    assert "NOT started" in out and "replace_reason must quote Todd's words" in out
    asyncio.run(mcp_server.dj_play_now([3], replace_reason=TODD))
    assert len(_starts(sent)) == 2


def test_failed_first_send_releases_the_claim(wire, monkeypatch):
    sent, st, _ = wire
    _as(monkeypatch, "karen")
    st["raw"] = "STOPPED: the server refused it (409)."
    asyncio.run(mcp_server.dj_play_now([1]))
    st["raw"] = None
    _as(monkeypatch, "jarvis")
    asyncio.run(mcp_server.dj_play_now([3]))
    assert len(_starts(sent)) == 1


def test_queue_and_volume_are_not_starts(wire, monkeypatch):
    sent, _, _ = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    _as(monkeypatch, "jarvis")
    asyncio.run(mcp_server.dj_queue([7]))
    assert any(s[0] == "queue" for s in sent)


def test_old_server_fails_open(wire, monkeypatch):
    sent, st, _ = wire
    st["route"] = False
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    _as(monkeypatch, "jarvis")
    asyncio.run(mcp_server.dj_play_now([3]))
    assert len(_starts(sent)) == 2


@pytest.mark.parametrize("tool,args", [
    ("dj_play_stream", ("http://x/stream.mp3",)),
    ("dj_play_book", ("Dune",)),
    ("dj_resume", ()),
])
def test_other_start_tools_refused(wire, monkeypatch, tool, args):
    sent, st, _ = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    if tool == "dj_resume":
        st["state"] = {**st["state"], "playing": False}
    _as(monkeypatch, "jarvis")
    before = list(sent)
    fn = getattr(mcp_server, tool, None) or getattr(dj_toolkit, tool)
    out = asyncio.run(fn(*args))
    assert out.startswith("NOT started, nothing was sent: Already started by karen"), out
    assert sent == before


def test_pool_start_now_refused_before_any_send(wire, monkeypatch):
    sent, _, _ = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))

    async def fake_lanes(sources, **_):
        return {"a": [1, 2]}, []

    monkeypatch.setattr(mcp_server, "_resolve_lanes", fake_lanes)
    _as(monkeypatch, "jarvis")
    before = list(sent)
    out = asyncio.run(mcp_server.dj_pool_set(sources=[{"kind": "bucket", "query": "x"}],
                                             start_now=True, replace_set=True))
    assert out.startswith("NOT started, nothing was sent: Already started by karen"), out
    assert sent == before  # no /api/playback/pool, no trim


def test_pool_without_start_while_playing_is_not_a_start(wire, monkeypatch):
    sent, _, _ = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))

    async def fake_lanes(sources, **_):
        return {"a": [1, 2]}, []

    monkeypatch.setattr(mcp_server, "_resolve_lanes", fake_lanes)
    _as(monkeypatch, "jarvis")
    out = asyncio.run(mcp_server.dj_pool_set(sources=[{"kind": "bucket", "query": "x"}], replace_set=True))
    assert "NOT started" not in out
    assert any(s[0] == "POST /api/playback/pool" for s in sent)


def test_any_start_command_claims_whichever_tool_sends_it(wire, monkeypatch):
    """dj_queue_by(now), dj_mix and friends send play_now through _enqueue: it claims too (Codex)."""
    sent, _, _ = wire
    _as(monkeypatch, "karen")
    asyncio.run(mcp_server.dj_play_now([1]))
    _as(monkeypatch, "jarvis")
    before = list(sent)
    out = asyncio.run(mcp_server._enqueue("play_now", {"track_ids": [4]}))
    assert isinstance(out, str) and out.startswith("NOT started, nothing was sent: Already started by karen")
    assert sent == before


def test_guard_dropping_every_track_releases(wire, monkeypatch):
    """The server answers id 0 when its queue guard dropped every track: nothing went out."""
    sent, st, _ = wire
    _as(monkeypatch, "karen")
    st["raw"] = {"id": 0, "pending": 0, "kept": 0, "notes": ["all repeats"]}
    asyncio.run(mcp_server.dj_play_now([1]))
    st["raw"] = None
    _as(monkeypatch, "jarvis")
    asyncio.run(mcp_server.dj_play_now([3]))
    assert len(_starts(sent)) == 1


def test_odd_409_body_still_refuses(monkeypatch):
    async def odd(path, body):
        req = httpx.Request("POST", "http://test")
        raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(409, json=["x"], request=req))

    monkeypatch.setattr(mcp_server, "_post", odd)
    claim_id, refused = asyncio.run(REAL_CLAIM("music", "x"))
    assert claim_id is None and refused.startswith("NOT started, nothing was sent: ")


def test_announce_gate_set_untouched():
    """Codex round 2: the claim map once reused the name START_CMDS and replaced the announce gate's set."""
    assert isinstance(mcp_server.START_CMDS, set) and {"queue", "play_next"} <= mcp_server.START_CMDS
    assert set(mcp_server.CLAIM_KINDS) == {"play_now", "play_stream", "play_book", "resume"}


@pytest.mark.parametrize("err", [  # #5848 A1
    httpx.ConnectError("refused"),
    httpx.ReadTimeout("slow"),
    _status_error(500, "db locked"),
])
def test_persona_fails_closed_when_gate_unreachable(wire, monkeypatch, err):
    sent, st, _ = wire
    st["gate_error"] = err
    _as(monkeypatch, "karen")
    out = asyncio.run(mcp_server.dj_play_now([1]))
    assert "music not started: Audiplex start gate unreachable" in str(out)
    assert not _starts(sent)


def test_no_persona_seat_still_fails_open(wire, monkeypatch):  # #5848 A1
    sent, st, _ = wire
    st["gate_error"] = httpx.ConnectError("refused")
    monkeypatch.delenv("DJ_PERSONA_NAME", raising=False)
    monkeypatch.setattr(mcp_server, "_seat_persona", lambda: "")
    asyncio.run(mcp_server.dj_play_now([1]))
    assert len(_starts(sent)) == 1


def test_book_start_names_the_book_when_gate_unreachable(wire, monkeypatch):  # #5848 A1
    sent, st, _ = wire
    st["gate_error"] = httpx.ConnectError("refused")
    _as(monkeypatch, "karen")
    out = asyncio.run(mcp_server.dj_play_book("Dune"))
    assert "book not started: Audiplex start gate unreachable" in str(out)
    assert not _starts(sent)
