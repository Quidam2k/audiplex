package com.audiplex.app.data.download

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.data.api.ProgressUpdate
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.playback.ServerPlace
import com.audiplex.app.playback.ServerReply
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CancellationException
import java.time.Instant
import retrofit2.HttpException
import com.squareup.moshi.Moshi
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Resolved resume target for a book, after reconciling the local Room copy
 * against the server. [hasProgress] is false when neither side has anything
 * (fresh book → start at 0:00).
 */
data class ResumeInfo(
    val positionSeconds: Double,
    val chapterIndex: Int,
    val isFinished: Boolean,
    val hasProgress: Boolean,
    /** #8630: set when the server did not answer: when this phone's own place was saved (0 = it has none). */
    val askSince: Long? = null
) {
    companion object {
        val NONE = ResumeInfo(0.0, 0, isFinished = false, hasProgress = false)
    }
}

/**
 * Local-first playback position store. Room is the source of truth for resume
 * (instant, offline-proof); the server is reconciled with latest-wins on
 * wall-clock `updated_at`. Server times are converted to this phone's clock on the
 * way in and back on the way out, with the difference measured at each answer (#8630).
 */
@Singleton
class PlaybackPositionRepository @Inject constructor(
    private val positionDao: PlaybackPositionDao,
    private val apiHolder: ApiServiceHolder,
    private val installed: InstallTime = InstallTime(Long.MAX_VALUE)
) {
    /** #8630: a server row this app has read: its time there, and when this phone first saw it. */
    private class Seen(val serverMs: Long, val notedAtMs: Long, val own: Boolean)

    // #8630, per book: this app's last accepted save (server time), and the newest row seen.
    private val ownSaves = ConcurrentHashMap<Int, Long>()
    private val newestSeen = ConcurrentHashMap<Int, Seen>()
    /** How far the server's clock is ahead of this phone's (negative: the phone is fast). */
    @Volatile private var serverAheadMs = 0L

    /** Local save used by PlaybackManager. Marks the row unsynced by default. */
    suspend fun saveLocal(
        bookId: Int,
        positionSeconds: Double,
        chapterIndex: Int,
        isFinished: Boolean,
        updatedAt: Long = System.currentTimeMillis(),
        syncedToServer: Boolean = false
    ) {
        positionDao.upsert(
            PlaybackPositionEntity(
                bookId = bookId,
                positionSeconds = positionSeconds,
                chapterIndex = chapterIndex,
                isFinished = isFinished,
                updatedAt = updatedAt,
                syncedToServer = syncedToServer
            )
        )
    }

    /**
     * #8630: the player's live save, local first, then the server. It says when the place was
     * last true here, so a late save, or a paused book's, loses to a newer one. A row this app saw
     * BEFORE that (or wrote itself) is certainly older, whatever a slow phone clock says.
     */
    suspend fun savePlace(
        bookId: Int,
        positionSeconds: Double,
        chapterIndex: Int,
        isFinished: Boolean = false,
        sampledAt: Long = System.currentTimeMillis(),
    ) {
        val sentAt = System.currentTimeMillis()
        val seen = newestSeen[bookId]
        val certainlyOlder = seen != null && (seen.own || seen.notedAtMs <= sampledAt)
        // Saved elsewhere after he last heard the book here, and already taken over: this one is old.
        if (seen != null && !certainlyOlder && seen.serverMs > sampledAt + serverAheadMs) return
        // Local first: instant and offline-proof.
        saveLocal(bookId, positionSeconds, chapterIndex, isFinished, sampledAt)
        val api = apiHolder.api ?: return
        // The server keeps microseconds; one more millisecond is surely not before its row.
        val stamp = maxOf(sampledAt + serverAheadMs, if (certainlyOlder) seen!!.serverMs + 1 else 0L)
        try {
            val saved = api.updateProgress(bookId, ProgressUpdate(
                positionSeconds = positionSeconds,
                chapterIndex = chapterIndex,
                isFinished = isFinished,
                clientUpdatedAt = Instant.ofEpochMilli(stamp).toString(),
                finishConfirmed = if (isFinished) true else null,
            ))
            noteOwnSave(saved, sentAt)
            positionDao.markSynced(bookId, sampledAt)
        } catch (e: HttpException) {
            // Refused: the row stays unsynced. If he is listening, the next save is newer than what was seen here.
            if (e.code() == 409) conflictSpot(bookId, e)?.let { noteSeen(it) }
        } catch (_: Exception) { }
    }

    /**
     * #8630: the server's place for a book already in the player. A newer one saved elsewhere is kept
     * on this phone too, so when it came too late to go there, the next Play finds it without the server.
     */
    suspend fun serverPlace(bookId: Int): ServerReply {
        val sentAt = System.currentTimeMillis()
        val (row, answered) = askServer(bookId)
        row ?: return ServerReply(answered, null)
        val at = parseIso(row.updatedAt) ?: return ServerReply(answered = false, null)
        noteClock(row.serverNow, sentAt)
        noteSeen(row)
        val place = ServerPlace(row.positionSeconds, at - serverAheadMs, ownSave = ownSaves[bookId] == at)
        if (!place.ownSave) {
            val mine = positionDao.getById(bookId)
            if (mine == null || place.savedAtMs > mine.updatedAt) positionDao.upsert(row.toEntity(place.savedAtMs, synced = true))
        }
        return ServerReply(answered = true, place)
    }

    /** The server's row, and whether it answered at all. A 404 is an answer: it holds no place. */
    private suspend fun askServer(bookId: Int): Pair<ProgressSchema?, Boolean> {
        val api = apiHolder.api ?: return null to false
        return try {
            api.getProgress(bookId) to true
        } catch (e: HttpException) {
            null to (e.code() == 404)
        } catch (e: CancellationException) {
            throw e  // he left the screen: nothing may start any more
        } catch (_: Exception) {
            null to false
        }
    }

    /** #8630: this phone's own place and when it was saved, without asking the server. */
    suspend fun localPlace(bookId: Int): Pair<ResumeInfo, Long>? =
        positionDao.getById(bookId)?.let { it.toResumeInfo() to it.updatedAt }

    private fun noteSeen(row: ProgressSchema) {
        val at = parseIso(row.updatedAt) ?: return
        val seen = Seen(at, System.currentTimeMillis(), own = ownSaves[row.bookId] == at)
        newestSeen.merge(row.bookId, seen) { old, new -> if (new.serverMs > old.serverMs) new else old }
    }

    private fun noteClock(serverTime: String?, sentAt: Long) {
        val at = serverTime?.let { parseIso(it) } ?: return
        serverAheadMs = at - (sentAt + System.currentTimeMillis()) / 2
    }

    private fun noteOwnSave(row: ProgressSchema, sentAt: Long) {
        val at = parseIso(row.updatedAt) ?: return
        // An older server doesn't say its time, but it stamps a save with the moment it arrives.
        noteClock(row.serverNow ?: row.updatedAt, sentAt)
        ownSaves[row.bookId] = at
        noteSeen(row)
    }

    /** A server time on this phone's clock. */
    private fun phoneMs(value: String): Long? = parseIso(value)?.minus(serverAheadMs)

    /**
     * Read local + attempt server, pick the newer by `updated_at`, propagate the
     * winner to the loser, and return the resume target. Offline / server 404 →
     * use whatever local has. Neither → [ResumeInfo.NONE] (0:00). No answer at all sets
     * [ResumeInfo.askSince], for the player to ask again (#8630).
     */
    suspend fun resolveStartPosition(bookId: Int): ResumeInfo {
        val local = positionDao.getById(bookId)
        val sentAt = System.currentTimeMillis()
        val (server, answered) = askServer(bookId)
        server?.let { noteClock(it.serverNow, sentAt); noteSeen(it) }  // #8630
        val serverUpdatedAt = server?.let { phoneMs(it.updatedAt) }

        val resume = when {
            local == null && server == null -> ResumeInfo.NONE

            // Only local (offline, or server has nothing yet). Push it up if we can.
            server == null -> {
                // #8158: a 409 means the server holds a newer spot than this stale row: use that.
                val adopted = if (!local!!.syncedToServer) pushToServer(local) else null
                adopted?.toResumeInfo() ?: local.toResumeInfo()
            }

            // Only server. Cache it locally as already-synced.
            local == null -> {
                positionDao.upsert(server.toEntity(serverUpdatedAt ?: System.currentTimeMillis(), synced = true))
                server.toResumeInfo()
            }

            // Both present — latest-wins.
            serverUpdatedAt != null && serverUpdatedAt > local.updatedAt -> {
                positionDao.upsert(server.toEntity(serverUpdatedAt, synced = true))
                server.toResumeInfo()
            }

            else -> {
                val adopted = if (!local.syncedToServer) pushToServer(local) else null  // #8158
                adopted?.toResumeInfo() ?: local.toResumeInfo()
            }
        }
        return if (answered) resume else resume.copy(askSince = local?.updatedAt ?: 0L)
    }

    /** PUT every locally-unsynced row to the server. Called opportunistically when online. */
    suspend fun flushUnsynced() {
        if (apiHolder.api == null) return
        for (row in positionDao.getUnsynced()) pushToServer(row)  // a failed row stays unsynced for the next flush
    }

    /**
     * #8158: a deferred push carries the time the spot was SAVED (client_updated_at), so the
     * server refuses it (409) when a newer spot is already there, e.g. from the other app. Then
     * this row takes the server's spot and stops retrying. Returns the adopted row on a 409.
     */
    private suspend fun pushToServer(local: PlaybackPositionEntity): PlaybackPositionEntity? {
        val api = apiHolder.api ?: return null
        try {
            val confirmed = local.isFinished && local.updatedAt >= installed.ms  // #8630
            val sentAt = System.currentTimeMillis()
            noteOwnSave(api.updateProgress(local.bookId, stampedUpdate(local, serverAheadMs, confirmed)), sentAt)
            positionDao.markSynced(local.bookId, local.updatedAt)
        } catch (e: HttpException) {
            if (e.code() == 409) return adoptServer(local, conflictSpot(local.bookId, e))
        } catch (e: CancellationException) {
            throw e  // #8630 as in askServer
        } catch (_: Exception) { }
        return null
    }

    /**
     * #8158: take the server's newer spot, from the 409 body (GET if that is unreadable). Never over
     * a row saved while the push was in flight: that one is newer still and goes up next time.
     */
    private suspend fun adoptServer(pushed: PlaybackPositionEntity, fromBody: ProgressSchema?): PlaybackPositionEntity? {
        val server = fromBody ?: askServer(pushed.bookId).first
        server ?: return null
        noteSeen(server)
        val adopted = server.toEntity(phoneMs(server.updatedAt) ?: System.currentTimeMillis(), synced = true)
        val now = positionDao.getById(pushed.bookId)
        if (now != null && now.updatedAt != pushed.updatedAt) return adopted  // resume still uses the winner
        positionDao.upsert(adopted)
        return adopted
    }

    private fun PlaybackPositionEntity.toResumeInfo() =
        ResumeInfo(positionSeconds, chapterIndex, isFinished, hasProgress = true)

    private fun ProgressSchema.toResumeInfo() =
        ResumeInfo(positionSeconds, chapterIndex, isFinished, hasProgress = true)

    private fun ProgressSchema.toEntity(updatedAt: Long, synced: Boolean) =
        PlaybackPositionEntity(
            bookId = bookId,
            positionSeconds = positionSeconds,
            chapterIndex = chapterIndex,
            isFinished = isFinished,
            updatedAt = updatedAt,
            syncedToServer = synced
        )

    /**
     * Parse the server's ISO-8601 `updated_at` to epoch millis. Handles both an
     * explicit offset (`...+00:00` / `...Z`) and a naive timestamp (SQLite can
     * drop the tz on round-trip) — naive is treated as UTC. Returns null if
     * unparseable, so reconciliation falls back to local.
     */
    private fun parseIso(value: String): Long? = try {
        OffsetDateTime.parse(value).toInstant().toEpochMilli()
    } catch (_: Exception) {
        try {
            LocalDateTime.parse(value).toInstant(ZoneOffset.UTC).toEpochMilli()
        } catch (_: Exception) {
            try { Instant.parse(value).toEpochMilli() } catch (_: Exception) { null }
        }
    }
}

