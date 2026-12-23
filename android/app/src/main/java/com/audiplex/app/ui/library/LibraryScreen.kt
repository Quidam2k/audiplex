package com.audiplex.app.ui.library

import androidx.activity.compose.BackHandler  // #10702
import androidx.lifecycle.Lifecycle  // #5421
import androidx.lifecycle.compose.LifecycleEventEffect  // #5421
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Book
import androidx.compose.material.icons.filled.Bookmark
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton  // #7477
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.SecondaryScrollableTabRow  // #8513
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.snapshots.SnapshotStateList
import androidx.compose.runtime.toMutableStateList
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.ui.player.NowPlayingCard
import coil3.compose.AsyncImage
import kotlinx.coroutines.launch
import com.audiplex.app.data.api.AudiplexApi
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.common.HomeAction  // #5396
import com.audiplex.app.ui.common.ItemActionSheet
import com.audiplex.app.ui.common.JumpToLetter
import com.audiplex.app.ui.common.ListOrder
import com.audiplex.app.ui.common.LocalGoHome
import com.audiplex.app.ui.common.LocalHomeTick
import com.audiplex.app.ui.common.SearchFilter  // #7532
import com.audiplex.app.ui.common.SearchTopBar  // #7532
import com.audiplex.app.ui.common.rememberSearchOpen  // #8514
import com.audiplex.app.ui.meditations.MeditationsTab // #839
import com.audiplex.app.ui.meditations.MeditationsViewModel
import com.audiplex.app.ui.spoken.AuthorSigns  // #8514
import com.audiplex.app.ui.spoken.SpokenTab  // #8514
import com.audiplex.app.ui.spoken.SpokenViewModel  // #8514
import com.audiplex.app.ui.youtube.YoutubeTab  // #8513
import com.audiplex.app.ui.youtube.YoutubeViewModel  // #8513
import com.audiplex.app.ui.common.ItemKind

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LibraryScreen(
    onBookClick: (Int) -> Unit,
    onSettingsClick: () -> Unit,
    onPlayerClick: () -> Unit,
    onDownloadsClick: () -> Unit,  // #7477: the offline way in
    viewModel: LibraryViewModel = hiltViewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val favoritesByType by viewModel.favoritesByType.collectAsState()
    val isRefreshing by viewModel.isRefreshing.collectAsState()
    val bigCover by viewModel.bigCoverMode.collectAsState()  // #7380
    // #5421: pick up books added while the app sat in the background.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { viewModel.reloadQuiet() }
    val screen = LocalConfiguration.current
    val fontScale = LocalDensity.current.fontScale
    LaunchedEffect(Unit) { viewModel.reportScreen(screen.screenWidthDp, screen.fontScale, fontScale / screen.fontScale) }
    var pendingBook by remember { mutableStateOf<BookSummary?>(null) }
    var searchQuery by rememberSaveable { mutableStateOf("") }  // #7532
    val searchOpen = rememberSearchOpen()  // #8514

    Column(modifier = Modifier.fillMaxSize()) {
        SearchTopBar(  // #7532: search whatever tab is showing
            // #5396: the title is a Home shortcut too, alongside the visible Home button.
            titleContent = {
                val goHome = LocalGoHome.current
                Text("Audiplex", modifier = Modifier.clickable(enabled = goHome != null) { goHome?.invoke() })
            },
            searchQuery = searchQuery,
            onSearchQueryChange = { searchQuery = it },
            open = searchOpen,
            standardActions = false,  // Library keeps its own Home / big covers / Settings row
            actions = {
                HomeAction()  // #5396
                IconButton(onClick = { viewModel.setBigCoverMode(!bigCover) }) {  // #7380 no-glasses mode
                    Icon(
                        Icons.Default.Book,
                        contentDescription = if (bigCover) "Big covers: on" else "Big covers: off",
                        tint = if (bigCover) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                IconButton(onClick = onSettingsClick) {
                    Icon(Icons.Default.Settings, contentDescription = "Settings")
                }
            }
        )

        NowPlayingCard(viewModel = hiltViewModel(), onOpen = onPlayerClick)  // #7528

        when (val state = uiState) {
            is LibraryUiState.Loading -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
                }
            }

            is LibraryUiState.NoServer -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            "No server configured",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.onSurface
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "Tap the gear icon to set your server URL",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
            }

            is LibraryUiState.Error -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            "Error loading library",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.error
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            state.message,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                            modifier = Modifier.padding(horizontal = 32.dp)
                        )
                        Spacer(Modifier.height(16.dp))  // #7477
                        OutlinedButton(onClick = onDownloadsClick) {  // #7477: play what's on the phone
                            Text("Downloaded books")  // #7477
                        }  // #7477
                    }
                }
            }

            is LibraryUiState.Success -> {
                LibraryContent(
                    state = state,
                    isRefreshing = isRefreshing,
                    favoriteBookIds = favoritesByType["book"].orEmpty(),
                    toReadBookIds = favoritesByType["to_read"].orEmpty(),
                    baseUrl = viewModel.getBaseUrl(),
                    bigCover = bigCover,
                    onCloseBigCover = { viewModel.setBigCoverMode(false) },
                    onPlayBook = { id -> viewModel.playBook(id, onStarted = onPlayerClick) },
                    onBookClick = onBookClick,
                    onPlayerClick = onPlayerClick,  // #8513
                    onBookLongPress = { pendingBook = it },
                    onFilterModeChange = { viewModel.setFilterMode(it) },
                    onRefresh = { viewModel.refreshLibrary() },
                    query = searchQuery,  // #7532
                    searchOpen = searchOpen.value,
                    onQueryChange = { searchQuery = it }
                )
            }
        }
    }

    pendingBook?.let { book ->
        val key = book.id.toString()
        ItemActionSheet(
            title = book.title,
            subtitle = book.author,
            kind = ItemKind.Book,
            isFavorited = key in favoritesByType["book"].orEmpty(),
            isInToRead = key in favoritesByType["to_read"].orEmpty(),
            onDismiss = { pendingBook = null },
            onToggleFavorite = { viewModel.toggleBookFavorite(book.id) },
            onToggleToRead = { viewModel.toggleBookToRead(book.id) },
            itemId = book.id  // #5485
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LibraryContent(
    state: LibraryUiState.Success,
    isRefreshing: Boolean,
    favoriteBookIds: Set<String>,
    toReadBookIds: Set<String>,
    baseUrl: String,
    bigCover: Boolean,
    onCloseBigCover: () -> Unit,
    onPlayBook: (Int) -> Unit,
    onBookClick: (Int) -> Unit,
    onPlayerClick: () -> Unit,  // #8513
    onBookLongPress: (BookSummary) -> Unit,
    onFilterModeChange: (LibraryFilterMode) -> Unit,
    onRefresh: () -> Unit,
    query: String,  // #7532
    searchOpen: Boolean,  // #8514
    onQueryChange: (String) -> Unit
) {
    // #10702: saveable, so opening a meditation and pressing back returns to Meditations, not Books.
    var selectedTab by rememberSaveable { mutableIntStateOf(0) }

    // #10702: back from Authors/Series/Meditations goes to Books first, instead of leaving the app.
    // #8514: with a search open, Back closes the search first (SearchTopBar).
    BackHandler(enabled = selectedTab != 0 && !searchOpen) { selectedTab = 0 }

    // #8514: an author to open on the Spoken Word tab, set by the signposts in Authors.
    var spokenAuthor by rememberSaveable { mutableStateOf<String?>(null) }
    fun showSpoken(author: String?) {
        spokenAuthor = author
        onQueryChange("")
        selectedTab = LibraryTab.SpokenWord.ordinal
    }

    // #5396: a Home tap lands on Books. handledTick survives a trip away, so returning by back
    // does not reset the tab; only a new Home tap does.
    val homeTick = LocalHomeTick.current
    var handledTick by rememberSaveable { mutableIntStateOf(homeTick) }
    LaunchedEffect(homeTick) {
        if (homeTick != handledTick) {
            selectedTab = 0
            onQueryChange("")  // #7532
            handledTick = homeTick
        }
    }

    LibraryTabRow(selectedTab) { index ->
        if (selectedTab != index) onQueryChange("")  // #7532: a new tab starts a new search
        spokenAuthor = null  // an author still waiting to open belonged to the tap before this one
        selectedTab = index
    }

    // #8514: what other tabs hold for these words. A tap goes there and keeps them.
    val tab = LibraryTab.values()[selectedTab]
    val searching = query.isNotBlank()
    fun chipShows(book: BookSummary) = when (state.filterMode) {
        LibraryFilterMode.Favorites -> book.id.toString() in favoriteBookIds
        LibraryFilterMode.ToRead -> book.id.toString() in toReadBookIds
        LibraryFilterMode.Recent -> recentlyAdded(listOf(book)).isNotEmpty()
        LibraryFilterMode.Series -> !book.series.isNullOrBlank()
        else -> true
    }
    SearchElsewhere(
        query = query,
        from = tab,
        filteredOut = if (tab == LibraryTab.Books && searching) state.books.count { !chipShows(it) && SearchFilter.matchesBook(it, query) } else 0,
        onTab = {
            if (it == LibraryTab.Books) onFilterModeChange(LibraryFilterMode.All)  // a chip could hide what the button counted
            selectedTab = it.ordinal
        },
        onAllBooks = { onFilterModeChange(LibraryFilterMode.All) },
        onBookClick = onBookClick,
    )

    // Books-tab-only: filter mode chips. #10071: six chips are wider than a phone, so the row scrolls.
    if (selectedTab == 0) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 12.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            FilterChip(
                selected = state.filterMode == LibraryFilterMode.All,
                onClick = { onFilterModeChange(LibraryFilterMode.All) },
                label = { Text("All") }
            )
            FilterChip(
                selected = state.filterMode == LibraryFilterMode.Favorites,
                onClick = { onFilterModeChange(LibraryFilterMode.Favorites) },
                label = { Text("★ Favorites") },
                leadingIcon = if (state.filterMode == LibraryFilterMode.Favorites) {
                    { Icon(Icons.Default.Star, contentDescription = null, modifier = Modifier.size(FilterChipDefaults.IconSize)) }
                } else null
            )
            FilterChip(
                selected = state.filterMode == LibraryFilterMode.ToRead,
                onClick = { onFilterModeChange(LibraryFilterMode.ToRead) },
                label = { Text("Want to read") },
                leadingIcon = if (state.filterMode == LibraryFilterMode.ToRead) {
                    { Icon(Icons.Default.Bookmark, contentDescription = null, modifier = Modifier.size(FilterChipDefaults.IconSize)) }
                } else null
            )
            for ((mode, label) in listOf(
                LibraryFilterMode.Recent to "Recently added",
                LibraryFilterMode.Authors to "Authors",
                LibraryFilterMode.Series to "Series"
            )) {
                FilterChip(
                    selected = state.filterMode == mode,
                    onClick = { onFilterModeChange(mode) },
                    label = { Text(label) }
                )
            }
        }
    }

    // #9295: on the Meditations tab, pull-to-refresh reloads the meditations.
    val meditationsViewModel: MeditationsViewModel = hiltViewModel()
    val youtubeViewModel: YoutubeViewModel = hiltViewModel()  // #8513
    val spokenViewModel: SpokenViewModel = hiltViewModel()  // #8514
    // #9295: the view models outlive tab switches, so reload each time a tab opens. Here and not in the
    // tabs, because a search starting or ending draws the tab afresh.
    LaunchedEffect(selectedTab) {
        when (selectedTab) {
            LibraryTab.Meditations.ordinal -> meditationsViewModel.refresh()
            LibraryTab.YouTube.ordinal -> youtubeViewModel.refresh()
            LibraryTab.SpokenWord.ordinal -> spokenViewModel.load()
        }
    }
    val tabStates = rememberSaveableStateHolder()
    // #8513 #8514: Books, Authors and Series list Audible only.
    val booksByTitle = remember(state.books) { ListOrder.sorted(state.books) { it.title } }  // "The Wild Shore" is under W
    val inProgress = state.inProgress.filter { SearchFilter.matchesBook(it.book, query) }
    // what he starred stays starred, whichever tab it lives on
    fun starred(ids: Set<String>) =
        ListOrder.sorted((state.books + state.youtube + state.spoken.books).filter { it.id.toString() in ids }) { it.title }

    PullToRefreshBox(
        isRefreshing = isRefreshing,
        onRefresh = {
            when (selectedTab) {
                LibraryTab.Meditations.ordinal -> meditationsViewModel.refresh()
                LibraryTab.YouTube.ordinal -> youtubeViewModel.refresh()  // #8513
                LibraryTab.SpokenWord.ordinal -> spokenViewModel.load(force = true)  // #8514 no library scan
                else -> onRefresh()
            }
        },
        modifier = Modifier.fillMaxSize()
    ) {
        // #10071: the Authors/Series tabs show the same tree as the chips.
        @Composable fun AuthorList() = Column(Modifier.fillMaxSize()) {
            val signs = remember(state.books, state.spoken) {  // not once per keystroke
                AuthorSigns.of(groupByAuthor(state.books), state.spoken.authors)
            }
            if (!searching) SpokenSignpost(signs.othersCount) { showSpoken(null) }
            ExpandableGroupList(
                remember(signs, query) { searchGroups(signs.authors, query) }, baseUrl, onBookClick, onBookLongPress,
                label = { groupBookLabel(it, bySeries = false) }, emptyText = noMatch("Authors", query), searching = searching,
                moreInSpoken = signs.more, onMore = ::showSpoken,
            )
        }
        @Composable fun SeriesList() {
            val tree = remember(state.books) { groupBySeries(state.books) }
            ExpandableGroupList(
                remember(tree, query) { searchGroups(tree, query) }, baseUrl, onBookClick, onBookLongPress,
                label = { groupBookLabel(it, bySeries = true) }, emptyText = noMatch("Series", query), searching = searching,
            )
        }
        @Composable fun TabBody() {
            when (selectedTab) {
                LibraryTab.Books.ordinal -> if (!bigCover && (state.filterMode == LibraryFilterMode.Authors || state.filterMode == LibraryFilterMode.Series)) {
                    val bySeries = state.filterMode == LibraryFilterMode.Series
                    key(bySeries) { // separate expand/scroll state per chip
                        if (bySeries) SeriesList() else AuthorList()
                    }
                } else {
                    val filteredBooks = SearchFilter.books(when (state.filterMode) {
                        LibraryFilterMode.Favorites -> starred(favoriteBookIds)
                        LibraryFilterMode.ToRead -> starred(toReadBookIds)
                        LibraryFilterMode.Recent -> recentlyAdded(state.books)
                        else -> booksByTitle
                    }, query)  // #7532
                    val list = when (state.filterMode) {
                        LibraryFilterMode.Favorites -> "Favorites"
                        LibraryFilterMode.ToRead -> "Want to read"
                        LibraryFilterMode.Recent -> "Recently added"
                        else -> "Books"
                    }
                    val emptyMessage = if (searching) noMatch(list, query) else when (state.filterMode) {
                        LibraryFilterMode.Favorites -> "No favorited books yet. Long-press a book cover to favorite it."
                        LibraryFilterMode.ToRead -> "Your Want to read list is empty. Long-press a book to add it."
                        LibraryFilterMode.Recent -> "Nothing added in the past month."
                        else -> null
                    }
                    if (bigCover) {
                        // #7380: one huge cover at a time over the same list the grid would show
                        BigCoverPager(
                            // Authors/Series have no flat list, so there the pager walks the whole library
                            books = bigCoverBooks(
                                filteredBooks, inProgress,
                                isAllMode = state.filterMode in listOf(
                                    LibraryFilterMode.All, LibraryFilterMode.Authors, LibraryFilterMode.Series
                                )
                            ),
                            baseUrl = baseUrl,
                            emptyMessage = emptyMessage,
                            resetKey = state.filterMode to query,  // #7532: a new search starts at its first cover
                            onPlay = onPlayBook,
                            searchOpen = searchOpen,
                            onClose = onCloseBigCover
                        )
                    } else BooksTab(
                        books = filteredBooks,
                        inProgress = if (state.filterMode == LibraryFilterMode.All) inProgress else emptyList(),
                        favoriteBookIds = favoriteBookIds,
                        toReadBookIds = toReadBookIds,
                        baseUrl = baseUrl,
                        onBookClick = onBookClick,
                        onBookLongPress = onBookLongPress,
                        emptyMessage = emptyMessage,
                        byTitle = state.filterMode != LibraryFilterMode.Recent
                    )
                }
                LibraryTab.Authors.ordinal -> AuthorList()
                LibraryTab.Series.ordinal -> SeriesList()
                // #839 — meditations get their own tab; the bulk download lives there.
                LibraryTab.Meditations.ordinal -> MeditationsTab(onMeditationClick = onBookClick, query = query, viewModel = meditationsViewModel)
                LibraryTab.YouTube.ordinal -> YoutubeTab(  // #8513
                    query = query, onChannelClick = onBookClick, onPlayerClick = onPlayerClick, viewModel = youtubeViewModel
                )
                LibraryTab.SpokenWord.ordinal -> SpokenTab(  // #8514
                    query = query, onBookClick = onBookClick, onBookLongPress = onBookLongPress,
                    openAuthor = spokenAuthor, onAuthorOpened = { spokenAuthor = null }, viewModel = spokenViewModel
                )
            }
        }
        // #8514: each tab keeps its place, open authors and chip while he looks at another. A search
        // starts at the top instead, and leaves the tab as it was.
        if (searching) TabBody() else tabStates.SaveableStateProvider(selectedTab) { TabBody() }
    }
}

