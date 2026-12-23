package com.audiplex.app.data

import android.os.SystemClock
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.library.BookGroup
import com.audiplex.app.ui.library.groupByAuthor
import com.audiplex.app.ui.pantheon.isPantheon
import com.audiplex.app.ui.spoken.SHELF_SPOKEN
import com.audiplex.app.ui.youtube.isYoutube
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import javax.inject.Inject
import javax.inject.Singleton

/** The Spoken Word shelf: every recording, and the same recordings by author, A to Z. */
data class SpokenShelf(val books: List<BookSummary> = emptyList(), val authors: List<BookGroup> = emptyList()) {
    companion object {
        /**
         * What the server's answer to ?shelf=spoken_word holds. A server from before the shelf ignores
         * the parameter and sends its whole library; that means "none yet", not two shelves mixed up.
         */
        fun of(answer: List<BookSummary>): SpokenShelf =
            if (answer.any { it.isYoutube() || it.isPantheon() }) SpokenShelf()
            else SpokenShelf(answer, groupByAuthor(answer))
    }
}

/**
 * #8514 #8345: loads the Spoken Word shelf (about 700 KB) once an hour and keeps it, per server and
 * account. An empty answer is not kept, so it is asked for again.
 */
@Singleton
class SpokenStore internal constructor(
    private val account: Flow<String>,
    private val now: () -> Long,
    private val fetch: suspend () -> List<BookSummary>,
) {
    @Inject constructor(apiHolder: ApiServiceHolder, settingsStore: SettingsStore) : this(
        account = combine(settingsStore.serverUrl, settingsStore.username) { url, user -> "$url|$user" },
        now = SystemClock::elapsedRealtime,
        fetch = {
            val api = apiHolder.api ?: throw IllegalStateException("No server configured")
            api.getBooks(shelf = SHELF_SPOKEN)
        },
    )

    private class Kept(val account: String, val at: Long, val shelf: SpokenShelf)

    private val lock = Mutex()
    private val kept = MutableStateFlow<Kept?>(null)

    /** What is loaded for the account signed in, whoever loaded it; empty until something is. */
    val loaded: Flow<SpokenShelf> = combine(kept, account) { k, current ->
        k?.takeIf { it.account == current }?.shelf ?: NONE
    }.distinctUntilChanged { a, b -> a === b }

    /** The shelf, from memory unless [force]d or an hour old. Throws when the server can't be reached. */
    suspend fun shelf(force: Boolean = false): SpokenShelf = lock.withLock {
        val account = this.account.first()
        kept.value?.takeIf { !force && it.account == account && now() - it.at < MAX_AGE_MS }?.let { return it.shelf }
        val answer = fetch()
        val shelf = withContext(Dispatchers.Default) { SpokenShelf.of(answer) }
        kept.value = Kept(account, now(), shelf).takeIf { shelf.books.isNotEmpty() }
        shelf
    }

    private companion object {
        const val MAX_AGE_MS = 3_600_000L
        val NONE = SpokenShelf()
    }
}
