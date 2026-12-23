package com.audiplex.app.data

import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.spoken.SHELF_SPOKEN
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/** #8514: the Spoken Word shelf is fetched once and kept, but never kept empty, stale or for someone else. */
class SpokenStore8514Test {
    private val account = MutableStateFlow("http://x/|owner")
    private var clock = 0L
    private var fetches = 0
    private var answer: () -> List<BookSummary> = { listOf(book(1)) }
    private val store = SpokenStore(account, { clock }) { fetches++; answer() }

    private fun book(id: Int, shelf: String? = SHELF_SPOKEN) = BookSummary(
        id = id, title = "Book $id", author = "Someone", narrator = null, series = null, seriesSequence = null,
        durationSeconds = 60.0, hasCover = false, addedAt = "2026-12-22T00:00:00", shelf = shelf,
    )

    @Test fun keptForAnHourAndForcedByAPull() = runTest {
        val first = store.shelf()
        assertSame(first, store.shelf())
        assertEquals(1, fetches)
        store.shelf(force = true)
        assertEquals(2, fetches)
        clock += 3_600_000
        store.shelf()
        assertEquals(3, fetches)
    }

    @Test fun anEmptyAnswerIsAskedAgain() = runTest {
        answer = { emptyList() }
        assertTrue(store.shelf().books.isEmpty())
        answer = { listOf(book(1), book(2)) }
        assertEquals(2, store.shelf().books.size)
        assertEquals(2, store.loaded.first().books.size)
    }

    @Test fun anotherAccountOrServerSeesNothingOfIt() = runTest {
        store.shelf()
        account.value = "http://x/|guest"
        assertTrue(store.loaded.first().books.isEmpty())
        answer = { emptyList() }
        assertTrue(store.shelf().books.isEmpty())
    }

    @Test fun aFailedPullKeepsWhatWasThere() = runTest {
        val first = store.shelf()
        answer = { throw IOException("off") }
        assertTrue(runCatching { store.shelf(force = true) }.isFailure)
        assertSame(first, store.loaded.first())
        assertSame(first, store.shelf())
    }
}
