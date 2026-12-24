package com.audiplex.app.ui.youtube

import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.api.BookDetail
import com.audiplex.app.data.db.PlaybackPositionDao
import com.audiplex.app.data.download.PlaybackPositionRepository
import com.audiplex.app.playback.EpisodeLog
import com.audiplex.app.playback.PlaybackManager
import javax.inject.Inject
import javax.inject.Singleton

/** #8513: every way the app starts a YouTube episode goes through here. Main thread. */
@Singleton
class YoutubePlay @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val playbackManager: PlaybackManager,
    private val episodeLog: EpisodeLog,
    private val positionRepository: PlaybackPositionRepository,
    private val positionDao: PlaybackPositionDao,
) {
    /** The book's one place, from the server or this phone, whichever is newer; null = none, or finished. */
    suspend fun savedPlace(bookId: Int): SavedPlace? {
        val place = positionRepository.resolveStartPosition(bookId)
        if (!place.hasProgress || place.isFinished) return null
        val at = positionDao.getById(bookId)?.updatedAt ?: return null
        return SavedPlace(place.positionSeconds, at)
    }

    /** Plain Play on a channel or the mix. False when it has no episodes. [onCarryOn]: it was loaded already (#8630). */
    suspend fun playChannel(book: BookDetail, onCarryOn: () -> Unit = {}): Boolean {
        val episodes = YoutubeLists.episodes(book)
        val start = YoutubeLists.startFor(book.id, episodes, episodeLog.now(), savedPlace(book.id)) ?: return false
        if (play(book, episodes, start)) onCarryOn()
        return true
    }

    /** A tap on one episode: from where it was left. */
    fun playEpisode(book: BookDetail, episodes: List<Episode>, episode: Episode) {
        play(book, episodes, YoutubeLists.startAt(episode, episodeLog.now()))
    }

    /** True when the episode was in the player already and only goes on. */
    private fun play(book: BookDetail, episodes: List<Episode>, start: EpisodeStart): Boolean {
        episodeLog.start()
        // already loaded: carry on, rather than fetch the same audio again
        val live = playbackManager.livePositionSeconds(book.id)
        val loaded = playbackManager.currentBook.value
        if (live != null && loaded != null && YoutubeLists.isOn(loaded, live, start.episode.key)) {
            playbackManager.resume()
            return true
        }
        playbackManager.play(
            YoutubeLists.playable(book, episodes, start.episode, episodeLog.now()),
            apiHolder.baseUrl,
            start.episode.startSeconds + start.offset,
        )
        return false
    }
}
