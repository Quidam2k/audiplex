package com.audiplex.app.ui.common

import com.audiplex.app.data.api.BookSummary
import java.text.Normalizer

/**
 * #7532: the search box on every screen filters what that screen already shows. Pure helpers, so
 * every list filters the same way (each word must appear somewhere, any case, any field).
 */
object SearchFilter {

    private val SPACES = Regex("\\s+")
    private val ACCENTS = Regex("""\p{M}+""")
    private val APOSTROPHES = Regex("['\u2019\u2018`]")

    /**
     * #8514: the server's own folding (library.py _fold), so a tab never says "nothing matches" about a
     * book the server just counted there: lower case, no accents, no apostrophes ("cats cradle").
     */
    internal fun fold(text: String): String {
        if (text.all { it < '\u0080' && it != '\'' && it != '`' }) return text.lowercase()
        return Normalizer.normalize(text, Normalizer.Form.NFKD).replace(ACCENTS, "").replace(APOSTROPHES, "").lowercase()
    }

    /** True when every word of [query] is in at least one of [fields]; a blank query matches all. */
    fun matches(query: String, vararg fields: String?): Boolean {
        val words = fold(query).split(SPACES).filter { it.isNotEmpty() }
        if (words.isEmpty()) return true
        val folded = fields.mapNotNull { it?.let(::fold) }
        return words.all { word -> folded.any { word in it } }
    }

    /** A book matches on its title, author, narrator, series or Pantheon collection. */
    fun matchesBook(book: BookSummary, query: String): Boolean =
        matches(query, book.title, book.author, book.narrator, book.series, book.collection)

    /** The books that match. Blank query: the same list. */
    fun books(books: List<BookSummary>, query: String): List<BookSummary> =
        if (query.isBlank()) books else books.filter { matchesBook(it, query) }

    /**
     * Author/series/collection groups: a group whose name matches keeps all its books, any other
     * keeps only its matching books, and a group left empty is dropped. Order is kept.
     */
    fun <G> groups(
        groups: List<G>,
        query: String,
        name: (G) -> String,
        books: (G) -> List<BookSummary>,
        rebuild: (G, List<BookSummary>) -> G,
    ): List<G> {
        if (query.isBlank()) return groups
        return groups.mapNotNull { group ->
            val all = books(group)
            when {
                matches(query, name(group)) -> group
                else -> books(all, query).let { kept ->
                    when {
                        kept.isEmpty() -> null
                        kept.size == all.size -> group
                        else -> rebuild(group, kept)
                    }
                }
            }
        }
    }

    /**
     * Rows that match, each with its position in the ORIGINAL list, so a tap on a filtered
     * chapter or track still plays the one it shows.
     */
    fun <T> indexed(items: List<T>, query: String, fields: (T) -> List<String?>): List<IndexedValue<T>> =
        items.withIndex().filter { matches(query, *fields(it.value).toTypedArray()) }
}
