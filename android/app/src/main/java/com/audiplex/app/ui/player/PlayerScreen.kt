package com.audiplex.app.ui.player

import androidx.compose.foundation.clickable
import androidx.compose.foundation.background  // #5684
import androidx.compose.foundation.gestures.detectVerticalDragGestures  // #5684
import androidx.compose.runtime.rememberUpdatedState  // #5684
import androidx.compose.material.icons.filled.Delete  // #5684
import androidx.compose.material.icons.filled.DragHandle  // #5684
import androidx.compose.material3.SwipeToDismissBox  // #5684
import androidx.compose.material3.SwipeToDismissBoxValue  // #5684
import androidx.compose.material3.rememberSwipeToDismissBoxState  // #5684
import androidx.compose.ui.graphics.graphicsLayer  // #5684
import androidx.compose.ui.zIndex  // #5684
import com.audiplex.app.playback.MusicQueueItem  // #5684
import com.audiplex.app.playback.dragTarget  // #5684
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Bedtime
import androidx.compose.material.icons.filled.Book
import androidx.compose.material.icons.filled.Forward30
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Replay10
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.Timer
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material.icons.automirrored.filled.StarHalf  // #6117
import androidx.compose.foundation.gestures.detectTapGestures  // #6117
import androidx.compose.ui.input.pointer.pointerInput  // #6117
import androidx.compose.material.icons.filled.SkipPrevious
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import coil3.compose.AsyncImage
import com.audiplex.app.ui.common.HomeAction  // #5396
import com.audiplex.app.data.api.AudiplexApi
import com.audiplex.app.playback.BedState
import com.audiplex.app.playback.MusicQueueState
import com.audiplex.app.playback.PlayerKind
import com.audiplex.app.playback.ChapterSeek  // #4219
import com.audiplex.app.playback.SkipInterval  // #4220
import com.audiplex.app.ui.common.SettingsAction  // #4221
import androidx.compose.foundation.ExperimentalFoundationApi  // #4220
import com.audiplex.app.ui.common.ItemActionSheet  // #5485
import com.audiplex.app.ui.common.ItemKind
import androidx.compose.foundation.combinedClickable  // #4220
import androidx.compose.material.icons.filled.FastForward  // #4220
import androidx.compose.material.icons.filled.Forward10  // #4220
import androidx.compose.material.icons.filled.Replay  // #4220
import androidx.compose.material.icons.filled.Replay30  // #4220
import androidx.compose.material.icons.filled.Shuffle  // #3295
import androidx.compose.material.icons.filled.Repeat  // #5336
import androidx.compose.material.icons.filled.RepeatOne  // #5336
import androidx.media3.common.Player  // #5336
import androidx.compose.material3.DropdownMenu  // #4220
import androidx.compose.material3.DropdownMenuItem  // #4220

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlayerScreen(
    onBack: () -> Unit,
    viewModel: PlayerViewModel = hiltViewModel()
) {
    val kind by viewModel.playerKind.collectAsState()
    val book by viewModel.currentBook.collectAsState()
    val music by viewModel.currentMusic.collectAsState()
    val ratings by viewModel.ratings.collectAsState()
    val streamTitle by viewModel.currentStreamTitle.collectAsState()
    val isPlaying by viewModel.isPlaying.collectAsState()
    val shuffleOn by viewModel.shuffleOn.collectAsState()  // #3295
    val repeatMode by viewModel.repeatMode.collectAsState()  // #5336
    val positionMs by viewModel.positionMs.collectAsState()
    val durationMs by viewModel.durationMs.collectAsState()
    val chapterIndex by viewModel.currentChapterIndex.collectAsState()
    val skipSeconds by viewModel.skipSeconds.collectAsState()  // #4220
    val sleepMinutesLeft by viewModel.sleepMinutesLeft.collectAsState()
    val bedState by viewModel.bedState.collectAsState()
    val sleepBedLevel by viewModel.sleepBedLevel.collectAsState()
    val sleepBookLevel by viewModel.sleepBookLevel.collectAsState()  // #5282
    val mixPreview by viewModel.mixPreview.collectAsState()  // #5282
    val sleepBeds by viewModel.sleepBeds.collectAsState()
    val sleepBedsError by viewModel.sleepBedsError.collectAsState()
    val defaultSleepBedId by viewModel.defaultSleepBedId.collectAsState()
    val controllerMeta by viewModel.controllerMetadata.collectAsState()
    var showSleep by remember { mutableStateOf(false) }
    // #5485: long-press the title for the file's location and (for a book) a download.
    var sheetFor by remember { mutableStateOf<SheetTarget?>(null) }
    sheetFor?.let { (sheetKind, id, title) ->
        ItemActionSheet(
            title = title,
            subtitle = null,
            kind = sheetKind,
            isFavorited = false,
            onDismiss = { sheetFor = null },
            onToggleFavorite = null,
            itemId = id
        )
    }
    // #7528: a queue gets the room under the controls (the cover shrinks for it).
    val queue = music?.takeIf { kind == PlayerKind.Music && it.items.size > 1 }

    if (showSleep) {
        SleepDialog(
            beds = sleepBeds,
            defaultBedId = defaultSleepBedId,
            bedsError = sleepBedsError,
            minutesLeft = sleepMinutesLeft,
            bedState = bedState,
            bedLevel = sleepBedLevel,
            onBedLevel = { viewModel.setSleepBedLevel(it) },
            bookLevel = sleepBookLevel,
            onBookLevel = { viewModel.setSleepBookLevel(it) },
            previewing = mixPreview,
            onStartPreview = { viewModel.startMixPreview(it) },
            onStopPreview = { viewModel.stopMixPreview() },
            onRetryBeds = { viewModel.loadSleepBeds() },
            onStart = { minutes, bed, fadeSeconds -> viewModel.startSleep(minutes, bed, fadeSeconds) },
            onExtend = { viewModel.extendSleep() },
            onCancel = { viewModel.cancelSleep() },
            onStopBed = { viewModel.stopSleepBed() },
            onRestartBed = { viewModel.restartSleepBed() },
            onDismiss = { showSleep = false },
        )
    }

    Column(
        modifier = Modifier.fillMaxSize(),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        TopAppBar(
            title = { Text("Now Playing") },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            },
            actions = {
                // #3714: sleep button. Tinted while a fade is armed or the bed plays.
                if (kind != null) {
                    IconButton(onClick = { viewModel.loadSleepBeds(); showSleep = true }) {
                        Icon(
                            Icons.Default.Bedtime,
                            contentDescription = "Sleep",
                            tint = if (bedState == BedState.Stopped)
                                MaterialTheme.colorScheme.error  // #4018: the bed died
                            else if (sleepMinutesLeft != null || bedState != BedState.Off)
                                MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                HomeAction()  // #5396
                SettingsAction()  // #4221
            },
            colors = TopAppBarDefaults.topAppBarColors(
                containerColor = MaterialTheme.colorScheme.surface
            )
        )

        if (kind == null) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                // #7528: the session is playing something this screen hasn't loaded yet.
                Text(
                    controllerMeta?.title?.let { "Loading the queue for \"$it\"…" } ?: "Nothing playing",
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            return
        }

        Spacer(Modifier.height(16.dp))

        // Cover + title block
        when (kind) {
            PlayerKind.Audiobook -> {
                val currentBook = book ?: return
                CoverArt(
                    coverUrl = if (currentBook.hasCover)
                        AudiplexApi.coverUrl(viewModel.getBaseUrl(), currentBook.id) else null,
                    contentDescription = currentBook.title,
                    fallbackIcon = Icons.Default.Book
                )
                Spacer(Modifier.height(24.dp))
                TitleBlock(
                    title = currentBook.title,
                    subtitle = currentBook.author,
                    detail = currentBook.chapters.getOrNull(chapterIndex)?.title,
                    onLongPress = { sheetFor = SheetTarget(ItemKind.Book, currentBook.id, currentBook.title) }
                )
            }
            PlayerKind.Music -> {
                val currentMusic = music ?: return
                val track = currentMusic.items.getOrNull(currentMusic.currentIndex)
                val albumId = track?.albumId
                val coverUrl = if (track?.albumHasCover == true && albumId != null)
                    AudiplexApi.musicCoverUrl(viewModel.getBaseUrl(), albumId) else null
                CoverArt(
                    coverUrl = coverUrl,
                    contentDescription = track?.track?.title ?: "",
                    fallbackIcon = Icons.Default.MusicNote,
                    widthFraction = if (queue != null) 0.4f else 0.7f  // #7528
                )
                Spacer(Modifier.height(if (queue != null) 12.dp else 24.dp))
                TitleBlock(
                    title = track?.track?.title ?: "",
                    subtitle = track?.track?.artistName,
                    detail = track?.albumTitle,
                    onLongPress = track?.track?.let { t -> { sheetFor = SheetTarget(ItemKind.Track, t.id, t.title) } }
                )
                // Rating lives on music only: the DJ picks tracks, and a
                // chapter of an audiobook is not a thing you rate (#3024).
                track?.track?.id?.let { trackId ->
                    Spacer(Modifier.height(12.dp))
                    StarRating(
                        rating = ratings[trackId] ?: 0.0,  // #6117
                        onTap = { star -> viewModel.rateTrack(trackId, star) },  // #5681
                        onClear = { viewModel.rateTrack(trackId, 0, clear = true) },  // #5681
                    )
                }
            }
            PlayerKind.Stream -> {
                val title = streamTitle ?: return
                CoverArt(
                    coverUrl = null,
                    contentDescription = title,
                    fallbackIcon = Icons.Default.MusicNote
                )
                Spacer(Modifier.height(24.dp))
                TitleBlock(
                    title = title,
                    subtitle = "Radio Free Luna",
                    detail = "Live stream"
                )
            }
            null -> Unit
        }

        if (queue == null) Spacer(Modifier.weight(1f)) else Spacer(Modifier.height(12.dp))

        // Seek bar — for music, scoped to current track; for audiobook, scoped to whole book.
        // A stream is endless/live with no known duration, so it has no seek bar (Slider is
        // skipped below for Stream — the 1L here is just an unused fallback for the range calc).
        val effectiveDuration = when (kind) {
            PlayerKind.Music -> durationMs.coerceAtLeast(1L)
            PlayerKind.Audiobook -> {
                val b = book
                if (durationMs > 0) durationMs
                else (b?.durationSeconds?.let { (it * 1000).toLong() } ?: 1L)
            }
            PlayerKind.Stream -> 1L
            null -> 1L
        }
        var isSeeking by remember { mutableStateOf(false) }
        var seekPosition by remember { mutableFloatStateOf(0f) }
        // #4219: an audiobook's bar spans the current chapter; seekPosition is then an
        // offset into it. No usable chapter = whole book, as before.
        var dragSpan by remember { mutableStateOf<ChapterSeek.Span?>(null) }
        val liveSpan = if (kind == PlayerKind.Audiobook)
            book?.let { ChapterSeek.span(it.chapters, chapterIndex, effectiveDuration) } else null
        val chapterSpan = if (isSeeking) dragSpan else liveSpan  // a drag keeps the chapter it started in
        val barPosition = chapterSpan?.offsetOf(positionMs) ?: positionMs
        val barLength = chapterSpan?.lengthMs ?: effectiveDuration

        if (kind != PlayerKind.Stream) Column(modifier = Modifier.padding(horizontal = 24.dp)) {
            Slider(
                value = if (isSeeking) seekPosition else barPosition.toFloat(),  // #4219
                onValueChange = {
                    if (!isSeeking) dragSpan = liveSpan  // #4219
                    isSeeking = true
                    seekPosition = it
                },
                onValueChangeFinished = {
                    viewModel.seekTo(chapterSpan?.bookMsOf(seekPosition.toLong()) ?: seekPosition.toLong())  // #4219
                    isSeeking = false
                },
                valueRange = 0f..barLength.toFloat().coerceAtLeast(1f),  // #4219
                colors = SliderDefaults.colors(
                    thumbColor = MaterialTheme.colorScheme.primary,
                    activeTrackColor = MaterialTheme.colorScheme.primary
                )
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Text(
                    text = viewModel.formatTime(if (isSeeking) seekPosition.toLong() else barPosition),  // #4219
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Text(
                    text = viewModel.formatTime(barLength),  // #4219
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            if (chapterSpan != null) {  // #4219: the whole book, as a second readout
                val bookMs = if (isSeeking) chapterSpan.bookMsOf(seekPosition.toLong()) else positionMs
                Text(
                    text = "Book ${viewModel.formatTime(bookMs)} / ${viewModel.formatTime(effectiveDuration)}",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.fillMaxWidth(),
                    textAlign = TextAlign.Center
                )
            }
        }

        Spacer(Modifier.height(16.dp))

        // Controls
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.Center,
            verticalAlignment = Alignment.CenterVertically
        ) {
            if (kind == PlayerKind.Music) Spacer(Modifier.width(48.dp))  // #3295 keeps Play centred opposite Shuffle
            IconButton(onClick = { viewModel.previousChapter() }) {
                Icon(
                    Icons.Default.SkipPrevious,
                    contentDescription = if (kind == PlayerKind.Music) "Previous track" else "Previous chapter",
                    modifier = Modifier.size(32.dp)
                )
            }

            Spacer(Modifier.width(8.dp))

            // Skip controls only for audiobook
            if (kind == PlayerKind.Audiobook) {
                SkipButton(back = true, seconds = skipSeconds,  // #4220
                    onClick = { viewModel.skipBack() }, onPick = { viewModel.setSkipSeconds(it) })
                Spacer(Modifier.width(16.dp))
            }

            FilledIconButton(
                onClick = { viewModel.togglePlayPause() },
                modifier = Modifier.size(64.dp),
                shape = CircleShape,
                colors = IconButtonDefaults.filledIconButtonColors(
                    containerColor = MaterialTheme.colorScheme.primary
                )
            ) {
                Icon(
                    if (isPlaying) Icons.Default.Pause else Icons.Default.PlayArrow,
                    contentDescription = if (isPlaying) "Pause" else "Play",
                    modifier = Modifier.size(36.dp)
                )
            }

            if (kind == PlayerKind.Audiobook) {
                Spacer(Modifier.width(16.dp))
                SkipButton(back = false, seconds = skipSeconds,  // #4220
                    onClick = { viewModel.skipForward() }, onPick = { viewModel.setSkipSeconds(it) })
            }

            Spacer(Modifier.width(8.dp))

            IconButton(onClick = { viewModel.nextChapter() }) {
                Icon(
                    Icons.Default.SkipNext,
                    contentDescription = if (kind == PlayerKind.Music) "Next track" else "Next chapter",
                    modifier = Modifier.size(32.dp)
                )
            }

            if (kind == PlayerKind.Music) {  // #7295 D: stop at the end of this song (the desktop's button); re-arms per song
                val stopArmed by viewModel.stopAfterArmed.collectAsState()  // #7295 review: the service state, not a screen-local flag
                IconButton(onClick = {
                    if (stopArmed) viewModel.cancelStopAfterCurrent() else viewModel.stopAfterCurrent()
                }) {
                    Icon(
                        Icons.Default.Timer,
                        contentDescription = if (stopArmed) "Stopping after this song (tap to cancel)" else "Stop after this song",
                        tint = if (stopArmed) MaterialTheme.colorScheme.primary
                               else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                        modifier = Modifier.size(26.dp)
                    )
                }
            }

            if (kind == PlayerKind.Music) {  // #3295 shuffle on/off for whatever is queued
                IconButton(onClick = { viewModel.toggleShuffle() }) {
                    Icon(
                        Icons.Default.Shuffle,
                        contentDescription = if (shuffleOn) "Shuffle on" else "Shuffle off",
                        tint = if (shuffleOn) MaterialTheme.colorScheme.primary
                               else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                        modifier = Modifier.size(26.dp)
                    )
                }
                IconButton(onClick = { viewModel.toggleRepeat() }) {  // #5336 off, all, one
                    Icon(
                        if (repeatMode == Player.REPEAT_MODE_ONE) Icons.Default.RepeatOne else Icons.Default.Repeat,
                        contentDescription = when (repeatMode) {
                            Player.REPEAT_MODE_ALL -> "Repeating the queue"
                            Player.REPEAT_MODE_ONE -> "Repeating this song"
                            else -> "Repeat off"
                        },
                        tint = if (repeatMode != Player.REPEAT_MODE_OFF) MaterialTheme.colorScheme.primary
                               else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                        modifier = Modifier.size(26.dp)
                    )
                }
            }
        }

        // Visible queue (#3105/#993): the DJ session Todd walks up to should
        // show what is queued and where he is in it, and let him jump around.
        // #7528: right under the controls, filling the rest of the screen.
        if (queue != null) {
            Spacer(Modifier.height(12.dp))
            UpNextQueue(
                queue = queue,
                onTrackClick = { viewModel.seekToTrack(it) },
                onRemove = { viewModel.removeQueueTrack(it) },  // #5684
                onMove = { from, to -> viewModel.moveQueueTrack(from, to) },  // #5684
                modifier = Modifier.weight(1f),
            )
        }

        Spacer(Modifier.height(if (queue != null) 8.dp else 24.dp))
    }
}

/**
 * The now-playing queue, current track marked, every row tappable to jump
 * straight there (#3105/#993). Header doubles as the "8/11" position readout
 * Todd was missing. Scrolls internally so it never pushes the transport
 * controls off-screen. #7528: opens on the current song (a DJ queue 18 songs in
 * used to show song 1 first) and follows it as the songs change.
 */
@Composable
private fun UpNextQueue(
    queue: MusicQueueState,
    onTrackClick: (Int) -> Unit,
    onRemove: (Int) -> Unit,  // #5684
    onMove: (Int, Int) -> Unit,  // #5684
    modifier: Modifier = Modifier,
) {
    val listState = rememberLazyListState(initialFirstVisibleItemIndex = queue.currentIndex)
    LaunchedEffect(queue.currentIndex) { listState.animateScrollToItem(queue.currentIndex) }
    var dragFrom by remember { mutableStateOf<Int?>(null) }  // #5684
    var dragOffset by remember { mutableStateOf(0f) }  // #5684
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
    ) {
        Text(
            text = "Up next · ${queue.currentIndex + 1}/${queue.items.size}",
            style = MaterialTheme.typography.titleSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(start = 8.dp, bottom = 4.dp)
        )
        LazyColumn(
            state = listState,
            modifier = Modifier.fillMaxWidth()
        ) {
            itemsIndexed(queue.items, key = { index, item -> "${item.track.id}-$index" }) { index, item ->  // #5684
                val isCurrent = index == queue.currentIndex
                val dragging = dragFrom == index  // #5684
                // #5684: a swipe either way removes the song (never the playing one). The state
                // outlives a track change, so it reads the CURRENT isCurrent, not the first one.
                val playingNow by rememberUpdatedState(isCurrent)
                val swipe = rememberSwipeToDismissBoxState(confirmValueChange = { value ->
                    if (value != SwipeToDismissBoxValue.Settled && !playingNow) { onRemove(index); true } else false
                })
                SwipeToDismissBox(
                    state = swipe,
                    enableDismissFromStartToEnd = !isCurrent,
                    enableDismissFromEndToStart = !isCurrent,
                    backgroundContent = {
                        Box(
                            Modifier.fillMaxSize().padding(horizontal = 16.dp),
                            contentAlignment = Alignment.CenterEnd,
                        ) { Icon(Icons.Default.Delete, contentDescription = "Remove from queue") }
                    },
                    modifier = Modifier
                        .zIndex(if (dragging) 1f else 0f)
                        .graphicsLayer { translationY = if (dragging) dragOffset else 0f },
                ) {
                    QueueRow(
                        item = item,
                        index = index,
                        isCurrent = isCurrent,
                        onClick = { onTrackClick(index) },
                        handle = Modifier.pointerInput(index, queue.items.size) {  // #5684 drag the handle to reorder
                            detectVerticalDragGestures(  // vertical only: never fights the swipe
                                onDragStart = { dragFrom = index; dragOffset = 0f },
                                onDragEnd = {
                                    val rowPx = listState.layoutInfo.visibleItemsInfo
                                        .firstOrNull { it.index == index }?.size?.toFloat() ?: 0f
                                    val to = dragTarget(index, dragOffset, rowPx, queue.items.size)
                                    dragFrom = null; dragOffset = 0f
                                    if (to != index) onMove(index, to)
                                },
                                onDragCancel = { dragFrom = null; dragOffset = 0f },
                                onVerticalDrag = { change, amount -> change.consume(); dragOffset += amount },
                            )
                        },
                    )
                }
            }
        }
    }
}

@Composable
private fun QueueRow(  // #5684 one Up-next row; [handle] is the drag handle's gesture
    item: MusicQueueItem,
    index: Int,
    isCurrent: Boolean,
    onClick: () -> Unit,
    handle: Modifier,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.surface)  // #5684 covers the swipe background
            .clickable(onClick = onClick)
            .padding(vertical = 8.dp, horizontal = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        if (isCurrent) {
            Icon(
                Icons.Default.MusicNote,
                contentDescription = "Now playing",
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(18.dp)
            )
        } else {
            Text(
                text = "${index + 1}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier = Modifier.width(18.dp)
            )
        }
        Spacer(Modifier.width(12.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = item.track.title,
                style = MaterialTheme.typography.bodyMedium,
                color = if (isCurrent)
                    MaterialTheme.colorScheme.primary
                else
                    MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            item.track.artistName?.let {
                Text(
                    text = it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }
        Icon(  // #5684
            Icons.Default.DragHandle,
            contentDescription = "Drag to reorder",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(40.dp).then(handle).padding(8.dp),
        )
    }
}

@Composable
private fun CoverArt(
    coverUrl: String?,
    contentDescription: String,
    fallbackIcon: ImageVector,
    widthFraction: Float = 0.7f,
) {
    if (coverUrl != null) {
        AsyncImage(
            model = coverUrl,
            contentDescription = contentDescription,
            contentScale = ContentScale.Crop,
            modifier = Modifier
                .fillMaxWidth(widthFraction)
                .aspectRatio(1f)
                .clip(RoundedCornerShape(16.dp))
        )
    } else {
        Box(
            modifier = Modifier
                .fillMaxWidth(widthFraction)
                .aspectRatio(1f)
                .clip(RoundedCornerShape(16.dp)),
            contentAlignment = Alignment.Center
        ) {
            Icon(
                fallbackIcon,
                contentDescription = null,
                modifier = Modifier.size(96.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}

/** #5485: what the title long-press sheet is about. */
private data class SheetTarget(val kind: ItemKind, val id: Int, val title: String)

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun TitleBlock(title: String, subtitle: String?, detail: String?, onLongPress: (() -> Unit)? = null) {
    Text(
        text = title,
        style = MaterialTheme.typography.titleLarge,
        textAlign = TextAlign.Center,
        maxLines = 2,
        overflow = TextOverflow.Ellipsis,
        modifier = Modifier.padding(horizontal = 32.dp)
            .then(if (onLongPress != null) Modifier.combinedClickable(onClick = {}, onLongClick = onLongPress) else Modifier)
    )
    subtitle?.let {
        Text(
            text = it,
            style = MaterialTheme.typography.bodyLarge,
            color = MaterialTheme.colorScheme.primary,
            textAlign = TextAlign.Center,
            modifier = Modifier.padding(horizontal = 32.dp)
        )
    }
    detail?.let {
        Spacer(Modifier.height(4.dp))
        Text(
            text = it,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(horizontal = 32.dp)
        )
    }
}


/**
 * Five taps' worth of taste signal (#3024).
 *
 * Tapping the star that is already set clears the rating — the natural way to
 * undo a mis-tap, and the only affordance for "actually, no opinion" that
 * does not need a second control.
 */
@Composable
private fun StarRating(rating: Double, onTap: (Int) -> Unit, onClear: () -> Unit) {
    // #5681: one tap target per star (no half zones). Tap = that star, tap again = +half,
    // again = back to whole; long-press clears. Bigger targets for eyes-light use.
    // #6785: the gesture below outlives a track change (its key is only the star), so it must
    // read the CURRENT callbacks; capturing them directly rated (and cleared) the first song.
    val tap by rememberUpdatedState(onTap)
    val clear by rememberUpdatedState(onClear)
    Row(
        horizontalArrangement = Arrangement.Center,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        (1..5).forEach { star ->
            val fill = starFill(star, rating)
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .size(56.dp)  // #5681 was 48
                    .pointerInput(star) {
                        detectTapGestures(onTap = { tap(star) }, onLongPress = { clear() })  // #5681 #6785
                    },
            ) {
                Icon(
                    imageVector = when (fill) {
                        StarFill.FULL -> Icons.Filled.Star
                        StarFill.HALF -> Icons.AutoMirrored.Filled.StarHalf
                        StarFill.EMPTY -> Icons.Filled.StarBorder
                    },
                    contentDescription = "Star $star: tap for $star, tap again for ${star + 0.5}, long-press to clear",
                    modifier = Modifier.size(36.dp),  // #5681
                    tint = if (fill != StarFill.EMPTY)
                        MaterialTheme.colorScheme.primary
                    else
                        MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}


/**
 * #4220: tap skips by Todd's chosen size; long-press picks it (10 s, 30 s, 1 min,
 * 5 min). The icon shows the size. Lock-screen and notification skips stay 30 s.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SkipButton(back: Boolean, seconds: Int, onClick: () -> Unit, onPick: (Int) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val icon = when {
        back && seconds == 10 -> Icons.Default.Replay10
        back && seconds == 30 -> Icons.Default.Replay30
        back -> Icons.Default.Replay
        seconds == 10 -> Icons.Default.Forward10
        seconds == 30 -> Icons.Default.Forward30
        else -> Icons.Default.FastForward
    }
    val what = if (back) "Skip back" else "Skip forward"
    Box(
        modifier = Modifier
            .size(48.dp)
            .clip(CircleShape)
            .combinedClickable(onClick = onClick, onLongClick = { menu = true }),
        contentAlignment = Alignment.Center
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Icon(icon, contentDescription = "$what ${SkipInterval.label(seconds)}", modifier = Modifier.size(if (seconds >= 60) 28.dp else 36.dp))
            if (seconds >= 60) Text(SkipInterval.label(seconds), style = MaterialTheme.typography.labelSmall)
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            SkipInterval.CHOICES_S.forEach { s ->
                DropdownMenuItem(
                    text = { Text(SkipInterval.label(s) + if (s == seconds) "  ✓" else "") },
                    onClick = { menu = false; onPick(s) }
                )
            }
        }
    }
}
