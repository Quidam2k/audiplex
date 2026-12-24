package com.audiplex.app.data.download

import android.content.Context
import android.net.Uri
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.db.DownloadDao
import com.audiplex.app.data.db.DownloadEntity
import com.audiplex.app.ui.youtube.shownAuthor  // #8513
import com.audiplex.app.ui.youtube.withShownAuthor  // #8513
import com.squareup.moshi.Moshi
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.withContext
import java.io.File
import javax.inject.Inject
import javax.inject.Singleton

/** Book.category value for standalone meditation sessions (#839). */
const val CATEGORY_MEDITATION = "meditation"

/** #7367: a book the server streams track by track; it downloads as a folder of tracks. */
fun isMiscBook(book: BookDetail): Boolean = book.category == "audiobook_misc" && book.trackUrls.isNotEmpty()

/** #7367: room kept free on top of the book itself, so a download never fills the phone. */
const val FREE_SPACE_MARGIN_BYTES = 50L * 1024 * 1024

/** #7367: null when [needed] bytes fit in [usable] with the margin; else the message shown on the book. */
fun spaceShortfallMessage(needed: Long, usable: Long): String? {
    if (usable >= needed + FREE_SPACE_MARGIN_BYTES) return null
    val mb = 1024L * 1024
    return "Not enough free space on the phone: this book needs about ${(needed + mb - 1) / mb} MB, " +
        "and ${usable / mb} MB is free."
}

