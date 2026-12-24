"""#5648 P3: DJ breaks with delivery="over" (Todd 59058, Pantheon asg 11721).

An "over" break is handed to the external DJ_OVER_MUSIC_CMD hook at T-30 s: with its
clip (--wav) when one is ready, otherwise with --fallback-say. It never pauses. The hook
is a recorder here; nothing is spawned and nothing reaches a phone.
"""

import asyncio
import json
import os  # #5648
import sys
from pathlib import Path

import pytest

from audiplex import dj_overlay, dj_pool, dj_prepare, dj_triggers, dj_vocal_window, playback_bus, public_mode
from audiplex.playback_bus import bus

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from audiplex_mcp import server as mcp_server  # noqa: E402

CUR, NXT = 11, 12
HOOK = "python hook.py"


class Dummy:
    def __init__(self, coro):
        self.coro, self.cancelled = coro, False

    def done(self):
        return False

    def cancel(self):
        self.cancelled = True


class Spawner:
    """Holds each render try until the test runs it (run_all, or run_one for a slow render)."""

    def __init__(self):
        self.pending: list[Dummy] = []

    def __call__(self, coro):
        d = Dummy(coro)
        self.pending.append(d)
        return d

    def run_all(self):
        while self.pending:
            self.run_one()

    def run_one(self):
        d = self.pending.pop(0)
        if d.cancelled:
            d.coro.close()
        else:
            asyncio.run(d.coro)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    speech = tmp_path / "speech_state.json"
    monkeypatch.setenv("DJ_SPEECH_STATE_FILE", str(speech))
    monkeypatch.setenv("AUDIPLEX_DJ_PREPARE_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("AUDIPLEX_PANTHEON_DB", str(tmp_path / "pantheon.db"))  # missing = fail-open
    monkeypatch.setenv("DJ_OVER_MUSIC_CMD", HOOK)
    monkeypatch.setattr(playback_bus, "_pool_session", lambda: None)
    monkeypatch.setattr(dj_triggers, "_schedule", lambda delay, fn: None)
    monkeypatch.setattr(dj_prepare, "_bank_clip", lambda entry: None)
    monkeypatch.setattr(bus, "_maybe_run_triggers", lambda state, device_key: None)
    dj_triggers.reset_warnings()
    dj_prepare._TASKS.clear()
    bus.reset()
    pool = dj_pool.get_pool()
    pool.state["prepared"] = []
    pool.state["outro"] = None
    pool.state.pop("prepare_settings", None)
    speech.write_text(json.dumps({"stt_active": False}), encoding="utf-8")
    hooks: list[list[str]] = []
    monkeypatch.setattr(dj_prepare, "_spawn_over_hook", lambda argv, entry_id: hooks.append(argv),
                        raising=False)
    public_room = _room(3.0, 2.0)  # #990 less than private, so a swapped mode shows
    room = _room(8.0, 4.0)  # #990 the window rule is a stub here; test_990_vocal_window has the real one
    monkeypatch.setattr(dj_vocal_window, "window",
                        lambda out, inc, public=False, out_len_s=None: {**(public_room if public else room), "public": public})
    monkeypatch.setenv("DJ_PATTER_FILE", str(tmp_path / "dj_patter.json"))  # #990 private: no file
    yield {"speech": speech, "log": tmp_path / "log.jsonl", "pool": pool, "spawn": Spawner(), "hooks": hooks,
           "room": room, "public_room": public_room, "patter": tmp_path / "dj_patter.json"}
    bus.reset()


def _public(env):  # #990
    env["patter"].write_text('{"public": true, "public_until": "2099-01-01T00:00:00+00:00"}', encoding="utf-8")


def _room(tail, head):  # #990
    return {"tail_s": tail, "head_s": head, "room_s": tail + head, "tail_why": "timed_lyrics",
            "head_why": "timed_lyrics", "public": False}


def _play(cur=CUR, nxt=NXT, pos_s=15.0, dur_s=200.0) -> float:
    """Report a playing song; returns the report time (its end is t + dur - pos)."""
    bus.set_state({
        "playing": True,
        "track": {"id": cur, "title": f"t{cur}"},
        "queue_index": 0,
        "queue": [{"index": 0, "id": cur}, {"index": 1, "id": nxt}],
        "position_ms": int(pos_s * 1000),
        "duration_ms": int(dur_s * 1000),
    })
    return bus.get_state()["updated_at"]


def _render_ok(monkeypatch, clip_id=777, wav="C:/dj/clip-777.wav"):
    async def ok(text, title):
        return {"clip_id": clip_id, "duration_seconds": 4.0, "rendered_at": 0.0, "wav_path": wav}
    monkeypatch.setattr(dj_prepare, "_render", ok)


def _render_fail(monkeypatch):
    calls = []

    async def fail(text, title):
        calls.append(text)
        raise RuntimeError("athena down")
    monkeypatch.setattr(dj_prepare, "_render", fail)
    return calls


def _entry(env):
    return env["pool"].state["prepared"][-1]


def _tick(env, now, run=True):
    out = dj_prepare.tick(bus, env["pool"], now=now, spawn=env["spawn"])
    if run:
        env["spawn"].run_all()
    return out


def _walk(env, t, until, step=5.0):
    starts, now = [], t
    while now <= until:
        if _tick(env, now)["started"]:
            starts.append(now)
        now += step
    return starts


def _argv_value(argv, flag):
    return argv[argv.index(flag) + 1]


def _log_lines(env):
    return [json.loads(x) for x in env["log"].read_text(encoding="utf-8").splitlines()]


def _pauses():
    return [r for r in bus._commands.values() if r.type == "pause"]


def test_over_hands_off_clip_at_T_minus_30(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play()  # ends at t + 185
    assert dj_prepare.prepare(bus, "That was X, here's Y", pool=env["pool"], now=t,
                              expect_next=NXT, agent="sam", delivery="over")["prepared"]
    _tick(env, t)
    assert _entry(env)["status"] == "ready"
    _tick(env, t + 150)  # 35 s left: too early
    assert env["hooks"] == []
    _tick(env, t + 155)  # 30 s left
    assert len(env["hooks"]) == 1
    argv = env["hooks"][0]
    assert argv[:2] == ["python", "hook.py"]
    assert _argv_value(argv, "--wav") == "C:/dj/clip-777.wav"
    assert "--fallback-say" not in argv
    assert _argv_value(argv, "--text") == "That was X, here's Y"
    assert float(_argv_value(argv, "--end-epoch")) == pytest.approx(t + 185)
    assert _argv_value(argv, "--track-id") == str(CUR)
    assert _argv_value(argv, "--next-track-id") == str(NXT)
    assert _argv_value(argv, "--persona") == "sam"
    assert _entry(env)["status"] == "handed_off"
    assert not _pauses()


def test_over_no_clip_by_T_minus_30_runs_fallback_say_with_same_args(env, monkeypatch):
    calls = _render_fail(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "the same words", pool=env["pool"], now=t, expect_next=NXT,
                       agent="sam", delivery="over")
    _walk(env, t, t + 155)
    assert len(calls) == 4  # every try failed before the hand-off
    assert len(env["hooks"]) == 1
    argv = env["hooks"][0]
    assert "--fallback-say" in argv and "--wav" not in argv
    assert _argv_value(argv, "--text") == "the same words"
    assert float(_argv_value(argv, "--end-epoch")) == pytest.approx(t + 185)
    assert _argv_value(argv, "--track-id") == str(CUR)
    assert _argv_value(argv, "--next-track-id") == str(NXT)
    assert _argv_value(argv, "--persona") == "sam"
    assert _entry(env)["status"] == "fallback_sent"


def test_over_never_pauses_even_when_every_try_fails(env, monkeypatch):
    _render_fail(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _walk(env, t, t + 155)
    assert len(env["hooks"]) == 1
    # the song then ends and the next one starts: still no pause
    _play(cur=NXT, nxt=13, pos_s=0.5)
    dj_triggers.on_state(bus.get_state(), bus, env["pool"], now=t + 186)
    assert not _pauses()
    assert _entry(env)["status"] == "fallback_sent"
    assert not any(x["event"] == "fallback_pause" for x in _log_lines(env))


def test_over_next_track_change_goes_to_fallback(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "next up", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _tick(env, t)
    assert _entry(env)["status"] == "ready"
    # Todd reordered the queue: 99 is next now, and the song has 30 s left
    t2 = _play(nxt=99, pos_s=170.0)
    _tick(env, t2)
    assert len(env["hooks"]) == 1
    argv = env["hooks"][0]
    assert "--fallback-say" in argv and "--wav" not in argv
    assert _argv_value(argv, "--text") == "next up"
    assert _argv_value(argv, "--next-track-id") == str(NXT)
    assert "next track changed" in _entry(env)["failed"]


def test_over_late_clip_after_fallback_gives_exactly_one_delivery(env, monkeypatch):
    slow = {}

    async def render(text, title):
        slow["done"] = True
        return {"clip_id": 9, "duration_seconds": 3.0, "rendered_at": 0.0, "wav_path": "C:/dj/late.wav"}

    monkeypatch.setattr(dj_prepare, "_render", render)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _tick(env, t, run=False)  # the first try is in flight and has not finished
    assert len(env["spawn"].pending) == 1
    _tick(env, t + 155, run=False)  # no clip by T-30: the fallback goes
    assert len(env["hooks"]) == 1 and "--fallback-say" in env["hooks"][0]
    env["spawn"].run_one()  # the render lands late
    assert "late.wav" not in str(_entry(env).get("wav_path"))  # never adopted as the clip
    assert _entry(env)["status"] == "fallback_sent"
    assert any(x["event"] == "late_render_discarded" for x in _log_lines(env))
    _tick(env, t + 160)
    _tick(env, t + 165)
    assert len(env["hooks"]) == 1


def test_over_clip_first_then_no_fallback(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _tick(env, t)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and "--wav" in env["hooks"][0]
    for dt in (160, 165, 170):
        _tick(env, t + dt)
    assert len(env["hooks"]) == 1


def test_over_last_try_starts_no_later_than_T_minus_40(env, monkeypatch):
    calls = _render_fail(monkeypatch)
    t = _play()
    end = t + 185
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, delivery="over")
    starts = _walk(env, t, t + 150)
    assert len(calls) == 4
    assert max(starts) <= end - dj_prepare.OVER_LAST_TRY_LEAD_S
    # a try due inside the last 40 s never starts
    assert dj_prepare.try_due_times(t, end, "over")[-1] <= end - dj_prepare.OVER_LAST_TRY_LEAD_S


def test_over_short_song_scales_tries_inside_T_minus_40(env, monkeypatch):
    calls = _render_fail(monkeypatch)
    t = _play(pos_s=110.0, dur_s=200.0)  # 90 s left
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, delivery="over")
    starts = _walk(env, t, t + 60, step=2.0)
    assert len(calls) == 4
    assert max(starts) <= t + 90 - dj_prepare.OVER_LAST_TRY_LEAD_S


def test_insert_still_pauses_when_every_try_fails(env, monkeypatch):
    _render_fail(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t)  # default delivery
    assert _entry(env)["delivery"] == "insert"
    _walk(env, t, t + 175)
    assert _entry(env)["status"] == "pause_at_boundary" and not env["hooks"]
    _play(cur=NXT, nxt=13, pos_s=0.5)
    dj_triggers.on_state(bus.get_state(), bus, env["pool"], now=t + 186)
    assert [r for r in _pauses() if r.source == "dj_prepare:fallback_pause"]


def test_over_skipped_song_is_cancelled_without_pause_or_hook(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _tick(env, t)
    dj_prepare.on_boundary(99, bus, env["pool"], now=t + 50)  # Todd skipped at 50 s
    assert _entry(env)["status"] == "dropped" and _entry(env)["drop_reason"] == "skipped"
    _tick(env, t + 155)
    assert env["hooks"] == [] and not _pauses()


def test_over_hook_defaults_to_pantheon_script_when_unset(monkeypatch):  # #5648
    monkeypatch.delenv("DJ_OVER_MUSIC_CMD", raising=False)  # #5648
    cmd = dj_prepare.over_cmd()  # #5648
    assert cmd.endswith("dj_over_music.py") and "python.exe" in cmd  # #5648


def test_server_tts_env_defaults_only_when_a_voice_is_set(monkeypatch):  # #5648

    for k in ("DJ_TTS_URL", "DJ_TTS_CMD", "DJ_TTS_VOICE"):  # #5648
        monkeypatch.delenv(k, raising=False)  # #5648

    real_root = dj_triggers.audiplex_paths.root  # #5648

    def no_root(key):  # #5648 no voice in local_paths.json either; other roots as configured
        if key == "dj_tts_voice":  # #5648
            raise dj_triggers.audiplex_paths.LocalPathsError(key)  # #5648
        return real_root(key)  # #5648
    monkeypatch.setattr(dj_triggers.audiplex_paths, "root", no_root)  # #5648
    dj_triggers.ensure_server_tts_env()  # #5648
    assert "DJ_TTS_CMD" not in os.environ  # #5648 no voice = stays unconfigured
    monkeypatch.setenv("DJ_TTS_VOICE", "chris")  # #5648
    dj_triggers.ensure_server_tts_env()  # #5648
    cmd = os.environ["DJ_TTS_CMD"]  # #5648
    assert "tts_render_cli.py" in cmd and "--agent {voice}" in cmd and "{out}" in cmd  # #5648
    monkeypatch.setenv("DJ_TTS_CMD", "mine {text} {out}")  # #5648
    dj_triggers.ensure_server_tts_env()  # #5648
    assert os.environ["DJ_TTS_CMD"] == "mine {text} {out}"  # #5648 an operator's command wins


def test_server_tts_voice_comes_from_local_config_when_env_has_none(monkeypatch):  # #5648
    for k in ("DJ_TTS_URL", "DJ_TTS_CMD", "DJ_TTS_VOICE", "PANTHEON_TTS_REMOTE_URL"):  # #5648
        monkeypatch.delenv(k, raising=False)  # #5648 the supervisor's launch: no env at all
    vals = {"dj_tts_voice": "chris", "tts_remote_url": "http://athena.test:7779"}  # #5648
    real_root = dj_triggers.audiplex_paths.root  # #5648
    monkeypatch.setattr(dj_triggers.audiplex_paths, "root",  # #5648
                        lambda key: vals[key] if key in vals else real_root(key))  # #5648
    dj_triggers.ensure_server_tts_env()  # #5648
    assert os.environ["DJ_TTS_VOICE"] == "chris" and "tts_render_cli.py" in os.environ["DJ_TTS_CMD"]  # #5648


def test_server_tts_env_takes_athena_url_from_local_config(monkeypatch):  # #5648
    for k in ("DJ_TTS_URL", "DJ_TTS_CMD", "PANTHEON_TTS_REMOTE_URL"):  # #5648
        monkeypatch.delenv(k, raising=False)  # #5648
    monkeypatch.setenv("DJ_TTS_VOICE", "chris")  # #5648
    monkeypatch.setattr(dj_triggers.audiplex_paths, "root",  # #5648
                        lambda key: "http://athena.test:7779" if key == "tts_remote_url" else "")  # #5648
    dj_triggers.ensure_server_tts_env()  # #5648
    assert os.environ["PANTHEON_TTS_REMOTE_URL"] == "http://athena.test:7779"  # #5648


def test_over_without_hook_command_logs_and_does_nothing(env, monkeypatch):
    monkeypatch.setenv("DJ_OVER_MUSIC_CMD", "")  # #5648 '' = hook turned off
    _render_ok(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, delivery="over")
    _tick(env, t)
    _tick(env, t + 155)
    assert env["hooks"] == [] and not _pauses()
    assert _entry(env)["status"] == "no_hook"
    assert any(x["event"] == "handoff_skipped" for x in _log_lines(env))


def test_over_hook_argv_keeps_quoted_command_and_text_with_spaces(env, monkeypatch):
    monkeypatch.setenv("DJ_OVER_MUSIC_CMD", '"C:/Program Files/py/python.exe" hook.py')
    _render_fail(monkeypatch)
    t = _play()
    dj_prepare.prepare(bus, "a line with spaces", pool=env["pool"], now=t, delivery="over")
    _walk(env, t, t + 155)
    argv = env["hooks"][0]
    assert argv[0] == "C:/Program Files/py/python.exe" and argv[1] == "hook.py"
    assert _argv_value(argv, "--text") == "a line with spaces"


def test_prepare_rejects_unknown_delivery(env):
    t = _play()
    with pytest.raises(ValueError):
        dj_prepare.prepare(bus, "line", pool=env["pool"], now=t, delivery="whisper")


def test_wav_is_kept_on_disk_for_the_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIPLEX_DJ_WAV_DIR", str(tmp_path / "wavs"))
    src = tmp_path / "tts.wav"
    src.write_bytes(b"RIFF")
    kept = Path(dj_triggers._keep_render(src, 42))
    assert kept.is_file() and kept.read_bytes() == b"RIFF" and kept.parent == tmp_path / "wavs"


def test_mcp_dj_announce_passes_delivery_through(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = "{}"

        def json(self):
            return {"id": "p1", "for_track": CUR, "song_ends_in_s": 150.0}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.update(json)
            return Resp()

    monkeypatch.setattr(mcp_server.httpx, "AsyncClient", FakeClient)
    fn = getattr(mcp_server.dj_announce, "fn", mcp_server.dj_announce)
    asyncio.run(fn("a line", mode="at_end", delivery="over"))
    assert sent["delivery"] == "over"
    asyncio.run(fn("a line", mode="at_end"))
    assert sent["delivery"] == "insert"
    assert "whisper" in asyncio.run(fn("a line", mode="at_end", delivery="whisper"))


def test_route_accepts_delivery_and_reports_the_entry(client, env, monkeypatch):
    _play()
    r = client.post("/api/playback/pool/prepared", json={"say": "hi", "delivery": "over"})
    assert r.status_code == 200 and r.json()["delivery"] == "over"
    got = client.get("/api/playback/pool/prepared", params={"track_id": CUR}).json()
    assert got["exists"] is True and got["entry"]["delivery"] == "over"
    assert client.get("/api/playback/pool/prepared", params={"track_id": 999}).json()["exists"] is False
    bad = client.post("/api/playback/pool/prepared", json={"say": "hi", "delivery": "whisper"})
    assert bad.status_code == 400


# ----- #5695: the phone plays the break itself (overlay_clip), one path per break -----


def _play_v(code, **kw) -> float:  # #5695 a playing song reported by app build `code`
    t = _play(**kw)
    st = dict(bus.get_state())
    st["app_version_code"] = code
    bus.set_state(st)
    return bus.get_state()["updated_at"]


def _overlays():  # #5695
    return [r for r in bus._commands.values() if r.type == "overlay_clip"]


def _prepare_over(env, t):  # #5695
    assert dj_prepare.prepare(bus, "That was X, here's Y", pool=env["pool"], now=t,
                              expect_next=NXT, agent="sam", delivery="over")["prepared"]


def test_overlay_phone_gets_one_overlay_clip_and_no_hook(env, monkeypatch):  # #5695
    _render_ok(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)  # T-30
    _tick(env, t + 160)  # a second pass must not send again
    assert env["hooks"] == []
    cmds = _overlays()
    assert len(cmds) == 1
    p = cmds[0].payload
    assert p["clip_id"] == 777 and p["clip_url"] == "/api/dj/clips/777"
    assert p["for_track_id"] == CUR and p["duck_to"] == pytest.approx(0.35)
    # 4 s clip in the default (8, 4) window: centred on the end, 0.2 s early -> 2.2 s before it
    assert p["start_at_ms"] == 200_000 - 2_200
    assert cmds[0].expires_at == pytest.approx(t + 185 + 30)
    assert _entry(env)["status"] == "handed_off" and _entry(env)["handoff"] == "overlay"
    assert not _pauses()


def test_older_phone_still_gets_the_pantheon_hook(env, monkeypatch):  # #5695
    _render_ok(monkeypatch)
    t = _play_v(83)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and "--wav" in env["hooks"][0]
    assert _overlays() == []


def test_dj_overlay_off_uses_the_hook(env, monkeypatch):  # #5695
    monkeypatch.setenv("DJ_OVERLAY", "off")
    _render_ok(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and _overlays() == []


def test_overlay_phone_with_no_clip_gets_only_the_fallback_say(env, monkeypatch):  # #5695
    _render_fail(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _walk(env, t, t + 160)
    assert len(env["hooks"]) == 1 and "--fallback-say" in env["hooks"][0]
    assert _overlays() == []


def test_overlay_phone_next_track_changed_gets_only_the_fallback_say(env, monkeypatch):  # #5695
    _render_ok(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    t2 = _play_v(84, nxt=99, pos_s=170.0)  # same song, 30 s left, the next track changed
    _tick(env, t2)
    assert _overlays() == []
    assert len(env["hooks"]) == 1 and "--fallback-say" in env["hooks"][0]


# ----- #990: the room is where nobody sings; too long = one shorter line, then a logged drop -----


def _render_lengths(monkeypatch, *secs):
    left = list(secs)

    async def render(text, title):
        return {"clip_id": 778, "duration_seconds": left.pop(0), "rendered_at": 0.0, "wav_path": "C:/dj/x.wav"}
    monkeypatch.setattr(dj_prepare, "_render", render)


def _no_fits(env):
    rows = [json.loads(x) for x in env["log"].read_text(encoding="utf-8").splitlines()]
    return [r["reason"] for r in rows if r["event"] == "no_fit"]


def test_too_long_asks_the_writer_once_then_plays_the_shorter_line(env, monkeypatch):
    _render_lengths(monkeypatch, 20.0, 6.0)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    ask = env["hooks"]
    assert len(ask) == 1 and "--shorten" in ask[0] and "--fallback-say" not in ask[0]
    assert ask[0][ask[0].index("--room-s"):] == ["--room-s", "12", "--clip-s", "20", "--max-words", "28"]
    assert dj_prepare.open_for(CUR, env["pool"])["status"] == "shortening"  # the T-20 backstop stays out
    _prepare_over(env, t + 20)
    _tick(env, t + 20)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and len(_overlays()) == 1 and _no_fits(env) == []


def test_a_second_long_line_is_dropped_and_logged(env, monkeypatch):
    _render_lengths(monkeypatch, 20.0, 19.0)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _prepare_over(env, t + 20)
    _tick(env, t + 20)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and _overlays() == [] and _no_fits(env) == ["too_long_after_rewrite"]
    assert dj_prepare.open_for(CUR, env["pool"])["status"] == "no_fit" and not _pauses()


def test_a_slow_writer_costs_the_break_not_dead_air(env, monkeypatch):
    _render_lengths(monkeypatch, 20.0)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + dj_prepare.SHORTEN_WAIT_S - 5)
    assert _no_fits(env) == []
    _tick(env, t + dj_prepare.SHORTEN_WAIT_S + 5)  # the wait runs from the real render end
    assert _no_fits(env) == ["no_shorter_line"]
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and _overlays() == [] and not _pauses()


def test_too_close_to_the_end_to_rewrite_is_a_logged_drop(env, monkeypatch):
    _render_lengths(monkeypatch, 20.0)
    t = _play_v(84, pos_s=110.0)  # 90 s left
    _prepare_over(env, t)
    _tick(env, t)
    assert env["hooks"] == [] and _no_fits(env) == ["too_long_too_late_to_rewrite"]


def test_no_room_is_never_rendered(env, monkeypatch):
    _render_lengths(monkeypatch)  # a render would raise IndexError
    env["room"].update(_room(0.0, 3.0))
    t = _play_v(84)
    got = dj_prepare.prepare(bus, "That was X", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    assert got["prepared"] is False and "3 s" in got["reason"]
    _tick(env, t)
    _tick(env, t + 155)
    assert env["hooks"] == [] and _overlays() == [] and _no_fits(env) == ["no_room"]
    assert dj_prepare.open_for(CUR, env["pool"])["status"] == "no_fit"


def test_a_gap_break_is_not_measured_against_the_singing(env):
    env["room"].update(_room(0.0, 0.0))
    t = _play_v(84)
    assert dj_prepare.prepare(bus, "That was X", pool=env["pool"], now=t)["prepared"]


def test_public_does_not_dip_and_drops_a_long_line(env, monkeypatch):
    _public(env)
    _render_lengths(monkeypatch, 4.0)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)
    assert _overlays()[0].payload["duck_to"] == 1.0
    _render_lengths(monkeypatch, 7.0)  # fits the private room, not the public one
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    assert env["hooks"] == [] and _no_fits(env) == ["too_long_no_writer"]


def test_a_mode_switched_after_the_render_is_measured_again(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _public(env)  # the music may be loud there
    _tick(env, t + 155)
    assert _overlays() == [] and env["hooks"] == [] and _no_fits(env) == ["mode_changed"]


@pytest.mark.parametrize("body", ["{\"public\": tr", "[]", ""])
def test_an_unreadable_mode_file_counts_as_public_for_placement(env, body):
    assert public_mode.placement_public() is False  # no file at all is the normal private case
    env["patter"].write_text(body, encoding="utf-8")
    assert public_mode.placement_public() is True and public_mode.is_public_live() is False
    assert dj_overlay.transition_window(CUR, NXT)["room_s"] == 5.0 and dj_overlay.duck_to(env["pool"]) == 1.0
    env["patter"].write_text('{"public": true}', encoding="utf-8")  # no end time = private, as before
    assert public_mode.placement_public() is False


def test_a_line_after_the_wait_is_refused_and_a_replay_starts_fresh(env, monkeypatch):
    _render_lengths(monkeypatch, 20.0, 6.0)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + dj_prepare.SHORTEN_WAIT_S + 5)
    assert _no_fits(env) == ["no_shorter_line"]
    late = dj_prepare.prepare(bus, "Late", pool=env["pool"], now=t + 60, expect_next=NXT, delivery="over")
    assert late["prepared"] is False and "given up" in late["reason"] and len(env["hooks"]) == 1
    again = dj_prepare.prepare(bus, "Again", pool=env["pool"], now=t + 400, expect_next=NXT, delivery="over")
    assert again["prepared"] is True


def test_the_hook_is_told_the_length_the_player_reports(env, monkeypatch):
    _render_ok(monkeypatch)
    t = _play_v(83, dur_s=200.0)  # no overlay player: the hook places the clip
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)
    argv = env["hooks"][0]
    assert "--wav" in argv and argv[argv.index("--song-s") + 1] == "200"


def test_private_dip_is_a_setting_that_survives_a_stop(client, env, monkeypatch):
    assert dj_overlay.duck_to(env["pool"]) == pytest.approx(0.35)
    r = client.put("/api/playback/pool/prepared/settings", json={"duck_to": 0.6})
    assert r.status_code == 200 and r.json() == {"fallback": "pause", "duck_to": 0.6}
    env["pool"].stop()
    assert dj_overlay.duck_to(env["pool"]) == 0.6
    for bad in (0, 1.5, "loud", True):
        assert client.put("/api/playback/pool/prepared/settings", json={"duck_to": bad}).status_code == 400
    _public(env)
    assert dj_overlay.duck_to(env["pool"]) == 1.0


def test_overlay_does_not_need_the_hook_command(env, monkeypatch):  # #5695
    monkeypatch.setenv("DJ_OVER_MUSIC_CMD", "")
    _render_ok(monkeypatch)
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    _tick(env, t + 155)
    assert len(_overlays()) == 1 and env["hooks"] == []


def test_overlay_wav_is_removed_after_hand_off(env, monkeypatch, tmp_path):  # #5695
    wav = tmp_path / "clip.wav"
    wav.write_bytes(b"RIFF")
    _render_ok(monkeypatch, wav=str(wav))
    t = _play_v(84)
    _prepare_over(env, t)
    _tick(env, t)
    assert wav.exists()
    _tick(env, t + 155)
    assert not wav.exists() and len(_overlays()) == 1


def test_overlay_lead_math():  # #5695 dj_callout_overlay.place, relative to the end
    from audiplex import dj_overlay
    assert dj_overlay.lead_before_end(4.0, 8.0, 4.0) == pytest.approx(2.2)
    assert dj_overlay.lead_before_end(10.0, 8.0, 4.0) == pytest.approx(6.2)  # latest = end + 4 - 10
    assert dj_overlay.lead_before_end(4.0, 1.0, 4.0) == pytest.approx(1.2)   # earliest = end - 1
    assert dj_overlay.lead_before_end(13.0, 8.0, 4.0) is None
    assert dj_overlay.lead_before_end(0.0, 8.0, 4.0) is None


def test_overlay_clip_is_a_start_command_for_the_stop_latch():  # #5695
    from audiplex import todd_stop
    assert "overlay_clip" in todd_stop.START_CMDS


# ----- #990: must-hear lines, and a line that would start late -----


def _dj_lines(monkeypatch, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "dj_lines.py").write_text(
        "def must_hear_reason(text):\n    return 'rain' if 'rain' in text.lower() else None\n", encoding="utf-8")
    monkeypatch.setattr(dj_prepare.dj_triggers.audiplex_paths, "pantheon", lambda *p: str(tmp_path.joinpath(*p)))


@pytest.mark.parametrize("tail,secs", [(0.0, 4.0), (8.0, 20.0)])  # no room at all; a clip too long for it
def test_a_must_hear_line_is_never_dropped_for_room(env, monkeypatch, tmp_path, tail, secs):
    _dj_lines(monkeypatch, tmp_path)
    _render_lengths(monkeypatch, secs)
    env["room"].update(_room(tail, 0.0))
    t = _play_v(84)
    got = dj_prepare.prepare(bus, "Rain in ten minutes", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    assert got["prepared"] is True
    _tick(env, t)
    assert env["hooks"] == []  # nobody is asked to shorten it
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and "--wav" in env["hooks"][0] and _overlays() == [] and _no_fits(env) == []


def test_a_must_hear_line_survives_a_mode_switch(env, monkeypatch, tmp_path):
    _dj_lines(monkeypatch, tmp_path)
    _render_ok(monkeypatch)
    t = _play_v(84)
    dj_prepare.prepare(bus, "Rain in ten minutes", pool=env["pool"], now=t, expect_next=NXT, delivery="over")
    _tick(env, t)
    _public(env)
    _tick(env, t + 155)
    assert len(env["hooks"]) == 1 and _overlays() == [] and _no_fits(env) == []


@pytest.mark.parametrize("left,played", [(30.0, True), (23.0, True), (21.0, False)])
def test_a_line_that_would_run_onto_the_next_singer_is_not_sent_to_the_phone(left, played):
    e = {"clip_id": 5, "clip_duration": 20.0, "for_track": CUR, "window": {**_room(20.0, 0.0)}}
    got = dj_overlay.payload(e, {"duration_ms": 200000}, NXT, left_s=left)
    assert (got is not None) is played
