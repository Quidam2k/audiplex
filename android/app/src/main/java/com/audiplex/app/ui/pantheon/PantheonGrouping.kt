package com.audiplex.app.ui.pantheon

import com.audiplex.app.data.api.BookSummary

/** #7333: the shelf values the server writes on Book.shelf. */
const val SHELF_PANTHEON = "pantheon"
const val SHELF_BOOKS = "books"

/** Shown for a Pantheon book with no collection (the server's default is "Other" too). */
const val OTHER_COLLECTION = "Other"

/** #7333: true when the book belongs on the Pantheon side rather than in Audiobooks. */
fun BookSummary.isPantheon(): Boolean = shelf == SHELF_PANTHEON

/** One collection on the Pantheon shelf (D&D, Monthly Essays, ...) and its books in order. */
data class PantheonCollection(val name: String, val books: List<BookSummary>)

private val MONTHS = listOf(
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)

/** 1..12 when the title starts with a month name ("November Essays"), else null. */
internal fun leadingMonth(title: String): Int? {
    val first = title.trimStart().substringBefore(' ').lowercase()
    return MONTHS.indexOf(first).takeIf { it >= 0 }?.plus(1)
}

private val YEAR = Regex("""\b(19|20)\d{2}\b""")

/**
 * Newest-first key for a month-named title: year*12 + month, the year read from the title
 * ("January 2027 Essays"). A title without a year counts as year 0, so any dated month sorts
 * ahead of the undated ones (today's folders carry no year).
 */
internal fun monthKey(title: String): Int? =
    leadingMonth(title)?.let { m -> (YEAR.find(title)?.value?.toInt() ?: 0) * 12 + m }

/**
 * #7333: groups the Pantheon books by collection. Only books whose shelf is 'pantheon' are kept
 * (an older server ignores ?shelf= and returns every book). Collections sort by name with
 * "Other" last. Inside one, month-named books (the monthly essays) come newest month first,
 * then the rest by title (see [monthKey] for the year).
 */
fun groupPantheon(books: List<BookSummary>): List<PantheonCollection> =
    books.filter { it.isPantheon() }
        .groupBy { it.collection?.takeIf { c -> c.isNotBlank() } ?: OTHER_COLLECTION }
        .map { (name, group) ->
            PantheonCollection(
                name,
                group.sortedWith(
                    compareBy<BookSummary> { monthKey(it.title)?.let { k -> -k } ?: 0 }
                        .thenBy(String.CASE_INSENSITIVE_ORDER) { it.title }
                ),
            )
        }
        .sortedWith(compareBy<PantheonCollection> { it.name == OTHER_COLLECTION }
            .thenBy(String.CASE_INSENSITIVE_ORDER) { it.name })

/**
 * #7380: the books the big-cover pager holds on the Pantheon side: Continue Listening first, then
 * every collection in the order the shelf shows them, with no book twice.
 */
fun pantheonBigCoverBooks(collections: List<PantheonCollection>, inProgress: List<BookSummary>): List<BookSummary> {
    val started = inProgress.distinctBy { it.id }
    val startedIds = started.mapTo(HashSet()) { it.id }
    return started + collections.flatMap { it.books }.filter { it.id !in startedIds }
}
