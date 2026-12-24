package com.audiplex.app.ui.youtube

import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.playback.EpisodeLogState
import com.audiplex.app.playback.EpisodeRules
import com.audiplex.app.playback.EpisodeSpot
import com.audiplex.app.ui.common.SearchFilter
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Locale

/** #8513: the server's names for the YouTube shelf (#4047 scanners/scrape.py). */
const val SHELF_YOUTUBE = "scrape"
const val YOUTUBE_MIX_TITLE = "All channels, newest first"

/** The author the server gave every channel until 12/23. Copies downloaded before that still hold it. */
const val YOUTUBE_SERVER_AUTHOR = "Scrape list"

/** The section's name everywhere he sees it (Todd, msg 82317: "I'd rather it's a podcast"). */
const val YOUTUBE_LABEL = "Podcasts"

fun BookSummary.isYoutube(): Boolean = shelf == SHELF_YOUTUBE || author == YOUTUBE_SERVER_AUTHOR

/** The author check covers a downloaded copy whose saved details predate the shelf field. */
fun BookDetail.isYoutube(): Boolean = shelf == SHELF_YOUTUBE || author == YOUTUBE_SERVER_AUTHOR

/** A saved copy's author as he should read it. */
fun shownAuthor(author: String?): String? = if (author == YOUTUBE_SERVER_AUTHOR) YOUTUBE_LABEL else author

/** The same for a saved copy's details, which stay on their shelf without the old author. */
fun BookDetail.withShownAuthor(): BookDetail =
    if (author == YOUTUBE_SERVER_AUTHOR) copy(author = YOUTUBE_LABEL, shelf = SHELF_YOUTUBE) else this

/** One episode. [position] is its place in book.chapters; [day] is "2026-12-22", or "" if unknown. */
data class Episode(
    val key: String,
    val channel: String,
    val day: String,
    val title: String,
    val startSeconds: Double,
    val lengthSeconds: Double,
    val position: Int,
    val isClip: Boolean = false,
)

/** One channel on the YouTube tab. [resume] is the half-heard episode Play would go back to. */
data class ChannelRow(
    val book: BookSummary,
    val latest: Episode?,
    val episodes: Int,
    val clips: Int,
    val unheard: Int,
    val resume: Episode?,
)

/** The one place the server keeps per book, and when it was saved (epoch ms). */
data class SavedPlace(val seconds: Double, val at: Long)

data class EpisodeStart(val episode: Episode, val offset: Double)

/** #8513: pure decisions for the YouTube tab, kept here so they can be unit-tested. */
object YoutubeLists {
    private val DATED = Regex("""^(\d{4}-\d{2}-\d{2}) - (.+)$""")
    private val FROM_MIX = Regex("""^(.+?): (\d{4}-\d{2}-\d{2} - .+)$""")

    /** Under this can be a clip (Karen, 12/22). */
    const val CLIP_MAX_S = 600.0

    /** The saved place must be this much newer than the phone's own log to win over it. */
    const val NEWER_MS = 60_000L

    /** The mix titles an episode "Channel: date - title"; a channel's own book leaves the channel off. */
    fun key(bookTitle: String, chapterTitle: String): String =
        if (bookTitle == YOUTUBE_MIX_TITLE) chapterTitle else "$bookTitle: $chapterTitle"

    /** The book's episodes, newest first, clips marked. */
    fun episodes(book: BookDetail): List<Episode> {
        val isMix = book.title == YOUTUBE_MIX_TITLE
        val all = book.chapters.mapIndexed { i, ch ->
            val mixed = if (isMix) FROM_MIX.find(ch.title) else null
            val channel = mixed?.groupValues?.get(1) ?: book.title
            val name = mixed?.groupValues?.get(2) ?: ch.title
            val dated = DATED.find(name)
            val end = ch.endSeconds ?: book.chapters.getOrNull(i + 1)?.startSeconds ?: book.durationSeconds
            Episode(
                key = key(book.title, ch.title),
                channel = channel,
                day = dated?.groupValues?.get(1).orEmpty(),
                title = dated?.groupValues?.get(2) ?: name,
                startSeconds = ch.startSeconds,
                lengthSeconds = (end - ch.startSeconds).coerceAtLeast(0.0),
                position = i,
            )
        }
        val clipMax = all.groupBy { it.channel }.mapValues { (_, eps) -> clipLimit(eps.map { it.lengthSeconds }) }
        val byDay = compareByDescending<Episode> { it.day }
        // same day: the mix is already newest first, a channel's own book runs oldest first
        return all.map { it.copy(isClip = it.lengthSeconds > 0 && it.lengthSeconds < clipMax.getValue(it.channel)) }
            .sortedWith(if (isMix) byDay.thenBy { it.position } else byDay.thenByDescending { it.position })
    }

