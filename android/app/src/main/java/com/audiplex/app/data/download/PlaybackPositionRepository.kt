package com.audiplex.app.data.download

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.data.api.ProgressUpdate
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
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
    val hasProgress: Boolean
) {
    companion object {
        val NONE = ResumeInfo(0.0, 0, isFinished = false, hasProgress = false)
    }
}

/**
 * Local-first playback position store. Room is the source of truth for resume
 * (instant, offline-proof); the server is reconciled with latest-wins on
 * wall-clock `updated_at`. Single-user, so clock skew between phone and server
 * is an accepted trade-off (no vector clocks).
 */
@Singleton
class PlaybackPositionRepository @Inject constructor(
    private val positionDao: PlaybackPositionDao,
    private val apiHolder: ApiServiceHolder
) {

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

    suspend fun markSynced(bookId: Int, updatedAt: Long) = positionDao.markSynced(bookId, updatedAt)

    /**
     * Read local + attempt server, pick the newer by `updated_at`, propagate the
     * winner to the loser, and return the resume target. Offline / server 404 →
     * use whatever local has. Neither → [ResumeInfo.NONE] (0:00).
     */
    suspend fun resolveStartPosition(bookId: Int): ResumeInfo {
        val local = positionDao.getById(bookId)
        val server = try { apiHolder.api?.getProgress(bookId) } catch (_: Exception) { null }
        val serverUpdatedAt = server?.let { parseIso(it.updatedAt) }

        return when {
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
            api.updateProgress(local.bookId, stampedUpdate(local))
            positionDao.markSynced(local.bookId, local.updatedAt)
        } catch (e: HttpException) {
            if (e.code() == 409) return adoptServer(local, conflictSpot(local.bookId, e))
        } catch (_: Exception) { }
        return null
    }

    /**
     * #8158: take the server's newer spot, from the 409 body (GET if that is unreadable). Never over
     * a row saved while the push was in flight: that one is newer still and goes up next time.
     */
    private suspend fun adoptServer(pushed: PlaybackPositionEntity, fromBody: ProgressSchema?): PlaybackPositionEntity? {
        val server = fromBody ?: try { apiHolder.api?.getProgress(pushed.bookId) } catch (_: Exception) { null }
        server ?: return null
        val adopted = server.toEntity(parseIso(server.updatedAt) ?: System.currentTimeMillis(), synced = true)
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
internal fun stampedUpdate(row: PlaybackPositionEntity) = ProgressUpdate(
    positionSeconds = row.positionSeconds,
    chapterIndex = row.chapterIndex,
    isFinished = row.isFinished,
    clientUpdatedAt = Instant.ofEpochMilli(row.updatedAt).toString(),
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
