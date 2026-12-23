package com.audiplex.app.playback

import android.content.Context
import android.util.Log
import com.audiplex.app.data.api.ChapterSchema
import com.audiplex.app.ui.youtube.YoutubeLists
import com.audiplex.app.ui.youtube.isYoutube
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Where one YouTube episode was left. [offset] is seconds into the episode, 0 = not started or
 * finished; [heard] stays true once it has played to the end; [at] = epoch ms of the last change.
 */
data class EpisodeSpot(val offset: Double, val heard: Boolean, val at: Long) {
    fun encode(): String = "$offset|$heard|$at"

    companion object {
        fun decode(s: String): EpisodeSpot? {
            val parts = s.split("|")
            if (parts.size != 3) return null
            return EpisodeSpot(parts[0].toDoubleOrNull() ?: return null, parts[1].toBoolean(), parts[2].toLongOrNull() ?: return null)
        }
    }
}

/** [spots] by episode key (see [YoutubeLists.key]); [last] = the episode last played in each book. */
data class EpisodeLogState(val spots: Map<String, EpisodeSpot> = emptyMap(), val last: Map<Int, String> = emptyMap())

object EpisodeRules {
    /** Positions are cut to whole ms, so an episode's first tick can read a hair before its start. */
    const val EDGE_S = 0.05

    /** Less than this played is an accidental tap, not a place worth keeping. */
    const val MIN_OFFSET_S = 5.0

    /** The end credits count as finished: the last minute, or the last tenth of a short clip. */
    fun nearEnd(offset: Double, length: Double): Boolean =
        length > 0 && length - offset <= minOf(60.0, length * 0.1)

    fun chapterAt(chapters: List<ChapterSchema>, positionSeconds: Double): Int =
        chapters.indexOfLast { it.startSeconds <= positionSeconds + EDGE_S }
}

/** #8513: the pure half of [EpisodeLog]. Main thread only, like the player it follows. */
class EpisodeTracker(initial: EpisodeLogState = EpisodeLogState()) {
    private val spots = initial.spots.toMutableMap()
    private val last = initial.last.toMutableMap()
    private val dirty = linkedSetOf<String>()
    private var flushedAt = 0L

    /** The episode he has been playing from somewhere before its last minute; only that one can finish. */
    private var running: String? = null

    /** Notes where [key] is now. True when it is time to save (a new episode, a finish, or every 5 s). */
    fun tick(bookId: Int, key: String, offset: Double, length: Double, now: Long): Boolean {
        val old = spots[key]
        val done = EpisodeRules.nearEnd(offset, length)
        // "Back 30 seconds" early in an episode lands in the end of the one before. He didn't hear that
        // one out, so it keeps the place and the mark it had.
        if (done && running != key) {
            running = null
            return false
        }
        running = key
        val heard = done || old?.heard == true
        spots[key] = EpisodeSpot(if (done || offset < EpisodeRules.MIN_OFFSET_S) 0.0 else offset, heard, now)
        dirty += key
        val switched = last.put(bookId, key) != key
        return switched || heard != (old?.heard == true) || now - flushedAt >= FLUSH_MS
    }

    /** The spots changed since the last call, for saving. */
    fun drain(now: Long): Map<String, EpisodeSpot> {
        flushedAt = now
        return dirty.associateWith { spots.getValue(it) }.also { dirty.clear() }
    }

    fun state() = EpisodeLogState(spots.toMap(), last.toMap())

    companion object { const val FLUSH_MS = 5_000L }
}

/**
 * #8513: remembers a place for every YouTube EPISODE. The server keeps one place per book, and a
 * whole channel is one book there, so a second episode used to erase the first one's spot. This
 * follows the player and keeps its own list on the phone, by channel + episode title, so the same
 * episode shares its spot between its channel and the all-channels mix.
 */
@Singleton
class EpisodeLog @Inject constructor(
    @ApplicationContext context: Context,
    private val playbackManager: PlaybackManager,
) {
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val tracker = EpisodeTracker(load())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var job: Job? = null

    private val _state = MutableStateFlow(tracker.state())
    /** For the screens; up to 5 s behind the player. */
    val state: StateFlow<EpisodeLogState> = _state

    /** Up to the moment, for deciding where to start. Main thread. */
    fun now(): EpisodeLogState = tracker.state()

    /** Safe to call again. Main thread. */
    fun start() {
        if (job != null) return
        job = scope.launch {
            playbackManager.positionMs.collect {
                // music must never stop because a bookmark could not be written
                runCatching { note() }.onFailure { t -> Log.w("EpisodeLog", "could not note the episode", t) }
            }
        }
    }

    private fun note() {
        val book = playbackManager.currentBook.value?.takeIf { it.isYoutube() } ?: return
        // null while a new episode is still loading, so its key never gets the old one's position
        val position = playbackManager.livePositionSeconds(book.id)?.takeIf { it > 0 } ?: return
        val index = EpisodeRules.chapterAt(book.chapters, position)
        val chapter = book.chapters.getOrNull(index) ?: return
        val now = System.currentTimeMillis()
        val offset = (position - chapter.startSeconds).coerceAtLeast(0.0)
        val length = (chapter.endSeconds ?: 0.0) - chapter.startSeconds
        val key = YoutubeLists.key(book.title, chapter.title)
        if (!tracker.tick(book.id, key, offset, length, now)) return
        val edit = prefs.edit()
        tracker.drain(now).forEach { (k, spot) -> edit.putString(SPOT + k, spot.encode()) }
        edit.putString(LAST + book.id, key).apply()
        _state.value = tracker.state()
    }

    private fun load(): EpisodeLogState {
        val spots = HashMap<String, EpisodeSpot>()
        val last = HashMap<Int, String>()
        for ((k, v) in prefs.all) {
            val value = v as? String ?: continue
            if (k.startsWith(SPOT)) EpisodeSpot.decode(value)?.let { spots[k.removePrefix(SPOT)] = it }
            else if (k.startsWith(LAST)) k.removePrefix(LAST).toIntOrNull()?.let { last[it] = value }
        }
        return EpisodeLogState(spots, last)
    }

    private companion object {
        const val PREFS = "youtube_episodes"
        const val SPOT = "e:"
        const val LAST = "b:"
    }
}
