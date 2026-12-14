package com.audiplex.app.playback

import androidx.media3.common.ForwardingPlayer
import androidx.media3.exoplayer.ExoPlayer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test
import java.lang.reflect.Proxy

/** #7316: the service's teardown found the ExoPlayer inside the session's ForwardingPlayer. */
class PlayerHooksRelease7316Test {

    private fun fakeExo(): ExoPlayer = Proxy.newProxyInstance(
        ExoPlayer::class.java.classLoader, arrayOf(ExoPlayer::class.java)
    ) { proxy, method, args ->
        when (method.name) {
            "equals" -> proxy === args?.get(0)
            "hashCode" -> System.identityHashCode(proxy)
            "toString" -> "fakeExo"
            else -> null
        }
    } as ExoPlayer

    @After
    fun reset() {
        PlayerHooks.exoPlayer = null
        PlayerHooks.onPlayerReleasing = null
    }

    @Test
    fun wrappedPlayerIsReleased() {
        val exo = fakeExo()
        var released = 0
        PlayerHooks.exoPlayer = exo
        PlayerHooks.onPlayerReleasing = { released++ }
        PlayerHooks.releaseIfCurrent(ForwardingPlayer(exo))
        assertEquals(1, released)
        assertNull(PlayerHooks.exoPlayer)
    }

    @Test
    fun bareExoPlayerIsReleasedToo() {
        val exo = fakeExo()
        var released = 0
        PlayerHooks.exoPlayer = exo
        PlayerHooks.onPlayerReleasing = { released++ }
        PlayerHooks.releaseIfCurrent(exo)
        assertEquals(1, released)
        assertNull(PlayerHooks.exoPlayer)
    }

    @Test
    fun anotherServicesPlayerIsLeftAlone() {
        val current = fakeExo()
        var released = 0
        PlayerHooks.exoPlayer = current
        PlayerHooks.onPlayerReleasing = { released++ }
        PlayerHooks.releaseIfCurrent(ForwardingPlayer(fakeExo()))
        assertEquals(0, released)
        assertSame(current, PlayerHooks.exoPlayer)
    }

    @Test
    fun oldComparisonNeverMatchedTheWrapper() {
        // The pre-#7316 check: `PlayerHooks.exoPlayer === session.player`.
        val exo = fakeExo()
        val sessionPlayer: Any = ForwardingPlayer(exo)
        assertEquals(false, exo === sessionPlayer)
    }
}
