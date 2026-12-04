package com.audiplex.app.ui.library

import android.os.SystemClock
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.FavoritesStore
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.api.AuthorSchema
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.data.api.SeriesSchema
import com.audiplex.app.data.download.CATEGORY_MEDITATION // #839
import com.audiplex.app.data.download.PlaybackPositionRepository
import com.audiplex.app.ui.pantheon.SHELF_BOOKS  // #7333
import com.audiplex.app.ui.pantheon.isPantheon  // #7333
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.stateIn
import com.audiplex.app.playback.PlaybackManager
import com.audiplex.app.data.download.DownloadRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import javax.inject.Inject
import com.audiplex.app.playback.BookIndexPrefetcher

enum class LibraryFilterMode { All, Favorites, ToRead, Recent, Authors, Series } // #10071

sealed class LibraryUiState {
    data object Loading : LibraryUiState()
    data class Success(
        val books: List<BookSummary>,
        val authors: List<AuthorSchema>,
        val series: List<SeriesSchema>,
        val inProgress: List<InProgressBook>,
        val filterAuthor: String? = null,
        val filterSeries: String? = null,
        val filterMode: LibraryFilterMode = LibraryFilterMode.All
    ) : LibraryUiState()
    data class Error(val message: String) : LibraryUiState()
    data object NoServer : LibraryUiState()
}

data class InProgressBook(
    val book: BookSummary,
    val progress: ProgressSchema
)

