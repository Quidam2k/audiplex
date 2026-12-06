"""#7491 one ask, one actor (Audiplex half). No persona config sets DJ_PERSONA_NAME, so every
seat reported 'mcp' and the #7408 start gate read Jarvis and Karen as ONE persona retrying:
both starts passed (12/04, and 12/06 18:41: Karen's 'Jane Says', Jarvis's 'Patzivota' 12 s
later). The seat now comes from the Pantheon wrapper's inbox pipe, and the start also takes
Pantheon's action_lock claim so a Pantheon back_to_music and a dj_* start can't both fire."""  # #7491

import asyncio  # #7491
import sys  # #7491
from pathlib import Path  # #7491

sys.path.insert(0, str(Path(__file__).resolve().parent))  # #7491 sibling test module
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # #7491 repo root, as test_7408 does

from test_7408_start_claim_mcp import _starts, wire  # noqa: F401  # #7491 reuse the real-claim fake server (and its sys.path)
from audiplex_mcp import server as mcp_server  # noqa: E402  # #7491

PIPE = r"\\.\pipe\pantheon-{}-inbox"  # #7491


def _seat(monkeypatch, pipe_name):  # #7491
    monkeypatch.delenv("DJ_PERSONA_NAME", raising=False)  # #7491 production: nobody sets it
    monkeypatch.setenv("WRAPPER_PIPE", PIPE.format(pipe_name))  # #7491


def test_seat_persona_from_pipe(monkeypatch):  # #7491
    for pipe_name, persona in (("jarvis", "jarvis"), ("gemini", "karen"), ("orolo", "orolo")):  # #7491
        _seat(monkeypatch, pipe_name)  # #7491
        assert mcp_server._seat_persona() == persona  # #7491
        assert mcp_server._caller_source().startswith(persona + ":")  # #7491
    monkeypatch.setenv("DJ_PERSONA_NAME", "dj")  # #7491 an explicit name still wins
    assert mcp_server._caller_source().startswith("dj:")  # #7491
    monkeypatch.delenv("DJ_PERSONA_NAME")  # #7491
    monkeypatch.delenv("WRAPPER_PIPE")  # #7491
    assert mcp_server._caller_source().startswith("mcp:")  # #7491


def test_two_seats_without_persona_name_second_is_refused(wire, monkeypatch):  # #7491 the 12/06 double start
    sent, _, clock = wire  # #7491
    _seat(monkeypatch, "gemini")  # #7491
    asyncio.run(mcp_server.dj_play_now([1, 2]))  # #7491
    assert len(_starts(sent)) == 1  # #7491
    clock["now"] += 12  # #7491
    _seat(monkeypatch, "jarvis")  # #7491
    out = asyncio.run(mcp_server.dj_play_now([3]))  # #7491
    assert out.startswith("NOT started, nothing was sent: Already started by karen")  # #7491
    assert len(_starts(sent)) == 1  # #7491


def test_pantheon_lock_refusal_sends_nothing(wire, monkeypatch):  # #7491
    sent, _, _ = wire  # #7491
    _seat(monkeypatch, "jarvis")  # #7491
    monkeypatch.setattr(mcp_server, "_pantheon_action_claim",  # #7491
                        lambda kind: "Karen already did this (music_start) for Todd's ask at 10:41:14.")  # #7491
    out = asyncio.run(mcp_server.dj_play_now([3]))  # #7491
    assert out.startswith("NOT started, nothing was sent: Karen already did this")  # #7491
    assert sent == []  # #7491


def test_server_refusal_gives_back_the_pantheon_claim(wire, monkeypatch):  # #7491
    sent, _, clock = wire  # #7491
    released = []  # #7491
    monkeypatch.setattr(mcp_server, "_pantheon_action_claim", lambda kind: "")  # #7491
    monkeypatch.setattr(mcp_server, "_pantheon_action_release", released.append)  # #7491
    _seat(monkeypatch, "gemini")  # #7491
    asyncio.run(mcp_server.dj_play_now([1]))  # #7491
    assert released == []  # #7491 a start that went out keeps its claim
    clock["now"] += 5  # #7491
    _seat(monkeypatch, "jarvis")  # #7491
    out = asyncio.run(mcp_server.dj_play_now([2]))  # #7491
    assert "Already started by karen" in out  # #7491
    assert released == ["music_start"]  # #7491
