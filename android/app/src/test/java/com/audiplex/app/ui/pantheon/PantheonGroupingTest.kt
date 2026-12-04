package com.audiplex.app.ui.pantheon

import com.audiplex.app.data.api.BookSummary
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** #7333: the Pantheon shelf's grouping, and what Audiobooks leaves out. */
class PantheonGroupingTest {
    private var nextId = 1
    private fun book(title: String, shelf: String? = SHELF_PANTHEON, collection: String? = null) = BookSummary(
        id = nextId++, title = title, author = null, narrator = null, series = null,
        seriesSequence = null, durationSeconds = 60.0, hasCover = false, addedAt = "2026-12-02",
        shelf = shelf, collection = collection,
    )

    @Test fun onlyPantheonBooksAreGrouped() {
        // An older server ignores ?shelf= and returns every book: they must not leak in.
        val groups = groupPantheon(listOf(
            book("The Diamond Age", shelf = null),
            book("Engines of Creation", shelf = SHELF_BOOKS),
            book("Our Story", collection = "Our Story"),
        ))
        assertEquals(listOf("Our Story"), groups.map { it.name })
        assertEquals(listOf("Our Story"), groups.single().books.map { it.title })
    }

    @Test fun collectionsByNameWithOtherLast() {
        val groups = groupPantheon(listOf(
            book("Odd one"),  // no collection -> Other
            book("WBtW Recaps", collection = "D&D"),
            book("Previously on Alex Stern", collection = "Recaps"),
            book("Blank", collection = " "),  // blank -> Other
            book("April Essays", collection = "Monthly Essays"),
        ))
        assertEquals(listOf("D&D", "Monthly Essays", "Recaps", OTHER_COLLECTION), groups.map { it.name })
        assertEquals(setOf("Odd one", "Blank"), groups.last().books.map { it.title }.toSet())
    }

    @Test fun monthlyEssaysNewestMonthFirst() {
        val essays = listOf("April Essays", "November Essays", "February Essays", "September Essays")
            .map { book(it, collection = "Monthly Essays") } + book("A Bonus Essay", collection = "Monthly Essays")
        assertEquals(
            listOf("November Essays", "September Essays", "April Essays", "February Essays", "A Bonus Essay"),
            groupPantheon(essays).single().books.map { it.title },
        )
    }

    @Test fun aDatedMonthSortsAheadAcrossTheYear() {  // Codex review: December vs next January
        val essays = listOf("December 2026 Essays", "January 2027 Essays", "November Essays")
            .map { book(it, collection = "Monthly Essays") }
        assertEquals(
            listOf("January 2027 Essays", "December 2026 Essays", "November Essays"),
            groupPantheon(essays).single().books.map { it.title },
        )
    }

    @Test fun leadingMonthOnlyMatchesTheFirstWord() {
        assertEquals(11, leadingMonth("November Essays"))
        assertEquals(5, leadingMonth("may essays"))
        assertNull(leadingMonth("Mayhem"))
        assertNull(leadingMonth("WBtW Recap 2026.11.19"))
    }

    @Test fun audiobooksSideLeavesPantheonBooksOut() {
        assertTrue(book("Our Story").isPantheon())
        assertFalse(book("Diamond Age", shelf = null).isPantheon())
        assertFalse(book("Engines of Creation", shelf = SHELF_BOOKS).isPantheon())
    }

    @Test fun bigCoverPagerStartsWithContinueListeningThenEveryCollectionOnce() {  // #7380
        val a = book("A", collection = "D&D")
        val b = book("B", collection = "D&D")
        val c = book("C", collection = "Our Story")
        val groups = groupPantheon(listOf(a, b, c))
        assertEquals(
            listOf("C", "A", "B"),
            pantheonBigCoverBooks(groups, listOf(c, c)).map { it.title },
        )
        assertEquals(listOf("A", "B", "C"), pantheonBigCoverBooks(groups, emptyList()).map { it.title })
    }
}
