"""#5836 step 3: a phone build that handles announce then="pause" stops itself at the outro clip's end.

The server sends then="pause" only to a phone reporting app_version_code >= THEN_PAUSE_MIN_VERSION_CODE,
and then sends no timed pause; it keeps only the late backstop (a real song started and is playing).
"""

import json
import time
from datetime import datetime, timezone

import pytest

from audiplex import dj_pool, dj_triggers, playback_bus
from audiplex.playback_bus import bus


@pytest.fixture(autouse=True)
def engine(tmp_path, monkeypatch):  # #5836 same isolation as test_5836_outro_pause_and_hold
    speech = tmp_path / "speech_state.json"
    speech.write_text('{"stt_active": false, "talk_active": false, "composing": false}', encoding="utf-8")
    monkeypatch.setenv("DJ_SPEECH_STATE_FILE", str(speech))
    monkeypatch.delenv("AUDIPLEX_PUBLIC_URL", raising=False)
    monkeypatch.setattr(dj_triggers, "_client_base_url", "http://phone-sees-this:8100")
    monkeypatch.setattr(playback_bus, "_pool_session", lambda: None)
    scheduled = []
    monkeypatch.setattr(dj_triggers, "_schedule", lambda delay, fn: scheduled.append((delay, fn)))
    dj_triggers.reset_warnings()
    bus.reset()
    yield {"scheduled": scheduled}
    bus.reset()


def _state(current, playing=True, title="song", version=None, position_ms=0, duration_ms=0):
    state = {"playing": playing, "track": {"id": current, "title": title}, "queue_index": 0,
             "queue": [{"index": 0, "id": current, "title": title}],
             "position_ms": position_ms, "duration_ms": duration_ms}
    if version is not None:
        state["app_version_code"] = version
    return state


def _cmds(kind):
    return [r for r in bus._commands.values() if r.type == kind]


def _arm(client, version):
    bus.set_state(_state(20, version=version))
    client.post("/api/playback/pool/outro", json={"clip_id": 555, "duration_seconds": 4.0})
    announce, = _cmds("announce")
    return announce


@pytest.mark.parametrize("version", [None, dj_triggers.THEN_PAUSE_MIN_VERSION_CODE - 1])
def test_older_phone_gets_no_then_and_the_timed_pause(engine, client, version):  # #5836
    announce = _arm(client, version)
    assert "then" not in announce.payload and "fade_ms" not in announce.payload
    assert dj_pool.get_pool().state["outro"]["pause_state"] == "armed"
    bus.set_state(_state(-3, title=announce.payload["title"], version=version, position_ms=1000, duration_ms=4000))
    assert len(engine["scheduled"]) == 1  # the timed after-clip pause, as before


def test_new_phone_gets_then_pause_and_no_timed_pause(engine, client):  # #5836
    v = dj_triggers.THEN_PAUSE_MIN_VERSION_CODE
    announce = _arm(client, v)
    assert announce.payload["then"] == "pause"
    assert announce.payload["fade_ms"] == dj_triggers.THEN_PAUSE_FADE_MS
    outro = dj_pool.get_pool().state["outro"]
    assert outro["pause_state"] == "phone"
    title = announce.payload["title"]
    bus.set_state(_state(-3, title=title, version=v, position_ms=1000, duration_ms=4000))
    assert engine["scheduled"] == [] and _cmds("pause") == []  # the phone owns the stop
    bus.set_state(_state(-3, playing=False, title=title, version=v, position_ms=4000, duration_ms=4000))
    assert outro["pause_state"] == "paused_by_phone"
    bus.set_state(_state(21, version=v))  # Todd pressed play: the next song is his
    assert _cmds("pause") == []


def test_new_phone_that_rolled_into_a_song_gets_the_late_backstop(engine, client):  # #5836
    v = dj_triggers.THEN_PAUSE_MIN_VERSION_CODE
    announce = _arm(client, v)
    bus.set_state(_state(-3, title=announce.payload["title"], version=v, position_ms=1000, duration_ms=4000))
    bus.set_state(_state(21, version=v))  # playing a real song: the phone did not stop
    fade, = _cmds("sleep_timer")  # #5836 the backstop fades too: a bare pause cut the phone's own fade short
    assert fade.source == "dj_triggers:outro_late" and _cmds("pause") == []  # #5836


def test_phone_paused_before_the_song_report_is_left_alone(engine, client):  # #5836
    v = dj_triggers.THEN_PAUSE_MIN_VERSION_CODE
    _arm(client, v)
    bus.set_state(_state(21, playing=False, version=v))  # never saw the clip report, but it is paused
    assert _cmds("pause") == []
    assert dj_pool.get_pool().state["outro"]["pause_state"] == "paused_by_phone"


def test_a_pause_early_in_the_clip_keeps_the_backstop(engine, client):  # #5836 a #5837 hold, or Todd's tap
    v = dj_triggers.THEN_PAUSE_MIN_VERSION_CODE
    announce = _arm(client, v)
    title = announce.payload["title"]
    bus.set_state(_state(-3, title=title, version=v, position_ms=0, duration_ms=4000))
    bus.set_state(_state(-3, playing=False, title=title, version=v, position_ms=200, duration_ms=4000))
    assert dj_pool.get_pool().state["outro"]["pause_state"] == "phone"
    bus.set_state(_state(21, version=v))  # the phone then rolled into a song without stopping
    fade, = _cmds("sleep_timer")  # #5836 the backstop fades too: a bare pause cut the phone's own fade short
    assert fade.source == "dj_triggers:outro_late" and _cmds("pause") == []  # #5836


