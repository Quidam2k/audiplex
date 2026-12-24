package com.audiplex.app.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #8630: a start by the service itself, after a spoken line, a talk or a call. */
class SelfResume8630Test {
    @Test fun `our own resume is known once, and only right after it`() {
        PlayerHooks.takeSelfResume(0)
        assertFalse(PlayerHooks.takeSelfResume(1_000))
        PlayerHooks.noteSelfResume(1_000)
        assertTrue(PlayerHooks.takeSelfResume(1_050))
        assertFalse(PlayerHooks.takeSelfResume(1_060))      // his own Play right after it
        PlayerHooks.noteSelfResume(2_000)
        assertFalse(PlayerHooks.takeSelfResume(9_000))
    }
}
