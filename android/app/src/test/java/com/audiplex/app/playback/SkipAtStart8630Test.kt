package com.audiplex.app.playback

import android.app.Application
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.db.DownloadDao
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.RecentlyPlayedDao
import com.audiplex.app.data.download.DownloadRepository
import com.audiplex.app.data.download.InstallTime
import com.audiplex.app.data.download.PlaybackPositionRepository
import com.squareup.moshi.Moshi
import java.lang.reflect.Proxy
import okhttp3.OkHttpClient
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** #8630: a skip right after Play, before the player knows the new book's length. The real PlaybackManager. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], application = Application::class)
class SkipAtStart8630Test {
    private inline fun <reified T> unused(): T =
        Proxy.newProxyInstance(T::class.java.classLoader, arrayOf(T::class.java)) { _, m, _ -> error("not expected: ${m.name}") } as T

    // The main looper is never run, so the book stays "asked for": exactly the moment of the fault.
    private fun manager(): PlaybackManager {
        val app = RuntimeEnvironment.getApplication()
        val moshi = Moshi.Builder().build()
        val http = OkHttpClient()
        val holder = ApiServiceHolder(http, moshi)
        val settings = SettingsStore(app)
        return PlaybackManager(
            app, holder, DownloadRepository(app, unused<DownloadDao>(), settings, moshi), unused<RecentlyPlayedDao>(),
            ClientLogReporter(app, holder, settings), settings, http,
            PlaybackPositionRepository(unused<PlaybackPositionDao>(), holder, InstallTime(0)),
        )
    }

    private fun book(id: Int, seconds: Double) = BookDetail(
        id = id, title = "Book $id", author = null, narrator = null, series = null, seriesSequence = null,
        durationSeconds = seconds, hasCover = false, addedAt = "", fileSize = 0,
    )

    @Test fun `in a fresh app a skip goes 30 s on, not to the start`() {
        val player = manager()
        player.play(book(33, 85_321.0), "http://test.invalid/", 15_788.0)
        player.skipForward()
        assertEquals(15_818_000L, player.positionMs.value)
    }

    @Test fun `after a ten minute meditation a skip is not cut off at ten minutes`() {
        val player = manager()
        player.play(book(7, 600.0), "http://test.invalid/")
        player.play(book(33, 85_321.0), "http://test.invalid/", 15_788.0)
        player.skipForward()
        assertEquals(15_818_000L, player.positionMs.value)
    }

    @Test fun `a skip still stops at the book's own end`() {
        val player = manager()
        player.play(book(7, 600.0), "http://test.invalid/", 590.0)
        player.skipForward()
        assertEquals(600_000L, player.positionMs.value)
    }

    @Test fun `an unknown length does not send a skip to the start`() {
        val player = manager()
        player.play(book(7, 0.0), "http://test.invalid/", 590.0)
        player.skipForward()
        assertEquals(620_000L, player.positionMs.value)
    }
}
