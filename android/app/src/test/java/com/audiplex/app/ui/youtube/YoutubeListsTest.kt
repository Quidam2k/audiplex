package com.audiplex.app.ui.youtube

import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.api.BookSummary
import com.audiplex.app.data.api.ChapterSchema
import com.audiplex.app.playback.EpisodeLogState
import com.audiplex.app.playback.EpisodeSpot
import java.time.LocalDate
import org.junit.Assert.*
import org.junit.Test

/** #8513: what the YouTube tab lists, what Play starts, and what counts as a clip. */
class YoutubeListsTest {
    private val ezra = "The Ezra Klein Show"

    /** (title, minutes) in book order, laid end to end like the server does. */
    private fun book(title: String, vararg tracks: Pair<String, Double>, id: Int = 1): BookDetail {
        var t = 0.0
        val chapters = tracks.mapIndexed { i, (name, minutes) ->
            ChapterSchema(i, name, t, t + minutes * 60).also { t += minutes * 60 }
        }
        return BookDetail(
            id = id, title = title, author = YOUTUBE_SERVER_AUTHOR, narrator = null, series = null, seriesSequence = null,
            durationSeconds = t, hasCover = false, addedAt = "2026-12-10T00:00:00", fileSize = 1, chapters = chapters,
            category = "audiobook_misc", trackUrls = tracks.indices.map { "/api/stream/$id/track/$it" }, shelf = SHELF_YOUTUBE,
        )
    }

    private fun summary(id: Int, title: String, shelf: String? = SHELF_YOUTUBE, author: String? = YOUTUBE_SERVER_AUTHOR) = BookSummary(
        id = id, title = title, author = author, narrator = null, series = null, seriesSequence = null,
        durationSeconds = 0.0, hasCover = false, addedAt = "2026-12-10T00:00:00", shelf = shelf,
    )

    // oldest first, as the server stores a channel
    private val show = book(
        ezra,
        "2026-12-04 - Animal suffering" to 67.6,
        "2026-12-16 - Netanyahu Lost" to 80.2,
        "2026-12-20 - Israeli election cut" to 2.6,
        "2026-12-22 - Attention" to 84.0,
        "2026-12-22 - Unlimited choice cut" to 2.5,
    )
    private val episodes = YoutubeLists.episodes(show)
    private fun titled(t: String) = episodes.first { it.title == t }
    private fun log(vararg spots: Pair<String, EpisodeSpot>, last: String? = null) = EpisodeLogState(
        spots.associate { (t, s) -> titled(t).key to s }, last?.let { mapOf(1 to titled(it).key) }.orEmpty(),
    )
    private val heard = EpisodeSpot(0.0, true, 1_000)

    @Test fun youtubeIsTheScrapeShelfOnly() {
        assertTrue(summary(1, ezra).isYoutube())
        assertTrue(show.copy(shelf = null).isYoutube())  // a download saved before the shelf field existed
        assertFalse(summary(2, "Anathem", shelf = null, author = "Neal Stephenson").isYoutube())
        assertFalse(summary(3, "D&D recap", shelf = "pantheon", author = null).isYoutube())
    }

    @Test fun episodesComeNewestFirstWithDateTitleAndLength() {
        assertEquals(
            listOf("Unlimited choice cut", "Attention", "Israeli election cut", "Netanyahu Lost", "Animal suffering"),
            episodes.map { it.title },
        )
        assertEquals("2026-12-22", titled("Attention").day)
        assertEquals(84.0 * 60, titled("Attention").lengthSeconds, 0.001)
        assertEquals(3, titled("Attention").position)  // still its place in the book
    }

    @Test fun mixEpisodesNameTheirChannelAndShareKeysWithIt() {
        val mix = book(YOUTUBE_MIX_TITLE, "$ezra: 2026-12-22 - Attention" to 84.0, "Theo - t3.gg: 2026-12-22 - Opus: 5.5 is back" to 25.0)
        val (a, b) = YoutubeLists.episodes(mix)
        assertEquals(ezra, a.channel)
        assertEquals(titled("Attention").key, a.key)
        assertEquals("Theo - t3.gg", b.channel)
        assertEquals("Opus: 5.5 is back", b.title)
    }

    @Test fun anUndatedTitleIsKeptAndGoesLast() {
        val eps = YoutubeLists.episodes(book("X", "No date here" to 20.0, "2026-12-01 - Dated" to 20.0))
        assertEquals(listOf("Dated", "No date here"), eps.map { it.title })
        assertEquals("No date", YoutubeLists.dayLabel(eps[1].day, LocalDate.of(2026, 12, 22)))
    }

    @Test fun shortCutsOfALongShowAreClips() {
        assertEquals(listOf("Unlimited choice cut", "Israeli election cut"), episodes.filter { it.isClip }.map { it.title })
    }

