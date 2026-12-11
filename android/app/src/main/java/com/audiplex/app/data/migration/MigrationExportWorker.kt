// #7052 P3: one-shot export of everything this app holds locally, before the Pantheon merge.
// It never deletes or edits this app's own data: positions are pushed (the server
// refuses an older one with 409 and we only record its row), books are COPIED to
// shared Audiobooks/Audiplex/<bookId>/, and the inventory goes to the server.
package com.audiplex.app.data.migration

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ContentValues
import android.content.Context
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.StatFs
import android.provider.MediaStore
import androidx.core.app.NotificationCompat
import androidx.hilt.work.HiltWorker
import androidx.work.CoroutineWorker
import androidx.work.ForegroundInfo
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.audiplex.app.BuildConfig
import com.audiplex.app.R
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.ProgressUpdate
import com.audiplex.app.data.db.DownloadDao
import com.audiplex.app.data.db.DownloadEntity
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.data.db.RecentlyPlayedDao
import com.audiplex.app.data.download.MiscTrackFiles
import dagger.assisted.Assisted
import dagger.assisted.AssistedInject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import retrofit2.HttpException
import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.time.Instant
import kotlin.coroutines.cancellation.CancellationException

/** Pure rules, unit-tested in MigrationExportTest. */
object MigrationExport {
    const val WORK_NAME = "audiplex_migration_export"
    const val SUMMARY_FILE = "migration/last_export.json"
    const val SPACE_MARGIN_BYTES = 1L shl 30  // keep 1 GB free after the copy

    /** A DataStore key we never export (the server refuses these names too). */
    fun isSecretKey(key: String): Boolean {
        val k = key.lowercase()
        return "token" in k || "password" in k || "jwt" in k
    }

    /** A value we never export: anything carrying a token in a URL. */
    fun isSecretValue(value: String): Boolean = "token=" in value.lowercase()

    private val secretParam = Regex("(?i)((?:access_|auth_|refresh_)?token|jwt|password|passwd|secret|key)(=|%3D)[^&\"\\\\\\s]*")
    private val userInfo = Regex("(?i)(:(?://|\\\\/\\\\/))[^/@\"\\\\\\s]+@")

    /** Last pass over the whole inventory text (settings, errors, metadata): no URL secret survives. */
    fun redact(text: String): String =
        userInfo.replace(secretParam.replace(text) { "${it.groupValues[1]}${it.groupValues[2]}REDACTED" }, "$1")

    /** SQL LIKE pattern for "<base>.<anything>", with LIKE's wildcards in base escaped. */
    fun likeName(base: String): String =
        base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"

    /** Audio container from the first bytes: extension + MIME for MediaStore. */
    fun sniff(head: ByteArray, n: Int): Pair<String, String> {
        fun at(i: Int, s: String) = n >= i + s.length && s.indices.all { head[i + it] == s[it].code.toByte() }
        return when {
            at(4, "ftyp") -> "m4a" to "audio/mp4"
            at(0, "ID3") -> "mp3" to "audio/mpeg"
            n >= 2 && head[0] == 0xFF.toByte() && (head[1].toInt() and 0xE0) == 0xE0 -> "mp3" to "audio/mpeg"
            at(0, "OggS") -> "ogg" to "audio/ogg"
            at(0, "fLaC") -> "flac" to "audio/flac"
            at(0, "RIFF") -> "wav" to "audio/x-wav"
            else -> "mp3" to "audio/mpeg"  // ExoPlayer sniffs content, the label is only a label
        }
    }

    /**
     * After a 409 we fetch the server's row. Same values -> "server_same" (the
     * normal case for an already-synced row); else "server_newer". Never "pushed".
     */
    fun conflictOutcome(
        local: PlaybackPositionEntity, serverSeconds: Double, serverChapter: Int, serverFinished: Boolean
    ): String =
        if (kotlin.math.abs(local.positionSeconds - serverSeconds) < 0.001 &&
            local.chapterIndex == serverChapter && local.isFinished == serverFinished
        ) "server_same" else "server_newer"

    fun relativeDir(bookId: Int) = "${Environment.DIRECTORY_AUDIOBOOKS}/Audiplex/$bookId/"
}

