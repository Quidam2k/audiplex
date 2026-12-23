package com.audiplex.app.playback

import android.app.Application
import android.content.Intent
import android.media.AudioManager
import android.os.Bundle
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.time.Duration

/** #8605: real key events through the real callback: it must remember the play press it ignored, and forget it again. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], application = Application::class)
class ConnectPlayWiring8605Test {
    private lateinit var player: ExoPlayer
    private lateinit var session: MediaSession
    private lateinit var callback: MultiTapMediaSessionCallback
    private val who = MediaSession.ControllerInfo.createTestOnlyControllerInfo("com.android.bluetooth", 1, 1, 1, 1, true, Bundle.EMPTY)
    private var connectedAtMs = 0L
    private val why = mutableListOf<String?>()

    private fun pass(ms: Long) = shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(ms))
    private fun connect() { connectedAtMs = SystemClock.elapsedRealtime() }
    private fun press(code: Int) {
        val intent = Intent(Intent.ACTION_MEDIA_BUTTON).putExtra(Intent.EXTRA_KEY_EVENT, KeyEvent(KeyEvent.ACTION_DOWN, code))
        assertTrue(callback.onMediaButtonEvent(session, who, intent))
    }

    @Before fun aPausedPlayer() {
        val app = RuntimeEnvironment.getApplication()
        player = ExoPlayer.Builder(app).build()
        session = MediaSession.Builder(app, player).setId("8605").build()
        callback = MultiTapMediaSessionCallback(
            player, app.getSystemService(AudioManager::class.java),
            msSinceRouteChange = { SystemClock.elapsedRealtime() - connectedAtMs },
            report = { _, detail -> why += detail["why"] },
        )
        pass(60_000)
        connect()
    }

    @After fun close() { session.release(); player.release() }

    @Test fun theHeadsetsOwnPlayIsIgnored_andASecondPressPlays() {
        pass(314); press(KeyEvent.KEYCODE_MEDIA_PLAY)
        assertFalse(player.playWhenReady)
        pass(300); press(KeyEvent.KEYCODE_MEDIA_PLAY)
        assertTrue(player.playWhenReady)
        assertEquals(listOf<String?>("connect_play_guard", "second_press_after_connect"), why)
    }

    @Test fun anIgnoredPressDoesNotCountForTheNextConnect() {
        pass(314); press(KeyEvent.KEYCODE_MEDIA_PLAY)
        pass(5_000); connect()
        pass(314); press(KeyEvent.KEYCODE_MEDIA_PLAY)
        assertFalse(player.playWhenReady)
        assertEquals(listOf<String?>("connect_play_guard", "connect_play_guard"), why)
    }

    @Test fun aSinglePressOfTheOneButtonIsJudgedWhenItCameDown() {
        pass(700); press(KeyEvent.KEYCODE_HEADSETHOOK)
        pass(600)  // the tap window closes 1.2 s after the connect
        assertFalse(player.playWhenReady)
        assertEquals(listOf<String?>("connect_play_guard"), why)
    }

    @Test fun fromOneSecondOnItPlaysAtOnce() {
        pass(1_000); press(KeyEvent.KEYCODE_MEDIA_PLAY)
        assertTrue(player.playWhenReady)
        assertEquals(listOf<String?>("play_key"), why)
    }
}