    @Test fun aChannelOfShortVideosHasNoClips() {
        val eps = YoutubeLists.episodes(book("Two Minute Papers", "2026-12-21 - A" to 6.4, "2026-12-22 - B" to 8.0))
        assertTrue(eps.none { it.isClip })
    }

    @Test fun aSevenMinuteVideoOnAThirteenMinuteChannelIsNotAClip() {
        val eps = YoutubeLists.episodes(book("Sabine", "2026-12-20 - Usual" to 6.8, "2026-12-21 - Long" to 13.1, "2026-12-22 - Teaser" to 0.9))
        assertEquals(listOf("Teaser"), eps.filter { it.isClip }.map { it.title })
    }

    @Test fun playOnAnUntouchedChannelStartsTheNewestFullEpisodeNeverTheOldest() {
        val start = YoutubeLists.startFor(1, episodes, EpisodeLogState(), null)!!
        assertEquals("Attention", start.episode.title)
        assertEquals(0.0, start.offset, 0.0)
    }

    @Test fun playResumesTheHalfHeardEpisode() {
        val start = YoutubeLists.startFor(1, episodes, log("Netanyahu Lost" to EpisodeSpot(900.0, false, 1_000), last = "Netanyahu Lost"), null)!!
        assertEquals("Netanyahu Lost", start.episode.title)
        assertEquals(900.0, start.offset, 0.0)
    }

    @Test fun playSkipsHeardEpisodesAndFallsBackToTheNewest() {
        assertEquals("Netanyahu Lost", YoutubeLists.startFor(1, episodes, log("Attention" to heard, last = "Attention"), null)!!.episode.title)
        val all = log("Attention" to heard, "Netanyahu Lost" to heard, "Animal suffering" to heard, last = "Attention")
        assertEquals("Attention", YoutubeLists.startFor(1, episodes, all, null)!!.episode.title)
    }

    @Test fun aNewerPlaceFromElsewhereWins() {
        val here = log("Attention" to EpisodeSpot(100.0, false, 1_000), last = "Attention")
        val at = titled("Netanyahu Lost").startSeconds + 600
        assertEquals("Netanyahu Lost", YoutubeLists.startFor(1, episodes, here, SavedPlace(at, 1_000 + 120_000))!!.episode.title)
        assertEquals("Attention", YoutubeLists.startFor(1, episodes, here, SavedPlace(at, 1_000 + 30_000))!!.episode.title)
    }

    @Test fun aSavedPlaceInsideAFinishedEpisodeIsIgnored() {
        val at = titled("Attention").startSeconds + 70 * 60
        val start = YoutubeLists.startFor(1, episodes, log("Attention" to heard, last = "Attention"), SavedPlace(at, 9_000_000))!!
        assertEquals("Netanyahu Lost", start.episode.title)
    }

    @Test fun noEpisodesNothingToPlay() = assertNull(YoutubeLists.startFor(1, emptyList(), EpisodeLogState(), null))

    @Test fun playingAFullEpisodeLeavesTheClipsOutButKeepsPlacesTrue() {
        val loaded = YoutubeLists.playable(show, episodes, titled("Attention"), EpisodeLogState())
        assertEquals(listOf(0, 1, 3), loaded.chapters.map { it.index })
        assertEquals(listOf("/api/stream/1/track/0", "/api/stream/1/track/1", "/api/stream/1/track/3"), loaded.trackUrls)
        assertEquals(titled("Attention").startSeconds, loaded.chapters.last().startSeconds, 0.0)
        assertEquals(show.durationSeconds, loaded.durationSeconds, 0.0)
        assertEquals(listOf(2, 4), YoutubeLists.playable(show, episodes, titled("Israeli election cut"), EpisodeLogState()).chapters.map { it.index })
    }

    @Test fun missingTrackUrlsLeaveTheBookAlone() {
        val odd = show.copy(trackUrls = show.trackUrls.drop(1))
        assertSame(odd, YoutubeLists.playable(odd, episodes, titled("Attention"), EpisodeLogState()))
    }

    @Test fun playingOnSkipsWhatHeHasHeard() {
        val oldest = episodes.last { !it.isClip }
        val heard = EpisodeLogState(mapOf(titled("Attention").key to EpisodeSpot(0.0, true, 5)))
        assertEquals(listOf(0, 1), YoutubeLists.playable(show, episodes, oldest, heard).chapters.map { it.index })
        // tapping the heard one still plays it
        assertEquals(listOf(0, 1, 3), YoutubeLists.playable(show, episodes, titled("Attention"), heard).chapters.map { it.index })
    }

