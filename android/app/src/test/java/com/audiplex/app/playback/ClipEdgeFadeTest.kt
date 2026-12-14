package com.audiplex.app.playback

import kotlin.math.PI
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ClipEdgeFadeTest {
    private val delta = 0.001f

    @Test
    fun `fade timings match the specified durations`() {
        assertEquals(2500L, ClipEdgeFade.OUT_MS)
        assertEquals(1500L, ClipEdgeFade.IN_MS)
    }

    @Test
    fun `only djclip media ids are clips`() {
        assertTrue(ClipEdgeFade.isClip("djclip:123"))
        assertFalse(ClipEdgeFade.isClip("42"))
        assertFalse(ClipEdgeFade.isClip(null))
    }

    @Test
    fun `song without clip neighbours stays at full level`() {
        for (positionMs in listOf(0L, 100_000L, 199_900L)) {
            assertEquals(
                1f,
                ClipEdgeFade.level(false, false, false, positionMs, 200_000L),
                delta
            )
        }
    }

    @Test
    fun `song before a clip fades out during its final 2500 ms`() {
        assertEquals(
            1f,
            ClipEdgeFade.level(false, false, true, 190_000L, 200_000L),
            delta
        )
        assertEquals(
            0.7071068f,
            ClipEdgeFade.level(false, false, true, 198_750L, 200_000L),
            delta
        )
        assertEquals(
            0f,
            ClipEdgeFade.level(false, false, true, 200_000L, 200_000L),
            delta
        )
        assertEquals(
            1f,
            ClipEdgeFade.level(false, false, true, 197_500L, 200_000L),
            delta
        )
    }

    @Test
    fun `song after a clip fades in during its first 1500 ms`() {
        assertEquals(
            0f,
            ClipEdgeFade.level(true, false, false, 0L, 200_000L),
            delta
        )
        assertEquals(
            0.7071068f,
            ClipEdgeFade.level(true, false, false, 750L, 200_000L),
            delta
        )
        for (positionMs in listOf(1500L, 10_000L)) {
            assertEquals(
                1f,
                ClipEdgeFade.level(true, false, false, positionMs, 200_000L),
                delta
            )
        }
        assertEquals(
            0f,
            ClipEdgeFade.level(true, false, false, -100L, 200_000L),
            delta
        )
    }

    @Test
    fun `a clip stays at full level after its first moments regardless of its neighbours`() {
        for (prevIsClip in listOf(false, true)) {
            for (nextIsClip in listOf(false, true)) {
                for (positionMs in listOf(ClipEdgeFade.CLIP_IN_MS, 750L, 4999L, 5000L)) {
                    assertEquals(
                        1f,
                        ClipEdgeFade.level(
                            prevIsClip, true, nextIsClip, positionMs, 5000L
                        ),
                        delta
                    )
                }
            }
        }
    }

    @Test
    fun `short song between clips takes the smaller fade level`() {
        assertEquals(
            sin(PI / 2 * (250.0 / 1500)).toFloat(),
            ClipEdgeFade.level(true, false, true, 250L, 2000L),
            delta
        )
        assertEquals(
            sin(PI / 2 * (750.0 / 2500)).toFloat(),
            ClipEdgeFade.level(true, false, true, 1250L, 2000L),
            delta
        )
    }

    @Test
    fun `unknown duration disables fade out while preserving fade in`() {
        for (durationMs in listOf(-1L, 0L)) {
            for (positionMs in listOf(0L, 750L, 200_000L)) {
                assertEquals(
                    1f,
                    ClipEdgeFade.level(false, false, true, positionMs, durationMs),
                    delta
                )
            }
            assertEquals(
                0.7071068f,
                ClipEdgeFade.level(true, false, true, 750L, durationMs),
                delta
            )
        }
    }

    // #4921: songs that stop dead fade out in DJ context; stingers, album segues and plain play don't.
    private val cur = ClipEdgeFade.AlbumPos(albumId = 7, disc = 1, track = 4)

    @Test
    fun `a cliff song the DJ queued fades out over the same 2500 ms tail`() {
        val other = ClipEdgeFade.AlbumPos(albumId = 9, disc = 1, track = 1)
        assertTrue(ClipEdgeFade.cliffFadeOut("cliff", true, cur, other))
        assertTrue(ClipEdgeFade.cliffFadeOut("cliff", true, cur, null))  // last in the queue
        assertEquals(1f, ClipEdgeFade.level(false, false, false, 190_000L, 200_000L, cliffOut = true), delta)
        assertEquals(0.7071068f, ClipEdgeFade.level(false, false, false, 198_750L, 200_000L, cliffOut = true), delta)
        assertEquals(0f, ClipEdgeFade.level(false, false, false, 200_000L, 200_000L, cliffOut = true), delta)
    }

    @Test
    fun `stinger natural and unlabelled endings never fade`() {
        for (kind in listOf("stinger", "natural", null)) {
            assertFalse(ClipEdgeFade.cliffFadeOut(kind, true, cur, null))
        }
    }

    @Test
    fun `outside DJ context a cliff plays as it always did`() {
        assertFalse(ClipEdgeFade.cliffFadeOut("cliff", false, cur, null))
        assertEquals(1f, ClipEdgeFade.level(false, false, false, 199_000L, 200_000L), delta)
    }

    @Test
    fun `a cliff into its own album's next track stays gapless`() {
        assertFalse(ClipEdgeFade.cliffFadeOut("cliff", true, cur, cur.copy(track = 5)))
        assertFalse(ClipEdgeFade.cliffFadeOut("cliff", true, cur, cur.copy(disc = 2, track = 1)))
        // same album but not the next track (a DJ jump) still fades
        assertTrue(ClipEdgeFade.cliffFadeOut("cliff", true, cur, cur.copy(track = 9)))
        assertTrue(ClipEdgeFade.cliffFadeOut("cliff", true, cur, cur.copy(track = 3)))
    }

    @Test
    fun `album successor needs a real album id`() {
        val none = ClipEdgeFade.AlbumPos(albumId = 0, disc = 0, track = 0)
        assertFalse(ClipEdgeFade.isAlbumSuccessor(none, none.copy(track = 1)))
        assertFalse(ClipEdgeFade.isAlbumSuccessor(null, cur))
    }
}
