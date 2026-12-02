package com.audiplex.app.ui.common

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.MusicActions
import com.audiplex.app.data.api.TrackRatingCreate
import com.audiplex.app.playback.ORIGIN_MANUAL
import com.audiplex.app.playback.PlaybackManager
import com.audiplex.app.playback.PlayerKind
import com.audiplex.app.ui.player.tapStar
import com.audiplex.app.data.api.FileInfo
import com.audiplex.app.data.download.DownloadRepository
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

/** #5485: what the long-press sheet needs from the server: where the file lives, and a book download. */
@HiltViewModel
class ItemSheetViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val downloadRepository: DownloadRepository,
    private val musicActions: MusicActions,  // #7295 D
    private val playbackManager: PlaybackManager
) : ViewModel() {

    // #7295 D: star a song from its sheet (same tap rules as the player: N, then N.5, long-press clears)
    private val _ratings = MutableStateFlow<Map<Int, Double>>(emptyMap())
    val ratings: StateFlow<Map<Int, Double>> = _ratings
    private var ratingsLoaded = false

    fun loadRatings() {
        if (ratingsLoaded) return
        ratingsLoaded = true
        viewModelScope.launch {
            val api = apiHolder.api ?: return@launch
            runCatching { api.getTrackRatings() }.onSuccess { loaded ->
                _ratings.value = loaded.associate { it.trackId to (it.stars ?: it.rating.toDouble()) }
            }
        }
    }

    fun rate(trackId: Int, star: Int, clear: Boolean = false) {
        val next = if (clear) null else tapStar(_ratings.value[trackId], star)
        _ratings.value = _ratings.value.toMutableMap().apply {
            if (next == null) remove(trackId) else put(trackId, next)
        }
        viewModelScope.launch {
            val api = apiHolder.api ?: return@launch
            runCatching {
                if (next == null) api.clearTrackRating(trackId)
                else api.setTrackRating(trackId, TrackRatingCreate(stars = next))
            }
        }
    }

    /**
     * #7295 D: put everything [kind]/[key] stands for next in the queue, or at its end.
     * Review fix: never replaces a loaded book or stream (the DJ helpers fall back to
     * play-now there); nothing loaded starts it as a MANUAL queue. [onResult] gets a
     * line to show.
     */
    fun queueEntity(kind: String, key: String, next: Boolean, onResult: (String) -> Unit = {}) {
        viewModelScope.launch {
            queueRefusal(playbackManager.playerKind.value)?.let { onResult(it); return@launch }
            val ids = musicActions.resolveTrackIds(kind, key)
            if (ids.isEmpty()) { onResult("Nothing to queue"); return@launch }
            val api = apiHolder.api ?: return@launch
            val byId = try {
                ids.distinct().chunked(200).flatMap { api.getTracks(it.joinToString(",")) }.associateBy { it.id }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (_: Exception) { onResult("Couldn't reach the server"); return@launch }
            val tracks = ids.mapNotNull { byId[it] }  // keep order and a playlist's repeats
            if (tracks.isEmpty()) { onResult("Nothing to queue"); return@launch }
            // Re-check after the network wait: a book may have started meanwhile.
            queueRefusal(playbackManager.playerKind.value)?.let { onResult(it); return@launch }
            when {
                playbackManager.currentMusic.value == null ->
                    playbackManager.playTracks(tracks, apiHolder.baseUrl, title = "Queue",
                        albumLookup = emptyMap(), origin = ORIGIN_MANUAL)
                next -> playbackManager.playNextTracks(tracks, apiHolder.baseUrl)
                else -> playbackManager.enqueueTracks(tracks, apiHolder.baseUrl)
            }
            onResult(if (next) "Playing next" else "Added to queue")
        }
    }

    private val _file = MutableStateFlow<Pair<String, FileInfo>?>(null)
    /**
     * The last file looked up, tagged with its "kind:id" key. The sheet shows it only when the key
     * matches the item on screen, so one item's path never shows on another's sheet. Never set for
     * anyone but an admin (the server answers 403).
     */
    val file: StateFlow<Pair<String, FileInfo>?> = _file
    private var requested: String? = null

    fun load(kind: String, id: Int) {
        val k = key(kind, id)
        if (k == requested) return
        requested = k
        viewModelScope.launch {
            val info = try { apiHolder.api?.getFileInfo(kind, id) } catch (_: Exception) { null }
            if (info != null && requested == k) _file.value = k to info
        }
    }

    fun downloadBook(id: Int) {
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: return@launch
                downloadRepository.startDownload(api.getBook(id), apiHolder.baseUrl)
            } catch (_: Exception) { }
        }
    }

    companion object {
        fun key(kind: String, id: Int) = "$kind:$id"

        /** The /api/files kind for a sheet, or null where there is no single file (artist, genre, playlist). */
        fun fileKind(kind: ItemKind): String? = when (kind) {
            ItemKind.Track -> "track"
            ItemKind.Album -> "album"
            ItemKind.Book -> "book"
            else -> null
        }

        /** The text Copy puts on the clipboard: the full path, or the folder for an album. */
        fun copyText(info: FileInfo): String =
            info.fileName?.let { name ->
                val sep = if (info.folder.contains('\\')) "\\" else "/"
                if (info.folder.endsWith(sep)) info.folder + name else info.folder + sep + name
            } ?: info.folder
    }
}

/**
 * #7295 review fix: why Play next / Add to queue must not run now, or null if it may.
 * A loaded book or stream is never replaced by a queue action (Todd listens to books here).
 */
internal fun queueRefusal(kind: PlayerKind?): String? = when (kind) {
    PlayerKind.Audiobook -> "Your book is loaded, so nothing was queued. Tap the song to switch to music."
    PlayerKind.Stream -> "The radio is on, so nothing was queued. Tap the song to switch to music."
    PlayerKind.Music, null -> null
}
