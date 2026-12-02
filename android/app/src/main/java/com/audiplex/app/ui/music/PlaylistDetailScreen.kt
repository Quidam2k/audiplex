package com.audiplex.app.ui.music

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Shuffle  // #3295
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.data.api.TrackSchema
import com.audiplex.app.ui.common.AddToBucketButton  // #7295
import com.audiplex.app.ui.common.AddToPlaylistButton
import com.audiplex.app.ui.common.SearchTopBar
import com.audiplex.app.ui.common.ItemActionSheet
import com.audiplex.app.ui.common.ItemKind
import com.audiplex.app.ui.common.NewPlaylistDialog
import com.audiplex.app.ui.common.PlaylistPickerSheet

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlaylistDetailScreen(
    playlistId: Int,
    onBack: () -> Unit,
    onPlayerClick: () -> Unit,
    viewModel: PlaylistDetailViewModel = hiltViewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val favoritesByType by viewModel.favoritesByType.collectAsState()
    val playlists by viewModel.playlists.collectAsState()

    var actionTrack by remember { mutableStateOf<TrackSchema?>(null) }
    var pickerForTrack by remember { mutableStateOf<TrackSchema?>(null) }
    var newPlaylistForTrack by remember { mutableStateOf<TrackSchema?>(null) }
    var searchQuery by rememberSaveable { mutableStateOf("") }
    val message by viewModel.message.collectAsState()  // #7295 C
    var renaming by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var pendingRemove by remember { mutableStateOf<com.audiplex.app.data.api.TrackSchema?>(null) }  // #7295 review: the row itself, not an index

    LaunchedEffect(playlistId) {
        viewModel.load(playlistId)
    }

    Column(modifier = Modifier.fillMaxSize()) {
        val titleText = (uiState as? PlaylistDetailUiState.Success)?.playlist?.name ?: "Playlist"
        SearchTopBar(
            title = titleText,
            searchQuery = searchQuery,
            onSearchQueryChange = { searchQuery = it },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            },
            actions = {
                (uiState as? PlaylistDetailUiState.Success)?.playlist?.let { playlist ->
                    AddToBucketButton(  // #7295
                        entityType = "playlist",
                        entityKey = playlist.id.toString(),
                        suggestedName = playlist.name
                    )
                    AddToPlaylistButton(
                        entityType = "playlist",
                        entityKey = playlist.id.toString(),
                        suggestedName = playlist.name
                    )
                }
            }
        )

        when (val state = uiState) {
            is PlaylistDetailUiState.Loading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
            }
            is PlaylistDetailUiState.Error -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    text = state.message,
                    color = MaterialTheme.colorScheme.error,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(32.dp)
                )
            }
            is PlaylistDetailUiState.Success -> PlaylistContent(
                state = state,
                query = searchQuery,
                favoriteTracks = favoritesByType["track"].orEmpty(),
                onPlay = { shuffle ->  // #3295 shuffle a playlist, like Most played
                    viewModel.playPlaylist(state.playlist, state.albumLookup, 0, shuffle)
                    onPlayerClick()
                },
                onTrackClick = { idx ->
                    viewModel.playPlaylist(state.playlist, state.albumLookup, idx)
                    onPlayerClick()
                },
                onTrackLongPress = { actionTrack = it },
                message = message,  // #7295 C
                onRename = { renaming = true },
                onDelete = { confirmDelete = true },
                onMove = { from, to ->  // #7295 review: applied at once, saved in order
                    viewModel.editTracks(playlistId) { it.toMutableList().also { l -> java.util.Collections.swap(l, from, to) } }
                },
                onRemove = { i -> pendingRemove = (uiState as? PlaylistDetailUiState.Success)?.playlist?.tracks?.getOrNull(i) }
            )
        }
    }

    val loaded = (uiState as? PlaylistDetailUiState.Success)?.playlist
    if (renaming && loaded != null) {  // #7295 C
        var text by remember { mutableStateOf(loaded.name) }
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { renaming = false },
            title = { Text("Rename playlist") },
            text = {
                androidx.compose.material3.OutlinedTextField(
                    value = text, onValueChange = { text = it }, singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
            },
            confirmButton = {
                androidx.compose.material3.TextButton(onClick = {
                    if (text.isNotBlank()) viewModel.update(playlistId, text.trim())
                    renaming = false
                }) { Text("Save") }
            },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { renaming = false }) { Text("Cancel") } }
        )
    }
    val removing = pendingRemove?.takeIf { p -> loaded?.tracks?.any { it === p } == true }
    if (removing != null) {  // #7295 review: one tap no longer removes a song outright
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { pendingRemove = null },
            title = { Text("Remove \"${removing.title}\"?") },
            text = { Text("It stays in your library.") },
            confirmButton = {
                androidx.compose.material3.TextButton(onClick = {
                    pendingRemove = null
                    viewModel.editTracks(playlistId) { list ->
                        val at = list.indexOfFirst { it === removing }  // that exact row, even if the list reloaded
                        if (at < 0) list else list.filterIndexed { i, _ -> i != at }
                    }
                }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { pendingRemove = null }) { Text("Cancel") } }
        )
    }
    if (confirmDelete && loaded != null) {
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Delete \"${loaded.name}\"?") },
            text = { Text("The songs stay in your library.") },
            confirmButton = {
                androidx.compose.material3.TextButton(onClick = {
                    confirmDelete = false
                    viewModel.delete(playlistId, onDeleted = onBack)
                }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { androidx.compose.material3.TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } }
        )
    }

    actionTrack?.let { track ->
        val key = track.id.toString()
        ItemActionSheet(
            title = track.title,
            subtitle = track.artistName,
            kind = ItemKind.Track,
            isFavorited = key in favoritesByType["track"].orEmpty(),
            onDismiss = { actionTrack = null },
            onToggleFavorite = { viewModel.toggleFavorite("track", key) },
            onAddToPlaylist = { pickerForTrack = track },
            onCreatePlaylist = { newPlaylistForTrack = track },
            itemId = track.id,  // #5485
            bucketKind = "track", bucketKey = key  // #7295
        )
    }

    pickerForTrack?.let { track ->
        PlaylistPickerSheet(
            playlists = playlists,
            onDismiss = { pickerForTrack = null },
            onPick = { playlist ->
                viewModel.addEntityToPlaylist("track", track.id.toString(), playlist.id)
            },
            onCreateNew = { newPlaylistForTrack = track }
        )
    }

    newPlaylistForTrack?.let { track ->
        NewPlaylistDialog(
            suggestedName = track.title,
            onDismiss = { newPlaylistForTrack = null },
            onConfirm = { name ->
                viewModel.createPlaylistFromEntity("track", track.id.toString(), name)
                newPlaylistForTrack = null
            }
        )
    }
}

