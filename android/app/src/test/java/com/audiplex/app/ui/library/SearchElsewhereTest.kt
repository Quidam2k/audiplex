package com.audiplex.app.ui.library

import com.audiplex.app.data.api.ShelfHits
import org.junit.Assert.assertEquals
import org.junit.Test

/** #8514: a search names the other tabs that hold a match. */
class SearchElsewhereTest {
    private fun hits(shelf: String, total: Int) = ShelfHits(shelf, "Server's $shelf", total, emptyList())
    private val all = listOf(hits("books", 3), hits("spoken_word", 21), hits("pantheon", 2), hits("scrape", 1), hits("new_shelf", 4))

    private fun labels(from: LibraryTab) = elsewhereButtons(from, all).map { it.label }

    @Test fun theTabHeIsOnIsLeftOut() {
        assertEquals(listOf("Spoken Word (21)", "Server's pantheon (2)", "YouTube (1 channel)"), labels(LibraryTab.Books))
        assertEquals(listOf("Books (3)", "Server's pantheon (2)", "YouTube (1 channel)"), labels(LibraryTab.SpokenWord))
    }

    @Test fun authorsAlreadyShowsEveryBookButSeriesDoesNot() {
        assertEquals("Spoken Word (21)", labels(LibraryTab.Authors).first())
        assertEquals("Books (3)", labels(LibraryTab.Series).first())
    }

    @Test fun onlyPantheonHasNoTabToGoTo() =
        assertEquals(listOf("Server's pantheon (2)"), elsewhereButtons(LibraryTab.Meditations, all).filter { it.tab == null }.map { it.label })
}
