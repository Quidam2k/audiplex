package com.audiplex.app.ui.music

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.FavoritesStore
import com.audiplex.app.data.MusicActions
import com.audiplex.app.data.api.PlaylistDetail
import com.audiplex.app.data.api.PlaylistSummary
import com.audiplex.app.data.api.PlaylistUpdate
import com.audiplex.app.data.api.TrackSchema
import com.audiplex.app.playback.PlaybackManager
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import javax.inject.Inject

sealed class PlaylistDetailUiState {
    data object Loading : PlaylistDetailUiState()
    data class Success(
        val playlist: PlaylistDetail,
        val albumLookup: Map<Int, Pair<String, Boolean>>
    ) : PlaylistDetailUiState()
    data class Error(val message: String) : PlaylistDetailUiState()
}

@HiltViewModel
class PlaylistDetailViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val playbackManager: PlaybackManager,
    val favoritesStore: FavoritesStore,
    val musicActions: MusicActions
) : ViewModel() {

    private val _uiState = MutableStateFlow<PlaylistDetailUiState>(PlaylistDetailUiState.Loading)
    val uiState: StateFlow<PlaylistDetailUiState> = _uiState

    val favoritesByType = favoritesStore.byType

    private val _playlists = MutableStateFlow<List<PlaylistSummary>>(emptyList())
    val playlists: StateFlow<List<PlaylistSummary>> = _playlists

    fun load(playlistId: Int) {
        viewModelScope.launch {
            _uiState.value = PlaylistDetailUiState.Loading
            try {
                val api = apiHolder.api ?: throw IllegalStateException("No server configured")
                val playlist = api.getPlaylist(playlistId)
                val albumLookup = try {
                    api.getAlbums().associate { it.id to (it.title to it.hasCover) }
                } catch (_: Exception) {
                    emptyMap()
                }
                _uiState.value = PlaylistDetailUiState.Success(playlist, albumLookup)
                _playlists.value = musicActions.loadPlaylists()
            } catch (e: Exception) {
                _uiState.value = PlaylistDetailUiState.Error(e.message ?: "Failed to load playlist")
            }
        }
    }

    /** What the last edit did, in plain words, or null. */
    private val _message = MutableStateFlow<String?>(null)
    val message: StateFlow<String?> = _message

    /** #7295 C: rename the playlist. */
    fun update(playlistId: Int, name: String) {
        viewModelScope.launch {
            saveMutex.withLock {
                try {
                    val api = apiHolder.api ?: return@withLock
                    val saved = api.updatePlaylist(playlistId, PlaylistUpdate(name = name))
                    val cur = _uiState.value as? PlaylistDetailUiState.Success ?: return@withLock
                    _message.value = null
                    _uiState.value = cur.copy(playlist = cur.playlist.copy(name = saved.name))
                    musicActions.playlistsChanged()
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    _message.value = "Couldn't save the change: ${e.message ?: "no connection"}"
                }
            }
        }
    }

    private val saveMutex = Mutex()

    /**
     * #7295 review: move or remove a song. The edit lands on the list on screen at once, and
     * saves go out one at a time carrying the LATEST list, so quick taps never race each other
     * (each used to PUT a full list built from the same stale snapshot). A failed save reloads.
     */
    fun editTracks(playlistId: Int, edit: (List<TrackSchema>) -> List<TrackSchema>) {
        val cur = _uiState.value as? PlaylistDetailUiState.Success ?: return
        val tracks = edit(cur.playlist.tracks)
        _uiState.value = cur.copy(playlist = cur.playlist.copy(tracks = tracks, trackCount = tracks.size))
        // NonCancellable: an edit on screen must reach the server even if Todd backs out at once.
        viewModelScope.launch(kotlinx.coroutines.NonCancellable) {
            saveMutex.withLock {
                val latest = (_uiState.value as? PlaylistDetailUiState.Success)?.playlist?.tracks ?: return@withLock
                if (latest !== tracks) return@withLock  // a newer edit will save the newer list
                try {
                    val api = apiHolder.api ?: return@withLock
                    api.updatePlaylist(playlistId, PlaylistUpdate(trackIds = latest.map { it.id }))
                    _message.value = null
                    musicActions.playlistsChanged()
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    _message.value = "Couldn't save the change: ${e.message ?: "no connection"}"
                    // Reload only if no newer edit is waiting: that one saves the whole list itself.
                    if ((_uiState.value as? PlaylistDetailUiState.Success)?.playlist?.tracks === tracks) load(playlistId)
                }
            }
        }
    }

    fun delete(playlistId: Int, onDeleted: () -> Unit) {
        viewModelScope.launch {
            try {
                val resp = apiHolder.api?.deletePlaylist(playlistId) ?: return@launch
                if (resp.isSuccessful) { musicActions.playlistsChanged(); onDeleted() }
                else _message.value = "Couldn't delete the playlist (server said ${resp.code()})."
            } catch (e: Exception) {
                _message.value = "Couldn't delete the playlist: ${e.message ?: "no connection"}"
            }
        }
    }

    fun playPlaylist(
        playlist: PlaylistDetail,
        albumLookup: Map<Int, Pair<String, Boolean>>,
        startIndex: Int = 0,
        shuffle: Boolean = false  // #3295
    ) {
        playbackManager.playPlaylist(playlist, apiHolder.baseUrl, albumLookup, startIndex, shuffle)
    }

    fun toggleFavorite(type: String, key: String) {
        viewModelScope.launch { favoritesStore.toggle(type, key) }
    }

    fun addEntityToPlaylist(entityKind: String, entityKey: String, playlistId: Int) {
        viewModelScope.launch {
            val trackIds = musicActions.resolveTrackIds(entityKind, entityKey)
            if (trackIds.isNotEmpty()) {
                musicActions.appendTrackIds(playlistId, trackIds)
                _playlists.value = musicActions.loadPlaylists()
            }
        }
    }

    fun createPlaylistFromEntity(entityKind: String, entityKey: String, name: String) {
        viewModelScope.launch {
            val trackIds = musicActions.resolveTrackIds(entityKind, entityKey)
            musicActions.createWithTracks(name, trackIds)
            _playlists.value = musicActions.loadPlaylists()
        }
    }

    fun getBaseUrl(): String = apiHolder.baseUrl
}
