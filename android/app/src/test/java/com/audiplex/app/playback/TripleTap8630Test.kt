package com.audiplex.app.playback

import android.app.Application
import android.content.Intent
import android.media.AudioManager
import android.os.Bundle
import android.os.Looper
import android.view.KeyEvent
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import java.time.Duration
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** #8630: the headset's triple tap on a book that is still loading. On its own, so it also compiles on the code before the fix. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], application = Application::class)
class TripleTap8630Test {

    @Test fun `a triple tap before the length is known goes 30 s on, not to the start`() {
        val app = RuntimeEnvironment.getApplication()
        val player = ExoPlayer.Builder(app).build()
        val session = MediaSession.Builder(app, player).setId("8630").build()
        try {
            player.setMediaItem(MediaItem.fromUri("http://test.invalid/book.m4b"), 15_788_000)
            val callback = MultiTapMediaSessionCallback(
                player, app.getSystemService(AudioManager::class.java), msSinceRouteChange = { null }, report = { _, _ -> },
            )
            val who = MediaSession.ControllerInfo.createTestOnlyControllerInfo("com.android.bluetooth", 1, 1, 1, 1, true, Bundle.EMPTY)
            repeat(3) {
                val key = KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_HEADSETHOOK)
                callback.onMediaButtonEvent(session, who, Intent(Intent.ACTION_MEDIA_BUTTON).putExtra(Intent.EXTRA_KEY_EVENT, key))
            }
            shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(600))
            assertEquals(15_818_000L, player.currentPosition)
        } finally {
            session.release()
            player.release()
        }
    }
}
