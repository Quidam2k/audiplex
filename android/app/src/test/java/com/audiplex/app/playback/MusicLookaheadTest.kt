package com.audiplex.app.playback

import org.junit.Assert.assertEquals
import org.junit.Test

class MusicLookaheadTest {

    private fun item(key: String, durationSec: Double = 180.0) = LookaheadItem(
        uri = "https://example.com/music/$key",
        key = key,
        durationSec = durationSec,
    )

    @Test
    fun emptyCandidatesReturnsEmptyList() {
        assertEquals(
            emptyList<LookaheadItem>(),
            lookaheadPlan(emptyList(), currentRemainingSec = 100.0),
        )
    }

    @Test
    fun currentOnlyReturnsCurrent() {
        val current = item("current")

        assertEquals(
            listOf(current),
            lookaheadPlan(listOf(current), currentRemainingSec = 100.0),
        )
    }

    @Test
    fun stopsAfterThreeFollowingTracks() {
        val candidates = (0..5).map { item("track$it", 60.0) }

        assertEquals(
            candidates.take(4),
            lookaheadPlan(candidates, currentRemainingSec = 60.0),
        )
    }

    @Test
    fun includesTrackThatCrossesWindowThenStops() {
        val candidates = (0..4).map { item("track$it", 200.0) }

        assertEquals(
            candidates.take(3),
            lookaheadPlan(candidates, currentRemainingSec = 600.0),
        )
    }

    @Test
    fun stopsWhenWindowIsReachedExactly() {
        val candidates = (0..3).map { item("track$it", 150.0) }

        assertEquals(
            candidates.take(3),
            lookaheadPlan(candidates, currentRemainingSec = 600.0),
        )
    }

    @Test
    fun currentRemainingBeyondWindowReturnsOnlyCurrent() {
        val current = item("current", 1200.0)
        val candidates = listOf(current, item("next"), item("later"))

        assertEquals(
            listOf(current),
            lookaheadPlan(candidates, currentRemainingSec = 1000.0),
        )
    }

    @Test
    fun duplicateKeysKeepFirstOccurrenceWithoutConsumingSlotsOrTime() {
        val current = item("current", 100.0)
        val first = item("first", 100.0)
        val second = item("second", 100.0)
        val third = item("third", 100.0)

        val candidates = listOf(
            current,
            current.copy(uri = "https://example.com/other/current", durationSec = 900.0),
            first,
            first.copy(uri = "https://example.com/other/first", durationSec = 900.0),
            second,
            third,
            item("fourth"),
        )

        assertEquals(
            listOf(current, first, second, third),
            lookaheadPlan(candidates, currentRemainingSec = 100.0),
        )
    }

    @Test
    fun zeroNegativeAndNaNDurationsCountAs240Seconds() {
        for (duration in listOf(0.0, -1.0, Double.NaN)) {
            val current = item("current")
            val unknown = item("unknown", duration)
            val next = item("next", 100.0)
            val candidates = listOf(current, unknown, next)

            assertEquals(
                "Duration $duration should fill the remaining 240 seconds",
                listOf(current, unknown),
                lookaheadPlan(candidates, currentRemainingSec = 660.0),
            )

            assertEquals(
                "Duration $duration should leave one second in the window",
                listOf(current, unknown, next),
                lookaheadPlan(candidates, currentRemainingSec = 659.0),
            )
        }
    }

    @Test
    fun negativeCurrentRemainingIsTreatedAsZero() {
        val candidates = (0..3).map { item("track$it", 200.0) }

        assertEquals(
            candidates.take(2),
            lookaheadPlan(
                candidates,
                currentRemainingSec = -100.0,
                windowSec = 200.0,
            ),
        )
    }

    @Test
    fun zeroMaxAheadStillIncludesCurrent() {
        val current = item("current")

        assertEquals(
            listOf(current),
            lookaheadPlan(
                listOf(current, item("next")),
                currentRemainingSec = 0.0,
                maxAhead = 0,
            ),
        )
    }
}