@Composable
private fun PlaylistContent(
    state: PlaylistDetailUiState.Success,
    query: String,
    favoriteTracks: Set<String>,
    onPlay: (shuffle: Boolean) -> Unit,  // #3295
    onTrackClick: (Int) -> Unit,
    onTrackLongPress: (TrackSchema) -> Unit,
    message: String?,
    onRename: () -> Unit,
    onDelete: () -> Unit,
    onMove: (Int, Int) -> Unit,
    onRemove: (Int) -> Unit
) {
    var editing by remember { mutableStateOf(false) }  // #7295 C: show move up / down / remove on each song
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        verticalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        item {
            Column(modifier = Modifier.padding(16.dp)) {
                Text(state.playlist.name, style = MaterialTheme.typography.titleLarge)
                Text(
                    text = "${state.playlist.trackCount} tracks",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }

        item {  // #7295 C
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                androidx.compose.material3.TextButton(onClick = onRename) { Text("Rename") }
                androidx.compose.material3.TextButton(onClick = { editing = !editing }) {
                    Text(if (editing) "Done" else "Reorder / remove")
                }
                androidx.compose.material3.TextButton(onClick = onDelete) {
                    Text("Delete", color = MaterialTheme.colorScheme.error)
                }
            }
            message?.let {
                Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(horizontal = 16.dp))
            }
        }

        item {
            Row(  // #3295 Play + Shuffle, the same pair Most played has
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Button(onClick = { onPlay(false) }, modifier = Modifier.weight(1f)) {
                    Icon(Icons.Default.PlayArrow, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text("Play")
                }
                OutlinedButton(onClick = { onPlay(true) }, modifier = Modifier.weight(1f)) {
                    Icon(Icons.Default.Shuffle, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text("Shuffle")
                }
            }
        }

        if (state.playlist.tracks.isNotEmpty()) {
            // Filter by title while preserving each track's ORIGINAL index —
            // playback seeks by position into the full list.
            val visibleTracks = state.playlist.tracks.withIndex()
                .filter { it.value.title.contains(query, ignoreCase = true) }

            item {
                Text(
                    "Tracks",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp)
                )
            }

            itemsIndexed(visibleTracks) { pos, entry ->
                val (index, track) = entry
                TrackRow(
                    index = index + 1,
                    track = track,
                    isFavorite = track.id.toString() in favoriteTracks,
                    onClick = { onTrackClick(index) },
                    onLongClick = { onTrackLongPress(track) }
                )
                if (editing) {  // #7295 C: the new order is saved the moment you tap
                    val count = state.playlist.tracks.size
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                        horizontalArrangement = Arrangement.End
                    ) {
                        androidx.compose.material3.IconButton(
                            enabled = index > 0,
                            onClick = { onMove(index, index - 1) }
                        ) { Icon(Icons.Default.KeyboardArrowUp, contentDescription = "Move up") }
                        androidx.compose.material3.IconButton(
                            enabled = index < count - 1,
                            onClick = { onMove(index, index + 1) }
                        ) { Icon(Icons.Default.KeyboardArrowDown, contentDescription = "Move down") }
                        androidx.compose.material3.IconButton(
                            onClick = { onRemove(index) }
                        ) { Icon(Icons.Default.Close, contentDescription = "Remove from playlist") }
                    }
                }
                if (pos < visibleTracks.size - 1) {
                    HorizontalDivider(
                        modifier = Modifier.padding(horizontal = 16.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant
                    )
                }
            }
        }

        item { Spacer(Modifier.height(80.dp)) }
    }
}
