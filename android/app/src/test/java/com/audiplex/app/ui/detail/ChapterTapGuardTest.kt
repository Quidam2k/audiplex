package com.audiplex.app.ui.detail

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #7382: an edge swipe-back must not start a chapter, a normal tap still must. */
class ChapterTapGuardTest {
    private val width = 1080f
    private val edge = 84f // 28 dp at 3x

    @Test fun leftEdgeTouchIsNotATap() = assertTrue(ChapterTapGuard.inEdgeBand(10f, width, edge))

    @Test fun rightEdgeTouchIsNotATap() = assertTrue(ChapterTapGuard.inEdgeBand(1075f, width, edge))

    @Test fun justInsideEachBandIsStillEdge() {
        assertTrue(ChapterTapGuard.inEdgeBand(83f, width, edge))
        assertTrue(ChapterTapGuard.inEdgeBand(width - edge + 1f, width, edge))
    }

    @Test fun normalTapOnTheRowStillPlays() {
        assertFalse(ChapterTapGuard.inEdgeBand(540f, width, edge))
        assertFalse(ChapterTapGuard.inEdgeBand(edge, width, edge)) // the band's inner boundary is a real tap
        assertFalse(ChapterTapGuard.inEdgeBand(width - edge, width, edge))
    }

    @Test fun clickWithNoTouchSeenStillPlays() = assertFalse(ChapterTapGuard.inEdgeBand(Float.NaN, width, edge))

    @Test fun rowSourceIsGuarded() {
        val src = java.io.File("src/main/java/com/audiplex/app/ui/detail/BookDetailScreen.kt").readText()
        assertTrue("chapter row must consult ChapterTapGuard", src.contains("ChapterTapGuard.inEdgeBand"))
    }
}
