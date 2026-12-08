package com.audiplex.app.ui.meditations

import com.audiplex.app.ui.common.SearchFilter  // #7532
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Download
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.db.DownloadEntity
import com.audiplex.app.ui.common.ItemActionSheet
import com.audiplex.app.ui.common.ItemKind

/**
 * Meditations tab — the whole point of it is the single "Download all"
 * action (#839), which queues every meditation in one tap instead of
 * making Todd open ten books and tap download on each.
 */
@Composable
fun MeditationsTab(
    onMeditationClick: (Int) -> Unit,
    query: String = "",  // #7532: the Library search box trims the rows; Download all still means all
    viewModel: MeditationsViewModel = hiltViewModel()
) {
    val state by viewModel.uiState.collectAsState()
    val downloadStates by viewModel.downloadStates.collectAsState()
    // #5485: long-press a row for its file and a download.
    var pending by remember { mutableStateOf<BookSummary?>(null) }
    pending?.let { item ->
        ItemActionSheet(
            title = item.title,
            subtitle = null,
            kind = ItemKind.Book,
            isFavorited = false,
            onDismiss = { pending = null },
            onToggleFavorite = null,
            itemId = item.id
        )
    }
    // #9295: the view model outlives tab switches, so reload each time the tab opens.
    LaunchedEffect(Unit) { viewModel.refresh() }

    if (state.isLoading) {
        Column(
            modifier = Modifier.fillMaxSize(),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally
        ) { CircularProgressIndicator() }
        return
    }

    if (state.meditations.isEmpty() && state.sleepSounds.isEmpty()) {
        Column(
            modifier = Modifier.fillMaxSize().padding(32.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally
        ) {
            Text(
                state.error ?: "No meditations in the library yet.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        return
    }

    val downloadedCount = state.meditations.count {
        downloadStates[it.id] == DownloadEntity.Status.COMPLETED
    }
    val allDownloaded = state.meditations.isNotEmpty() && downloadedCount == state.meditations.size

    Column(modifier = Modifier.fillMaxSize()) {
        Column(modifier = Modifier.padding(16.dp)) {
            Button(
                onClick = { viewModel.downloadAll() },
                enabled = !state.isQueueing && !allDownloaded,
                modifier = Modifier.fillMaxWidth()
            ) {
                if (state.isQueueing) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        strokeWidth = 2.dp,
                        color = MaterialTheme.colorScheme.onPrimary
                    )
                    Text("  Queueing…")
                } else {
                    Icon(Icons.Default.Download, contentDescription = null)
                    Text(
                        if (allDownloaded) "  All ${state.meditations.size} downloaded"
                        else "  Download all ${state.meditations.size}"
                    )
                }
            }
            Text(
                text = "$downloadedCount of ${state.meditations.size} on this device",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 8.dp)
            )
            state.error?.let { message ->
                Text(
                    text = message,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.padding(top = 4.dp)
                )
            }
        }

        HorizontalDivider()

        val meditations = SearchFilter.books(state.meditations, query)  // #7532
        val sleepSounds = SearchFilter.books(state.sleepSounds, query)
        LazyColumn(modifier = Modifier.fillMaxSize()) {
            if (query.isNotBlank() && meditations.isEmpty() && sleepSounds.isEmpty()) {
                item(key = "no-match") {
                    Text(
                        text = "Nothing matches \"${query.trim()}\".",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(16.dp)
                    )
                }
            }
            items(meditations, key = { it.id }) { meditation ->
                MeditationRow(meditation, downloadStates[meditation.id], onMeditationClick) { pending = it }
            }
            // #5465: sleep sounds in their own section, below the meditations.
            if (sleepSounds.isNotEmpty()) {
                item(key = "sleep-sounds-header") {
                    Text(
                        text = "Sleep sounds",
                        style = MaterialTheme.typography.titleSmall,
                        color = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 20.dp, bottom = 4.dp)
                    )
                }
                items(sleepSounds, key = { it.id }) { sound ->
                    MeditationRow(sound, downloadStates[sound.id], onMeditationClick) { pending = it }
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun MeditationRow(
    meditation: BookSummary,
    downloadStatus: String?,
    onClick: (Int) -> Unit,
    onLongPress: (BookSummary) -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .combinedClickable(onClick = { onClick(meditation.id) }, onLongClick = { onLongPress(meditation) })
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = meditation.title,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis
            )
            Text(
                text = formatDuration(meditation.durationSeconds),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        when (downloadStatus) {
            DownloadEntity.Status.COMPLETED -> Icon(
                Icons.Default.CheckCircle,
                contentDescription = "Downloaded",
                tint = MaterialTheme.colorScheme.primary
            )
            DownloadEntity.Status.DOWNLOADING,
            DownloadEntity.Status.PENDING -> CircularProgressIndicator(
                modifier = Modifier.size(18.dp),
                strokeWidth = 2.dp
            )
            else -> {}
        }
    }
    HorizontalDivider()
}

private fun formatDuration(seconds: Double): String {
    val totalMinutes = (seconds / 60).toInt()
    return if (totalMinutes >= 60) {
        "${totalMinutes / 60}h ${totalMinutes % 60}m"
    } else {
        "$totalMinutes min"
    }
}
