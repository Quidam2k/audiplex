package com.audiplex.app.playback

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.cache.CacheWriter
import androidx.media3.datasource.cache.ContentMetadata
import java.io.InterruptedIOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal const val MAX_AHEAD = 3
internal const val WINDOW_SEC = 900.0
internal const val DEBOUNCE_MS = 2_000L
internal const val UNKNOWN_DURATION_SEC = 240.0
/** #8288: the player's own read-ahead (PlaybackService LoadControl) and its memory cap. */
internal const val READ_AHEAD_MS = 600_000
internal const val READ_AHEAD_BYTES = 32 * 1024 * 1024

private const val TAG = "MusicLookahead"
private const val MAX_CANDIDATES = 10

internal data class LookaheadItem(
    val uri: String,
    val key: String,
    val durationSec: Double,
)

/**
 * #8288: ExoPlayer reads only ~50 s ahead, so a dead zone longer than that stopped the song.
 * This writes the rest of the current song and the next few (up to 15 min / 3 tracks) into the
 * music disk cache ([StreamCache]) so playback carries on from disk. Always on, cellular too
 * (Todd's pick, msg 79722); books, clips and local files are left alone.
 */
// #8288 The first candidate is current, followed by tracks in play order.
internal fun lookaheadPlan(
    candidates: List<LookaheadItem>,
    currentRemainingSec: Double,
    maxAhead: Int = MAX_AHEAD,
    windowSec: Double = WINDOW_SEC,
): List<LookaheadItem> {
    val current = candidates.firstOrNull() ?: return emptyList()
    val result = mutableListOf(current)
    val seen = hashSetOf(current.key)
    var coveredSec = currentRemainingSec.coerceAtLeast(0.0)
    val following = candidates.listIterator(1)

    while (result.size - 1 < maxAhead && coveredSec < windowSec && following.hasNext()) {
        val item = following.next()
        if (!seen.add(item.key)) continue

        result.add(item)
        coveredSec += item.durationSec.takeIf { it > 0.0 } ?: UNKNOWN_DURATION_SEC
    }

    return result
}

