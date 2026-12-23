package com.audiplex.app.ui.library

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SuggestionChip
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ShelfHits
import com.audiplex.app.ui.pantheon.SHELF_BOOKS
import com.audiplex.app.ui.pantheon.SHELF_PANTHEON
import com.audiplex.app.ui.spoken.SHELF_SPOKEN
import com.audiplex.app.ui.youtube.SHELF_YOUTUBE
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

/** What the server found for [query] on every shelf. */
data class ElsewhereState(val query: String = "", val hits: List<ShelfHits> = emptyList(), val failed: Boolean = false)

/** One button under the search box: another tab ([tab] null = the Pantheon shelf, which has none here). */
internal data class ElsewhereButton(val label: String, val tab: LibraryTab?, val hits: ShelfHits)

/** The other tabs that hold a match. [from] is left out, and so is a tab whose list [from] already shows. */
internal fun elsewhereButtons(from: LibraryTab, hits: List<ShelfHits>): List<ElsewhereButton> = hits.mapNotNull { h ->
    val tab = when (h.shelf) {
        SHELF_BOOKS -> LibraryTab.Books.takeUnless { from == LibraryTab.Authors } ?: return@mapNotNull null  // the same books
        SHELF_SPOKEN -> LibraryTab.SpokenWord
        SHELF_YOUTUBE -> LibraryTab.YouTube
        SHELF_PANTHEON -> null
        else -> return@mapNotNull null
    }
    if (tab == from || h.total == 0) return@mapNotNull null
    val count = if (tab == LibraryTab.YouTube) (if (h.total == 1) "1 channel" else "${h.total} channels") else "${h.total}"
    ElsewhereButton("${tab?.label ?: h.label} ($count)", tab, h)
}

@HiltViewModel
class SearchElsewhereViewModel internal constructor(private val find: suspend (String) -> List<ShelfHits>) : ViewModel() {
    @Inject constructor(apiHolder: ApiServiceHolder) : this({ q ->
        apiHolder.api?.searchLibrary(q) ?: throw IllegalStateException("No server configured")
    })

    private val _state = MutableStateFlow(ElsewhereState())
    val state: StateFlow<ElsewhereState> = _state
    private var job: Job? = null

    /** Asks once he pauses typing; a newer word cancels the older question. */
    fun search(query: String) {
        val q = query.trim()
        job?.cancel()  // first: a letter typed and taken back must not let the longer word's answer land
        if (q == _state.value.query && !_state.value.failed) return
        if (q.length < 2) {
            _state.value = ElsewhereState()
            return
        }
        job = viewModelScope.launch {
            delay(300)
            _state.value = try {
                ElsewhereState(q, find(q))
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                ElsewhereState(q, failed = true)
            }
        }
    }
}

/**
 * #8514: a search looks at the tab he is on; this says by name which other tabs hold a match, so
 * "nothing matches" is never said about a book one tab over. [filteredOut] = matches in Books that the
 * chosen chip hides.
 */
@Composable
internal fun SearchElsewhere(
    query: String,
    from: LibraryTab,
    filteredOut: Int,
    onTab: (LibraryTab) -> Unit,
    onAllBooks: () -> Unit,
    onBookClick: (Int) -> Unit,
    viewModel: SearchElsewhereViewModel = hiltViewModel(),
) {
    val state by viewModel.state.collectAsState()
    LaunchedEffect(query) { viewModel.search(query) }
    if (query.isBlank()) return
    // while he types on, the last answer would name counts for other words
    val current = state.takeIf { it.query == query.trim() } ?: ElsewhereState()
    SearchElsewhereContent(query, from, current, filteredOut, onTab, onAllBooks, onBookClick)
}

/** Without its view model, so a layout test can draw it. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SearchElsewhereContent(
    query: String,
    from: LibraryTab,
    state: ElsewhereState,
    filteredOut: Int,
    onTab: (LibraryTab) -> Unit,
    onAllBooks: () -> Unit,
    onBookClick: (Int) -> Unit,
) {
    var pantheon by remember { mutableStateOf<ShelfHits?>(null) }
    val buttons = elsewhereButtons(from, state.hits)
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)) {
        if (buttons.isNotEmpty() || filteredOut > 0) FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                "Also in:",
                style = MaterialTheme.typography.titleSmall,
                modifier = Modifier.align(Alignment.CenterVertically),
            )
            if (filteredOut > 0) SuggestionChip(onClick = onAllBooks, label = { Text("All books ($filteredOut more)") })
            for (b in buttons) SuggestionChip(
                onClick = { b.tab?.let(onTab) ?: run { pantheon = b.hits } },
                label = { Text(b.label) },
            )
        }
        if (state.failed) Text(
            "Couldn't search the other tabs.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.error,
        )
        // the server knows channels, not episode titles; the YouTube tab reads those itself
        if (from != LibraryTab.YouTube && query.trim().length >= 2) TextButton(onClick = { onTab(LibraryTab.YouTube) }) {
            Text("Look for an episode called \"${query.trim()}\"")
        }
    }
    pantheon?.let { hits ->
        PantheonHits(hits, onDismiss = { pantheon = null }, onBookClick = { pantheon = null; onBookClick(it) })
    }
}

@Composable
private fun PantheonHits(hits: ShelfHits, onDismiss: () -> Unit, onBookClick: (Int) -> Unit) = AlertDialog(
    onDismissRequest = onDismiss,
    title = { Text("On the Pantheon shelf") },
    text = {
        LazyColumn(Modifier.heightIn(max = 420.dp)) {
            items(hits.books, key = BookSummary::id) { book ->
                Text(
                    book.title,
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.fillMaxWidth().clickable { onBookClick(book.id) }.padding(vertical = 14.dp),
                )
            }
            val rest = hits.total - hits.books.size
            if (rest > 0) item { Text("and $rest more. Add a word to narrow it down.") }
        }
    },
    confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
)
