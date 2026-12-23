package com.audiplex.app.ui.youtube

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.playback.EpisodeLog
import com.audiplex.app.playback.EpisodeLogState
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import javax.inject.Inject

data class YoutubeUiState(
    val mix: BookSummary? = null,
    val channels: List<BookSummary> = emptyList(),
    /** Every channel's episodes, newest first, read from the mix. */
    val episodes: List<Episode> = emptyList(),
    val isLoading: Boolean = true,
    /** What to say when the list is empty. */
    val emptyReason: String = "",
    val error: String? = null,
    /** The book whose Play was tapped and hasn't started yet. */
    val starting: Int? = null,
)

@HiltViewModel
class YoutubeViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val settingsStore: SettingsStore,
    private val youtubePlay: YoutubePlay,
    private val episodeLog: EpisodeLog,
) : ViewModel() {

    private val _uiState = MutableStateFlow(YoutubeUiState())
    val uiState: StateFlow<YoutubeUiState> = _uiState

    val log: StateFlow<EpisodeLogState> = episodeLog.state

    private var loadJob: Job? = null
    private var playJob: Job? = null

    init { episodeLog.start() }

    fun getBaseUrl(): String = apiHolder.baseUrl

    /** Each time the tab opens, and on pull-to-refresh. A list already showing stays up meanwhile. */
    fun refresh() {
        loadJob?.cancel()
        loadJob = viewModelScope.launch {
            _uiState.value = _uiState.value.let { it.copy(isLoading = it.channels.isEmpty(), error = null) }
            try {
                val api = apiHolder.api ?: throw IllegalStateException("No server configured")
                // an older server ignores ?shelf= and sends every book
                val books = api.getBooks(shelf = SHELF_YOUTUBE).filter { it.isYoutube() }
                val (mixes, channels) = books.partition { it.title == YOUTUBE_MIX_TITLE }
                val mix = mixes.firstOrNull()
                var error: String? = null
                val episodes = try {
                    mix?.let { api.getBook(it.id) }
                        ?.let { withContext(Dispatchers.Default) { YoutubeLists.episodes(it) } }.orEmpty()  // thousands of titles
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    error = "Couldn't read the episode dates, so channels are in A to Z order. Pull down to try again."
                    emptyList()
                }
                _uiState.value = _uiState.value.copy(
                    mix = mix, channels = channels, episodes = episodes, isLoading = false,
                    emptyReason = YoutubeLists.emptyReason(settingsStore.username.first()), error = error,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _uiState.value = _uiState.value.copy(
                    isLoading = false, error = "Couldn't load your YouTube channels. ${e.message.orEmpty()}".trim(),
                )
            }
        }
    }

    /** Plain Play on a channel or the mix. */
    fun playChannel(bookId: Int, onStarted: () -> Unit) = start(bookId, onStarted) { youtubePlay.playChannel(it) }

    /** An episode found by search plays inside its own channel, so the channel remembers it. */
    fun playFound(episode: Episode, onStarted: () -> Unit) {
        val state = _uiState.value
        val bookId = (state.channels.firstOrNull { it.title == episode.channel } ?: state.mix)?.id ?: return
        start(bookId, onStarted) { book ->
            val episodes = YoutubeLists.episodes(book)
            val found = episodes.firstOrNull { it.key == episode.key }
            if (found != null) youtubePlay.playEpisode(book, episodes, found)
            found != null
        }
    }

    private fun start(bookId: Int, onStarted: () -> Unit, play: suspend (BookDetail) -> Boolean) {
        playJob?.cancel()  // the latest tap wins
        playJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(starting = bookId, error = null)
            var problem: String? = null
            try {
                val book = apiHolder.api?.getBook(bookId) ?: throw IllegalStateException("No server configured")
                if (!play(book)) problem = "That one isn't on the server any more. Pull down to refresh."
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                problem = "Couldn't reach the music server, so nothing started."
            }
            _uiState.value = _uiState.value.copy(starting = null, error = problem)
            if (problem == null) onStarted()
        }
    }
}
