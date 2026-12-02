package com.audiplex.app.ui.music

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.BucketActions
import com.audiplex.app.data.api.BucketDescriptionBody
import com.audiplex.app.data.api.BucketDetail
import com.audiplex.app.data.api.BucketSummary
import com.audiplex.app.data.api.BucketTracksBody
import com.audiplex.app.playback.ORIGIN_MANUAL
import com.audiplex.app.playback.PlaybackManager
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

/** #7295: the Buckets tab: the DJ's themed song pools, listed and created from the phone. */
@HiltViewModel
class BucketsViewModel @Inject constructor(
    private val bucketActions: BucketActions
) : ViewModel() {
    /** null = not loaded yet. */
    private val _buckets = MutableStateFlow<List<BucketSummary>?>(null)
    val buckets: StateFlow<List<BucketSummary>?> = _buckets

    fun load() {
        viewModelScope.launch {
            // #7295 review: a failed load keeps what we had; an empty answer is real (the last bucket went)
            val list = bucketActions.loadBucketsOrNull()
            if (list != null) _buckets.value = list
            else if (_buckets.value == null) _buckets.value = emptyList()
        }
    }

    /** Create, then reload; [onCreated] gets the new bucket's name so the tab can open it. */
    fun create(name: String, description: String, onCreated: (String) -> Unit) {
        viewModelScope.launch {
            val made = bucketActions.create(name, description) ?: return@launch
            load()
            onCreated(made)
        }
    }
}

sealed class BucketDetailUiState {
    data object Loading : BucketDetailUiState()
    data class Success(
        val bucket: BucketDetail,
        val albumLookup: Map<Int, Pair<String, Boolean>>
    ) : BucketDetailUiState()
    data class Error(val message: String) : BucketDetailUiState()
}

/** #7295: one bucket: play it, change its description, remove songs, delete it. */
@HiltViewModel
class BucketDetailViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val playbackManager: PlaybackManager
) : ViewModel() {
    private val _uiState = MutableStateFlow<BucketDetailUiState>(BucketDetailUiState.Loading)
    val uiState: StateFlow<BucketDetailUiState> = _uiState

    /** What the last edit did, in plain words ("Couldn't ..."), or null. */
    private val _message = MutableStateFlow<String?>(null)
    val message: StateFlow<String?> = _message

    fun load(name: String) {
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: throw IllegalStateException("No server configured")
                val bucket = api.getBucket(name)
                val albumLookup = try {
                    api.getAlbums().associate { it.id to (it.title to it.hasCover) }
                } catch (_: Exception) {
                    emptyMap()
                }
                _uiState.value = BucketDetailUiState.Success(bucket, albumLookup)
            } catch (e: Exception) {
                _uiState.value = BucketDetailUiState.Error(e.message ?: "Couldn't load the bucket")
            }
        }
    }

    /**
     * Play the bucket from song [startIndex] on (the songs before it are left out), or shuffled.
     * #7295 review: songs not in the library are skipped (a missing first song used to drop them
     * all); false when nothing is playable, so the caller doesn't open an old Player.
     */
    fun play(state: BucketDetailUiState.Success, startIndex: Int = 0, shuffle: Boolean = false): Boolean {
        val rows = if (shuffle) state.bucket.tracks else state.bucket.tracks.drop(startIndex.coerceAtLeast(0))
        val list = rows.mapNotNull { it.toTrackSchema() }
        if (list.isEmpty()) { _message.value = "Nothing here is in the library to play."; return false }
        playbackManager.playTracks(
            tracks = list,
            baseUrl = apiHolder.baseUrl,
            title = state.bucket.name,
            albumLookup = state.albumLookup,
            shuffle = shuffle,
            origin = ORIGIN_MANUAL
        )
        return true
    }

    fun removeTrack(name: String, trackId: Int) = edit(name, "remove that song") {
        it.removeFromBucket(name, BucketTracksBody(listOf(trackId)))
    }

    fun describe(name: String, text: String) = edit(name, "save the description") {
        it.describeBucket(name, BucketDescriptionBody(text))
    }

    fun delete(name: String, onDeleted: () -> Unit) {
        viewModelScope.launch {
            try {
                val resp = apiHolder.api?.deleteBucket(name) ?: return@launch
                if (resp.isSuccessful) onDeleted()
                else _message.value = "Couldn't delete \"$name\" (server said ${resp.code()})."
            } catch (e: Exception) {
                _message.value = "Couldn't delete \"$name\": ${e.message ?: "no connection"}"
            }
        }
    }

    private fun edit(
        name: String,
        what: String,
        call: suspend (com.audiplex.app.data.api.AudiplexApi) -> retrofit2.Response<okhttp3.ResponseBody>
    ) {
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: return@launch
                val resp = call(api)
                if (resp.isSuccessful) {
                    _message.value = null
                    load(name)
                } else {
                    _message.value = "Couldn't $what (server said ${resp.code()})."
                }
            } catch (e: Exception) {
                _message.value = "Couldn't $what: ${e.message ?: "no connection"}"
            }
        }
    }
}
