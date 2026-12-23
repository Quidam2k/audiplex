package com.audiplex.app.ui.spoken

import com.audiplex.app.data.SpokenShelf
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ProgressSchema
import com.audiplex.app.ui.library.UNKNOWN_AUTHOR
import com.audiplex.app.ui.library.groupByAuthor
import com.audiplex.app.ui.library.inProgressOf
import org.junit.Assert.*
import org.junit.Test

/** #8514 #8345: the Spoken Word tab, and what Authors says about it. */
class SpokenListsTest {
    private fun book(
        id: Int, title: String, author: String?, kind: String? = "Books", shelf: String? = SHELF_SPOKEN,
        minutes: Int = 60, narrator: String? = null,
    ) = BookSummary(
        id = id, title = title, author = author, narrator = narrator, series = null, seriesSequence = null,
        durationSeconds = minutes * 60.0, hasCover = false, addedAt = "2026-12-22T00:00:00", shelf = shelf, collection = kind,
    )

    private val cradle = book(1, "Cat's Cradle", "Kurt Vonnegut", minutes = 428)
    private val speech = book(2, "Sermon", "Kurt Vonnegut", kind = "Talks and courses")
    private val lecture = book(3, "The Uncarved Block", "Alan Watts", kind = null, shelf = null)
    private val unknown = book(4, "Side B", "Unknown", kind = "Radio")
    private val stray = book(5, "Odd", "Zed", kind = null)
    private val shelf = SpokenShelf.of(listOf(unknown, speech, lecture, cradle, stray))

    @Test fun authorsRunAToZWithTheUnknownLast() =
        assertEquals(listOf("Alan Watts", "Kurt Vonnegut", "Zed", UNKNOWN_AUTHOR), shelf.authors.map { it.name })

    @Test fun lecturesWithoutAKindAreTalks() {
        assertEquals("Talks and courses", SpokenLists.kind(lecture))
        assertEquals("Other", SpokenLists.kind(stray))
        assertEquals(
            listOf("Books" to 1, "Talks and courses" to 2, "Radio" to 1, "Other" to 1), SpokenLists.kinds(shelf.books),
        )
    }

    @Test fun aChipKeepsOnlyItsKind() {
        val talks = SpokenLists.ofKind(shelf.authors, "Talks and courses")
        assertEquals(listOf("Alan Watts" to listOf(3), "Kurt Vonnegut" to listOf(2)), talks.map { it.name to it.books.map { b -> b.id } })
        assertSame(shelf.authors, SpokenLists.ofKind(shelf.authors, null))
    }

    @Test fun twoReadingsDifferByLengthAndReader() {
        assertEquals("7 h 8 min, read by Tony Roberts", SpokenLists.label(cradle.copy(narrator = "Tony Roberts")))
        assertEquals("7 h 8 min", SpokenLists.label(cradle.copy(narrator = " ")))
        assertNull(SpokenLists.label(cradle.copy(durationSeconds = 0.0)))
    }

    /** A server from before the shelf ignores ?shelf= and sends its whole library. */
    @Test fun anOldServersWholeLibraryIsNotTheShelf() {
        val whole = listOf(book(9, "D&D recap", null, kind = "D&D", shelf = "pantheon"), lecture)
        assertTrue(SpokenShelf.of(whole).books.isEmpty())
    }

    @Test fun authorsPointsAtWhoIsOnlyOnTheOtherTab() {
        val audible = groupByAuthor(listOf(book(20, "Anathem", "Neal Stephenson", shelf = null), book(21, "Timequake", "Kurt  Vonnegut", shelf = null)))
        val signs = AuthorSigns.of(audible, shelf.authors)
        // Watts sat under Books until now, so he keeps a row, with no books of its own: a signpost
        assertEquals(listOf("Alan Watts", "Kurt  Vonnegut", "Neal Stephenson"), signs.authors.map { it.name })
        assertTrue(signs.authors.first().books.isEmpty())
        assertEquals(mapOf("Alan Watts" to 1, "Kurt  Vonnegut" to 2), signs.more)
        assertEquals(2, signs.othersCount)  // Zed and the unknown one
    }

    @Test fun noSignpostsWhileTheShelfIsEmpty() {
        val audible = groupByAuthor(listOf(book(20, "Anathem", "Neal Stephenson", shelf = null)))
        val signs = AuthorSigns.of(audible, SpokenShelf().authors)
        assertEquals(AuthorSigns(audible, emptyMap(), 0), signs)
    }

    @Test fun theUnknownAuthorStaysLastBesideAMovedOne() {
        val audible = groupByAuthor(listOf(book(20, "No Tag", null, shelf = null), book(21, "Anathem", "Neal Stephenson", shelf = null)))
        val spoken = groupByAuthor(listOf(book(1, "Zen", "Zeno Watts", kind = null, shelf = null)))
        assertEquals(listOf("Neal Stephenson", "Zeno Watts", "Unknown author"), AuthorSigns.of(audible, spoken).authors.map { it.name })
    }

    /** His place in a lecture must outlive the move off the Books list. */
    @Test fun aHalfHeardLectureStaysInContinueListening() {
        fun at(id: Int, day: Int, done: Boolean = false) = ProgressSchema(id, 60.0, 0, "2026-12-$day", done)
        val audible = book(20, "Anathem", "Neal Stephenson", shelf = null)
        val shown = inProgressOf(listOf(audible) + shelf.books + lecture, listOf(at(20, 10), at(3, 21), at(1, 22, done = true)))
        assertEquals(listOf(3, 20), shown.map { it.book.id })
    }

    @Test fun anEmptyShelfSaysWhy() {
        assertTrue("signed in as \"guest\"" in SpokenLists.emptyReason("guest"))
        assertTrue("isn't signed in" in SpokenLists.emptyReason(""))
    }
}