/** The Audiobooks tabs, in screen order. YouTube and Spoken Word come early, to be on screen without sliding (#8513 #8514). */
enum class LibraryTab(val label: String) {
    Books("Books"), YouTube("YouTube"), SpokenWord("Spoken Word"), Authors("Authors"), Series("Series"), Meditations("Meditations")
}

/** #8514: "Spoken Word" goes on two lines when large text leaves too little room. Never shortened. */
@Composable
private fun tabLabel(tab: LibraryTab): String =
    if (LocalConfiguration.current.screenWidthDp / LocalDensity.current.fontScale < 320f) tab.label.replace(' ', '\n') else tab.label

/** #8513: six tabs don't fit a fixed row, so this one scrolls (as Music's does, #7082), with an arrow at each side that has more. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LibraryTabRow(selected: Int, onSelect: (Int) -> Unit) {
    val scroll = rememberScrollState()
    Box {
        SecondaryScrollableTabRow(
            selectedTabIndex = selected,
            scrollState = scroll,
            edgePadding = 0.dp,
            containerColor = MaterialTheme.colorScheme.surface,
            contentColor = MaterialTheme.colorScheme.primary
        ) {
            LibraryTab.values().forEach { tab ->
                Tab(
                    selected = selected == tab.ordinal,
                    onClick = { onSelect(tab.ordinal) },
                    text = { Text(tabLabel(tab), maxLines = 2, softWrap = false, textAlign = TextAlign.Center) }
                )
            }
        }
        if (scroll.canScrollBackward) MoreTabs(toTheRight = false)
        if (scroll.canScrollForward) MoreTabs(toTheRight = true)
    }
}

/** Fades the tabs out under an arrow. Only a picture: a tap goes to the tab beneath. */
@Composable
private fun BoxScope.MoreTabs(toTheRight: Boolean) {
    val row = MaterialTheme.colorScheme.surface
    val fade = listOf(row.copy(alpha = 0f), row, row)
    Box(Modifier.matchParentSize().padding(bottom = 3.dp)) {  // the line under the open tab stays whole
        Box(
            Modifier
                .align(if (toTheRight) Alignment.CenterEnd else Alignment.CenterStart)
                .fillMaxHeight()
                .width(48.dp)
                .background(Brush.horizontalGradient(if (toTheRight) fade else fade.reversed()))
                .testTag(if (toTheRight) "tabs to the right" else "tabs to the left"),
            contentAlignment = if (toTheRight) Alignment.CenterEnd else Alignment.CenterStart
        ) {
            Icon(
                if (toTheRight) Icons.AutoMirrored.Filled.KeyboardArrowRight else Icons.AutoMirrored.Filled.KeyboardArrowLeft,
                contentDescription = null, tint = MaterialTheme.colorScheme.onSurface
            )
        }
    }
}

