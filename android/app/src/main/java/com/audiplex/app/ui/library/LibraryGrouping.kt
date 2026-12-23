package com.audiplex.app.ui.library

import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.ui.common.ListOrder
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit

data class BookGroup(val name: String, val books: List<BookSummary>)

const val UNKNOWN_AUTHOR = "Unknown author"

fun seqKey(seq: String?): Double =
    seq?.trim()?.toDoubleOrNull() ?: Double.POSITIVE_INFINITY

fun groupBySeries(books: List<BookSummary>): List<BookGroup> {
    val bookOrder = compareBy<BookSummary> { seqKey(it.seriesSequence) }
        .thenBy(String.CASE_INSENSITIVE_ORDER) { it.title }

    return books
        .filter { !it.series.isNullOrBlank() }
        .groupBy { it.series.orEmpty().trim() }
        .map { (name, members) ->
            BookGroup(name, members.sortedWith(bookOrder))
        }
        .let { groups -> ListOrder.sorted(groups) { it.name } }  // #8514
}

/** #8514: "Dirk Maggs - translator": a credit that isn't the author. */
private val ROLE = Regex("""\s+-\s+(translator|foreword|editor|contributor|introduction|afterword|adaptation)$""", RegexOption.IGNORE_CASE)

/** "Walter M. Miller, Jr.": the part after the comma belongs to the name before it. */
private val SUFFIX = Regex("""^(jr|sr|ii|iii|iv|m\.?d|ph\.?d)\.?$""", RegexOption.IGNORE_CASE)

/**
 * #8514: the people a book is listed under, each on their own: "Neil Gaiman, Terry Pratchett" is found
 * under both. Translators and the like are left out unless nobody else is named.
 */
internal fun authorNames(author: String?): List<String> {
    val names = mutableListOf<String>()
    for (part in author.orEmpty().split(",", ";").map { it.trim() }.filter { it.isNotEmpty() }) {
        if (names.isNotEmpty() && SUFFIX.matches(part)) names[names.lastIndex] += " $part"
        else names += if (part.equals("Unknown", ignoreCase = true)) UNKNOWN_AUTHOR else part
    }
    return names.filterNot { ROLE.containsMatchIn(it) }
        .ifEmpty { names.map { it.replace(ROLE, "") } }
        .ifEmpty { listOf(UNKNOWN_AUTHOR) }
}

/** #8514: "George R.R. Martin" and "George R. R. Martin" are one author. */
internal fun authorKey(name: String): String = ListOrder.sortKey(name).filter { it.isLetterOrDigit() }

fun groupByAuthor(books: List<BookSummary>): List<BookGroup> {
    val bookOrder = compareBy<BookSummary> { it.series.isNullOrBlank() }
        .thenBy(String.CASE_INSENSITIVE_ORDER) { it.series.orEmpty().trim() }
        .thenBy {
            if (it.series.isNullOrBlank()) {
                Double.POSITIVE_INFINITY
            } else {
                seqKey(it.seriesSequence)
            }
        }
        .thenBy(String.CASE_INSENSITIVE_ORDER) { it.title }

    return books
        .flatMap { book -> authorNames(book.author).map { it to book } }
        .groupBy { (name, _) -> authorKey(name) }
        .values
        .map { credits ->
            val spelling = credits.groupingBy { it.first }.eachCount().maxBy { it.value }.key
            BookGroup(spelling, credits.map { it.second }.distinctBy { it.id }.sortedWith(bookOrder))
        }
        .let { groups -> ListOrder.sorted(groups) { it.name } }
        .sortedBy { it.name == UNKNOWN_AUTHOR }  // stable: only moves it to the end
}

fun parseAddedAt(s: String): Instant? {
    return try {
        val normalized = s.replaceFirst(' ', 'T')
        val timePart = normalized.substringAfter('T', "")
        val hasOffset = normalized.endsWith("Z", ignoreCase = true) ||
            timePart.any { it == '+' || it == '-' }

        if (hasOffset) {
            OffsetDateTime.parse(normalized).toInstant()
        } else {
            LocalDateTime.parse(normalized).toInstant(ZoneOffset.UTC)
        }
    } catch (_: Exception) {
        null
    }
}

fun recentlyAdded(
    books: List<BookSummary>,
    now: Instant = Instant.now(),
    days: Long = 30
): List<BookSummary> {
    val cutoff = now.minus(days, ChronoUnit.DAYS)

    return books
        .mapNotNull { book ->
            parseAddedAt(book.addedAt)?.let { addedAt -> book to addedAt }
        }
        .filter { (_, addedAt) -> addedAt >= cutoff }
        .sortedWith(
            compareByDescending<Pair<BookSummary, Instant>> { it.second }
                .thenBy { it.first.title }
        )
        .map { it.first }
}

fun groupBookLabel(book: BookSummary, bySeries: Boolean): String? {
    if (bySeries) {
        return book.seriesSequence?.let { "#$it" }
    }

    val series = book.series
    return if (!series.isNullOrBlank()) {
        series + (book.seriesSequence?.let { " #$it" } ?: "")
    } else {
        null
    }
}
