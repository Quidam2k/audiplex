package com.audiplex.app.data.download

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.ui.detail.continueFrom
import com.squareup.moshi.Moshi
import java.time.Instant
import kotlin.math.abs
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** #8630: what a save says about its time and its end, and which row counts as our own. */
class PlaceSave8630Test {
    private lateinit var server: MockWebServer
    private lateinit var dao: FakeDao

    @Before fun setUp() {
        server = MockWebServer().apply { start() }
        dao = FakeDao()
    }

    @After fun tearDown() = server.shutdown()

    private fun repo(installedAt: Long = 0L): PlaybackPositionRepository {
        val holder = ApiServiceHolder(OkHttpClient(), Moshi.Builder().build())
        holder.setBaseUrl(server.url("/").toString())
        return PlaybackPositionRepository(dao, holder, InstallTime(installedAt))
    }

    private fun row(pos: Double, at: Long, finished: Boolean = false) =
        """{"book_id":33,"position_seconds":$pos,"chapter_index":7,"updated_at":"${Instant.ofEpochMilli(at)}","is_finished":$finished}"""

    private fun reply(pos: Double, at: Long) = server.enqueue(MockResponse().setBody(row(pos, at)))

    private fun sentBody() = server.takeRequest().body.readUtf8()

    private fun stampOf(body: String) =
        Instant.parse(Regex("\"client_updated_at\":\"([^\"]+)\"").find(body)!!.groupValues[1]).toEpochMilli()

    private fun near(expected: Long, actual: Long) =
        assertTrue("expected about $expected, got $actual", abs(expected - actual) < 5_000)

    @Test fun `a live save carries its time and does not claim an end`() = runTest {
        val now = System.currentTimeMillis()
        reply(100.0, now)
        repo().savePlace(33, 100.0, 1)
        val body = sentBody()
        near(now, stampOf(body))
        assertFalse(body, body.contains("finish_confirmed"))
        assertTrue(dao.rows.getValue(33).syncedToServer)
    }

    @Test fun `a paused book's save says when it was last heard`() = runTest {
        val paused = System.currentTimeMillis() - 25_000
        reply(100.0, System.currentTimeMillis())
        repo().savePlace(33, 100.0, 1, sampledAt = paused)
        assertEquals(paused, stampOf(sentBody()))
        assertEquals(paused, dao.rows.getValue(33).updatedAt)
    }

    @Test fun `a true end is confirmed`() = runTest {
        reply(85_321.0, System.currentTimeMillis())
        repo().savePlace(33, 85_321.0, 68, isFinished = true)
        assertTrue(sentBody().contains("\"finish_confirmed\":true"))
    }

    @Test fun `a finish saved by this version is confirmed later, one from before the update is not`() = runTest {
        dao.rows[33] = PlaybackPositionEntity(33, 85_321.0, 68, true, 2_000_000, syncedToServer = false)
        reply(85_321.0, 3_000_000)
        repo(installedAt = 1_000_000).flushUnsynced()
        assertTrue(sentBody().contains("\"finish_confirmed\":true"))

        dao.rows[33] = PlaybackPositionEntity(33, 85_321.0, 68, true, 2_000_000, syncedToServer = false)
        reply(85_321.0, 3_000_000)
        repo(installedAt = 2_500_000).flushUnsynced()
        assertFalse(sentBody().contains("finish_confirmed"))
    }

    @Test fun `an unsent false finish that is refused takes the server's place and stops`() = runTest {
        dao.rows[33] = PlaybackPositionEntity(33, 85_321.0, 68, true, 2_000_000, syncedToServer = false)
        server.enqueue(MockResponse().setResponseCode(409).setBody(
            """{"detail":{"reason":"finish_far_from_end","position_seconds":15788.0,"chapter_index":15,"is_finished":false,"updated_at":"2026-12-23T07:06:00Z"}}"""))
        val repo = repo(installedAt = 2_500_000)
        repo.flushUnsynced()
        repo.flushUnsynced()
        val kept = dao.rows.getValue(33)
        assertEquals(15_788.0, kept.positionSeconds, 0.0)
        assertFalse(kept.isFinished)
        assertEquals(1, server.requestCount)
    }

