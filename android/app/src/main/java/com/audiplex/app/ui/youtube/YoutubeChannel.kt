package com.audiplex.app.ui.youtube

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.playback.EpisodeLog
import com.audiplex.app.playback.EpisodeLogState
import com.audiplex.app.playback.PlaybackManager
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import java.time.LocalDate
import javax.inject.Inject

@HiltViewModel
class YoutubeChannelViewModel @Inject constructor(
    private val youtubePlay: YoutubePlay,
    private val episodeLog: EpisodeLog,
    playbackManager: PlaybackManager,
) : ViewModel() {
    val log: StateFlow<EpisodeLogState> = episodeLog.state

    private val _saved = MutableStateFlow<SavedPlace?>(null)
    val saved: StateFlow<SavedPlace?> = _saved

    /** The key of the episode sounding now, or null. */
    val playingKey: StateFlow<String?> = combine(
        playbackManager.currentBook, playbackManager.currentChapterIndex, playbackManager.isPlaying,
    ) { book, index, playing ->
        if (!playing || book == null || !book.isYoutube()) null
        else book.chapters.getOrNull(index)?.let { YoutubeLists.key(book.title, it.title) }
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), null)

    init { episodeLog.start() }

    fun load(bookId: Int) {
        viewModelScope.launch { _saved.value = youtubePlay.savedPlace(bookId) }
    }

    fun playChannel(book: BookDetail, onStarted: () -> Unit) {
        viewModelScope.launch { if (youtubePlay.playChannel(book)) onStarted() }
    }

    fun playEpisode(book: BookDetail, episodes: List<Episode>, episode: Episode) =
        youtubePlay.playEpisode(book, episodes, episode)
}

/**
 * #8513: what the book screen shows for a YouTube channel (or the all-channels mix): its episodes,
 * newest first. It sits inside the book screen so every way in, search included, lands here and
 * never on the plain Play button that would start at the oldest episode.
 */
@Composable
fun YoutubeChannel(
    book: BookDetail,
    query: String,
    onPlayerClick: () -> Unit,
    download: @Composable () -> Unit,
    viewModel: YoutubeChannelViewModel = hiltViewModel(),
) {
    val log by viewModel.log.collectAsState()
    val saved by viewModel.saved.collectAsState()
    val playingKey by viewModel.playingKey.collectAsState()
    val episodes = remember(book) { YoutubeLists.episodes(book) }
    LaunchedEffect(book.id) { viewModel.load(book.id) }

    YoutubeChannelContent(
        book = book,
        episodes = episodes,
        log = log,
        saved = saved,
        playingKey = playingKey,
        query = query,
        today = LocalDate.now(),
        onPlay = { viewModel.playChannel(book, onPlayerClick) },
        onPlayEpisode = {
            viewModel.playEpisode(book, episodes, it)
            onPlayerClick()
        },
        download = download,
    )
}

/** The screen without its view model, so a layout test can draw it. */
@Composable
fun YoutubeChannelContent(
    book: BookDetail,
    episodes: List<Episode>,
    log: EpisodeLogState,
    saved: SavedPlace?,
    playingKey: String?,
    query: String,
    today: LocalDate,
    onPlay: () -> Unit,
    onPlayEpisode: (Episode) -> Unit,
    download: @Composable () -> Unit,
) {
    val isMix = book.title == YOUTUBE_MIX_TITLE
    var showClips by rememberSaveable { mutableStateOf(false) }
    val (clips, full) = remember(episodes) { episodes.partition { it.isClip } }
    val searching = query.isNotBlank()
    // a search looks through both, whichever side is showing
    val shown = if (searching) YoutubeLists.search(episodes, query) else if (showClips) clips else full
    val start = YoutubeLists.startFor(book.id, episodes, log, saved)

    LazyColumn(Modifier.fillMaxSize()) {
        if (start != null) {
            item(key = "play") {
                Column(Modifier.padding(16.dp)) {
                    Button(onClick = onPlay, modifier = Modifier.fillMaxWidth()) {
                        Icon(Icons.Default.PlayArrow, contentDescription = null)
                        Spacer(Modifier.width(8.dp))
                        Text(
                            when {
                                start.offset > 0 -> "Resume"
                                log.spots[start.episode.key]?.heard == true -> "Play the newest"
                                else -> "Play the newest unheard"
                            }
                        )
                    }
                    Text(
                        "${YoutubeLists.dayLabel(start.episode.day, today)}: ${start.episode.title}",
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                    Text(
                        if (isMix) "After it, the next older one you haven't heard plays." else "After it, the next newer one you haven't heard plays.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    // the mix is every channel's audio over again, far too big to download
                    if (!isMix) {
                        Spacer(Modifier.height(8.dp))
                        download()
                    }
                }
            }
        }
        if (clips.isNotEmpty() && !searching) {
            item(key = "kinds") {
                Row(
                    Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 16.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    FilterChip(selected = !showClips, onClick = { showClips = false }, label = { Text("Episodes (${full.size})") })
                    FilterChip(selected = showClips, onClick = { showClips = true }, label = { Text("Clips (${clips.size})") })
                }
            }
        }
        if (shown.isEmpty()) {
            item(key = "none") {
                Text(
                    if (searching) "Nothing matches \"${query.trim()}\"." else "No episodes here yet.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(16.dp),
                )
            }
        }
        items(shown, key = { it.position }) { episode ->
            YoutubeEpisodeRow(
                episode = episode,
                spot = log.spots[episode.key],
                today = today,
                showChannel = isMix,
                isPlaying = episode.key == playingKey,
                onPlay = { onPlayEpisode(episode) },
            )
        }
        item(key = "bottom") { Spacer(Modifier.height(80.dp)) }
    }
}
