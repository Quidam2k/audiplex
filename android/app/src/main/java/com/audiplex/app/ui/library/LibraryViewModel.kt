package com.audiplex.app.ui.library

import android.os.SystemClock
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.FavoritesStore
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.SpokenShelf  // #8514
import com.audiplex.app.data.SpokenStore  // #8514
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.data.download.CATEGORY_MEDITATION // #839
import com.audiplex.app.data.download.PlaybackPositionRepository
import com.audiplex.app.ui.pantheon.SHELF_BOOKS  // #7333
import com.audiplex.app.ui.pantheon.isPantheon  // #7333
import com.audiplex.app.ui.youtube.SHELF_YOUTUBE  // #8513
import com.audiplex.app.ui.youtube.YOUTUBE_LABEL  // #8513
import com.audiplex.app.ui.youtube.YoutubePlay  // #8513
import com.audiplex.app.ui.youtube.isYoutube  // #8513
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import com.audiplex.app.playback.ClientLogReporter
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
        val progress: List<ProgressSchema> = emptyList(),
        val filterMode: LibraryFilterMode = LibraryFilterMode.All,
        // these three are filled in as their shelves arrive
        val youtube: List<BookSummary> = emptyList(),  // #8513 its own tab; here only for the ones he starred
        val spoken: SpokenShelf = SpokenShelf(),  // #8514 its own tab; here for Favorites and the Authors signposts
        val inProgress: List<InProgressBook> = emptyList(),
    ) : LibraryUiState()
    data class Error(val message: String) : LibraryUiState()
    data object NoServer : LibraryUiState()
}

data class InProgressBook(
    val book: BookSummary,
    val progress: ProgressSchema
)

/** Continue Listening: everything begun and not finished, latest first. */
internal fun inProgressOf(books: List<BookSummary>, progress: List<ProgressSchema>): List<InProgressBook> {
    val begun = progress.filterNot { it.isFinished }.associateBy { it.bookId }
    return books.distinctBy { it.id }
        .mapNotNull { book -> begun[book.id]?.let { InProgressBook(book, it) } }
        .sortedByDescending { it.progress.updatedAt }
}

