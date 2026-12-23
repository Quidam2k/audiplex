package com.audiplex.app.playback

import com.audiplex.app.data.api.ChapterSchema
import org.junit.Assert.*
import org.junit.Test

/** #8513: each YouTube episode keeps its own spot. */
class EpisodeLogTest {
    private val hour = 3600.0

    @Test fun aSecondEpisodeDoesNotEraseTheFirstOnesSpot() {
        val t = EpisodeTracker()
        t.tick(1, "a", 900.0, hour, 10_000)
        t.tick(1, "b", 60.0, hour, 20_000)
        assertEquals(900.0, t.state().spots.getValue("a").offset, 0.0)
        assertEquals("b", t.state().last[1])
    }

    @Test fun playingToTheEndMarksItHeardAndClearsTheSpot() {
        val t = EpisodeTracker()
        t.tick(1, "a", 1000.0, hour, 10_000)
        assertFalse(t.state().spots.getValue("a").heard)
        assertTrue(t.tick(1, "a", hour - 30, hour, 10_250))  // saved at once
        assertEquals(EpisodeSpot(0.0, true, 10_250), t.state().spots["a"])
    }

    @Test fun backThirtySecondsDoesNotFinishTheEpisodeBefore() {
        val t = EpisodeTracker(EpisodeLogState(mapOf("a" to EpisodeSpot(900.0, false, 1))))
        t.tick(1, "b", 10.0, hour, 10_000)
        assertFalse(t.tick(1, "a", hour - 20, hour, 10_250))  // the jump lands in the end of "a"
        t.tick(1, "a", hour - 1, hour, 29_000)
        t.tick(1, "b", 0.0, hour, 30_000)
        assertEquals(EpisodeSpot(900.0, false, 1), t.state().spots["a"])  // still where he left it, still not heard
        assertEquals("b", t.state().last[1])
    }

    @Test fun playingThroughAfterAJumpBackStillCounts() {
        val t = EpisodeTracker()
        t.tick(1, "b", 10.0, hour, 10_000)
        t.tick(1, "a", hour - 90, hour, 10_250)  // further back, before the last minute
        assertTrue(t.tick(1, "a", hour - 30, hour, 70_000))
        assertTrue(t.state().spots.getValue("a").heard)
        t.tick(1, "a", hour - 5, hour, 95_000)
        assertEquals(EpisodeSpot(0.0, true, 95_000), t.state().spots["a"])
    }

    @Test fun aReplayKeepsTheHeardMarkAndGetsASpot() {
        val t = EpisodeTracker(EpisodeLogState(mapOf("a" to EpisodeSpot(0.0, true, 1))))
        t.tick(1, "a", 300.0, hour, 10_000)
        assertEquals(EpisodeSpot(300.0, true, 10_000), t.state().spots["a"])
    }

    @Test fun anAccidentalTapLeavesNoSpot() {
        val t = EpisodeTracker()
        t.tick(1, "a", 2.0, hour, 10_000)
        assertEquals(0.0, t.state().spots.getValue("a").offset, 0.0)
    }

    @Test fun savesOnAChangeOfEpisodeAndEveryFiveSeconds() {
        val t = EpisodeTracker()
        assertTrue(t.tick(1, "a", 10.0, hour, 10_000))
        t.drain(10_000)
        assertFalse(t.tick(1, "a", 10.25, hour, 10_250))
        assertTrue(t.tick(1, "a", 15.0, hour, 15_000))
        t.drain(15_000)
        t.tick(1, "a", 16.0, hour, 16_000)
        assertTrue(t.tick(1, "b", 6.0, hour, 16_250))
        assertEquals(setOf("a", "b"), t.drain(16_250).keys)  // the old episode's last spot is saved too
        assertTrue(t.drain(16_251).isEmpty())
    }

    @Test fun nearTheEndCountsAsFinished() {
        assertTrue(EpisodeRules.nearEnd(hour - 60, hour))
        assertFalse(EpisodeRules.nearEnd(hour - 61, hour))
        assertFalse(EpisodeRules.nearEnd(100.0, 150.0))  // a short clip: only its last tenth
        assertFalse(EpisodeRules.nearEnd(10.0, 0.0))  // unknown length is never finished
    }

    /** Positions are cut to whole ms; a hair under an episode's start must not finish the one before it. */
    @Test fun theFirstTickOfAnEpisodeBelongsToThatEpisode() {
        val chapters = listOf(ChapterSchema(0, "a", 0.0, 477.4816), ChapterSchema(1, "b", 477.4816, 900.0))
        assertEquals(1, EpisodeRules.chapterAt(chapters, 477.481))
        assertEquals(0, EpisodeRules.chapterAt(chapters, 470.0))
    }

    @Test fun spotsSurviveBeingWrittenDown() {
        val spot = EpisodeSpot(1234.5, true, 1_797_980_000_000)
        assertEquals(spot, EpisodeSpot.decode(spot.encode()))
        assertNull(EpisodeSpot.decode("junk"))
        assertNull(EpisodeSpot.decode("x|true|1"))
    }
}