    /**
     * A clip is under 10 minutes AND under a third of the channel's usual (median) full episode, so
     * an 80-minute show's 3-minute cuts are clips but a 7-minute video on a 13-minute channel isn't.
     * A channel with nothing over 10 minutes just makes short videos: none are clips (0).
     */
    fun clipLimit(lengths: List<Double>): Double {
        val full = lengths.filter { it >= CLIP_MAX_S }.sorted()
        if (full.isEmpty()) return 0.0
        return minOf(CLIP_MAX_S, full[full.size / 2] / 3)
    }

    /** Channels by newest full episode; without the mix's episode list, by name. */
    fun channelRows(channels: List<BookSummary>, mixEpisodes: List<Episode>, log: EpisodeLogState): List<ChannelRow> {
        val byChannel = mixEpisodes.groupBy { it.channel }
        return channels.map { book ->
            val (clips, full) = byChannel[book.title].orEmpty().partition { it.isClip }
            val last = log.last[book.id]?.takeIf { (log.spots[it]?.offset ?: 0.0) > 0 }
            ChannelRow(
                book = book,
                latest = full.firstOrNull(),
                episodes = full.size,
                clips = clips.size,
                unheard = full.count { log.spots[it.key]?.heard != true },
                resume = last?.let { key -> (full + clips).firstOrNull { it.key == key } },
            )
        }.sortedWith(
            compareByDescending<ChannelRow> { it.latest?.day.orEmpty() }
                .thenBy(String.CASE_INSENSITIVE_ORDER) { it.book.title }
        )
    }

    /** The episode playing at [seconds] into the whole book. */
    fun at(episodes: List<Episode>, seconds: Double): Episode? =
        episodes.filter { it.startSeconds <= seconds + EpisodeRules.EDGE_S }.maxByOrNull { it.startSeconds }

    /**
     * True when the player, [seconds] into the list it [loaded] earlier, is on [key] with some of it left.
     * By title, never by position: new uploads go to the front of the all-channels mix, so the same
     * number of seconds in a newer list is another episode.
     */
    fun isOn(loaded: BookDetail, seconds: Double, key: String): Boolean {
        val chapter = loaded.chapters.getOrNull(EpisodeRules.chapterAt(loaded.chapters, seconds)) ?: return false
        val length = (chapter.endSeconds ?: 0.0) - chapter.startSeconds
        return key(loaded.title, chapter.title) == key && !EpisodeRules.nearEnd(seconds - chapter.startSeconds, length)
    }

    /**
     * What plain Play does: go back to the half-heard episode, else the newest unheard full one,
     * else the newest. Never the oldest, which is where the book itself begins. [saved] (the
     * server's place) wins only when something else moved it after this phone's own log.
     */
    fun startFor(bookId: Int, episodes: List<Episode>, log: EpisodeLogState, saved: SavedPlace?): EpisodeStart? {
        if (episodes.isEmpty()) return null
        val lastKey = log.last[bookId]
        val lastSpot = lastKey?.let { log.spots[it] }
        if (saved != null && saved.at > (lastSpot?.at ?: 0L) + NEWER_MS) {
            val episode = at(episodes, saved.seconds)
            val offset = saved.seconds - (episode?.startSeconds ?: 0.0)
            // the server's place trails by up to 30 s, so it can still sit inside one the log saw finish
            val finished = episode?.let { log.spots[it.key] }?.let { it.heard && it.offset <= 0 } == true
            if (episode != null && !finished && offset >= EpisodeRules.MIN_OFFSET_S &&
                !EpisodeRules.nearEnd(offset, episode.lengthSeconds)
            ) {
                return EpisodeStart(episode, offset)
            }
        }
        if (lastSpot != null && lastSpot.offset > 0) {
            episodes.firstOrNull { it.key == lastKey }?.let { return EpisodeStart(it, lastSpot.offset) }
        }
        val full = episodes.filter { !it.isClip }.ifEmpty { episodes }
        val next = full.firstOrNull { log.spots[it.key]?.heard != true } ?: full.first()
        return startAt(next, log)
    }

