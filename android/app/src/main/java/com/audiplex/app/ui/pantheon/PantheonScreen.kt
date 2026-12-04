package com.audiplex.app.ui.pantheon

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Book
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.audiplex.app.ui.common.HomeAction
import com.audiplex.app.ui.common.SettingsAction
import com.audiplex.app.ui.library.BookGridItem
import com.audiplex.app.ui.library.BigCoverPager
import com.audiplex.app.ui.library.ContinueListeningCard
import com.audiplex.app.ui.player.NowPlayingCard

/**
 * #7333: the third side, "Pantheon": everything we've made for Todd (D&D, monthly essays,
 * recaps, Our Story), one header per collection. Tapping a book opens the usual book screen.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PantheonScreen(
    onBookClick: (Int) -> Unit,
    onPlayerClick: () -> Unit,
    viewModel: PantheonViewModel = hiltViewModel(),
) {
    val uiState by viewModel.uiState.collectAsState()
    val bigCover by viewModel.bigCoverMode.collectAsState()  // #7380
    // Pick up a narration published while the app sat in the background (as Library does, #5421).
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { viewModel.load(quiet = true) }

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Pantheon") },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.surface),
            actions = {
                HomeAction()
                IconButton(onClick = { viewModel.setBigCoverMode(!bigCover) }) {  // #7380 no-glasses mode
                    Icon(
                        Icons.Default.Book,
                        contentDescription = if (bigCover) "Big covers: on" else "Big covers: off",
                        tint = if (bigCover) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                SettingsAction()
            },
        )
        NowPlayingCard(viewModel = hiltViewModel(), onOpen = onPlayerClick)

        when (val state = uiState) {
            is PantheonUiState.Loading -> Centered {
                CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
            }
            is PantheonUiState.Error -> Centered {
                Message("Couldn't load the Pantheon shelf.\n${state.message}")
            }
            is PantheonUiState.Success -> if (state.collections.isEmpty()) {
                Centered { Message("Nothing on this shelf yet. Things we make for you land here.") }
            } else if (bigCover) {
                // #7380: one huge cover at a time over the whole shelf, Continue Listening first
                BigCoverPager(
                    books = pantheonBigCoverBooks(state.collections, state.inProgress),
                    baseUrl = viewModel.getBaseUrl(),
                    emptyMessage = null,
                    resetKey = "pantheon",
                    onPlay = { id -> viewModel.playBook(id, onStarted = onPlayerClick) },
                    onClose = { viewModel.setBigCoverMode(false) },
                )
            } else {
                PantheonGrid(state, viewModel.getBaseUrl(), onBookClick)
            }
        }
    }
}

@Composable
private fun PantheonGrid(state: PantheonUiState.Success, baseUrl: String, onBookClick: (Int) -> Unit) {
    LazyVerticalGrid(
        columns = GridCells.Adaptive(minSize = 110.dp),
        contentPadding = PaddingValues(12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (state.inProgress.isNotEmpty()) {
            item(span = { GridItemSpan(maxLineSpan) }, key = "continue") {
                Column {
                    Header("Continue Listening", MaterialTheme.colorScheme.primary)
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        items(state.inProgress, key = { it.id }) { book ->
                            ContinueListeningCard(book = book, baseUrl = baseUrl, onClick = { onBookClick(book.id) })
                        }
                    }
                }
            }
        }
        for (collection in state.collections) {
            item(span = { GridItemSpan(maxLineSpan) }, key = "c:${collection.name}") {
                Header("${collection.name} (${collection.books.size})", MaterialTheme.colorScheme.onSurface)
            }
            items(collection.books, key = { "b:${it.id}" }) { book ->
                BookGridItem(
                    book = book,
                    baseUrl = baseUrl,
                    isFavorite = false,
                    isInToRead = false,
                    onClick = { onBookClick(book.id) },
                    onLongClick = { onBookClick(book.id) },
                )
            }
        }
    }
}

@Composable
private fun Header(text: String, color: Color) {
    Text(
        text,
        style = MaterialTheme.typography.titleMedium,
        color = color,
        modifier = Modifier.padding(top = 4.dp, bottom = 8.dp),
    )
}

@Composable
private fun Centered(content: @Composable () -> Unit) {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { content() }
}

@Composable
private fun Message(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        textAlign = TextAlign.Center,
        modifier = Modifier.padding(32.dp),
    )
}
