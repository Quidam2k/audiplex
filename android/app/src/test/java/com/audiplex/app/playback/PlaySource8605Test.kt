package com.audiplex.app.playback

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/** #8605: every start names who asked, and never someone who asked earlier. */
class PlaySource8605Test {

    @Before
    @After
    fun clear() {
        PlayerHooks.takePlaySource(0L)
        PlayerHooks.takePauseSource(0L)
    }

    @Test
    fun `another app's play names the start, once`() {
        PlayerHooks.noteSessionPlay("session:com.pantheon.app", 1_000L)
        assertEquals("session:com.pantheon.app", PlayerHooks.takePlaySource(1_035L))
        assertNull(PlayerHooks.takePlaySource(1_036L))
    }

    @Test
    fun `whoever is nearest wins over our own session command`() {
        PlayerHooks.notePlay("app_ui", 1_000L)
        PlayerHooks.noteSessionPlay("session:com.audiplex.app", 1_001L)
        assertEquals("app_ui", PlayerHooks.takePlaySource(1_010L))
        assertNull(PlayerHooks.takePlaySource(1_011L))
    }

    @Test
    fun `an old note names nothing, and a fresh session command beats it`() {
        PlayerHooks.notePlay("book", 1_000L)
        assertNull(PlayerHooks.takePlaySource(1_000L + PlayerHooks.SESSION_SOURCE_TTL_MS + 1))
        PlayerHooks.notePlay("book", 1_000L)
        PlayerHooks.noteSessionPlay("session:com.pantheon.app", 9_000L)
        assertEquals("session:com.pantheon.app", PlayerHooks.takePlaySource(9_010L))
    }

    @Test
    fun `a play noted while already playing is dropped by the next pause`() {
        PlayerHooks.notePlay("dj", 1_000L)
        PlayerHooks.takePauseSource(1_100L)
        assertNull(PlayerHooks.takePlaySource(1_200L))
    }
}
