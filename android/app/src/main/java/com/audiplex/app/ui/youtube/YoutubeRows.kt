package com.audiplex.app.ui.youtube

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.audiplex.app.playback.EpisodeSpot
import com.audiplex.app.ui.detail.ChapterTapGuard
import com.audiplex.app.ui.library.BookCoverImage
import java.time.LocalDate

/** #8513: one channel. The row opens it; the button at the right plays it. */
@Composable
fun YoutubeChannelRow(
    row: ChannelRow,
    baseUrl: String,
    today: LocalDate,
    starting: Boolean,
    onOpen: () -> Unit,
    onPlay: () -> Unit,
    onLongPress: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .rowTap(onTap = onOpen, onLongPress = onLongPress)
            .padding(start = 16.dp, end = 4.dp, top = 10.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BookCoverImage(book = row.book, baseUrl = baseUrl, modifier = Modifier.size(48.dp).clip(RoundedCornerShape(6.dp)))
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(row.book.title, style = MaterialTheme.typography.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
            row.latest?.let {
                Text(
                    "${YoutubeLists.dayLabel(it.day, today)}: ${it.title}",
                    style = MaterialTheme.typography.bodyMedium,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    YoutubeLists.countLabel(row),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            row.resume?.let {
                Text(
                    "Play goes back to: ${it.title}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        PlayButton("Play ${row.book.title}", starting, onPlay)
    }
    HorizontalDivider()
}

@Composable
fun PlayButton(label: String, starting: Boolean, onPlay: () -> Unit) {
    IconButton(onClick = onPlay) {
        if (starting) CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp)
        else Icon(Icons.Default.PlayArrow, contentDescription = label, tint = MaterialTheme.colorScheme.primary)
    }
}

/** #8513: one episode. A tap plays it from where it was left. */
@Composable
fun YoutubeEpisodeRow(
    episode: Episode,
    spot: EpisodeSpot?,
    today: LocalDate,
    showChannel: Boolean,
    isPlaying: Boolean,
    onPlay: () -> Unit,
) {
    val heard = spot?.heard == true && spot.offset <= 0
    val status = if (isPlaying) "Playing now" else YoutubeLists.statusLabel(episode, spot)
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .rowTap(onTap = onPlay, onLongPress = null)
            .padding(horizontal = 16.dp, vertical = 10.dp)
    ) {
        if (showChannel) {
            Text(
                episode.channel,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Text(
            episode.title,
            style = MaterialTheme.typography.bodyLarge,
            fontWeight = if (heard) FontWeight.Normal else FontWeight.SemiBold,
            color = if (heard) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface,
            maxLines = 3,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            "${YoutubeLists.dayLabel(episode.day, today)} · ${YoutubeLists.lengthLabel(episode.lengthSeconds)} · $status",
            style = MaterialTheme.typography.bodyMedium,
            color = if (heard) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.primary,
        )
        if (spot != null && spot.offset > 0 && episode.lengthSeconds > 0) {
            LinearProgressIndicator(
                progress = { (spot.offset / episode.lengthSeconds).toFloat().coerceIn(0f, 1f) },
                modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
            )
        }
    }
    HorizontalDivider()
}

/** A row tap that ignores the edge back swipe, as the chapter list does (#7382). */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun Modifier.rowTap(onTap: () -> Unit, onLongPress: (() -> Unit)?): Modifier {
    var downX by remember { mutableFloatStateOf(Float.NaN) }  // NaN = no touch seen (TalkBack click): never edge
    var rowWidth by remember { mutableFloatStateOf(0f) }
    val edgePx = with(LocalDensity.current) { ChapterTapGuard.EDGE_DP.dp.toPx() }
    return this
        .onSizeChanged { rowWidth = it.width.toFloat() }
        .pointerInput(Unit) {
            awaitEachGesture {
                downX = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial).position.x
                waitForUpOrCancellation(PointerEventPass.Final)  // after the click has read it
                downX = Float.NaN
            }
        }
        .combinedClickable(
            onClick = { if (!ChapterTapGuard.inEdgeBand(downX, rowWidth, edgePx)) onTap() },
            onLongClick = onLongPress,
        )
}
