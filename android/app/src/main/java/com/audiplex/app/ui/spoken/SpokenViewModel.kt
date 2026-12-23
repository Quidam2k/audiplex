package com.audiplex.app.ui.spoken

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.data.SpokenShelf
import com.audiplex.app.data.SpokenStore
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import javax.inject.Inject

data class SpokenUiState(
    val shelf: SpokenShelf = SpokenShelf(),
    val isLoading: Boolean = true,
    /** What to say when the shelf is empty. */
    val emptyReason: String = "",
    val error: String? = null,
)

@HiltViewModel
class SpokenViewModel @Inject constructor(
    private val spokenStore: SpokenStore,
    private val settingsStore: SettingsStore,
    private val apiHolder: ApiServiceHolder,
) : ViewModel() {

    private data class Status(val loading: Boolean = true, val error: String? = null, val pulled: Boolean = false)
    private val status = MutableStateFlow(Status())

    /** The shelf comes from the store, so the tab and the Library never disagree about it. */
    val uiState: StateFlow<SpokenUiState> = combine(spokenStore.loaded, settingsStore.username, status) { shelf, user, s ->
        val empty = shelf.books.isEmpty()
        // with a list on screen, only a pull he made himself has to say that it failed
        SpokenUiState(shelf, empty && s.loading, SpokenLists.emptyReason(user), s.error.takeIf { empty || s.pulled })
    }.stateIn(viewModelScope, SharingStarted.Eagerly, SpokenUiState())

    private var job: Job? = null

    fun getBaseUrl(): String = apiHolder.baseUrl

    /** Each time the tab opens (from memory), and on pull-to-refresh ([force]). Never starts a library scan. */
    fun load(force: Boolean = false) {
        job?.cancel()
        job = viewModelScope.launch {
            status.value = Status()
            status.value = try {
                spokenStore.shelf(force)
                Status(loading = false)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Status(false, "Couldn't load your spoken word recordings. ${e.message.orEmpty()}".trim(), pulled = force)
            }
        }
    }
}
