package com.audiplex.app.data.download

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** #7367: the free-space check a multi-file download makes before it starts. */
class DownloadSpaceTest {
    private val mb = 1024L * 1024

    @Test
    fun fitsWithTheMargin() {
        assertNull(spaceShortfallMessage(needed = 300 * mb, usable = 350 * mb))
    }

    @Test
    fun refusesInsideTheMargin() {
        assertEquals(
            "Not enough free space on the phone: this book needs about 293 MB, and 320 MB is free.",
            spaceShortfallMessage(needed = 307_012_122, usable = 320 * mb),
        )
    }

    @Test
    fun nothingLeftToFetchStillNeedsTheMargin() {
        assertNull(spaceShortfallMessage(needed = 0, usable = 60 * mb))
    }
}
