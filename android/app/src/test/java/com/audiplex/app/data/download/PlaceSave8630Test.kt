package com.audiplex.app.data.download

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.playback.ServerReply
import com.audiplex.app.ui.detail.continueFrom
import com.audiplex.app.ui.detail.playFrom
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
        near(phoneNow + 5_000, repo.serverPlace(33).place!!.savedAtMs)
    }

    @Test fun `our own save is known again, somebody else's is not`() = runTest {
        val at = System.currentTimeMillis()
        val repo = repo()
        reply(100.0, at)
        repo.savePlace(33, 100.0, 1)
        reply(100.0, at)
        assertTrue(repo.serverPlace(33).place!!.ownSave)
        reply(15_788.0, at + 20_000)
        assertFalse(repo.serverPlace(33).place!!.ownSave)
    }

    @Test fun `a deferred push counts as our own save`() = runTest {
        val at = System.currentTimeMillis()
        dao.rows[33] = PlaybackPositionEntity(33, 100.0, 1, false, at - 60_000, syncedToServer = false)
        val repo = repo()
        reply(100.0, at)
        repo.flushUnsynced()
        reply(100.0, at)
        assertTrue(repo.serverPlace(33).place!!.ownSave)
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

    /** Paused here, listened on the PC, opened the book's page: the 30 s loop then wakes with the old place. */
    @Test fun `an old paused place is dropped once a newer one was seen`() = runTest {
        val now = System.currentTimeMillis()
        val paused = now - 3_600_000
        dao.rows[33] = PlaybackPositionEntity(33, 90.0, 1, false, paused - 20_000, syncedToServer = true)
        reply(15_788.0, now - 60_000)
        val repo = repo()
        assertEquals(15_788.0, repo.resolveStartPosition(33).positionSeconds, 0.0)
        repo.savePlace(33, 100.0, 1, sampledAt = paused)
        assertEquals(1, server.requestCount)
        assertEquals(15_788.0, dao.rows.getValue(33).positionSeconds, 0.0)
    }

    /** After a true end the 30 s loop saves once more, as it always has (that fix waits for Todd's yes). */
    @Test fun `a save right after our own is not refused by our own row`() = runTest {
        val end = System.currentTimeMillis()
        reply(85_321.0, end + 500)
        reply(85_320.9, end + 1_000)
        val repo = repo()
        repo.savePlace(33, 85_321.0, 68, isFinished = true)
        repo.savePlace(33, 85_320.9, 68, sampledAt = end - 200)
        server.takeRequest()
        assertTrue(stampOf(sentBody()) > end + 500)
    }

    @Test fun `the server's clock is measured from the first answer`() = runTest {
        val phoneNow = System.currentTimeMillis()
        val serverNow = Instant.ofEpochMilli(phoneNow - 600_000).toString()
        dao.rows[33] = PlaybackPositionEntity(33, 100.0, 1, false, phoneNow - 60_000, syncedToServer = true)
        // Saved elsewhere 30 s ago by the server's clock; on this fast phone that looks 10 min older.
        server.enqueue(MockResponse().setBody(row(15_788.0, phoneNow - 630_000).dropLast(1) + ""","server_now":"$serverNow"}"""))
        assertEquals(15_788.0, repo().resolveStartPosition(33).positionSeconds, 0.0)
    }

    @Test fun `the phone's own place comes with its time`() = runTest {
        dao.rows[33] = PlaybackPositionEntity(33, 100.0, 1, false, 2_000_000, syncedToServer = true)
        val (place, savedAt) = repo().localPlace(33)!!
        assertEquals(100.0, place.positionSeconds, 0.0)
        assertEquals(2_000_000L, savedAt)
        assertEquals(null, repo().localPlace(48))
    }

    @Test fun `no server place without an answer`() = runTest {
        server.enqueue(MockResponse().setResponseCode(503))
        assertEquals(ServerReply(answered = false, null), repo().serverPlace(33))
        server.enqueue(MockResponse().setResponseCode(404))        // it answered: no place yet
        assertEquals(ServerReply(answered = true, null), repo().serverPlace(33))
    }

    /** It may have come too late to go there; the next Play must find it without the server. */
    @Test fun `a newer place from the server is kept on the phone, an older one is not`() = runTest {
        val now = System.currentTimeMillis()
        dao.rows[33] = PlaybackPositionEntity(33, 2.0, 0, false, now - 60_000, syncedToServer = true)
        reply(15_788.0, now - 30_000)
        repo().serverPlace(33)
        assertEquals(15_788.0, dao.rows.getValue(33).positionSeconds, 0.0)
        reply(500.0, now - 50_000)
        repo().serverPlace(33)
        assertEquals(15_788.0, dao.rows.getValue(33).positionSeconds, 0.0)
    }

    @Test fun `a start without the server's answer says so`() = runTest {
        dao.rows[33] = PlaybackPositionEntity(33, 100.0, 1, false, 2_000_000, syncedToServer = true)
        server.enqueue(MockResponse().setResponseCode(503))
        val unanswered = repo().resolveStartPosition(33)
        assertEquals(100.0, unanswered.positionSeconds, 0.0)
        assertEquals(2_000_000L, unanswered.askSince)
        server.enqueue(MockResponse().setResponseCode(404))
        assertEquals(null, repo().resolveStartPosition(33).askSince)
        server.enqueue(MockResponse().setResponseCode(503))
        assertEquals(0L, repo().resolveStartPosition(48).askSince)  // no place here either
    }

    @Test fun `Continue uses the place read at the press`() {
        val shown = ResumeInfo(2.0, 0, isFinished = false, hasProgress = true)
        assertEquals(15_788.0, continueFrom(ResumeInfo(15_788.0, 15, isFinished = false, hasProgress = true), shown), 0.0)
        assertEquals(2.0, continueFrom(null, shown), 0.0)
        assertEquals(2.0, continueFrom(ResumeInfo.NONE, shown), 0.0)
        assertEquals(2.0, continueFrom(ResumeInfo(85_321.0, 68, isFinished = true, hasProgress = true), shown), 0.0)
    }

    @Test fun `Play on an open page of a finished or new book goes to a place set since`() {
        val length = 36_000.0
        val finished = ResumeInfo(length, 68, isFinished = true, hasProgress = true)
        val set = ResumeInfo(18_000.0, 30, isFinished = false, hasProgress = true)
        for (shown in listOf(finished, ResumeInfo.NONE)) {
            assertEquals(18_000.0, playFrom(set, shown, length), 0.0)
            assertEquals(0.0, playFrom(shown, shown, length), 0.0)      // nothing was set
            assertEquals(0.0, playFrom(null, shown, length), 0.0)       // no answer and no place here
            assertEquals(0.0, playFrom(finished, shown, length), 0.0)
            // a regular save after the end says "not finished" at the end: still the top
            assertEquals(0.0, playFrom(ResumeInfo(length - 1, 68, isFinished = false, hasProgress = true), shown, length), 0.0)
        }
    }

    @Test fun `Play on the page of a started book stays exactly Continue`() {
        val shown = ResumeInfo(1_200.0, 4, isFinished = false, hasProgress = true)
        val answers = listOf(
            null, ResumeInfo.NONE,
            ResumeInfo(1_500.0, 5, isFinished = false, hasProgress = true),
            ResumeInfo(35_999.0, 68, isFinished = false, hasProgress = true),
            ResumeInfo(36_000.0, 68, isFinished = true, hasProgress = true),
        )
        for (now in answers) assertEquals(continueFrom(now, shown), playFrom(now, shown, 36_000.0), 0.0)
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
