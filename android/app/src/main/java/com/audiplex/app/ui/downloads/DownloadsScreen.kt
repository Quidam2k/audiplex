package com.audiplex.app.ui.downloads

import androidx.compose.runtime.saveable.rememberSaveable
import com.audiplex.app.ui.common.SearchTopBar
import com.audiplex.app.ui.common.SearchFilter
import androidx.compose.foundation.clickable  // #7477
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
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
import com.audiplex.app.data.db.DownloadEntity

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DownloadsScreen(
    onBack: () -> Unit,
    onBookClick: (Int) -> Unit,  // #7477
    viewModel: DownloadsViewModel = hiltViewModel()
) {
    val downloads by viewModel.downloads.collectAsState()
    val totalStorage by viewModel.totalStorageUsed.collectAsState()
    var showDeleteAllDialog by remember { mutableStateOf(false) }
    var searchQuery by rememberSaveable { mutableStateOf("") }  // #7532

    Column(modifier = Modifier.fillMaxSize()) {
        SearchTopBar(  // #7532: search on every screen; Home + Settings come with it (#5396, #4221)
            title = "Downloads",
            searchQuery = searchQuery,
            onSearchQueryChange = { searchQuery = it },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            }
        )

        if (downloads.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    "No downloads",
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        } else {
            // #7532: rows keyed by book id, so a delete still hits the row it shows
            val shown = downloads.filter { SearchFilter.matches(searchQuery, it.title, it.author) }
            LazyColumn(modifier = Modifier.fillMaxSize()) {
                item {
                    Column(modifier = Modifier.padding(16.dp)) {
                        Text(
                            "Storage used: ${formatFileSize(totalStorage)}",
                            style = MaterialTheme.typography.titleMedium
                        )
                        Spacer(Modifier.height(8.dp))
                        OutlinedButton(
                            onClick = { showDeleteAllDialog = true },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text("Delete All Downloads", color = MaterialTheme.colorScheme.error)
                        }
                    }
                    HorizontalDivider()
                }

                if (shown.isEmpty()) item {
                    Text(
                        "Nothing matches \"${searchQuery.trim()}\".",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(16.dp)
                    )
                }
                items(shown, key = { it.bookId }) { download ->
                    DownloadRow(
                        download = download,
                        onOpen = DownloadsTap.target(download)?.let { id -> { onBookClick(id) } },  // #7477
                        onDelete = { viewModel.deleteDownload(download.bookId) }
                    )
                    HorizontalDivider(modifier = Modifier.padding(horizontal = 16.dp))
                }

                item { Spacer(Modifier.height(16.dp)) }
            }
        }
    }

    if (showDeleteAllDialog) {
        AlertDialog(
            onDismissRequest = { showDeleteAllDialog = false },
            title = { Text("Delete all downloads?") },
            text = { Text("This will remove all downloaded audiobooks (${formatFileSize(totalStorage)}) from your device.") },
            confirmButton = {
                TextButton(onClick = {
                    viewModel.deleteAll()
                    showDeleteAllDialog = false
                }) {
                    Text("Delete All", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { showDeleteAllDialog = false }) {
                    Text("Cancel")
                }
            }
        )
    }
}

@Composable
private fun DownloadRow(
    download: DownloadEntity,
    onOpen: (() -> Unit)?,  // #7477: null = not finished, nothing to open
    onDelete: () -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .then(if (onOpen != null) Modifier.clickable(onClick = onOpen) else Modifier)  // #7477
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                download.title,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            download.author?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
            Text(
                "${statusLabel(download.status)} · ${formatFileSize(download.fileSize)}",
                style = MaterialTheme.typography.bodySmall,
                color = when (download.status) {
                    DownloadEntity.Status.COMPLETED -> MaterialTheme.colorScheme.primary
                    DownloadEntity.Status.FAILED -> MaterialTheme.colorScheme.error
                    else -> MaterialTheme.colorScheme.onSurfaceVariant
                }
            )
        }
        IconButton(onClick = onDelete) {
            Icon(
                Icons.Default.Delete,
                contentDescription = "Delete download",
                tint = MaterialTheme.colorScheme.error
            )
        }
    }
}

/** #7477: a finished download opens its book page, which loads from the download's saved
 *  metadata and plays the local file with no server (BookDetailViewModel.loadBook). */
internal object DownloadsTap {
    fun target(download: DownloadEntity): Int? =
        download.bookId.takeIf { download.status == DownloadEntity.Status.COMPLETED }
}

private fun statusLabel(status: String): String = when (status) {
    DownloadEntity.Status.PENDING -> "Pending"
    DownloadEntity.Status.DOWNLOADING -> "Downloading"
    DownloadEntity.Status.PAUSED -> "Paused"
    DownloadEntity.Status.COMPLETED -> "Downloaded"
    DownloadEntity.Status.FAILED -> "Failed"
    else -> status
}

private fun formatFileSize(bytes: Long): String {
    val gb = bytes / (1024.0 * 1024.0 * 1024.0)
    if (gb >= 1.0) return "%.1f GB".format(gb)
    val mb = bytes / (1024.0 * 1024.0)
    return "%.0f MB".format(mb)
}