    /** A tapped episode starts where it was left; a finished or new one from its beginning. */
    fun startAt(episode: Episode, log: EpisodeLogState) = EpisodeStart(episode, log.spots[episode.key]?.offset ?: 0.0)

    /**
     * The book with only [target]'s kind left in it, so playing on from a full episode reaches the
     * next full episode, not a run of clips (and the other way round). Episodes he has heard are left
     * out too, unless [target] is one. The kept chapters hold their whole-book start times, so every
     * saved position still means the same place.
     */
    fun playable(book: BookDetail, episodes: List<Episode>, target: Episode, log: EpisodeLogState): BookDetail {
        if (book.trackUrls.size != book.chapters.size) return book
        val keep = episodes.filter {
            it.position == target.position || (it.isClip == target.isClip && log.spots[it.key]?.heard != true)
        }.mapTo(HashSet()) { it.position }
        if (keep.size == book.chapters.size) return book
        return book.copy(
            chapters = book.chapters.filterIndexed { i, _ -> i in keep },
            trackUrls = book.trackUrls.filterIndexed { i, _ -> i in keep },
        )
    }

    fun search(episodes: List<Episode>, query: String): List<Episode> =
        if (query.isBlank()) episodes else episodes.filter { SearchFilter.matches(query, it.title, it.channel) }

    fun dayLabel(day: String, today: LocalDate): String {
        val date = runCatching { LocalDate.parse(day) }.getOrNull() ?: return "No date"
        return when {
            date == today -> "Today"
            date == today.minusDays(1) -> "Yesterday"
            date.year == today.year -> date.format(DateTimeFormatter.ofPattern("EEE, MMM d", Locale.US))
            else -> date.format(DateTimeFormatter.ofPattern("MMM d, yyyy", Locale.US))
        }
    }

    fun lengthLabel(seconds: Double): String {
        val minutes = Math.round(seconds / 60).toInt()
        return when {
            seconds < 60 -> "${seconds.toInt()} sec"
            minutes < 60 -> "$minutes min"
            minutes % 60 == 0 -> "${minutes / 60} h"
            else -> "${minutes / 60} h ${minutes % 60} min"
        }
    }

    /** "New", "52 min left" or "Heard". */
    fun statusLabel(episode: Episode, spot: EpisodeSpot?): String = when {
        spot != null && spot.offset > 0 -> "${lengthLabel(episode.lengthSeconds - spot.offset)} left"
        spot?.heard == true -> "Heard"
        else -> "New"
    }

    fun countLabel(row: ChannelRow): String {
        val episodes = if (row.episodes == 1) "1 episode" else "${row.episodes} episodes"
        val clips = when (row.clips) { 0 -> ""; 1 -> ", 1 clip"; else -> ", ${row.clips} clips" }
        return "$episodes, ${row.unheard} new$clips"
    }

    fun mixLabel(channels: Int): String = when {
        channels < 2 -> "Full episodes, one after the next"
        channels == 2 -> "Full episodes from both shows, one after the next"
        else -> "Full episodes from all $channels shows, one after the next"
    }

    /** The server shows this shelf to its owner's account only, so say so instead of a blank page. */
    fun emptyReason(username: String): String = when (username) {
        "admin" -> "No podcasts on the server yet."
        "" -> "Podcasts show only on the owner's account, and this app isn't signed in."
        else -> "Podcasts show only on the owner's account. This app is signed in as \"$username\"."
    }
}