    @Test fun channelsSortByNewestFullEpisode() {
        val mix = YoutubeLists.episodes(
            book(
                YOUTUBE_MIX_TITLE,
                "B: 2026-12-22 - clip" to 1.0, "A: 2026-12-21 - full" to 30.0, "C: 2026-12-20 - full" to 30.0, "B: 2026-12-19 - full" to 30.0,
            )
        )
        val books = listOf(summary(1, "A"), summary(2, "B"), summary(3, "C"), summary(4, "Nothing yet"))
        val rows = YoutubeLists.channelRows(books, mix, EpisodeLogState())
        assertEquals(listOf("A", "C", "B", "Nothing yet"), rows.map { it.book.title })
        assertEquals("1 episode, 1 new, 1 clip", YoutubeLists.countLabel(rows[2]))
    }

    @Test fun withoutTheMixChannelsAreInNameOrder() {
        val rows = YoutubeLists.channelRows(listOf(summary(1, "vlogbrothers"), summary(2, "TED")), emptyList(), EpisodeLogState())
        assertEquals(listOf("TED", "vlogbrothers"), rows.map { it.book.title })
    }

    @Test fun searchFindsEpisodesByTitleAndChannel() {
        assertEquals(listOf("Attention"), YoutubeLists.search(episodes, "attention").map { it.title })
        assertEquals(5, YoutubeLists.search(episodes, "ezra klein").size)
    }

    @Test fun labelsReadPlainly() {
        val today = LocalDate.of(2026, 12, 22)
        assertEquals("Today", YoutubeLists.dayLabel("2026-12-22", today))
        assertEquals("Yesterday", YoutubeLists.dayLabel("2026-12-21", today))
        assertEquals("Wed, Dec 16", YoutubeLists.dayLabel("2026-12-16", today))
        assertEquals("Apr 30, 2025", YoutubeLists.dayLabel("2025-04-30", today))
        assertEquals("1 h 24 min", YoutubeLists.lengthLabel(84.0 * 60))
        assertEquals("1 h", YoutubeLists.lengthLabel(3600.0))
        assertEquals("45 sec", YoutubeLists.lengthLabel(45.0))
        assertEquals("New", YoutubeLists.statusLabel(titled("Attention"), null))
        assertEquals("24 min left", YoutubeLists.statusLabel(titled("Attention"), EpisodeSpot(3600.0, false, 0)))
        assertEquals("Heard", YoutubeLists.statusLabel(titled("Attention"), heard))
    }

    @Test fun theMixSaysBothForTwoChannels() {
        assertEquals("Full episodes, one after the next", YoutubeLists.mixLabel(1))
        assertEquals("Full episodes from both shows, one after the next", YoutubeLists.mixLabel(2))
        assertEquals("Full episodes from all 12 shows, one after the next", YoutubeLists.mixLabel(12))
    }

    /** Todd, msg 82313: "Scrape list" is no author, also in a copy downloaded while the server still said so. */
    @Test fun anOldCopyNeverShowsTheOldAuthor() {
        val old = show.copy(author = "Scrape list", shelf = null)
        assertTrue(old.isYoutube() && old.withShownAuthor().isYoutube())
        assertEquals("Podcasts", old.withShownAuthor().author)
        assertEquals("Podcasts", shownAuthor("Scrape list"))
        val novel = show.copy(author = "Jo Walton", shelf = null)
        assertEquals(novel, novel.withShownAuthor())
        assertEquals("Jo Walton", shownAuthor("Jo Walton"))
        assertEquals(null, shownAuthor(null))
    }

    @Test fun anotherAccountIsToldWhyTheTabIsEmpty() {
        assertTrue(YoutubeLists.emptyReason("jimmy").contains("signed in as \"jimmy\""))
        assertEquals("No podcasts on the server yet.", YoutubeLists.emptyReason("admin"))
    }

    /** The book screen's own Play starts a never-played book at 0:00, which here is the oldest episode. */
    @Test fun everyPlainPlayGoesThroughTheChannelRule() {
        fun src(path: String) = java.io.File("src/main/java/com/audiplex/app/$path").readText()
        assertTrue(src("ui/detail/BookDetailScreen.kt").contains("if (state.book.isYoutube())"))
        assertTrue(src("ui/library/LibraryViewModel.kt").contains("if (youtubePlay.playChannel(book)) onStarted()"))
    }

    /** The mix gets new uploads at the front, so the same seconds are another episode in a newer list. */
    @Test fun carryingOnGoesByTheEpisodeNotTheSeconds() {
        val loaded = book(YOUTUBE_MIX_TITLE, "$ezra: 2026-12-22 - Attention" to 84.0, "TED: 2026-12-21 - Cars" to 13.0)
        val attention = titled("Attention").key
        assertTrue(YoutubeLists.isOn(loaded, 600.0, attention))
        assertFalse(YoutubeLists.isOn(loaded, 600.0, "TED: 2026-12-23 - Brand new"))
        assertFalse(YoutubeLists.isOn(loaded, 85 * 60.0, attention))  // it has run on to the next one
        assertFalse(YoutubeLists.isOn(loaded, 84 * 60 - 10.0, attention))  // over: start it again instead
    }
}
