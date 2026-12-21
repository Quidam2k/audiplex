package com.audiplex.app.playback

import androidx.media3.common.Player
import androidx.media3.common.Timeline
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #5336: the music player's repeat button and what it must not break. */
class Repeat5336Test {
    @Test fun tapsCycleOffAllOneOff() {
        assertEquals(Player.REPEAT_MODE_ALL, RepeatRules.next(Player.REPEAT_MODE_OFF))
        assertEquals(Player.REPEAT_MODE_ONE, RepeatRules.next(Player.REPEAT_MODE_ALL))
        assertEquals(Player.REPEAT_MODE_OFF, RepeatRules.next(Player.REPEAT_MODE_ONE))
    }

    @Test fun aRepeatLoopIsTheSongsNaturalEnd() {
        assertTrue(RepeatRules.isNaturalEnd(Player.MEDIA_ITEM_TRANSITION_REASON_AUTO))
        assertTrue(RepeatRules.isNaturalEnd(Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT))
        assertFalse(RepeatRules.isNaturalEnd(Player.MEDIA_ITEM_TRANSITION_REASON_SEEK))
        assertFalse(RepeatRules.isNaturalEnd(Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED))
    }

    /** Stop-after-this-song on a repeating song: its loop spends the request (#7295), never carries it on. */
    @Test fun stopAfterOnRepeatOneIsSpentAtTheLoop() {
        val auto = RepeatRules.isNaturalEnd(Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT)
        val edge = stopAfterEdge("song", "song", auto)
        assertEquals(StopAfterEdge.Spent, edge)
        assertTrue(RepeatRules.pauseOnLoop(edge, repeatLoop = true, playing = true))  // looped before the pause: pause now
        assertFalse(RepeatRules.pauseOnLoop(edge, repeatLoop = true, playing = false))  // the end-of-item pause already fired
        assertFalse(RepeatRules.pauseOnLoop(edge, repeatLoop = false, playing = true))  // #7295: a move to the next song keeps playing
        assertFalse(RepeatRules.pauseOnLoop(stopAfterEdge(null, "song", auto), repeatLoop = true, playing = true))
    }

    /** MusicLookahead walks getNextWindowIndex until it comes back to the start: under repeat-one that is at once. */
    @Test fun lookaheadUnderRepeatOneSeesOnlyTheCurrentSong() {
        val timeline = Windows(5)
        assertEquals(2, timeline.getNextWindowIndex(2, Player.REPEAT_MODE_ONE, false))
        assertEquals(2, timeline.getNextWindowIndex(2, Player.REPEAT_MODE_ONE, true))
        assertEquals(3, timeline.getNextWindowIndex(2, Player.REPEAT_MODE_OFF, false))  // control
    }

    private class Windows(private val n: Int) : Timeline() {
        override fun getWindowCount() = n
        override fun getWindow(windowIndex: Int, window: Window, defaultPositionProjectionUs: Long) = window
        override fun getPeriodCount() = n
        override fun getPeriod(periodIndex: Int, period: Period, setIds: Boolean) = period
        override fun getIndexOfPeriod(uid: Any) = uid as? Int ?: -1
        override fun getUidOfPeriod(periodIndex: Int): Any = periodIndex
    }
}
