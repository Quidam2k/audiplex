package com.audiplex.app.ui.library

import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.data.download.ResumeInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** #7380: which books the big-cover pager holds, and where a tap starts. */
class BigCoverBrowseTest {
    private fun book(id: Int) = BookSummary(
        id = id, title = "B$id", author = null, narrator = null, series = null,
        seriesSequence = null, durationSeconds = 3600.0, hasCover = true, addedAt = "2026-01-01 00:00:00"
    )

    @Test fun onAllContinueListeningComesFirstWithoutDuplicates() {
        val shown = listOf(book(1), book(2), book(3), book(4))
        val inProgress = listOf(inProgressOf(3), inProgressOf(1))
        assertEquals(listOf(3, 1, 2, 4), bigCoverBooks(shown, inProgress, isAllMode = true).map { it.id })
    }

    @Test fun otherChipsAreExactlyTheShownList() {
        val shown = listOf(book(5), book(6))
        assertEquals(listOf(5, 6), bigCoverBooks(shown, listOf(inProgressOf(9)), isAllMode = false).map { it.id })
    }

    @Test fun emptyListStaysEmpty() = assertTrue(bigCoverBooks(emptyList(), emptyList(), true).isEmpty())

    @Test fun tapResumesWhereHeLeftOff() =
        assertEquals(1234.5, startSecondsFor(ResumeInfo(1234.5, 3, isFinished = false, hasProgress = true)), 0.0)

    @Test fun finishedOrUnstartedBookStartsAtTheTop() {
        assertEquals(0.0, startSecondsFor(ResumeInfo(900.0, 3, isFinished = true, hasProgress = true)), 0.0)
        assertEquals(0.0, startSecondsFor(ResumeInfo.NONE), 0.0)
    }

    private fun inProgressOf(id: Int): InProgressBook =
        InProgressBook(book(id), ProgressSchema(id, 100.0, 1, "2026-12-01T00:00:00", false))
}