@HiltWorker
class MigrationExportWorker @AssistedInject constructor(
    @Assisted context: Context,
    @Assisted params: WorkerParameters,
    private val positionDao: PlaybackPositionDao,
    private val downloadDao: DownloadDao,
    private val recentlyPlayedDao: RecentlyPlayedDao,
    private val apiHolder: ApiServiceHolder,
    private val settingsStore: SettingsStore,
) : CoroutineWorker(context, params) {

    private companion object {
        const val CHANNEL_ID = "migration_export"
        const val NOTIFICATION_ID = 21000
    }

    private val resolver get() = applicationContext.contentResolver

    // Expedited work on API < 31 runs as a foreground service and needs this override.
    override suspend fun getForegroundInfo(): ForegroundInfo = foregroundInfo("Exporting for Pantheon")

    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        setForeground(foregroundInfo("Exporting for Pantheon"))
        val inv = JSONObject()
        inv.put("schema", 1)
        inv.put("exported_at", Instant.now().toString())
        inv.put("app", JSONObject().put("version_name", BuildConfig.VERSION_NAME)
            .put("version_code", BuildConfig.VERSION_CODE).put("sdk", Build.VERSION.SDK_INT))

        val counts = linkedMapOf<String, Int>()
        fun bump(k: String) { counts[k] = (counts[k] ?: 0) + 1 }

        // 1. positions, finished books included
        val positions = JSONArray()
        val localPositions = positionDao.getAll()
        for ((i, row) in localPositions.withIndex()) {
            setProgress(workDataOf("step" to "positions", "done" to i, "total" to localPositions.size))
            val entry = exportPosition(row)
            bump("position_" + entry.getString("outcome"))
            positions.put(entry)
        }
        inv.put("positions", positions)

        // 2. downloads: copy completed ones to shared storage, list the rest
        val downloads = JSONArray()
        val all = downloadDao.getAll()
        for ((i, d) in all.withIndex()) {
            setProgress(workDataOf("step" to "books", "done" to i, "total" to all.size))
            setForeground(foregroundInfo("Copying ${d.title} (${i + 1}/${all.size})"))
            val entry = exportDownload(d, sourceBytes(d))
            bump("download_" + entry.getString("outcome"))
            downloads.put(entry)
        }
        inv.put("downloads", downloads)

        // 3. the rest: settings (no secrets), history, sleep bed cache names
        val settings = JSONObject()
        for ((k, v) in settingsStore.exportSnapshot()) {
            if (MigrationExport.isSecretKey(k) || MigrationExport.isSecretValue(v)) continue
            settings.put(k, v)
        }
        inv.put("settings", settings)
        val history = JSONArray()
        for (t in recentlyPlayedDao.getAll()) {
            history.put(JSONObject().put("track_id", t.trackId).put("title", t.title)
                .put("artist_id", t.artistId).put("artist_name", t.artistName ?: JSONObject.NULL)
                .put("album_id", t.albumId).put("album_title", t.albumTitle)
                .put("album_has_cover", t.albumHasCover).put("disc_number", t.discNumber)
                .put("track_number", t.trackNumber).put("duration_seconds", t.durationSeconds)
                .put("played_at", t.playedAt))
        }
        inv.put("recently_played", history)
        val beds = JSONArray()
        File(applicationContext.filesDir, "sleep_beds").listFiles()?.sortedBy { it.name }?.forEach {
            beds.put(JSONObject().put("name", it.name).put("bytes", it.length()))
        }
        inv.put("sleep_beds_cache", beds)  // re-fetchable by URL; listed, not copied
        inv.put("counts", JSONObject(counts as Map<*, *>))

        // 4. upload, keep a copy for Todd, keep a summary for the Settings screen
        val text = MigrationExport.redact(inv.toString(1))
        val upload = upload(text)
        val copy = writeDownloadCopy(text)
        val clean = setOf("position_pushed", "position_server_same", "position_server_newer",
            "download_copied", "download_already_shared", "download_not_completed")
        val complete = upload.optBoolean("ok") && counts.keys.all { it in clean }
        val summary = JSONObject().put("finished_at", Instant.now().toString())
            .put("state", if (complete) "complete" else "partial")
            .put("counts", JSONObject(counts as Map<*, *>)).put("upload", upload)
            .put("download_copy", copy ?: JSONObject.NULL)
        File(applicationContext.filesDir, MigrationExport.SUMMARY_FILE).apply {
            parentFile?.mkdirs(); writeText(summary.toString(1))
        }
        Result.success(workDataOf("summary" to summary.toString()))
    }

    private suspend fun exportPosition(row: PlaybackPositionEntity): JSONObject {
        val e = JSONObject().put("book_id", row.bookId).put("local", JSONObject()
            .put("position_seconds", row.positionSeconds).put("chapter_index", row.chapterIndex)
            .put("is_finished", row.isFinished).put("updated_at", row.updatedAt)
            .put("synced_to_server", row.syncedToServer))
        val api = apiHolder.api ?: return e.put("outcome", "failed").put("error", "no server configured")
        try {
            val s = api.updateProgress(row.bookId, ProgressUpdate(
                positionSeconds = row.positionSeconds, chapterIndex = row.chapterIndex,
                isFinished = row.isFinished,
                clientUpdatedAt = Instant.ofEpochMilli(row.updatedAt).toString()))
            return e.put("outcome", "pushed").put("server", serverJson(s.positionSeconds, s.chapterIndex, s.isFinished, s.updatedAt))
        } catch (c: CancellationException) {
            throw c
        } catch (h: HttpException) {
            if (h.code() != 409) return e.put("outcome", "failed").put("error", "http ${h.code()}")
            // The server kept its newer row. Record what it said, then its row; touch nothing.
            e.put("conflict_body", h.response()?.errorBody()?.string() ?: JSONObject.NULL)
            return try {
                val s = api.getProgress(row.bookId)
                e.put("outcome", MigrationExport.conflictOutcome(row, s.positionSeconds, s.chapterIndex, s.isFinished))
                    .put("server", serverJson(s.positionSeconds, s.chapterIndex, s.isFinished, s.updatedAt))
            } catch (c: CancellationException) {
                throw c
            } catch (x: Exception) {
                e.put("outcome", "server_newer").put("error", "409; refetch failed: ${x.javaClass.simpleName}")
            }
        } catch (x: Exception) {
            return e.put("outcome", "failed").put("error", x.javaClass.simpleName)
        }
    }

    private fun serverJson(sec: Double, ch: Int, fin: Boolean, at: String) = JSONObject()
        .put("position_seconds", sec).put("chapter_index", ch).put("is_finished", fin).put("updated_at", at)

    /** Bytes this download occupies locally (0 for a shared content:// copy). */
    private fun sourceBytes(d: DownloadEntity): Long {
        if (d.status != DownloadEntity.Status.COMPLETED || d.localFilePath.startsWith("content://")) return 0
        val f = File(d.localFilePath)
        return if (f.isDirectory) f.listFiles()?.filter { it.name.startsWith("track_") && !it.name.endsWith(".part") }
            ?.sumOf { it.length() } ?: 0 else f.length()
    }

    private suspend fun exportDownload(d: DownloadEntity, bookBytes: Long): JSONObject {
        val e = JSONObject().put("book_id", d.bookId).put("title", d.title)
            .put("author", d.author ?: JSONObject.NULL).put("status", d.status)
            .put("file_size", d.fileSize).put("downloaded_bytes", d.downloadedBytes)
            .put("book_metadata_json", d.bookMetadataJson)
        if (d.status != DownloadEntity.Status.COMPLETED) return e.put("outcome", "not_completed")
        if (d.localFilePath.startsWith("content://")) {
            e.put("kind", "shared_uri").put("uri", d.localFilePath)
            val size = runCatching {
                resolver.openFileDescriptor(Uri.parse(d.localFilePath), "r")?.use { it.statSize }
            }.getOrNull()
            return if (size != null && size > 0) e.put("outcome", "already_shared").put("bytes", size)
            else e.put("outcome", "shared_unreadable")
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return e.put("outcome", "unsupported_api")
        val src = File(d.localFilePath)
        if (!src.exists()) return e.put("outcome", "source_missing").put("path", d.localFilePath)

        val sources: List<Pair<File, Int?>> = if (src.isDirectory) {
            val manifest = MiscTrackFiles.readManifest(src)
                ?: return e.put("kind", "tracks").put("outcome", "manifest_unreadable")
            e.put("kind", "tracks").put("manifest", JSONObject().put("total", manifest.totalSize)
                .put("track_indices", JSONArray(manifest.indices)))
            manifest.indices.map { MiscTrackFiles.finalFile(src, it) to it }
        } else {
            e.put("kind", "file")
            listOf(src to null)
        }
        val free = StatFs(Environment.getExternalStorageDirectory().path).availableBytes
        if (bookBytes + MigrationExport.SPACE_MARGIN_BYTES > free) {  // per book: free shrinks as we copy
            return e.put("outcome", "skipped_no_space").put("needed_bytes", bookBytes).put("free_bytes", free)
        }

        val files = JSONArray()
        var allOk = true
        for ((file, index) in sources) {
            val r = copyOne(d.bookId, file, index)
            if (r.getString("outcome") !in setOf("copied", "already_copied")) allOk = false
            files.put(r)
        }
        return e.put("files", files).put("outcome", if (allOk) "copied" else "copy_failed")
    }

    /** Copy one file into shared Audiobooks/Audiplex/<bookId>/, verifying the byte count. */
    private fun copyOne(bookId: Int, file: File, trackIndex: Int?): JSONObject {
        val out = JSONObject().put("source_name", file.name).put("bytes", file.length())
        if (trackIndex != null) out.put("track_index", trackIndex)
        if (!file.exists()) return out.put("outcome", "source_missing")
        val head = ByteArray(12)
        val n = FileInputStream(file).use { it.read(head) }
        val (sniffedExt, mime) = MigrationExport.sniff(head, maxOf(n, 0))
        val ownExt = file.extension.lowercase()
        val ext = if (ownExt in setOf("m4b", "m4a", "mp3", "ogg", "flac", "wav", "opus")) ownExt else sniffedExt
        val base = if (trackIndex != null) "track_%03d".format(trackIndex) else "$bookId"
        val name = "$base.$ext"
        val rel = MigrationExport.relativeDir(bookId)
        val collection = MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)

        val expected = file.length()
        existing(collection, rel, base)?.let { (uri, _, pending) ->
            val real = runCatching { resolver.openFileDescriptor(uri, "r")?.use { it.statSize } }.getOrNull()
            if (!pending && real == expected) {
                return out.put("outcome", "already_copied").put("uri", uri.toString())
            }
            // Our own partial copy from an earlier run (scoped storage only lets us delete our rows).
            runCatching { resolver.delete(uri, null, null) }
        }
        val values = ContentValues().apply {
            put(MediaStore.Audio.Media.DISPLAY_NAME, name)
            put(MediaStore.Audio.Media.MIME_TYPE, mime)
            put(MediaStore.Audio.Media.RELATIVE_PATH, rel)
            put(MediaStore.Audio.Media.IS_PENDING, 1)
            put(MediaStore.Audio.Media.IS_AUDIOBOOK, 1)
            put(MediaStore.Audio.Media.IS_MUSIC, 0)
        }
        val uri = try {
            resolver.insert(collection, values)
        } catch (x: Exception) {  // e.g. a provider that refuses the Audiobooks folder
            return out.put("outcome", "copy_failed").put("error", "insert: ${x.javaClass.simpleName}")
        } ?: return out.put("outcome", "copy_failed").put("error", "insert refused")
        try {
            val written = FileInputStream(file).use { input ->
                resolver.openOutputStream(uri, "w")?.use { output -> copy(input, output) }
                    ?: throw IllegalStateException("no output stream")
            }
            val stat = resolver.openFileDescriptor(uri, "r")?.use { it.statSize } ?: -1L
            if (written != expected || stat != expected) {
                resolver.delete(uri, null, null)
                return out.put("outcome", "copy_failed").put("error", "bytes $written/$stat != $expected")
            }
            if (isStopped) throw CancellationException("stopped before publish")
            val published = resolver.update(uri, ContentValues().apply { put(MediaStore.Audio.Media.IS_PENDING, 0) }, null, null)
            if (published < 1) {
                resolver.delete(uri, null, null)
                return out.put("outcome", "copy_failed").put("error", "publish refused")
            }
            return out.put("outcome", "copied").put("uri", uri.toString()).put("display_name", displayName(uri) ?: name)
        } catch (c: CancellationException) {
            runCatching { resolver.delete(uri, null, null) }
            throw c
        } catch (x: Exception) {
            runCatching { resolver.delete(uri, null, null) }
            return out.put("outcome", "copy_failed").put("error", x.javaClass.simpleName)
        }
    }

    private fun copy(input: InputStream, output: java.io.OutputStream): Long {
        val buf = ByteArray(256 * 1024)
        var total = 0L
        while (true) {
            if (isStopped) throw CancellationException("export stopped")
            val r = input.read(buf)
            if (r < 0) break
            output.write(buf, 0, r)
            total += r
        }
        return total
    }

    /** Our earlier copy of [base] (any extension MediaStore settled on), pending rows included. */
    private fun existing(collection: Uri, rel: String, base: String): Triple<Uri, Long, Boolean>? {
        val proj = arrayOf(MediaStore.Audio.Media._ID, MediaStore.Audio.Media.SIZE, MediaStore.Audio.Media.IS_PENDING)
        val sel = "${MediaStore.Audio.Media.RELATIVE_PATH} = ? AND ${MediaStore.Audio.Media.DISPLAY_NAME} LIKE ? ESCAPE '\\'"
        val args = arrayOf(rel, MigrationExport.likeName(base))
        val cursor = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            resolver.query(collection, proj, Bundle().apply {
                putString(android.content.ContentResolver.QUERY_ARG_SQL_SELECTION, sel)
                putStringArray(android.content.ContentResolver.QUERY_ARG_SQL_SELECTION_ARGS, args)
                putInt(MediaStore.QUERY_ARG_MATCH_PENDING, MediaStore.MATCH_INCLUDE)
            }, null)
        } else {
            @Suppress("DEPRECATION")
            resolver.query(MediaStore.setIncludePending(collection), proj, sel, args, null)
        }
        cursor?.use {
            if (it.moveToFirst()) {
                val id = it.getLong(0)
                return Triple(android.content.ContentUris.withAppendedId(collection, id), it.getLong(1), it.getInt(2) == 1)
            }
        }
        return null
    }

    private fun displayName(uri: Uri): String? =
        resolver.query(uri, arrayOf(MediaStore.MediaColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        }

    private suspend fun upload(text: String): JSONObject {
        val api = apiHolder.api ?: return JSONObject().put("ok", false).put("error", "no server configured")
        return try {
            val body = api.putMigrationInventory(text.toRequestBody("application/json".toMediaType())).string()
            JSONObject().put("ok", true).put("response", JSONObject(body))
        } catch (c: CancellationException) {
            throw c
        } catch (h: HttpException) {
            JSONObject().put("ok", false).put("error", "http ${h.code()}: ${h.response()?.errorBody()?.string()}")
        } catch (x: Exception) {
            JSONObject().put("ok", false).put("error", x.javaClass.simpleName)
        }
    }

    /** Todd's own copy in Download/Audiplex/. Null below API 29 or on failure. */
    private fun writeDownloadCopy(text: String): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return null
        return try {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, "audiplex-export-${System.currentTimeMillis()}.json")
                put(MediaStore.Downloads.MIME_TYPE, "application/json")
                put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/Audiplex")
            }
            val uri = resolver.insert(MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), values)
                ?: return null
            val ok = resolver.openOutputStream(uri, "w")?.use { it.write(text.toByteArray(Charsets.UTF_8)); true } ?: false
            if (!ok) { runCatching { resolver.delete(uri, null, null) }; return null }
            uri.toString()
        } catch (_: Exception) {
            null
        }
    }

    private fun foregroundInfo(text: String): ForegroundInfo {
        val nm = applicationContext.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "Pantheon export", NotificationManager.IMPORTANCE_LOW))
        }
        val n = NotificationCompat.Builder(applicationContext, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle(text).setOngoing(true).setSilent(true).build()
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ForegroundInfo(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            ForegroundInfo(NOTIFICATION_ID, n)
        }
    }
}