# ----- a dropped goodbye fades out instead of cutting off (Todd msg 58829) -----


def _speech(tmp_path, talking, spoke=None):  # #5836
    (tmp_path / "speech_state.json").write_text(  # #5836
        json.dumps({"stt_active": talking, "todd_last_spoke_at": spoke}), encoding="utf-8")  # #5836


def _drop(client, tmp_path, version):  # #5836 he talks as he gets home, then the song ends
    _speech(tmp_path, True)  # #5836
    bus.set_state(_state(20, version=version))  # #5836
    client.post("/api/playback/pool/outro", json={"clip_id": 555, "duration_seconds": 4.0})  # #5836
    later = datetime.fromtimestamp(time.time() + 5, tz=timezone.utc).isoformat()  # #5836
    _speech(tmp_path, False, later)  # #5836
    bus.set_state(_state(21, version=version))  # #5836


def test_dropped_goodbye_fades_on_a_phone_that_can(client, tmp_path):  # #5836
    _drop(client, tmp_path, dj_triggers.THEN_PAUSE_MIN_VERSION_CODE)
    fade, = _cmds("sleep_timer")  # exactly one stop, and it is a fade
    assert fade.payload == {"minutes": 0.0, "fade_seconds": 3}  # starts now; no bed, so nothing plays on
    assert fade.source == "dj_triggers:outro_dropped"
    assert _cmds("pause") == [] and _cmds("announce") == []  # the words never play over him
    bus.set_state(_state(21, playing=False, version=80))
    bus.set_state(_state(21, version=80))  # he pressed play again: it is his now
    assert len(_cmds("sleep_timer")) == 1


@pytest.mark.parametrize("version", [None, dj_triggers.THEN_PAUSE_MIN_VERSION_CODE - 1])
def test_dropped_goodbye_still_pauses_an_older_phone(client, tmp_path, version):  # #5836
    _drop(client, tmp_path, version)
    pause, = _cmds("pause")
    assert pause.source == "dj_triggers:outro_dropped" and _cmds("sleep_timer") == []


def test_pool_status_says_the_goodbye_was_dropped(client, tmp_path):  # #5836 what Pantheon's ride sweep reads
    _drop(client, tmp_path, dj_triggers.THEN_PAUSE_MIN_VERSION_CODE)
    outro = client.get("/api/playback/pool").json()["outro"]
    assert (outro["pause_state"], outro["drop_reason"]) == ("paused_no_outro", "stale")


# ----- a stop is for the ride's music only, and never arrives late -----


@pytest.mark.parametrize("version,kind,retry", [
    (dj_triggers.THEN_PAUSE_MIN_VERSION_CODE, "sleep_timer", dj_triggers.FADE_RETRY_S),
    (None, "pause", dj_triggers.OUTRO_PAUSE_RETRY_S)])
def test_the_stop_retries_soon_expires_soon_and_gives_way(client, tmp_path, version, kind, retry):  # #5836 R2
    _drop(client, tmp_path, version)
    stop, = _cmds(kind)
    assert stop.redeliver_after_s == retry  # not the bus's 60 s, which stopped him a minute into the next song
    assert stop.expires_at <= time.time() + dj_triggers.OUTRO_PAUSE_EXPIRE_S
    assert dj_triggers.THEN_PAUSE_FADE_MS / 1000 < dj_triggers.FADE_RETRY_S < dj_triggers.OUTRO_PAUSE_EXPIRE_S
    bus._enqueue("play_now", {"track_ids": [99]}, source="web")
    assert stop.status == "failed" and "superseded" in stop.ack_detail  # retired: it can never be sent again


def _own(current, version=dj_triggers.THEN_PAUSE_MIN_VERSION_CODE, origin="manual"):  # #5836
    return {**_state(current, version=version), "queue_origin": origin}


def _outro():
    return dj_pool.get_pool().state["outro"]


def test_his_own_album_is_left_alone_when_the_goodbye_was_held(client, tmp_path):  # #5836 R1
    _speech(tmp_path, True)
    bus.set_state(_own(20, origin="dj"))
    client.post("/api/playback/pool/outro", json={"clip_id": 555, "duration_seconds": 4.0})
    _speech(tmp_path, False)
    bus.set_state(_own(300))
    bus.set_state(_own(301))
    assert [_cmds(k) for k in ("sleep_timer", "pause", "announce")] == [[], [], []]
    assert (_outro()["pause_state"], _outro()["drop_reason"]) == ("his_own_music", "his_own_music")


def test_his_own_album_is_left_alone_when_the_clip_never_played(engine, client):  # #5836 R1
    bus.set_state(_own(20, origin="dj"))
    client.post("/api/playback/pool/outro", json={"clip_id": 555, "duration_seconds": 4.0})
    bus.set_state(_own(300))
    assert _cmds("sleep_timer") == [] and _cmds("pause") == []
    assert _outro()["pause_state"] == "his_own_music"


@pytest.mark.parametrize("armed,later", [("dj", "dj"), ("manual", "manual"), (None, None)])
def test_the_rides_own_music_still_stops(client, tmp_path, armed, later):  # #5836 he rode to his own album, or an old phone
    _speech(tmp_path, True)
    bus.set_state(_own(20, origin=armed))
    client.post("/api/playback/pool/outro", json={"clip_id": 555, "duration_seconds": 4.0})
    _speech(tmp_path, False, datetime.fromtimestamp(time.time() + 5, tz=timezone.utc).isoformat())
    bus.set_state(_own(21, origin=later))
    assert len(_cmds("sleep_timer")) == 1 and _outro()["pause_state"] == "paused_no_outro"
