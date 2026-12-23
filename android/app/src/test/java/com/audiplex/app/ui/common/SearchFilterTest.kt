package com.audiplex.app.ui.common

import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ChapterSchema
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** #7532: every screen's search box filters its list the same way. */
class SearchFilterTest {

    private fun book(
        id: Int, title: String, author: String? = null, narrator: String? = null,
        series: String? = null, collection: String? = null,
    ) = BookSummary(
        id = id, title = title, author = author, narrator = narrator, series = series,
        seriesSequence = null, durationSeconds = 60.0, hasCover = false, addedAt = "2026-12-01",
        collection = collection,
    )

    private data class Grp(val name: String, val books: List<BookSummary>)

    private val diamond = book(1, "The Diamond Age", author = "Neal Stephenson", narrator = "Jennifer Wiltsie")
    private val quick = book(2, "Quicksilver", author = "Neal Stephenson", series = "The Baroque Cycle")
    private val dune = book(3, "Dune", author = "Frank Herbert", collection = "Monthly Essays")
    private val all = listOf(diamond, quick, dune)

    @Test fun blankQueryMatchesEverything() {
        assertTrue(SearchFilter.matches("", "x"))
        assertTrue(SearchFilter.matches("   ", null))
        assertSame(all, SearchFilter.books(all, " "))
    }

    @Test fun caseInsensitive() = assertTrue(SearchFilter.matches("DIAMOND", "The Diamond Age"))

    @Test fun everyWordMustHitSomeField() {
        assertTrue(SearchFilter.matches("stephenson diamond", "The Diamond Age", "Neal Stephenson"))
        assertFalse(SearchFilter.matches("stephenson dune", "The Diamond Age", "Neal Stephenson"))
    }

    @Test fun noMatchIsEmpty() = assertEquals(emptyList<BookSummary>(), SearchFilter.books(all, "zzz"))

    @Test fun booksSearchNarratorSeriesAndCollection() {
        assertEquals(listOf(diamond), SearchFilter.books(all, "wiltsie"))
        assertEquals(listOf(quick), SearchFilter.books(all, "baroque"))
        assertEquals(listOf(dune), SearchFilter.books(all, "essays"))
        assertEquals(listOf(diamond, quick), SearchFilter.books(all, "neal"))
    }

    @Test fun groupsKeepNameMatchesWholeAndTrimOthers() {
        val neal = Grp("Neal Stephenson", listOf(diamond, quick))
        val frank = Grp("Frank Herbert", listOf(dune))
        val groups = listOf(neal, frank)
        fun run(q: String) = SearchFilter.groups(groups, q, { it.name }, { it.books }, { g, b -> g.copy(books = b) })

        assertSame(groups, run(""))
        assertEquals(listOf(neal), run("stephenson"))            // whole group by name
        assertSame(neal, run("stephenson").single())
        assertEquals(listOf(Grp("Neal Stephenson", listOf(quick))), run("quicksilver"))  // trimmed
        assertEquals(listOf(neal, frank), run("e"))                // order kept
        assertEquals(emptyList<Grp>(), run("nothing here"))        // empty groups dropped
    }

    @Test fun indexedKeepsOriginalPositions() {
        val chapters = listOf("Opening Credits", "Chapter 1", "Chapter 2", "Chapter 12", "End Credits")
        fun idx(q: String) = SearchFilter.indexed(chapters, q) { listOf(it) }.map { it.index }

        assertEquals(listOf(0, 4), idx("credits"))
        assertEquals(listOf(1, 3), idx("chapter 1"))
        assertEquals(listOf(0, 1, 2, 3, 4), idx(""))
        assertEquals("Chapter 12", SearchFilter.indexed(chapters, "12") { listOf(it) }.single().value)
    }

    /** Jarvis (c): a tap on a filtered chapter row plays the chapter the row shows. */
    @Test fun filteredChapterTapPlaysTheChapterShown() {
        val chapters = listOf("Opening Credits", "Part One", "Nell", "Hackworth", "Part Two", "Nell Again")
            .mapIndexed { i, t -> ChapterSchema(index = i, title = t, startSeconds = i * 600.0, endSeconds = null) }
        val shown = SearchFilter.indexed(chapters, "nell") { listOf(it.title) }
        // BookDetailScreen passes IndexedValue.index to playFromChapter(index)
        var played = -1
        val playFromChapter = { index: Int -> played = index }
        playFromChapter(shown[1].index)  // second row on screen: "Nell Again"
        assertEquals(5, played)
        assertEquals("Nell Again", chapters[played].title)
        assertEquals(chapters[played].startSeconds, shown[1].value.startSeconds, 0.0)
    }

    /** #8514: the server drops accents and apostrophes, so the phone must find the same books. */
    @Test fun accentsAndApostrophesDoNotHideABook() {
        for ((typed, title) in listOf(
            "footm" to "Foo\u2122", "cats cradle" to "Cat's Cradle", "cat\u2019s" to "Cat's Cradle", "cats" to "Cat\u2019s Cradle",
            "galapagos" to "Gal\u00e1pagos", "GAL\u00c1PAGOS" to "Galapagos",
        )) assertTrue("$typed / $title", SearchFilter.matches(typed, title))
        assertFalse(SearchFilter.matches("cats", "Cat Stories"))
        assertTrue(SearchFilter.matches("'", "anything"))  // nothing left to look for
    }
}