    @Test fun `a slow phone clock does not get its own next save refused`() = runTest {
        val serverNow = System.currentTimeMillis() + 60_000
        reply(15_788.0, serverNow)                  // the place as read when the book was opened
        reply(100.0, serverNow + 1_000)
        val repo = repo()
        repo.serverPlace(33)
        repo.savePlace(33, 100.0, 1)
        server.takeRequest()
        assertTrue(stampOf(sentBody()) > serverNow)
    }

    @Test fun `a phone clock ten minutes fast is measured and corrected`() = runTest {
        val phoneNow = System.currentTimeMillis()
        val ahead = 600_000L
        reply(100.0, phoneNow - ahead)
        reply(100.0, phoneNow - ahead + 1_000)
        val repo = repo()
        repo.savePlace(33, 100.0, 1)
        repo.savePlace(48, 200.0, 1)                // another book, so only the measured clock counts
        server.takeRequest()
        near(phoneNow - ahead, stampOf(sentBody()))
        reply(15_788.0, phoneNow - ahead + 5_000)   // set by somebody else 5 s later
        near(phoneNow + 5_000, repo.serverPlace(33)!!.savedAtMs)
    }

    @Test fun `our own save is known again, somebody else's is not`() = runTest {
        val at = System.currentTimeMillis()
        val repo = repo()
        reply(100.0, at)
        repo.savePlace(33, 100.0, 1)
        reply(100.0, at)
        assertTrue(repo.serverPlace(33)!!.ownSave)
        reply(15_788.0, at + 20_000)
        assertFalse(repo.serverPlace(33)!!.ownSave)
    }

    @Test fun `a deferred push counts as our own save`() = runTest {
        val at = System.currentTimeMillis()
        dao.rows[33] = PlaybackPositionEntity(33, 100.0, 1, false, at - 60_000, syncedToServer = false)
        val repo = repo()
        reply(100.0, at)
        repo.flushUnsynced()
        reply(100.0, at)
        assertTrue(repo.serverPlace(33)!!.ownSave)
    }

    @Test fun `a refused live save stays unsent and the next one goes through`() = runTest {
        val other = System.currentTimeMillis() + 40_000
        server.enqueue(MockResponse().setResponseCode(409).setBody("""{"detail":${row(15_788.0, other)}}"""))
        reply(130.0, other + 1_000)
        val repo = repo()
        repo.savePlace(33, 100.0, 1)
        assertFalse(dao.rows.getValue(33).syncedToServer)
        repo.savePlace(33, 130.0, 1)
        server.takeRequest()
        assertTrue(stampOf(sentBody()) > other)
        assertTrue(dao.rows.getValue(33).syncedToServer)
    }

    @Test fun `no server place without an answer`() = runTest {
        server.enqueue(MockResponse().setResponseCode(503))
        assertEquals(null, repo().serverPlace(33))
    }

    @Test fun `Continue uses the place read at the press`() {
        val shown = ResumeInfo(2.0, 0, isFinished = false, hasProgress = true)
        assertEquals(15_788.0, continueFrom(ResumeInfo(15_788.0, 15, isFinished = false, hasProgress = true), shown), 0.0)
        assertEquals(2.0, continueFrom(null, shown), 0.0)
        assertEquals(2.0, continueFrom(ResumeInfo.NONE, shown), 0.0)
        assertEquals(2.0, continueFrom(ResumeInfo(85_321.0, 68, isFinished = true, hasProgress = true), shown), 0.0)
    }

    private class FakeDao : PlaybackPositionDao {
        val rows = mutableMapOf<Int, PlaybackPositionEntity>()
        override suspend fun getById(bookId: Int) = rows[bookId]
        override fun observeById(bookId: Int): Flow<PlaybackPositionEntity?> = flowOf(rows[bookId])
        override suspend fun getUnsynced() = rows.values.filter { !it.syncedToServer }
        override suspend fun getAll() = rows.values.toList()
        override suspend fun upsert(entity: PlaybackPositionEntity) { rows[entity.bookId] = entity }
        override suspend fun markSynced(bookId: Int, updatedAt: Long) {
            rows[bookId]?.takeIf { it.updatedAt == updatedAt }?.let { rows[bookId] = it.copy(syncedToServer = true) }
        }
    }
}
