package com.audiplex.app.ui.pantheon

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.download.DownloadRepository
import com.audiplex.app.data.download.PlaybackPositionRepository
import com.audiplex.app.playback.PlaybackManager
import com.audiplex.app.ui.library.startSecondsFor
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import javax.inject.Inject

/** #7333: what the Pantheon side shows. */
sealed class PantheonUiState {
    data object Loading : PantheonUiState()
    data class Success(
        val collections: List<PantheonCollection>,
        val inProgress: List<BookSummary>,  // most recently listened first
    ) : PantheonUiState()
    data class Error(val message: String) : PantheonUiState()
}

/** #7333: loads the Pantheon shelf (everything we made) grouped by collection. */
@HiltViewModel
class PantheonViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val settingsStore: SettingsStore,  // #7380 the same no-glasses switch as the Books tab
    private val playbackPositionRepository: PlaybackPositionRepository,  // #7380
    private val playbackManager: PlaybackManager,  // #7380
    private val downloadRepository: DownloadRepository,  // #7380 cached metadata offline
) : ViewModel() {

    private val _uiState = MutableStateFlow<PantheonUiState>(PantheonUiState.Loading)
    val uiState: StateFlow<PantheonUiState> = _uiState

    private var loadJob: Job? = null

    init { load() }

    /**
     * [quiet] keeps the current list on screen (no spinner), and keeps it on a failure. A new load
     * cancels the one in flight, so an older response never overwrites a newer one.
     */
    fun load(quiet: Boolean = false) {
        loadJob?.cancel()
        loadJob = viewModelScope.launch {
            if (!quiet) _uiState.value = PantheonUiState.Loading
            try {
                val api = apiHolder.api ?: error("No server configured")
                val books = api.getBooks(shelf = SHELF_PANTHEON).filter { it.isPantheon() }
                val progress = try { api.getAllProgress() } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    null
                }
                val byId = books.associateBy { it.id }
                val inProgress = progress
                    ?.filter { !it.isFinished && it.bookId in byId }
                    ?.sortedByDescending { it.updatedAt }
                    ?.mapNotNull { byId[it.bookId] }
                    // Progress unreachable: keep the row we had (refreshed books), not an empty one.
                    ?: (_uiState.value as? PantheonUiState.Success)?.inProgress
                        ?.mapNotNull { byId[it.id] }.orEmpty()
                _uiState.value = PantheonUiState.Success(groupPantheon(books), inProgress)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                if (!(quiet && _uiState.value is PantheonUiState.Success)) {
                    _uiState.value = PantheonUiState.Error(e.message ?: "Failed to load")
                }
            }
        }
    }

    fun getBaseUrl(): String = apiHolder.baseUrl

    /** #7380: no-glasses mode, one switch for the Books tab and this shelf, remembered across launches. */
    val bigCoverMode: StateFlow<Boolean> = settingsStore.bigCoverMode
        .stateIn(viewModelScope, SharingStarted.Eagerly, false)

    fun setBigCoverMode(on: Boolean) {
        if (!on) playJob?.cancel()  // closing the pager must not be followed by the player opening
        viewModelScope.launch { settingsStore.setBigCoverMode(on) }
    }

    private var playJob: Job? = null

    /** #7380: a tap on a big cover plays that book from his saved spot (or the top), then [onStarted]. */
    fun playBook(bookId: Int, onStarted: () -> Unit) {
        playJob?.cancel()  // the latest tap wins
        playJob = viewModelScope.launch {
            try {
                val book = try {
                    apiHolder.api?.getBook(bookId) ?: throw IllegalStateException("No server configured")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    downloadRepository.getCachedBookDetail(bookId) ?: throw e
                }
                val resume = playbackPositionRepository.resolveStartPosition(bookId)
                playbackManager.play(book, apiHolder.baseUrl, startSecondsFor(resume), askSince = resume.askSince)
                onStarted()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // offline with no download: stay on the pager, the cover simply doesn't start
            }
        }
    }
}
