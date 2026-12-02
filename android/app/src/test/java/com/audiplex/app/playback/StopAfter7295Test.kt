package com.audiplex.app.playback

import org.junit.Assert.assertEquals
import org.junit.Test

/** #7295 review: stop-after-this-song is bound to the song it was set on. */
class StopAfter7295Test {
    @Test fun noRequestKeeps() =
        assertEquals(StopAfterEdge.Keep, stopAfterEdge(null, "a", auto = false))

    @Test fun manualSkipOffTheSongDrops() =
        assertEquals(StopAfterEdge.Drop, stopAfterEdge("a", "a", auto = false))

    @Test fun naturalEndIsSpent() =  // Spent also clears the flag (onItemTransition)
        assertEquals(StopAfterEdge.Spent, stopAfterEdge("a", "a", auto = true))

    @Test fun transitionElsewhereKeeps() {
        assertEquals(StopAfterEdge.Keep, stopAfterEdge("a", "b", auto = true))
        assertEquals(StopAfterEdge.Keep, stopAfterEdge("a", "b", auto = false))
    }

    @Test fun unknownItemDropsOnAnyManualChange() =
        assertEquals(StopAfterEdge.Drop, stopAfterEdge(PlayerHooks.STOP_AFTER_UNKNOWN, "b", auto = false))
}