/** #8158: the PUT body for a deferred push, stamped with when the spot was saved. */
internal fun stampedUpdate(row: PlaybackPositionEntity, serverAheadMs: Long = 0L, finishConfirmed: Boolean = false) = ProgressUpdate(
    positionSeconds = row.positionSeconds,
    chapterIndex = row.chapterIndex,
    isFinished = row.isFinished,
    clientUpdatedAt = Instant.ofEpochMilli(row.updatedAt + serverAheadMs).toString(),
    finishConfirmed = if (finishConfirmed) true else null,
)

/** #8158: the server's spot carried in a 409 "stale" body ({"detail": {...}}), or null. */
internal fun conflictSpot(bookId: Int, e: HttpException): ProgressSchema? = try {
    val body = e.response()?.errorBody()?.string()
    val detail = body?.let { conflictAdapter.fromJson(it) }?.get("detail") as? Map<*, *>
    val pos = (detail?.get("position_seconds") as? Number)?.toDouble()
    val at = detail?.get("updated_at") as? String
    if (pos == null || at == null) null else ProgressSchema(
        bookId = bookId,
        positionSeconds = pos,
        chapterIndex = (detail["chapter_index"] as? Number)?.toInt() ?: 0,
        updatedAt = at,
        isFinished = detail["is_finished"] as? Boolean ?: false,
    )
} catch (_: Exception) { null }

private val conflictAdapter = Moshi.Builder().build().adapter(Map::class.java)