@Composable
private fun BooksTab(
    books: List<BookSummary>,
    inProgress: List<InProgressBook>,
    favoriteBookIds: Set<String>,
    toReadBookIds: Set<String>,
    baseUrl: String,
    onBookClick: (Int) -> Unit,
    onBookLongPress: (BookSummary) -> Unit,
    emptyMessage: String?,
    byTitle: Boolean  // #8514: Recently added is newest first, so letters mean nothing there
) {
    if (books.isEmpty() && inProgress.isEmpty() && emptyMessage != null) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text(
                text = emptyMessage,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(32.dp)
            )
        }
        return
    }
    val gridState = rememberLazyGridState()
    val scope = rememberCoroutineScope()
    val letters = remember(books, byTitle) { if (byTitle) ListOrder.letters(books) { it.title } else emptyList() }
    Box(Modifier.fillMaxSize()) {
        LazyVerticalGrid(
            state = gridState,
            columns = GridCells.Adaptive(minSize = 110.dp),
            contentPadding = PaddingValues(start = 12.dp, top = 12.dp, end = 12.dp, bottom = 88.dp),  // clears the A–Z button
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            if (inProgress.isNotEmpty()) {
                item(span = { GridItemSpan(maxLineSpan) }) {
                    Column {
                        Text(
                            "Continue Listening",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.padding(bottom = 8.dp)
                        )
                        LazyRow(
                            horizontalArrangement = Arrangement.spacedBy(12.dp)
                        ) {
                            items(inProgress) { item ->
                                ContinueListeningCard(
                                    book = item.book,
                                    baseUrl = baseUrl,
                                    onClick = { onBookClick(item.book.id) }
                                )
                            }
                        }
                        Spacer(Modifier.height(16.dp))
                        Text(
                            "All Books (${books.size})",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.onSurface
                        )
                    }
                }
            }

            items(books) { book ->
                BookGridItem(
                    book = book,
                    baseUrl = baseUrl,
                    isFavorite = book.id.toString() in favoriteBookIds,
                    isInToRead = book.id.toString() in toReadBookIds,
                    onClick = { onBookClick(book.id) },
                    onLongClick = { onBookLongPress(book) }
                )
            }
        }
        JumpToLetter(
            letters = letters,
            onJump = { i -> scope.launch { gridState.scrollToItem(i + if (inProgress.isNotEmpty()) 1 else 0) } },
            modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp)
        )
    }
}