@OptIn(UnstableApi::class)
class MusicLookahead(
    private val context: Context,
    private val upstream: DataSource.Factory,
    private val report: (message: String, detail: Map<String, String>) -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()

    private var pending: Runnable? = null
    private var job: Job? = null
    private var runningKeys: List<String>? = null
    private var completedKeys: List<String>? = null

    @Volatile
    private var writer: CacheWriter? = null

    fun onPlayerChanged(player: Player) {
        pending?.let { handler.removeCallbacks(it) }
        if (!scope.isActive) return

        val task = Runnable {
            pending = null
            plan(player)
        }
        pending = task
        handler.postDelayed(task, DEBOUNCE_MS)
    }

    private fun plan(player: Player) {
        val timeline = player.currentTimeline
        val start = player.currentMediaItemIndex

        if (start !in 0 until timeline.windowCount) {
            cancel()
            return
        }

        val candidates = mutableListOf<LookaheadItem>()
        val repeatMode = player.repeatMode
        val shuffle = player.shuffleModeEnabled
        var index = start

        do {
            val item = player.getMediaItemAt(index).asLookaheadItem()

            if (item == null && index == start) {
                cancel()
                return
            }

            if (item != null) candidates.add(item)
            if (candidates.size >= MAX_CANDIDATES) break

            index = timeline.getNextWindowIndex(index, repeatMode, shuffle)
        } while (index != C.INDEX_UNSET && index != start)

        val durationMs = player.duration
        val currentRemainingSec = if (durationMs != C.TIME_UNSET) {
            (durationMs - player.currentPosition) / 1000.0
        } else {
            candidates.first().durationSec
        }

        if (!player.playWhenReady) return  // paused music: a running write carries on, nothing new starts

        // #8288 review: ExoPlayer holds the cache lock from its read point to the end of the song it
        // plays, so a writer there only bypasses the cache. The current song is covered by the
        // player's own 10-min read-ahead (PlaybackService LoadControl); this writes the next ones.
        val items = lookaheadPlan(candidates, currentRemainingSec).drop(1)
        val keys = items.map { it.key }

        synchronized(lock) {
            if (keys == runningKeys && job?.isActive == true) return
            if (keys.isEmpty() || keys == completedKeys) {
                cancelLocked()  // a stale plan must not keep spending data
                return
            }

            cancelLocked()
            runningKeys = keys
            job = scope.launch {
                cachePlan(items, keys)
            }
        }
    }

    private fun MediaItem.asLookaheadItem(): LookaheadItem? {
        if (!mediaId.startsWith("track:")) return null

        val config = localConfiguration ?: return null
        val scheme = config.uri.scheme
        if (!scheme.equals("http", ignoreCase = true) &&
            !scheme.equals("https", ignoreCase = true)
        ) {
            return null
        }

        val uri = config.uri.toString()
        return LookaheadItem(
            uri = uri,
            key = config.customCacheKey ?: uri,
            durationSec = mediaMetadata.extras?.getDouble("durationSeconds", 0.0) ?: 0.0,
        )
    }

    private fun CoroutineScope.cachePlan(
        items: List<LookaheadItem>,
        keys: List<String>,
    ) {
        val startedMs = SystemClock.elapsedRealtime()
        var done = 0
        var added = 0L
        var failed = 0
        var partial = 0

        for (item in items) {
            if (!isActive) return

            try {
                val source = StreamCache.musicFactory(context, upstream).createDataSource()
                val spec = DataSpec.Builder()
                    .setUri(item.uri)
                    .setKey(item.key)
                    .build()

                val currentWriter = CacheWriter(source, spec, null) { _, _, newBytes ->
                    added += newBytes
                }

                // #8288 Publish the writer atomically with the cancellation check.
                synchronized(lock) {
                    if (!isActive) return
                    writer = currentWriter
                }

                try {
                    currentWriter.cache()
                    // #8288 review: a span held by the player is read past the cache, not into it,
                    // and CacheWriter still returns. Count only a track that is wholly on disk.
                    if (onDisk(item.key)) done++ else partial++
                } finally {
                    synchronized(lock) {
                        if (writer === currentWriter) writer = null
                    }
                }
            } catch (_: InterruptedIOException) {
                return
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (!isActive) return
                failed++
                Log.w(TAG, "Failed to cache ${shortKey(item)}", e)
            }
        }

        val elapsedMs = SystemClock.elapsedRealtime() - startedMs

        synchronized(lock) {
            if (!isActive) return
            // #8288 a failed track (dead zone) is retried on the next change; a clean plan is not redone
            completedKeys = if (failed == 0 && partial == 0) keys else null
            runningKeys = null
            job = null
        }

        if (added > 0L || failed > 0 || partial > 0) {
            report(
                "lookahead $done/${items.size} tracks on disk",
                mapOf(
                    "tracks" to done.toString(),
                    "new_bytes" to added.toString(),
                    "failed" to failed.toString(),
                    "partial" to partial.toString(),
                    "ms" to elapsedMs.toString(),
                    "keys" to items.joinToString(",") { shortKey(it) },
                ),
            )
        }
    }

    private fun onDisk(key: String): Boolean {
        val cache = StreamCache.get(context)
        val length = ContentMetadata.getContentLength(cache.getContentMetadata(key))
        return length > 0 && cache.isCached(key, 0, length)
    }

    private fun shortKey(item: LookaheadItem): String {
        return Uri.parse(item.uri).lastPathSegment ?: "unknown"
    }

    private fun cancel() {
        synchronized(lock) {
            cancelLocked()
        }
    }

    private fun cancelLocked() {
        job?.cancel()
        writer?.cancel()
        writer = null
        job = null
        runningKeys = null
    }

    fun release() {
        pending?.let { handler.removeCallbacks(it) }
        pending = null
        cancel()
        scope.cancel()
    }
}
