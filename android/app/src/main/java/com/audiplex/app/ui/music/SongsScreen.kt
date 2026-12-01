package com.audiplex.app.ui.music

import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.FavoritesStore
import com.audiplex.app.data.api.TrackSchema
import com.audiplex.app.playback.ORIGIN_MANUAL
import com.audiplex.app.playback.PlaybackManager
import com.audiplex.app.ui.common.ItemActionSheet
import com.audiplex.app.ui.common.ItemKind
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

/**
 * #7295 D: songs from the whole library (what the desktop's search box finds), and your favorite
 * songs when the star filter is on and nothing is typed. The other tabs only filter their own lists.
 */
@HiltViewModel
class SongsViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val playbackManager: PlaybackManager,
    val favoritesStore: FavoritesStore
) : ViewModel() {
    /** null = nothing asked for yet; a failed search leaves [error] set. */
    private val _songs = MutableStateFlow<List<TrackSchema>?>(null)
    val songs: StateFlow<List<TrackSchema>?> = _songs
    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error
    private var job: Job? = null
    private var albumLookup: Map<Int, Pair<String, Boolean>> = emptyMap()

    val favoritesByType = favoritesStore.byType

    /** Search (after a short pause so typing doesn't fire a request per letter), or show favorites. */
    fun show(query: String, favoritesOnly: Boolean, favoriteTrackIds: Set<String>) {
        job?.cancel()
        val q = query.trim()
        job = viewModelScope.launch {
            _error.value = null
            try {
                val api = apiHolder.api ?: return@launch
                when {
                    q.length >= 2 -> {
                        delay(300)
                        _songs.value = api.searchMusic(q).tracks
                    }
                    favoritesOnly -> {
                        val ids = favoriteTrackIds.mapNotNull { it.toIntOrNull() }
                        _songs.value = ids.chunked(200).flatMap { api.getTracks(it.joinToString(",")) }
                    }
                    else -> _songs.value = null
                }
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _error.value = "Couldn't load songs: ${e.message ?: "no connection"}"
            }
        }
    }

    /** Play the list from [index] on. */
    fun play(songs: List<TrackSchema>, index: Int, title: String) {
        viewModelScope.launch {
            if (albumLookup.isEmpty()) {
                albumLookup = try {
                    apiHolder.api?.getAlbums()?.associate { it.id to (it.title to it.hasCover) }.orEmpty()
                } catch (_: Exception) { emptyMap() }
            }
            playbackManager.playTracks(
                tracks = songs.drop(index),
                baseUrl = apiHolder.baseUrl,
                title = title,
                albumLookup = albumLookup,
                origin = ORIGIN_MANUAL
            )
        }
    }

    fun toggleFavorite(key: String) {
        viewModelScope.launch { favoritesStore.toggle("track", key) }
    }
}

@Composable
fun SongsTab(
    query: String,
    favoritesOnly: Boolean,
    onPlayerClick: () -> Unit,
    viewModel: SongsViewModel = hiltViewModel()
) {
    val songs by viewModel.songs.collectAsState()
    val error by viewModel.error.collectAsState()
    val favorites by viewModel.favoritesByType.collectAsState()
    val favTracks = favorites["track"].orEmpty()
    var sheetFor by remember { mutableStateOf<TrackSchema?>(null) }

    LaunchedEffect(query, favoritesOnly, favTracks) { viewModel.show(query, favoritesOnly, favTracks) }

    val list = songs
    when {
        error != null -> Text(error!!, color = MaterialTheme.colorScheme.error,
            modifier = Modifier.padding(24.dp))
        list == null -> Text(
            "Type at least two letters in the search box to find any song in the library, or turn on the star filter to see your favorite songs.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(24.dp)
        )
        list.isEmpty() -> Text(
            if (query.isBlank()) "No favorite songs yet." else "Nothing in the library matches \"${query.trim()}\".",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(24.dp)
        )
        else -> LazyColumn(modifier = Modifier.fillMaxSize()) {
            itemsIndexed(list, key = { _, t -> t.id }) { i, track ->
                TrackRow(
                    index = i + 1,
                    track = track,
                    isFavorite = track.id.toString() in favTracks,
                    onClick = {
                        viewModel.play(list, i, if (query.isBlank()) "Favorite songs" else "Search: ${query.trim()}")
                        onPlayerClick()
                    },
                    onLongClick = { sheetFor = track }
                )
            }
        }
    }

    sheetFor?.let { track ->
        val key = track.id.toString()
        ItemActionSheet(
            title = track.title,
            subtitle = track.artistName,
            kind = ItemKind.Track,
            isFavorited = key in favTracks,
            onDismiss = { sheetFor = null },
            onToggleFavorite = { viewModel.toggleFavorite(key) },
            itemId = track.id,
            bucketKind = "track", bucketKey = key
        )
    }
}
