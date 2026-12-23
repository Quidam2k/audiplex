package com.audiplex.app.ui.library

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.download.ResumeInfo

/**
 * #7380 (default-and-veto, approved in plan-back 61854): the big-cover pager follows the Books
 * chip. On All it opens with Continue Listening books first, then the rest in list order; on
 * Favorites / Want to read / Recently added it is exactly that list.
 */
fun bigCoverBooks(
    shown: List<BookSummary>,
    inProgress: List<InProgressBook>,
    isAllMode: Boolean
): List<BookSummary> {
    if (!isAllMode) return shown
    val started = inProgress.map { it.book }.distinctBy { it.id }
    val startedIds = started.mapTo(HashSet()) { it.id }
    return started + shown.filter { it.id !in startedIds }
}

/** Tap on a big cover: pick up where he left off, or start at the top. */
fun startSecondsFor(resume: ResumeInfo): Double =
    if (resume.hasProgress && !resume.isFinished) resume.positionSeconds else 0.0

@Composable
fun BigCoverPager(
    books: List<BookSummary>,
    baseUrl: String,
    emptyMessage: String?,
    resetKey: Any,  // the Books chip: a new chip starts again at the first cover
    onPlay: (Int) -> Unit,
    searchOpen: Boolean = false,  // #8514: Back closes an open search box first
    onClose: () -> Unit
) {
    BackHandler(enabled = !searchOpen, onBack = onClose)
    Column(modifier = Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.End
        ) {
            IconButton(onClick = onClose) {
                Icon(Icons.Default.Close, contentDescription = "Back to the list")
            }
        }
        if (books.isEmpty()) {
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                Text(
                    emptyMessage ?: "No books here.",
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(32.dp)
                )
            }
            return
        }
        key(resetKey) {
        val pagerState = rememberPagerState(pageCount = { books.size })
        HorizontalPager(
            state = pagerState,
            modifier = Modifier.weight(1f).fillMaxWidth(),
            key = { page -> books.getOrNull(page)?.id ?: page }  // a refresh keeps the same book on screen
        ) { page ->
            val book = books[page]
            Column(
                modifier = Modifier.fillMaxSize().padding(horizontal = 20.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                BookCoverImage(
                    book = book,
                    baseUrl = baseUrl,
                    modifier = Modifier
                        .fillMaxWidth()
                        .aspectRatio(1f)
                        .clip(RoundedCornerShape(16.dp))
                        .semantics { contentDescription = "Play ${book.title}" }
                        .clickable { onPlay(book.id) }
                )
                Spacer(Modifier.height(20.dp))
                Text(
                    book.title,
                    style = MaterialTheme.typography.headlineMedium,
                    textAlign = TextAlign.Center,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis
                )
                book.author?.let {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        it,
                        style = MaterialTheme.typography.titleLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                Spacer(Modifier.height(12.dp))
                Text(
                    "${page + 1} of ${books.size}  ·  tap the cover to play",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
        }
    }
}
