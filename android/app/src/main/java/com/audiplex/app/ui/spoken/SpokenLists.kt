package com.audiplex.app.ui.spoken

import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.library.BookGroup
import com.audiplex.app.ui.library.UNKNOWN_AUTHOR
import com.audiplex.app.ui.library.authorKey
import com.audiplex.app.ui.common.ListOrder
import com.audiplex.app.ui.youtube.YoutubeLists

/** The server's name for the shelf (#8345). */
const val SHELF_SPOKEN = "spoken_word"

/** #8514: pure decisions for the Spoken Word tab, kept here so they can be unit-tested. */
object SpokenLists {
    private const val TALKS = "Talks and courses"

    /** The kinds in chip order; the names are the server's. */
    val KINDS = listOf("Books", TALKS, "Radio", "Comedy", "Poetry", "Other")

    /** A lecture folder's books are listed with the shelf but carry no kind of their own: they are talks. */
    fun kind(book: BookSummary): String = when {
        book.collection in KINDS -> book.collection!!
        book.shelf != SHELF_SPOKEN -> TALKS
        else -> "Other"
    }

    /** Each kind that has anything, with how many recordings. */
    fun kinds(books: List<BookSummary>): List<Pair<String, Int>> {
        val counts = books.groupingBy(::kind).eachCount()
        return KINDS.mapNotNull { k -> counts[k]?.let { k to it } }
    }

    /** The author tree with only [kind] left in it; null keeps everything. */
    fun ofKind(authors: List<BookGroup>, kind: String?): List<BookGroup> =
        if (kind == null) authors
        else authors.mapNotNull { g -> g.books.filter { kind(it) == kind }.takeIf { it.isNotEmpty() }?.let { g.copy(books = it) } }

    /** Under a title: how long, and who reads it. Two readings of one book differ only here. */
    fun label(book: BookSummary): String? = listOfNotNull(
        book.durationSeconds.takeIf { it > 0 }?.let(YoutubeLists::lengthLabel),
        book.narrator?.trim()?.takeIf { it.isNotEmpty() }?.let { "read by $it" },
    ).joinToString(", ").ifEmpty { null }

    /** The server shows this shelf to its owner's account only, so say so instead of a blank page. */
    fun emptyReason(username: String): String = when (username) {
        "admin" -> "No spoken word recordings on the server yet."
        "" -> "Spoken word recordings show only on the owner's account, and this app isn't signed in."
        else -> "Spoken word recordings show only on the owner's account. This app is signed in as \"$username\"."
    }
}

/**
 * What the Authors list says about the Spoken Word tab, so nobody scrolls it for an author who is only
 * over there. [authors] = the list to draw; one with no books is only a signpost. [more] = recordings on
 * the other tab, by group name. [othersCount] = authors found only there and not named in this list.
 */
data class AuthorSigns(val authors: List<BookGroup>, val more: Map<String, Int>, val othersCount: Int) {
    companion object {
        fun of(audible: List<BookGroup>, spoken: List<BookGroup>): AuthorSigns {
            val there = spoken.associateBy { authorKey(it.name) }
            val here = audible.mapTo(HashSet()) { authorKey(it.name) }
            val onlyThere = there.filterKeys { it !in here }.values
            // Lecture folders were listed under Books before the tab existed, so their authors stay findable here.
            val moved = onlyThere.filter { g -> g.books.any { it.shelf != SHELF_SPOKEN } }.map { BookGroup(it.name, emptyList()) }
            val authors = if (moved.isEmpty()) audible else ListOrder.sorted(audible + moved) { it.name }.sortedBy { it.name == UNKNOWN_AUTHOR }
            val more = authors.mapNotNull { a -> there[authorKey(a.name)]?.let { a.name to it.books.size } }.toMap()
            return AuthorSigns(authors, more, onlyThere.size - moved.size)
        }
    }
}
