package com.audiplex.app.ui.music

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Inventory2
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.ui.common.SearchTopBar

/** #7295: the Music app's Buckets tab: the DJ's themed song pools. Tap one to open it. */
@Composable
fun BucketsTab(
    query: String,
    onBucketClick: (String) -> Unit,
    viewModel: BucketsViewModel = hiltViewModel()
) {
    val buckets by viewModel.buckets.collectAsState()
    var creating by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { viewModel.load() }

    LazyColumn(
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { creating = true }
                    .padding(vertical = 12.dp, horizontal = 8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Icon(Icons.Default.Add, contentDescription = null, tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(24.dp))
                Spacer(Modifier.size(16.dp))
                Text("New bucket", style = MaterialTheme.typography.bodyLarge)
            }
        }
        val list = buckets?.filter { it.name.contains(query, ignoreCase = true) }
        when {
            list == null -> item {
                Text("Loading buckets…", style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(vertical = 24.dp, horizontal = 8.dp))
            }
            list.isEmpty() -> item {
                Text(
                    "No buckets yet. A bucket is a themed pool of songs the DJ plays from; add songs from any album, artist, folder or song.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(vertical = 24.dp, horizontal = 8.dp)
                )
            }
            else -> itemsIndexed(list, key = { _, b -> b.name }) { _, b ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onBucketClick(b.name) }
                        .padding(vertical = 12.dp, horizontal = 8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(Icons.Default.Inventory2, contentDescription = null,
                        tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(24.dp))
                    Spacer(Modifier.size(16.dp))
                    Column(modifier = Modifier.weight(1f)) {
                        Text(b.name, style = MaterialTheme.typography.bodyLarge)
                        Text(
                            listOfNotNull("${b.trackCount} tracks", b.description?.takeIf { it.isNotBlank() })
                                .joinToString(" · "),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                }
            }
        }
    }

    if (creating) {
        NewBucketDialog(
            onDismiss = { creating = false },
            onConfirm = { name, description ->
                creating = false
                viewModel.create(name, description, onCreated = onBucketClick)
            }
        )
    }
}

@Composable
private fun NewBucketDialog(onDismiss: () -> Unit, onConfirm: (String, String) -> Unit) {
    var name by remember { mutableStateOf("") }
    var description by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("New bucket") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = name, onValueChange = { name = it }, singleLine = true,
                    label = { Text("Name") }, modifier = Modifier.fillMaxWidth()
                )
                OutlinedTextField(
                    value = description, onValueChange = { description = it },
                    label = { Text("What it's for (optional)") }, modifier = Modifier.fillMaxWidth()
                )
            }
        },
        confirmButton = {
            TextButton(onClick = { if (name.isNotBlank()) onConfirm(name.trim(), description.trim()) }) {
                Text("Create")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

/** #7295: one bucket: play or shuffle it, describe it, drop songs, delete it. */
@Composable
fun BucketDetailScreen(
    name: String,
    onBack: () -> Unit,
    onPlayerClick: () -> Unit,
    viewModel: BucketDetailViewModel = hiltViewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val message by viewModel.message.collectAsState()
    var searchQuery by rememberSaveable { mutableStateOf("") }
    var describing by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var pendingRemove by remember { mutableStateOf<com.audiplex.app.data.api.BucketTrackRow?>(null) }  // #7295 review

    LaunchedEffect(name) { viewModel.load(name) }

    Column(modifier = Modifier.fillMaxSize()) {
        SearchTopBar(
            title = name,
            searchQuery = searchQuery,
            onSearchQueryChange = { searchQuery = it },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            }
        )
        when (val state = uiState) {
            is BucketDetailUiState.Loading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
            }
            is BucketDetailUiState.Error -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(state.message, color = MaterialTheme.colorScheme.error,
                    textAlign = TextAlign.Center, modifier = Modifier.padding(32.dp))
            }
            is BucketDetailUiState.Success -> {
                val tracks = state.bucket.tracks
                val shown = tracks.filter { it.title.contains(searchQuery, ignoreCase = true) }
                LazyColumn(contentPadding = PaddingValues(16.dp)) {
                    item {
                        Column(Modifier.padding(bottom = 8.dp)) {
                            state.bucket.description?.takeIf { it.isNotBlank() }?.let {
                                Text(it, style = MaterialTheme.typography.bodyMedium)
                            }
                            Text(
                                "${tracks.size} tracks",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            message?.let {
                                Text(it, style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.error,
                                    modifier = Modifier.padding(top = 4.dp))
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                TextButton(onClick = { if (viewModel.play(state)) onPlayerClick() }) { Text("Play") }
                                TextButton(onClick = { if (viewModel.play(state, shuffle = true)) onPlayerClick() }) { Text("Shuffle") }
                                TextButton(onClick = { describing = true }) { Text("Describe") }
                                TextButton(onClick = { confirmDelete = true }) {
                                    Text("Delete", color = MaterialTheme.colorScheme.error)
                                }
                            }
                        }
                    }
                    if (shown.isEmpty()) {
                        item {
                            Text(
                                if (tracks.isEmpty()) "No songs yet. Add some from an album, artist, folder or song."
                                else "No songs match.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(vertical = 24.dp)
                            )
                        }
                    }
                    itemsIndexed(shown, key = { _, t -> t.trackId }) { _, t ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable(enabled = !t.missing) {
                                    if (viewModel.play(state, startIndex = tracks.indexOf(t))) onPlayerClick()
                                }
                                .padding(vertical = 4.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(t.title, style = MaterialTheme.typography.bodyLarge,
                                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(
                                    if (t.missing) "not in library" else (t.artistName ?: ""),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1, overflow = TextOverflow.Ellipsis
                                )
                            }
                            IconButton(onClick = { pendingRemove = t }) {  // #7295 review: asks first
                                Icon(Icons.Default.Close, contentDescription = "Remove from bucket")
                            }
                        }
                    }
                }

                if (describing) {
                    var text by remember { mutableStateOf(state.bucket.description.orEmpty()) }
                    AlertDialog(
                        onDismissRequest = { describing = false },
                        title = { Text("What this bucket is for") },
                        text = {
                            OutlinedTextField(value = text, onValueChange = { text = it },
                                modifier = Modifier.fillMaxWidth())
                        },
                        confirmButton = {
                            TextButton(onClick = {
                                if (text.isNotBlank()) viewModel.describe(name, text.trim())
                                describing = false
                            }) { Text("Save") }
                        },
                        dismissButton = { TextButton(onClick = { describing = false }) { Text("Cancel") } }
                    )
                }
                pendingRemove?.let { t ->
                    AlertDialog(
                        onDismissRequest = { pendingRemove = null },
                        title = { Text("Remove \"${t.title}\" from \"$name\"?") },
                        text = { Text("It stays in your library.") },
                        confirmButton = {
                            TextButton(onClick = {
                                pendingRemove = null
                                viewModel.removeTrack(name, t.trackId)
                            }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
                        },
                        dismissButton = { TextButton(onClick = { pendingRemove = null }) { Text("Cancel") } }
                    )
                }
                if (confirmDelete) {
                    AlertDialog(
                        onDismissRequest = { confirmDelete = false },
                        title = { Text("Delete \"$name\"?") },
                        text = { Text("The songs stay in your library.") },
                        confirmButton = {
                            TextButton(onClick = {
                                confirmDelete = false
                                viewModel.delete(name, onDeleted = onBack)
                            }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
                        },
                        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } }
                    )
                }
            }
        }
    }
}