@HiltViewModel
class LibraryViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val settingsStore: SettingsStore,
    private val playbackPositionRepository: PlaybackPositionRepository,
    val favoritesStore: FavoritesStore,
    private val indexPrefetcher: BookIndexPrefetcher,  // #4217
    private val playbackManager: PlaybackManager,  // #7380
    private val downloadRepository: DownloadRepository,  // #7380 cached metadata offline
    private val youtubePlay: YoutubePlay,  // #8513
    private val spokenStore: SpokenStore,  // #8514
    private val clientLog: ClientLogReporter,
) : ViewModel() {

    /** Audible, as last loaded. The other two shelves come later, from whoever loads them. */
    private val library = MutableStateFlow<LibraryUiState>(LibraryUiState.Loading)
    private val channels = MutableStateFlow<List<BookSummary>>(emptyList())  // #8513
    val uiState: StateFlow<LibraryUiState> = combine(library, spokenStore.loaded, channels) { s, spoken, youtube ->
        if (s !is LibraryUiState.Success) s
        else s.copy(youtube = youtube, spoken = spoken, inProgress = inProgressOf(s.books + spoken.books, s.progress))
    }.stateIn(viewModelScope, SharingStarted.Eagerly, LibraryUiState.Loading)

    private val _isRefreshing = MutableStateFlow(false)
    val isRefreshing: StateFlow<Boolean> = _isRefreshing

    val favoritesByType = favoritesStore.byType

    // #5421: elapsedRealtime counts deep sleep, so a phone locked overnight
    // still reloads on unlock (nanoTime would not). Before init: a library opened again in a running app loads at once.
    private val reloadGate = ReloadGate(now = { SystemClock.elapsedRealtime() })

    init {
        viewModelScope.launch {
            settingsStore.serverUrl.distinctUntilChanged().collect { url ->
                channels.value = emptyList()  // #8513 another server's
                if (url.isBlank()) {
                    library.value = LibraryUiState.NoServer
                } else {
                    apiHolder.setBaseUrl(url)
                    loadLibrary()
                }
            }
        }
        viewModelScope.launch {  // #4217 a resume reads the index from disk
            uiState.map { s -> (s as? LibraryUiState.Success)?.inProgress.orEmpty().map { it.book.id } }
                .distinctUntilChanged().collect { indexPrefetcher.warm(it) }
        }
    }

    fun loadLibrary() {
        viewModelScope.launch {
            library.value = LibraryUiState.Loading
            doLoad()
        }
    }

    /**
     * #5421: called on every resume. Re-fetches the list without the Loading
     * flash and without a server scan, so a book added while the app sat in
     * the background shows up. Keeps the filters; on failure keeps the list.
     */
    fun reloadQuiet() {
        if (_isRefreshing.value || !reloadGate.shouldReloadOnResume()) return
        val current = library.value
        if (current is LibraryUiState.Loading || current is LibraryUiState.NoServer) return
        val success = current as? LibraryUiState.Success
        viewModelScope.launch {
            doLoad(success?.filterMode ?: LibraryFilterMode.All, quiet = true)
        }
    }

    private suspend fun doLoad(
        filterMode: LibraryFilterMode = LibraryFilterMode.All,
        quiet: Boolean = false
    ) {
        val token = reloadGate.begin() // #5421
        var succeeded = false
        try {
            val api = apiHolder.api ?: run {
                val keepList = quiet && library.value is LibraryUiState.Success
                if (reloadGate.isCurrent(token) && !keepList) library.value = LibraryUiState.NoServer
                return
            }
            // Opportunistic offline→online flush: we have connectivity now, so
            // PUT any positions saved while offline. Runs in the background so
            // it never delays the library render.
            viewModelScope.launch {
                try { playbackPositionRepository.flushUnsynced() } catch (_: Exception) { }
            }
            // Meditations, Pantheon and YouTube have their own places (#839 #7333 #8513).
            val books = api.getBooks(shelf = SHELF_BOOKS)
                .filterNot { it.category == CATEGORY_MEDITATION || it.isPantheon() || it.isYoutube() }
            val progressList = try { api.getAllProgress() } catch (_: Exception) { emptyList() }

            if (!reloadGate.isCurrent(token)) return // a newer load owns the screen
            // A quiet reload keeps the filter mode picked since it started.
            val mode = if (quiet) (library.value as? LibraryUiState.Success)?.filterMode ?: filterMode
                else filterMode
            library.value = LibraryUiState.Success(books = books, progress = progressList, filterMode = mode)
            succeeded = true
            viewModelScope.launch { addChannels(token) }
            viewModelScope.launch {
                try { spokenStore.shelf() }  // uiState picks it up
                catch (e: CancellationException) { throw e }
                catch (_: Exception) { }  // the tab itself says why when he opens it
            }
            favoritesStore.refresh()
        } catch (e: Exception) {
            val keepList = quiet && library.value is LibraryUiState.Success
            if (reloadGate.isCurrent(token) && !keepList) {
                library.value = LibraryUiState.Error(e.message ?: "Failed to load library")
            }
        } finally {
            reloadGate.end(token, succeeded)
        }
    }

    /** #8513: these come after the list is up; slow or failed, Books stays as it is. */
    private suspend fun addChannels(token: Int) {
        val found = try {
            apiHolder.api?.getBooks(shelf = SHELF_YOUTUBE)?.filter { it.isYoutube() } ?: return
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            return
        }
        if (reloadGate.isCurrent(token)) channels.value = found.map { it.copy(author = YOUTUBE_LABEL) }  // the title is already the show
    }

    /** Once per app start: his real screen width and text sizes, which every layout here has to fit. */
    fun reportScreen(widthDp: Int, systemFont: Float, appText: Float) {
        if (screenReported || apiHolder.api == null) return  // no server yet: the report would be dropped
        screenReported = true
        clientLog.report("info", "screen_size", detail = mapOf(
            "width_dp" to "$widthDp", "system_font" to "$systemFont", "audiplex_text" to "$appText",
        ))
    }

    private companion object { var screenReported = false }

    fun refreshLibrary() {
        val current = library.value as? LibraryUiState.Success
        viewModelScope.launch {
            _isRefreshing.value = true
            try {
                apiHolder.api?.scanLibrary()
            } catch (_: Exception) { }
            doLoad(current?.filterMode ?: LibraryFilterMode.All)
            _isRefreshing.value = false
        }
    }

    fun setFilterMode(mode: LibraryFilterMode) {
        val current = (library.value as? LibraryUiState.Success) ?: return
        library.value = current.copy(filterMode = mode)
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
                if (book.isYoutube()) {  // #8513: a channel's book begins at its oldest episode
                    if (youtubePlay.playChannel(book)) onStarted()
                    return@launch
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