@HiltViewModel
class LibraryViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val settingsStore: SettingsStore,
    private val playbackPositionRepository: PlaybackPositionRepository,
    val favoritesStore: FavoritesStore,
    private val indexPrefetcher: BookIndexPrefetcher,  // #4217
    private val playbackManager: PlaybackManager,  // #7380
    private val downloadRepository: DownloadRepository,  // #7380 cached metadata offline
) : ViewModel() {

    private val _uiState = MutableStateFlow<LibraryUiState>(LibraryUiState.Loading)
    val uiState: StateFlow<LibraryUiState> = _uiState

    private val _isRefreshing = MutableStateFlow(false)
    val isRefreshing: StateFlow<Boolean> = _isRefreshing

    val favoritesByType = favoritesStore.byType

    init {
        viewModelScope.launch {
            settingsStore.serverUrl.distinctUntilChanged().collect { url ->
                if (url.isBlank()) {
                    _uiState.value = LibraryUiState.NoServer
                } else {
                    apiHolder.setBaseUrl(url)
                    loadLibrary()
                }
            }
        }
    }

    fun loadLibrary(
        filterAuthor: String? = null,
        filterSeries: String? = null,
        filterMode: LibraryFilterMode = LibraryFilterMode.All
    ) {
        viewModelScope.launch {
            _uiState.value = LibraryUiState.Loading
            doLoad(filterAuthor, filterSeries, filterMode)
        }
    }

    // #5421: elapsedRealtime counts deep sleep, so a phone locked overnight
    // still reloads on unlock (nanoTime would not).
    private val reloadGate = ReloadGate(now = { SystemClock.elapsedRealtime() })

    /**
     * #5421: called on every resume. Re-fetches the list without the Loading
     * flash and without a server scan, so a book added while the app sat in
     * the background shows up. Keeps the filters; on failure keeps the list.
     */
    fun reloadQuiet() {
        if (_isRefreshing.value || !reloadGate.shouldReloadOnResume()) return
        val current = _uiState.value
        if (current is LibraryUiState.Loading || current is LibraryUiState.NoServer) return
        val success = current as? LibraryUiState.Success
        viewModelScope.launch {
            doLoad(
                success?.filterAuthor, success?.filterSeries,
                success?.filterMode ?: LibraryFilterMode.All,
                quiet = true
            )
        }
    }

    private suspend fun doLoad(
        filterAuthor: String? = null,
        filterSeries: String? = null,
        filterMode: LibraryFilterMode = LibraryFilterMode.All,
        quiet: Boolean = false
    ) {
        val token = reloadGate.begin() // #5421
        var succeeded = false
        try {
            val api = apiHolder.api ?: run {
                val keepList = quiet && _uiState.value is LibraryUiState.Success
                if (reloadGate.isCurrent(token) && !keepList) _uiState.value = LibraryUiState.NoServer
                return
            }
            // Opportunistic offline→online flush: we have connectivity now, so
            // PUT any positions saved while offline. Runs in the background so
            // it never delays the library render.
            viewModelScope.launch {
                try { playbackPositionRepository.flushUnsynced() } catch (_: Exception) { }
            }
            // #839 — meditations are Books too, but they have their own tab.
            // Filter them out here so ten meditations don't get mixed into the
            // audiobook list (and out of in-progress, below, via allBooks).
            val books = api.getBooks(
                author = filterAuthor,
                series = filterSeries
            ).filterNot { it.category == CATEGORY_MEDITATION || it.isPantheon() } // #839 #7333
            // #7333: things we made live on the Pantheon side, not in Audiobooks.
            val authors = api.getAuthors(shelf = SHELF_BOOKS)
            val series = api.getSeries(shelf = SHELF_BOOKS)
            val progressList = try { api.getAllProgress() } catch (_: Exception) { emptyList() }

            val progressMap = progressList.associateBy { it.bookId }
            val allBooks = if (filterAuthor != null || filterSeries != null) {
                try {
                    // #839 — keep meditations out of "continue listening" too.
                    api.getBooks().filterNot { it.category == CATEGORY_MEDITATION || it.isPantheon() }  // #7333
                } catch (_: Exception) { books }
            } else books

            val inProgress = allBooks
                .mapNotNull { book ->
                    progressMap[book.id]?.let { progress ->
                        if (!progress.isFinished) InProgressBook(book, progress) else null
                    }
                }
                .sortedByDescending { it.progress.updatedAt }

            if (!reloadGate.isCurrent(token)) return // a newer load owns the screen
            indexPrefetcher.warm(inProgress.map { it.book.id })  // #4217 resume reads the index from disk
            // A quiet reload keeps the filter mode picked since it started.
            val mode = if (quiet) (_uiState.value as? LibraryUiState.Success)?.filterMode ?: filterMode
                else filterMode
            _uiState.value = LibraryUiState.Success(
                books = books,
                authors = authors,
                series = series,
                inProgress = inProgress,
                filterAuthor = filterAuthor,
                filterSeries = filterSeries,
                filterMode = mode
            )
            succeeded = true
            favoritesStore.refresh()
        } catch (e: Exception) {
            val keepList = quiet && _uiState.value is LibraryUiState.Success
            if (reloadGate.isCurrent(token) && !keepList) {
                _uiState.value = LibraryUiState.Error(e.message ?: "Failed to load library")
            }
        } finally {
            reloadGate.end(token, succeeded)
        }
    }

    fun refreshLibrary() {
        val current = _uiState.value as? LibraryUiState.Success
        viewModelScope.launch {
            _isRefreshing.value = true
            try {
                apiHolder.api?.scanLibrary()
            } catch (_: Exception) { }
            doLoad(current?.filterAuthor, current?.filterSeries, current?.filterMode ?: LibraryFilterMode.All)
            _isRefreshing.value = false
        }
    }

    fun clearFilter() {
        loadLibrary()
    }

    fun setFilterMode(mode: LibraryFilterMode) {
        val current = (_uiState.value as? LibraryUiState.Success) ?: return
        _uiState.value = current.copy(filterMode = mode)
    }

    fun toggleBookFavorite(bookId: Int) {
        viewModelScope.launch { favoritesStore.toggle("book", bookId.toString()) }
    }

    fun toggleBookToRead(bookId: Int) {
        viewModelScope.launch { favoritesStore.toggle("to_read", bookId.toString()) }
    }

    fun getBaseUrl(): String = apiHolder.baseUrl

    /** #7380: no-glasses mode, remembered across launches. */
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
                // like the detail screen: cached download metadata when the server can't be reached
                val book = try {
                    apiHolder.api?.getBook(bookId) ?: throw IllegalStateException("No server configured")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    downloadRepository.getCachedBookDetail(bookId) ?: throw e
                }
                val start = startSecondsFor(playbackPositionRepository.resolveStartPosition(bookId))
                playbackManager.play(book, apiHolder.baseUrl, start)
                onStarted()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // offline with no download: stay on the pager, the cover simply doesn't start
            }
        }
    }
}
