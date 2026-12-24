package com.audiplex.app.ui.detail

import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import com.audiplex.app.ui.common.SearchTopBar
import com.audiplex.app.ui.common.SearchFilter
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Book
import androidx.compose.material.icons.filled.Bookmark
import androidx.compose.material.icons.filled.BookmarkBorder
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import coil3.compose.AsyncImage
import com.audiplex.app.data.api.AudiplexApi
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.db.DownloadEntity
import com.audiplex.app.ui.youtube.YoutubeChannel  // #8513
import com.audiplex.app.ui.youtube.isYoutube  // #8513

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BookDetailScreen(
    bookId: Int,
    onBack: () -> Unit,
    onPlayerClick: () -> Unit,
    viewModel: BookDetailViewModel = hiltViewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val downloadState by viewModel.downloadState.collectAsState()
    val marks by viewModel.marks.collectAsState()  // #8514
    var searchQuery by rememberSaveable { mutableStateOf("") }  // #7532

    LaunchedEffect(bookId) {
        viewModel.loadBook(bookId)
    }

    Column(modifier = Modifier.fillMaxSize()) {
        SearchTopBar(  // #7532: search on every screen; Home + Settings come with it (#5396, #4221)
            // #8513: a YouTube channel shows its own name
            title = (uiState as? BookDetailUiState.Success)?.book?.takeIf { it.isYoutube() }?.title ?: "Book Details",
            searchQuery = searchQuery,
            onSearchQueryChange = { searchQuery = it },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            }
        )

        when (val state = uiState) {
            is BookDetailUiState.Loading -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
                }
            }

            is BookDetailUiState.Error -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text(
                        state.message,
                        color = MaterialTheme.colorScheme.error,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.padding(32.dp)
                    )
                }
            }

            is BookDetailUiState.Success -> if (state.book.isYoutube()) {  // #8513: episodes, newest first
                YoutubeChannel(
                    book = state.book,
                    query = searchQuery,
                    onPlayerClick = onPlayerClick,
                    download = {
                        DownloadSection(
                            book = state.book,
                            downloadState = downloadState,
                            onStartDownload = { viewModel.startDownload(state.book) },
                            onPauseDownload = { viewModel.pauseDownload() },
                            onResumeDownload = { viewModel.resumeDownload() },
                            onDeleteDownload = { viewModel.deleteDownload() }
                        )
                    }
                )
            } else {
                BookDetailContent(
                    book = state.book,
                    baseUrl = viewModel.getBaseUrl(),
                    marks = {
                        BookMarks(
                            favorite = "${state.book.id}" in marks["book"].orEmpty(),
                            wantToRead = "${state.book.id}" in marks["to_read"].orEmpty(),
                            onToggle = { viewModel.toggleMark(it, state.book.id) }
                        )
                    },
                    hasProgress = state.resume.hasProgress,
                    progressChapter = state.resume.chapterIndex.takeIf { state.resume.hasProgress },
                    downloadState = downloadState,
                    onPlay = {
                        if (state.resume.hasProgress && !state.resume.isFinished) {
                            viewModel.resume(state.book, state.resume, onPlayerClick)  // #8630 once it has started
                        } else {
                            viewModel.play(state.book)
                            onPlayerClick()
                        }
                    },
                    onPlayFromChapter = { index ->
                        viewModel.playFromChapter(state.book, index, state.resume)  // #7382 extra: undo needs the saved place
                        onPlayerClick()
                    },
                    onStartDownload = { viewModel.startDownload(state.book) },
                    onPauseDownload = { viewModel.pauseDownload() },
                    onResumeDownload = { viewModel.resumeDownload() },
                    onDeleteDownload = { viewModel.deleteDownload() },
                    chapterQuery = searchQuery  // #7532
                )
            }
        }
    }
}