@Singleton
class DownloadRepository @Inject constructor(
    @ApplicationContext private val context: Context,
    private val downloadDao: DownloadDao,
    private val settingsStore: SettingsStore,
    private val moshi: Moshi
) {
    private val downloadsDir = context.getExternalFilesDir("downloads")

    /** #5462: [unmeteredOnly] pins the download to Wi-Fi whatever the cellular setting says (auto-download). */
    suspend fun startDownload(book: BookDetail, baseUrl: String, unmeteredOnly: Boolean = false) {
        // #839 — meditations go to shared storage so the Pantheon companion can
        // read them; everything else keeps the app-private path. On API < 29
        // createDestination returns null and meditations fall back to private
        // storage too (no cross-app read there, same as before this change).
        if (isMiscBook(book)) {  // #7367
            startTrackDownload(book, baseUrl, unmeteredOnly)
            return
        }
        val filePath = if (book.category == CATEGORY_MEDITATION) {
            MeditationStore.createDestination(context, book.title)
                ?: File(downloadsDir, "${book.id}.m4a").absolutePath
        } else {
            File(downloadsDir, "${book.id}.m4b").absolutePath
        }
        val metadataJson = moshi.adapter(BookDetail::class.java).toJson(book)
        val entity = DownloadEntity(
            bookId = book.id,
            title = book.title,
            author = book.author,
            fileSize = book.fileSize,
            localFilePath = filePath,
            bookMetadataJson = metadataJson
        )
        downloadDao.upsert(entity)
        enqueueWork(book.id, baseUrl, unmeteredOnly)
    }

    /**
     * #7367: a multi-file book downloads into the folder downloads/<id>/ (one file per track).
     * Checked for free space first; the Wi-Fi rule is the same setting as every other book.
     */
    private suspend fun startTrackDownload(book: BookDetail, baseUrl: String, unmeteredOnly: Boolean) {
        val dir = File(downloadsDir, "${book.id}")
        val metadataJson = moshi.adapter(BookDetail::class.java).toJson(book)
        val shortfall = withContext(Dispatchers.IO) {
            // A folder from an older track list (the book was re-scanned) must not be reused.
            if (dir.exists() && !MiscTrackFiles.matches(dir, book.trackUrls, book.fileSize)) dir.deleteRecursively()
            val have = dir.listFiles()?.sumOf { it.length() } ?: 0L
            val usable = (downloadsDir ?: dir.parentFile)?.usableSpace ?: 0L
            spaceShortfallMessage((book.fileSize - have).coerceAtLeast(0), usable)
        }
        val entity = DownloadEntity(
            bookId = book.id,
            title = book.title,
            author = book.author,
            fileSize = book.fileSize,
            localFilePath = dir.absolutePath,
            bookMetadataJson = metadataJson,
            status = if (shortfall != null) DownloadEntity.Status.FAILED else DownloadEntity.Status.PENDING,
            errorMessage = shortfall,
        )
        downloadDao.upsert(entity)
        if (shortfall == null) enqueueWork(book.id, baseUrl, unmeteredOnly)
    }

    suspend fun pauseDownload(bookId: Int) {
        WorkManager.getInstance(context).cancelUniqueWork(workName(bookId))
        downloadDao.updateStatus(bookId, DownloadEntity.Status.PAUSED)
    }

    suspend fun resumeDownload(bookId: Int, baseUrl: String) {
        // #7367: Retry on a multi-file book re-checks the free space it failed on.
        val entity = downloadDao.getById(bookId)
        if (entity != null) {
            val shortfall = withContext(Dispatchers.IO) {
                val dir = File(entity.localFilePath)
                // Codex: the folder may not exist yet (the first try failed on space).
                val misc = getBookDetailFromJson(entity.bookMetadataJson)?.let(::isMiscBook) == true
                if (!misc) return@withContext null
                val usable = (downloadsDir ?: dir.parentFile)?.usableSpace ?: 0L
                val have = dir.listFiles()?.sumOf { it.length() } ?: 0L
                spaceShortfallMessage((entity.fileSize - have).coerceAtLeast(0), usable)
            }
            if (shortfall != null) {
                downloadDao.updateStatus(bookId, DownloadEntity.Status.FAILED, shortfall)
                return
            }
        }
        downloadDao.updateStatus(bookId, DownloadEntity.Status.PENDING)
        enqueueWork(bookId, baseUrl)
    }

    suspend fun deleteDownload(bookId: Int) {
        WorkManager.getInstance(context).cancelUniqueWork(workName(bookId))
        val entity = downloadDao.getById(bookId)
        if (entity != null) {
            withContext(Dispatchers.IO) { deleteLocalCopy(entity.localFilePath) }  // #7367: folders are big
        }
        downloadDao.delete(bookId)
    }

    suspend fun deleteAll() {
        val all = downloadDao.getAll()
        for (entity in all) {
            WorkManager.getInstance(context).cancelUniqueWork(workName(entity.bookId))
            withContext(Dispatchers.IO) { deleteLocalCopy(entity.localFilePath) }  // #7367
        }
        for (entity in all) {
            downloadDao.delete(entity.bookId)
        }
    }

    fun observeDownload(bookId: Int): Flow<DownloadEntity?> = downloadDao.observeById(bookId)

    fun observeAllDownloads(): Flow<List<DownloadEntity>> =
        downloadDao.observeAll().map { all -> all.map { it.copy(author = shownAuthor(it.author)) } }  // #8513

    suspend fun getLocalPath(bookId: Int): String? = withContext(Dispatchers.IO) { localPathOf(bookId) }

    /** File and MediaStore checks are disk and binder calls; keep them off the main thread (#845). */
    private suspend fun localPathOf(bookId: Int): String? {
        val entity = downloadDao.getById(bookId) ?: return null
        if (entity.status != DownloadEntity.Status.COMPLETED) return null
        if (MeditationStore.isContentUri(entity.localFilePath)) {
            // A MediaStore row the user may have deleted from another app.
            return if (contentUriExists(entity.localFilePath)) entity.localFilePath else null
        }
        val file = File(entity.localFilePath)
        if (!file.exists()) return null
        // #7367: a folder is a multi-file book; the player checks it track by track
        // (MiscTrackFiles.localPaths) and streams any track that is missing.
        return entity.localFilePath
    }

    /** #845: whether this book's download work is queued or running, so a stale PENDING row can be retried. */
    suspend fun isWorkActive(bookId: Int): Boolean = withContext(Dispatchers.IO) {
        try {
            WorkManager.getInstance(context).getWorkInfosForUniqueWork(workName(bookId)).get()
                .any { !it.state.isFinished }
        } catch (_: Exception) {
            false
        }
    }

    private fun deleteLocalCopy(pathOrUri: String) {
        if (MeditationStore.isContentUri(pathOrUri)) {
            MeditationStore.delete(context, pathOrUri)
        } else {
            val f = File(pathOrUri)
            if (f.isDirectory) f.deleteRecursively() else f.delete()  // #7367: tracks and .part files
        }
    }

    private fun contentUriExists(uriString: String): Boolean = try {
        context.contentResolver.openFileDescriptor(Uri.parse(uriString), "r")
            ?.use { true } ?: false
    } catch (_: Exception) {
        false
    }

    fun getBookDetailFromJson(json: String): BookDetail? =
        try { moshi.adapter(BookDetail::class.java).fromJson(json)?.withShownAuthor() } catch (_: Exception) { null }

    /** Cached book metadata from a download, for offline detail display. */
    suspend fun getCachedBookDetail(bookId: Int): BookDetail? {
        val entity = downloadDao.getById(bookId) ?: return null
        return getBookDetailFromJson(entity.bookMetadataJson)
    }

    fun totalStorageUsed(): Flow<Long> = downloadDao.observeTotalStorageUsed()

    private suspend fun enqueueWork(bookId: Int, baseUrl: String, unmeteredOnly: Boolean = false) {
        val cellular = !unmeteredOnly && settingsStore.downloadOnCellular.first()
        val constraints = Constraints.Builder()
            .setRequiredNetworkType(if (cellular) NetworkType.CONNECTED else NetworkType.UNMETERED)
            .build()

        val request = OneTimeWorkRequestBuilder<DownloadWorker>()
            .setInputData(workDataOf(
                DownloadWorker.KEY_BOOK_ID to bookId,
                DownloadWorker.KEY_BASE_URL to baseUrl
            ))
            .setConstraints(constraints)
            .build()

        WorkManager.getInstance(context)
            .enqueueUniqueWork(workName(bookId), ExistingWorkPolicy.REPLACE, request)
    }

    private fun workName(bookId: Int) = "download_$bookId"
}
