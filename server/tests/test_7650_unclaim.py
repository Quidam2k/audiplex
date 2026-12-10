"""#7650: a poller that hung up (a reloaded browser tab) must not sit on a command.

The bus marks a command delivered when a long-poll claims it. If that poll's
client is already gone, nobody will ever ack it, and before this it waited out
the redelivery delay (60 s) while the music Todd asked for never started.
"""
import asyncio

from audiplex.playback_bus import PlaybackBus


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_unclaimed_command_goes_to_the_next_poll_at_once():
    bus = PlaybackBus(seq_start=0)
    bus.register_device("web-a", "Web page", "web")
    bus.set_active_device("web-a")

    async def scenario():
        rec = await bus.enqueue("play_now", {"track_ids": [1]}, source="test")
        first = await bus.next(0.1, device_id="web-a")
        assert first.id == rec.id and first.status == "delivered"
        assert await bus.next(0.1, device_id="web-a") is None  # delivered: not offered again yet
        assert bus.unclaim(rec.id) is True
        again = await bus.next(0.1, device_id="web-a")
        assert again is not None and again.id == rec.id
        return rec

    rec = _run(scenario())
    assert rec.delivery_count == 2


def test_unclaim_leaves_acked_and_unknown_commands_alone():
    bus = PlaybackBus(seq_start=0)

    async def scenario():
        rec = await bus.enqueue("pause", {}, source="test")
        await bus.next(0.1)
        bus.ack(rec.id, "ok")
        return rec

    rec = _run(scenario())
    assert bus.unclaim(rec.id) is False
    assert rec.status == "acked"
    assert bus.unclaim(999999) is False
