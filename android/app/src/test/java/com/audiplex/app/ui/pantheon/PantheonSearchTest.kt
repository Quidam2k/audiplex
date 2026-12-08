package com.audiplex.app.ui.pantheon

import com.audiplex.app.data.api.BookSummary
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Test

/** #7532: the Pantheon shelf's search box trims collections and Continue Listening. */
class PantheonSearchTest {
    private fun book(id: Int, title: String, collection: String) = BookSummary(
        id = id, title = title, author = null, narrator = null, series = null,
        seriesSequence = null, durationSeconds = 60.0, hasCover = false, addedAt = "2026-12-02",
        shelf = SHELF_PANTHEON, collection = collection,
    )

    private val dragon = book(1, "Dragon Heist recap", "D&D")
    private val tomb = book(2, "Tomb of Annihilation recap", "D&D")
    private val march = book(3, "March essay", "Monthly Essays")
    private val state = PantheonUiState.Success(
        collections = listOf(PantheonCollection("D&D", listOf(dragon, tomb)), PantheonCollection("Monthly Essays", listOf(march))),
        inProgress = listOf(tomb, march),
    )

    @Test fun blankSearchIsTheWholeShelf() = assertSame(state, searchPantheon(state, "  "))

    @Test fun collectionNameKeepsTheWholeCollection() {
        val shown = searchPantheon(state, "essays")
        assertEquals(listOf("Monthly Essays"), shown.collections.map { it.name })
        assertEquals(listOf(march), shown.inProgress)
    }

    @Test fun titleSearchTrimsCollectionsAndContinueListening() {
        val shown = searchPantheon(state, "tomb")
        assertEquals(listOf(PantheonCollection("D&D", listOf(tomb))), shown.collections)
        assertEquals(listOf(tomb), shown.inProgress)
        // taps resolve by book id, and the id survives the filter
        assertEquals(2, shown.collections.single().books.single().id)
    }
}