/** #8514: the two marks that were only on a long press in the library. [onToggle] gets the list's name. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun BookMarks(favorite: Boolean, wantToRead: Boolean, onToggle: (String) -> Unit) {
    FlowRow(Modifier.padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        FilterChip(
            selected = favorite,
            onClick = { onToggle("book") },
            label = { Text("Favorite") },
            leadingIcon = { Icon(if (favorite) Icons.Default.Star else Icons.Default.StarBorder, contentDescription = null) }
        )
        FilterChip(
            selected = wantToRead,
            onClick = { onToggle("to_read") },
            label = { Text("Want to read") },
            leadingIcon = { Icon(if (wantToRead) Icons.Default.Bookmark else Icons.Default.BookmarkBorder, contentDescription = null) }
        )
    }
}

@Composable
private fun BookDetailContent(
    book: BookDetail,
    baseUrl: String,
    marks: @Composable () -> Unit,
    hasProgress: Boolean,
    progressChapter: Int?,
    downloadState: DownloadEntity?,
    onPlay: () -> Unit,
    onPlayFromChapter: (Int) -> Unit,
    onStartDownload: () -> Unit,
    onPauseDownload: () -> Unit,
    onResumeDownload: () -> Unit,
    onDeleteDownload: () -> Unit,
    chapterQuery: String = ""  // #7532
) {
    // #7532: chapters trimmed to the search, each keeping its index in the book
    val shownChapters = SearchFilter.indexed(book.chapters, chapterQuery) { listOf(it.title) }
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        verticalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        // Cover art + metadata header
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(16.dp)
            ) {
                // Cover art
                if (book.hasCover) {
                    AsyncImage(
                        model = AudiplexApi.coverUrl(baseUrl, book.id),
                        contentDescription = book.title,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .size(160.dp)
                            .clip(RoundedCornerShape(8.dp))
                    )
                } else {
                    Box(
                        modifier = Modifier
                            .size(160.dp)
                            .clip(RoundedCornerShape(8.dp)),
                        contentAlignment = Alignment.Center
                    ) {
                        Icon(
                            Icons.Default.Book,
                            contentDescription = null,
                            modifier = Modifier.size(64.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }

                Spacer(Modifier.width(16.dp))

                // Metadata
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = book.title,
                        style = MaterialTheme.typography.titleLarge
                    )
                    Spacer(Modifier.height(4.dp))
                    book.author?.let {
                        Text(
                            text = it,
                            style = MaterialTheme.typography.bodyLarge,
                            color = MaterialTheme.colorScheme.primary
                        )
                    }
                    book.narrator?.let {
                        Text(
                            text = "Narrated by $it",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    book.series?.let { series ->
                        val display = if (book.seriesSequence != null) "$series #${book.seriesSequence}" else series
                        Text(
                            text = display,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = formatDuration(book.durationSeconds),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }

        // Play button
        item {
            Button(
                onClick = onPlay,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp)
            ) {
                Icon(Icons.Default.PlayArrow, contentDescription = null)
                Spacer(Modifier.width(8.dp))
                Text(
                    if (hasProgress) "Resume${progressChapter?.let { " from Chapter ${it + 1}" } ?: ""}"
                    else "Play"
                )
            }
        }

        item { marks() }  // #8514

        // Download section
        item {
            DownloadSection(
                book = book,
                downloadState = downloadState,
                onStartDownload = onStartDownload,
                onPauseDownload = onPauseDownload,
                onResumeDownload = onResumeDownload,
                onDeleteDownload = onDeleteDownload,
                modifier = Modifier.padding(horizontal = 16.dp)
            )
        }

        // Chapters
        if (book.chapters.isNotEmpty()) {
            item {
                Text(
                    if (chapterQuery.isBlank()) "Chapters (${book.chapters.size})"
                    else "Chapters (${shownChapters.size} of ${book.chapters.size})",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp)
                )
            }

            itemsIndexed(shownChapters, key = { _, it -> it.index }) { pos, (index, chapter) ->
                // #7382: where the finger went down; a touch in the edge band is a back swipe, not a tap
                var downX by remember { mutableFloatStateOf(Float.NaN) }  // NaN = no touch seen (TalkBack click): never edge
                var rowWidth by remember { mutableFloatStateOf(0f) }
                val edgePx = with(LocalDensity.current) { ChapterTapGuard.EDGE_DP.dp.toPx() }
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .onSizeChanged { rowWidth = it.width.toFloat() }
                        .pointerInput(Unit) {
                            awaitEachGesture {
                                downX = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial).position.x
                                waitForUpOrCancellation(PointerEventPass.Final)  // after clickable has read it
                                downX = Float.NaN  // a later TalkBack/keyboard click must not reuse this touch
                            }
                        }
                        .clickable {
                            if (!ChapterTapGuard.inEdgeBand(downX, rowWidth, edgePx)) onPlayFromChapter(index)
                        }
                        .padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = chapter.title,
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = formatDuration(chapter.startSeconds),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                if (pos < shownChapters.size - 1) {
                    HorizontalDivider(
                        modifier = Modifier.padding(horizontal = 16.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant
                    )
                }
            }
        }

        // Bottom spacing
        item { Spacer(Modifier.height(80.dp)) }
    }
}

@Composable
private fun DownloadSection(
    book: BookDetail,
    downloadState: DownloadEntity?,
    onStartDownload: () -> Unit,
    onPauseDownload: () -> Unit,
    onResumeDownload: () -> Unit,
    onDeleteDownload: () -> Unit,
    modifier: Modifier = Modifier
) {
    val status = downloadState?.status
    Column(modifier = modifier.fillMaxWidth()) {
        when (status) {
            null -> {
                OutlinedButton(
                    onClick = onStartDownload,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Icon(Icons.Default.Download, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text("Download · ${formatFileSize(book.fileSize)}")
                }
            }

            DownloadEntity.Status.PENDING, DownloadEntity.Status.DOWNLOADING -> {
                val progress = if ((downloadState.fileSize) > 0) {
                    downloadState.downloadedBytes.toFloat() / downloadState.fileSize.toFloat()
                } else 0f
                LinearProgressIndicator(
                    progress = { progress },
                    modifier = Modifier.fillMaxWidth()
                )
                Spacer(Modifier.height(4.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        "${(progress * 100).toInt()}% · ${formatFileSize(downloadState.downloadedBytes)} / ${formatFileSize(downloadState.fileSize)}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    IconButton(onClick = onPauseDownload) {
                        Icon(Icons.Default.Pause, contentDescription = "Pause download")
                    }
                }
            }

            DownloadEntity.Status.PAUSED -> {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    OutlinedButton(
                        onClick = onResumeDownload,
                        modifier = Modifier.weight(1f)
                    ) { Text("Resume") }
                    OutlinedButton(
                        onClick = onDeleteDownload,
                        modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.outlinedButtonColors(
                            contentColor = MaterialTheme.colorScheme.error
                        )
                    ) { Text("Cancel") }
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    "Paused · ${formatFileSize(downloadState.downloadedBytes)} / ${formatFileSize(downloadState.fileSize)}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }

            DownloadEntity.Status.COMPLETED -> {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(
                            Icons.Default.CheckCircle,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.size(20.dp)
                        )
                        Spacer(Modifier.width(8.dp))
                        Text(
                            "Downloaded · ${formatFileSize(downloadState.fileSize)}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.primary
                        )
                    }
                    TextButton(onClick = onDeleteDownload) {
                        Text("Remove", color = MaterialTheme.colorScheme.error)
                    }
                }
            }

            DownloadEntity.Status.FAILED -> {
                OutlinedButton(
                    onClick = onResumeDownload,
                    modifier = Modifier.fillMaxWidth()
                ) { Text("Retry Download") }
                downloadState.errorMessage?.let { msg ->
                    Spacer(Modifier.height(4.dp))
                    Text(
                        msg,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error
                    )
                }
            }
        }
    }
}

private fun formatFileSize(bytes: Long): String {
    val gb = bytes / (1024.0 * 1024.0 * 1024.0)
    if (gb >= 1.0) return "%.1f GB".format(gb)
    val mb = bytes / (1024.0 * 1024.0)
    return "%.0f MB".format(mb)
}

private fun formatDuration(seconds: Double): String {
    val totalSeconds = seconds.toLong()
    val hours = totalSeconds / 3600
    val minutes = (totalSeconds % 3600) / 60
    val secs = totalSeconds % 60
    return if (hours > 0) {
        "%d:%02d:%02d".format(hours, minutes, secs)
    } else {
        "%d:%02d".format(minutes, secs)
    }
}
