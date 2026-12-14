"""#4921: a DJ-queued song that stops dead ('cliff') fades over its last 2.5 s on the PC renderer;
stingers, natural endings, gapless album segues and crossfaded changes are left alone."""
from __future__ import annotations

import pytest

from audiplex_pc.player import Player, QueueItem, cliff_fade_out, clip_edge_level, is_album_successor

from test_8197_clip_edges import FakeVlc


def _track(i: int, tail: str | None, pos=None) -> QueueItem:
    return QueueItem("track", i, f"t{i}", "a", f"http://x/{i}", tail_kind=tail, album_pos=pos)


@pytest.fixture
def make():
    made = []

    def build(*items: QueueItem) -> Player:
        player = Player()
        player._player = FakeVlc()
        player.play_now(list(items))
        made.append(player)
        return player

    yield build
    for player in made:
        player.queue = []  # lets any edge watcher thread exit


def _level_at(player: Player, at: int) -> int:
    with player._lock:
        player._player.length, player._player.at = 200_000, at
        player._apply_main_volume()
        return player._player.volumes[-1]


def test_pure_rule():
    cur = (7, 1, 4)
    assert cliff_fade_out("cliff", cur, (9, 1, 1), False)
    assert cliff_fade_out("cliff", cur, None, False)
    assert cliff_fade_out("cliff", cur, (7, 1, 9), False)  # same album, not the next track
    for kind in ("stinger", "natural", None):
        assert not cliff_fade_out(kind, cur, None, False)
    assert not cliff_fade_out("cliff", cur, (7, 1, 5), False)
    assert not cliff_fade_out("cliff", cur, (7, 2, 1), False)
    assert not cliff_fade_out("cliff", cur, None, True)  # crossfade already covers it
    assert not is_album_successor((0, 1, 1), (0, 1, 2))
    assert clip_edge_level(False, False, False, 198_750, 200_000, True) == pytest.approx(0.7071, abs=1e-3)


def test_cliff_song_fades_out(make):
    player = make(_track(1, "cliff", (7, 1, 4)), _track(2, None, (9, 1, 1)))
    assert _level_at(player, 100_000) == 100
    assert _level_at(player, 198_750) == 71
    assert _level_at(player, 200_000) == 0
    assert player._edge_watch is not None


def test_stinger_and_natural_play_to_the_end(make):
    for tail in ("stinger", "natural", None):
        player = make(_track(1, tail), _track(2, None))
        assert _level_at(player, 199_500) == 100


def test_album_segue_stays_gapless(make):
    player = make(_track(1, "cliff", (7, 1, 4)), _track(2, None, (7, 1, 5)))
    assert _level_at(player, 199_500) == 100


def test_crossfade_on_means_no_second_fade(make):
    player = make(_track(1, "cliff", (7, 1, 4)), _track(2, None, (9, 1, 1)))
    player.crossfade_ms = 4000
    assert _level_at(player, 199_500) == 100
