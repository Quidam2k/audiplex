package com.audiplex.app.ui.spoken

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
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
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.library.ExpandableGroupList
import com.audiplex.app.ui.library.searchGroups

/**
 * #8514 #8345: the owner's own recordings, apart from Audible: authors A to Z, closed, with a chip per
 * kind. [openAuthor] is an author to open and scroll to, handed over by a signpost on another tab.
 */
@Composable
fun SpokenTab(
    query: String,
    onBookClick: (Int) -> Unit,
    onBookLongPress: (BookSummary) -> Unit,
    openAuthor: String? = null,
    onAuthorOpened: () -> Unit = {},
    viewModel: SpokenViewModel = hiltViewModel(),
) {
    val state by viewModel.uiState.collectAsState()
    SpokenTabContent(state, query, viewModel.getBaseUrl(), onBookClick, onBookLongPress, openAuthor, onAuthorOpened)
}

/** The tab without its view model, so a layout test can draw it. */
@Composable
fun SpokenTabContent(
    state: SpokenUiState,
    query: String,
    baseUrl: String,
    onBookClick: (Int) -> Unit,
    onBookLongPress: (BookSummary) -> Unit,
    openAuthor: String? = null,
    onAuthorOpened: () -> Unit = {},
) {
    val shelf = state.shelf
    if (shelf.books.isEmpty()) {
        LazyColumn(Modifier.fillMaxSize()) {  // a LazyColumn, so pull-to-refresh still works on an empty tab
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

    var picked by rememberSaveable { mutableStateOf<String?>(null) }
    LaunchedEffect(openAuthor) { if (openAuthor != null) picked = null }  // the author may have nothing of this kind
    val kinds = remember(shelf) { SpokenLists.kinds(shelf.books) }
    val searching = query.isNotBlank()
    // a search looks through every kind, whichever chip was on
    val kind = if (searching || openAuthor != null) null else picked
    val groups = remember(shelf, kind, query) { searchGroups(SpokenLists.ofKind(shelf.authors, kind), query) }

    Column(Modifier.fillMaxSize()) {
        state.error?.let {
            Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(16.dp))
        }
        if (!searching) Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            FilterChip(selected = kind == null, onClick = { picked = null }, label = { Text("All (${shelf.books.size})") })
            for ((name, count) in kinds) {
                FilterChip(selected = kind == name, onClick = { picked = name }, label = { Text("$name ($count)") })
            }
        }
        ExpandableGroupList(
            groups = groups,
            baseUrl = baseUrl,
            onBookClick = onBookClick,
            onBookLongPress = onBookLongPress,
            label = SpokenLists::label,
            emptyText = "Nothing in Spoken Word matches \"${query.trim()}\".",
            searching = searching,
            openGroup = openAuthor,
            onGroupOpened = onAuthorOpened,
        )
    }
}
