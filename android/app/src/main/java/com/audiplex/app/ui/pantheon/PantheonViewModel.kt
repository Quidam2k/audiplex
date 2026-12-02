package com.audiplex.app.ui.pantheon

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.api.BookSummary
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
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
}
