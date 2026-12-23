package com.audiplex.app.ui.common

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.input.ImeAction

/**
 * Drop-in replacement for the music screens' [TopAppBar] that toggles between a
 * title and an inline search field. The leading **Search** icon is prepended to
 * [actions]; opening it swaps the bar into a borderless [TextField] with a
 * **Close** button that clears the query. Navigation icon + caller actions pass
 * through unchanged in title mode.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SearchTopBar(
    title: String,
    searchQuery: String,
    onSearchQueryChange: (String) -> Unit,
    navigationIcon: @Composable () -> Unit = {},
    open: MutableState<Boolean> = rememberSearchOpen(),
    actions: @Composable RowScope.() -> Unit = {}
) = SearchTopBar(
    titleContent = { Text(title) },
    searchQuery = searchQuery,
    onSearchQueryChange = onSearchQueryChange,
    navigationIcon = navigationIcon,
    open = open,
    actions = actions
)

/** #8514: whether a screen's search box is open. */
@Composable
fun rememberSearchOpen(): MutableState<Boolean> = rememberSaveable { mutableStateOf(false) }

/**
 * #7532: the same bar with a composable title (Library's title is itself a Home shortcut).
 * [standardActions] false leaves Home/Volumes/Settings out, for a screen that lays out its own.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SearchTopBar(
    titleContent: @Composable () -> Unit,
    searchQuery: String,
    onSearchQueryChange: (String) -> Unit,
    navigationIcon: @Composable () -> Unit = {},
    standardActions: Boolean = true,
    open: MutableState<Boolean> = rememberSearchOpen(),
    actions: @Composable RowScope.() -> Unit = {}
) {
    var searching by open
    val focusRequester = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current

    val colors = TopAppBarDefaults.topAppBarColors(
        containerColor = MaterialTheme.colorScheme.surface
    )

    if (searching) {
        val close = { searching = false; onSearchQueryChange("") }
        // #8514: Back closes the box. A screen with a handler of its own turns it off meanwhile ([open]),
        // because coming back from a book registers that one last and it would be asked first.
        BackHandler(onBack = close)
        LaunchedEffect(searching) {
            focusRequester.requestFocus()
        }
        TopAppBar(
            title = {
                TextField(
                    value = searchQuery,
                    onValueChange = onSearchQueryChange,
                    modifier = Modifier
                        .fillMaxWidth()
                        .focusRequester(focusRequester),
                    placeholder = { Text("Search") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { keyboard?.hide() }),
                    colors = TextFieldDefaults.colors(
                        focusedContainerColor = MaterialTheme.colorScheme.surface,
                        unfocusedContainerColor = MaterialTheme.colorScheme.surface,
                        focusedIndicatorColor = androidx.compose.ui.graphics.Color.Transparent,
                        unfocusedIndicatorColor = androidx.compose.ui.graphics.Color.Transparent
                    )
                )
            },
            navigationIcon = {
                IconButton(onClick = close) {
                    Icon(Icons.Default.Close, contentDescription = "Close search")
                }
            },
            colors = colors
        )
    } else {
        TopAppBar(
            title = titleContent,
            navigationIcon = navigationIcon,
            actions = {
                IconButton(onClick = { searching = true }) {
                    Icon(Icons.Default.Search, contentDescription = "Search")
                }
                actions()
                if (standardActions) {
                    HomeAction()  // #5396
                    SettingsAction()  // #4221
                }
            },
            colors = colors
        )
    }
}
