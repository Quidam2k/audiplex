package com.audiplex.app.data.download

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.playback.ProgressSaveRule
import com.squareup.moshi.Moshi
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

/**
 * #8158: an idle app must not rewind the app he is listening on. A paused book saves nothing,
 * a deferred push says when its spot was saved, and a 409 (server newer) takes the server's spot.
 */
class PositionSync8158Test {
    private lateinit var server: MockWebServer
    private lateinit var dao: FakeDao
    private lateinit var repo: PlaybackPositionRepository

    @Before fun setUp() {
        server = MockWebServer().apply { start() }
        dao = FakeDao()
        val holder = ApiServiceHolder(OkHttpClient(), Moshi.Builder().build())
        holder.setBaseUrl(server.url("/").toString())
        repo = PlaybackPositionRepository(dao, holder)
    }

    @After fun tearDown() = server.shutdown()

    private fun row(pos: Double, updatedAt: Long) =
        PlaybackPositionEntity(48, pos, 3, false, updatedAt, syncedToServer = false)

    private fun progressJson(pos: Double, at: String) =
        """{"book_id":48,"position_seconds":$pos,"chapter_index":7,"updated_at":"$at","is_finished":false}"""

    @Test fun `a paused book at the same spot is not saved again`() {
        assertFalse(ProgressSaveRule.moved(48 to 61016.0, 48, 61016.0))
        assertFalse(ProgressSaveRule.moved(48 to 61016.0, 48, 61016.4))
    }

    @Test fun `a moved spot, another book, or no last save is saved`() {
        assertTrue(ProgressSaveRule.moved(48 to 61016.0, 48, 61046.0))
        assertTrue(ProgressSaveRule.moved(48 to 61016.0, 33, 61016.0))
        assertTrue(ProgressSaveRule.moved(null, 48, 61016.0))
    }

    @Test fun `a deferred push says when its spot was saved`() = runTest {
        dao.rows[48] = row(61016.0, 1_765_700_000_000)
        server.enqueue(MockResponse().setBody(progressJson(61016.0, "2025-12-14T08:13:20Z")))
        repo.flushUnsynced()
        val body = server.takeRequest().body.readUtf8()
        assertTrue(body, body.contains("\"client_updated_at\":\"2025-12-14T08:13:20Z\""))
        assertTrue(dao.rows.getValue(48).syncedToServer)
    }

    @Test fun `a stale push refused with 409 takes the server's newer spot`() = runTest {
        dao.rows[48] = row(61016.0, 1_765_700_000_000)
        server.enqueue(MockResponse().setResponseCode(409).setBody("""{"detail":{"reason":"stale"}}"""))
        server.enqueue(MockResponse().setBody(progressJson(65175.0, "2025-12-15T00:30:54Z")))
        repo.flushUnsynced()
        val adopted = dao.rows.getValue(48)
        assertEquals(65175.0, adopted.positionSeconds, 0.0)
        assertEquals(7, adopted.chapterIndex)
        assertTrue(adopted.syncedToServer)
    }

    @Test fun `a 409 body carrying the server spot is adopted without another request`() = runTest {
        dao.rows[48] = row(61016.0, 1_765_700_000_000)
        server.enqueue(MockResponse().setResponseCode(409).setBody(
            """{"detail":{"reason":"stale","position_seconds":65175.0,"chapter_index":7,"is_finished":false,"updated_at":"2025-12-15T00:30:54Z"}}"""))
        repo.flushUnsynced()
        assertEquals(65175.0, dao.rows.getValue(48).positionSeconds, 0.0)
        assertTrue(dao.rows.getValue(48).syncedToServer)
        assertEquals(1, server.requestCount)
    }

    @Test fun `resume with no server read uses the server spot when the push is refused`() = runTest {
        dao.rows[48] = row(61016.0, 1_765_700_000_000)
        server.enqueue(MockResponse().setResponseCode(503))  // GET fails: offline-looking
        server.enqueue(MockResponse().setResponseCode(409))  // the stale push is refused
        server.enqueue(MockResponse().setBody(progressJson(65175.0, "2025-12-15T00:30:54Z")))
        val start = repo.resolveStartPosition(48)
        assertEquals(65175.0, start.positionSeconds, 0.0)
    }

    @Test fun `a failed push stays unsynced for the next flush`() = runTest {
        dao.rows[48] = row(61016.0, 1_765_700_000_000)
        server.enqueue(MockResponse().setResponseCode(500))
        repo.flushUnsynced()
        assertFalse(dao.rows.getValue(48).syncedToServer)
        assertEquals(61016.0, dao.rows.getValue(48).positionSeconds, 0.0)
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
