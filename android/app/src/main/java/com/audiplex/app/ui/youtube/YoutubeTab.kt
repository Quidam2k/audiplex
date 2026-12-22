package com.audiplex.app.ui.youtube

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.playback.EpisodeLogState
import com.audiplex.app.ui.common.ItemActionSheet
import com.audiplex.app.ui.common.ItemKind
import com.audiplex.app.ui.common.SearchFilter
import java.time.LocalDate

/**
 * #8513: the YouTube tab, every channel we follow as audio (Todd msgs 74272, 74277, 81575).
 * Built like the Meditations tab. The search box finds channels and single episodes.
 */
@Composable
fun YoutubeTab(
    query: String,
    onChannelClick: (Int) -> Unit,
    onPlayerClick: () -> Unit,
    viewModel: YoutubeViewModel = hiltViewModel(),
) {
    val state by viewModel.uiState.collectAsState()
    val log by viewModel.log.collectAsState()
    // Long-press a channel for its file and a download, as on Meditations.
    var pending by remember { mutableStateOf<BookSummary?>(null) }
    pending?.let { book ->
        ItemActionSheet(
            title = book.title,
            subtitle = null,
            kind = ItemKind.Book,
            isFavorited = false,
            onDismiss = { pending = null },
            onToggleFavorite = null,
            itemId = book.id,
        )
    }
    // the view model outlives tab switches, so reload each time the tab opens
    LaunchedEffect(Unit) { viewModel.refresh() }

    YoutubeTabContent(
        state = state,
        log = log,
        query = query,
        baseUrl = viewModel.getBaseUrl(),
        today = LocalDate.now(),
        onChannelClick = onChannelClick,
        onPlayChannel = { viewModel.playChannel(it, onPlayerClick) },
        onPlayEpisode = { viewModel.playFound(it, onPlayerClick) },
        onLongPress = { pending = it },
    )
}

/** The tab without its view model, so a layout test can draw it. */
@Composable
fun YoutubeTabContent(
    state: YoutubeUiState,
    log: EpisodeLogState,
    query: String,
    baseUrl: String,
    today: LocalDate,
    onChannelClick: (Int) -> Unit,
    onPlayChannel: (Int) -> Unit,
    onPlayEpisode: (Episode) -> Unit,
    onLongPress: (BookSummary) -> Unit,
) {
    if (state.isLoading || (state.channels.isEmpty() && state.mix == null)) {
        // a LazyColumn, so pull-to-refresh still works on an empty tab
        LazyColumn(Modifier.fillMaxSize()) {
            item {
                Column(Modifier.fillMaxWidth().padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    if (state.isLoading) CircularProgressIndicator()
                    else Text(
                        state.error ?: state.emptyReason,
                        style = MaterialTheme.typography.bodyLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                    )
                }
            }
        }
        return
    }

    val searching = query.isNotBlank()
    val rows = remember(state.channels, state.episodes, log) { YoutubeLists.channelRows(state.channels, state.episodes, log) }
    val shownRows = if (searching) rows.filter { SearchFilter.matches(query, it.book.title) } else rows
    val found = remember(state.episodes, query) { if (query.isBlank()) emptyList() else YoutubeLists.search(state.episodes, query) }

    LazyColumn(Modifier.fillMaxSize()) {
        state.error?.let { message ->
            item(key = "error") {
                Text(
                    message,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.padding(16.dp),
                )
            }
        }
        val mix = state.mix
        if (!searching && mix != null) {
            item(key = "mix") { MixCard(mix, state, onChannelClick, onPlayChannel) }
        }
        if (searching && shownRows.isEmpty() && found.isEmpty()) {
            item(key = "no-match") {
                Text(
                    "Nothing matches \"${query.trim()}\".",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(16.dp),
                )
            }
        }
        items(shownRows, key = { "c:${it.book.id}" }) { row ->
            YoutubeChannelRow(
                row = row,
                baseUrl = baseUrl,
                today = today,
                starting = state.starting == row.book.id,
                onOpen = { onChannelClick(row.book.id) },
                onPlay = { onPlayChannel(row.book.id) },
                onLongPress = { onLongPress(row.book) },
            )
        }
        if (found.isNotEmpty()) {
            item(key = "found-header") {
                Text(
                    if (found.size == 1) "1 episode" else "${found.size} episodes",
                    style = MaterialTheme.typography.titleSmall,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 20.dp, bottom = 4.dp),
                )
            }
            items(found, key = { "e:${it.position}" }) { episode ->
                YoutubeEpisodeRow(
                    episode = episode,
                    spot = log.spots[episode.key],
                    today = today,
                    showChannel = true,
                    isPlaying = false,
                    onPlay = { onPlayEpisode(episode) },
                )
            }
        }
    }
}

@Composable
private fun MixCard(mix: BookSummary, state: YoutubeUiState, onOpen: (Int) -> Unit, onPlay: (Int) -> Unit) {
    Card(onClick = { onOpen(mix.id) }, modifier = Modifier.fillMaxWidth().padding(12.dp)) {
        Row(
            Modifier.padding(start = 16.dp, end = 4.dp, top = 12.dp, bottom = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text(mix.title, style = MaterialTheme.typography.titleMedium)
                Text(
                    "Full episodes from all ${state.channels.size} channels, one after the next",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            PlayButton("Play ${mix.title}", state.starting == mix.id) { onPlay(mix.id) }
        }
    }
}