@Composable
internal fun ContinueListeningCard(  // #7333 shared with the Pantheon shelf
    book: BookSummary,
    baseUrl: String,
    onClick: () -> Unit
) {
    Card(
        modifier = Modifier
            .width(140.dp)
            .clickable(onClick = onClick),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)
    ) {
        Column {
            BookCoverImage(
                book = book,
                baseUrl = baseUrl,
                modifier = Modifier
                    .fillMaxWidth()
                    .aspectRatio(1f)
                    .clip(RoundedCornerShape(topStart = 12.dp, topEnd = 12.dp))
            )
            Text(
                text = book.title,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(8.dp)
            )
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun BookGridItem(  // #7333 shared with the Pantheon shelf
    book: BookSummary,
    baseUrl: String,
    isFavorite: Boolean,
    isInToRead: Boolean,
    onClick: () -> Unit,
    onLongClick: () -> Unit
) {
    Column(
        modifier = Modifier.combinedClickable(onClick = onClick, onLongClick = onLongClick),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Box(modifier = Modifier.fillMaxWidth().aspectRatio(1f)) {
            BookCoverImage(
                book = book,
                baseUrl = baseUrl,
                modifier = Modifier.fillMaxSize().clip(RoundedCornerShape(8.dp))
            )
            // Overlap chips: star (favorite) top-end, bookmark (to-read)
            // top-start. Two ribbons make the state legible at a glance.
            if (isFavorite) {
                Icon(
                    Icons.Default.Star,
                    contentDescription = "Favorite",
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier
                        .align(Alignment.TopEnd)
                        .padding(4.dp)
                        .size(20.dp)
                )
            }
            if (isInToRead) {
                Icon(
                    Icons.Default.Bookmark,
                    contentDescription = "Want to read",
                    tint = MaterialTheme.colorScheme.tertiary,
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .padding(4.dp)
                        .size(20.dp)
                )
            }
        }
        Spacer(Modifier.height(4.dp))
        Text(
            text = book.title,
            style = MaterialTheme.typography.bodySmall,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth()
        )
        book.author?.let { author ->
            Text(
                text = author,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth()
            )
        }
    }
}

@Composable
internal fun BookCoverImage(  // #7380 the big-cover pager shares it
    book: BookSummary,
    baseUrl: String,
    modifier: Modifier = Modifier
) {
    if (book.hasCover) {
        AsyncImage(
            model = AudiplexApi.coverUrl(baseUrl, book.id),
            contentDescription = book.title,
            contentScale = ContentScale.Crop,
            modifier = modifier
        )
    } else {
        Box(
            modifier = modifier,
            contentAlignment = Alignment.Center
        ) {
            Icon(
                Icons.Default.Book,
                contentDescription = null,
                modifier = Modifier.size(48.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}

/** #8514: pinned over the Authors list, because he scrolls that list for authors who are only on the other tab. */
@Composable
fun SpokenSignpost(othersCount: Int, onClick: () -> Unit) {
    if (othersCount == 0) return
    Surface(onClick = onClick, color = MaterialTheme.colorScheme.secondaryContainer, modifier = Modifier.fillMaxWidth()) {
        Row(
            Modifier.heightIn(min = 48.dp).padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                "Spoken Word: $othersCount more author" + if (othersCount == 1) "" else "s",
                style = MaterialTheme.typography.titleMedium,
                modifier = Modifier.weight(1f)
            )
            Icon(Icons.AutoMirrored.Filled.ArrowForward, contentDescription = null)
        }
    }
}

/**
 * #10071: authors or series as a tree. Groups start collapsed; tapping one
 * expands its books in place (series in reading order, see LibraryGrouping).
 * [moreInSpoken] adds a line under an author who has recordings on the Spoken Word tab too; [onMore]
 * goes there. A group with no books is only that signpost. [openGroup] is opened and scrolled to once.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ExpandableGroupList(
    groups: List<BookGroup>,
    baseUrl: String,
    onBookClick: (Int) -> Unit,
    onBookLongPress: (BookSummary) -> Unit,
    label: (BookSummary) -> String?,
    emptyText: String,
    searching: Boolean = false,  // #7532
    moreInSpoken: Map<String, Int> = emptyMap(),
    onMore: (String) -> Unit = {},
    openGroup: String? = null,
    onGroupOpened: () -> Unit = {}
) {
    // Groups start closed; #7532: while searching they start open. A tap turns one the other way.
    val toggled = rememberSaveable(
        saver = listSaver<SnapshotStateList<String>, String>(
            save = { it.toList() },
            restore = { it.toMutableStateList() }
        )
    ) { mutableStateListOf() }
    if (searching && groups.isEmpty()) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text(emptyText, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center, modifier = Modifier.padding(32.dp))
        }
        return
    }

    fun isOpen(group: BookGroup) = (group.name in toggled) != searching
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val letters = remember(groups) { ListOrder.letters(groups) { it.name } }
    // open groups take more rows
    fun rowOf(index: Int) = groups.take(index).sumOf { 1 + if (isOpen(it)) it.books.size else 0 }
    LaunchedEffect(openGroup, groups) {
        val wanted = authorKey(openGroup ?: return@LaunchedEffect)
        val index = groups.indexOfFirst { authorKey(it.name) == wanted }
        if (index < 0) {
            if (groups.isNotEmpty()) onGroupOpened()  // not here: don't jump to it on some later load
            return@LaunchedEffect
        }
        groups[index].let { if (!isOpen(it)) toggled.add(it.name) }
        listState.scrollToItem(rowOf(index))
        onGroupOpened()
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(state = listState, contentPadding = PaddingValues(top = 8.dp, bottom = 88.dp)) {
            groups.forEach { group ->
                val open = isOpen(group)
                item(key = "group:${group.name}") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable {
                                if (group.books.isEmpty()) onMore(group.name)
                                else if (!toggled.remove(group.name)) toggled.add(group.name)
                            }
                            .padding(vertical = 12.dp, horizontal = 16.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                text = group.name,
                                style = MaterialTheme.typography.bodyLarge,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis
                            )
                            moreInSpoken[group.name]?.let { n ->
                                Text(
                                    text = if (group.books.isEmpty()) "$n in Spoken Word" else "$n more in Spoken Word",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.primary,
                                    modifier = Modifier.clickable { onMore(group.name) }.padding(vertical = 8.dp)
                                )
                            }
                        }
                        if (group.books.isNotEmpty()) Text(
                            text = if (group.books.size == 1) "1 book" else "${group.books.size} books",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Icon(
                            if (group.books.isEmpty()) Icons.AutoMirrored.Filled.ArrowForward
                            else if (open) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = if (group.books.isEmpty()) null else if (open) "Collapse" else "Expand",
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(start = 8.dp)
                        )
                    }
                }
                if (open) {
                    items(group.books, key = { "book:${group.name}:${it.id}" }) { book ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .combinedClickable(
                                    onClick = { onBookClick(book.id) },
                                    onLongClick = { onBookLongPress(book) }
                                )
                                .padding(start = 32.dp, end = 16.dp, top = 6.dp, bottom = 6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            BookCoverImage(
                                book = book,
                                baseUrl = baseUrl,
                                modifier = Modifier.size(48.dp).clip(RoundedCornerShape(6.dp))
                            )
                            Spacer(Modifier.width(12.dp))
                            Column(Modifier.weight(1f)) {
                                Text(
                                    text = book.title,
                                    style = MaterialTheme.typography.bodyMedium,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                label(book)?.let { line ->
                                    Text(
                                        text = line,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
        JumpToLetter(  // #8514
            letters = letters,
            onJump = { i -> scope.launch { listState.scrollToItem(rowOf(i)) } },
            modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp)
        )
    }
}

/** #7532: author/series groups trimmed to the search (a matching name keeps the whole group). */
internal fun searchGroups(groups: List<BookGroup>, query: String): List<BookGroup> =
    SearchFilter.groups(groups, query, { it.name }, { it.books }, { g, books -> g.copy(books = books) })

/** Names the list it looked in: "no books match" was untrue of a book one tab over (#8514). */
private fun noMatch(list: String, query: String) = "Nothing in $list matches \"${query.trim()}\"."
