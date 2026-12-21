package com.audiplex.app.playback

import androidx.media3.common.Player

/**
 * #5336: the music player's repeat button. Off by default; a book, a stream or a
 * sleep bed always plays with repeat off, so a saved repeat never loops a chapter.
 */
internal object RepeatRules {
    /** Tap order: off, then the whole queue, then this song, then off again. */
    fun next(mode: Int): Int = when (mode) {
        Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
        Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
        else -> Player.REPEAT_MODE_OFF
    }

    /**
     * A song ending on its own, including the loop back to its start under repeat-one.
     * Stop-after-this-song counts both as the song's natural end (#7295), so a repeat
     * never turns the request into "drop it" or carries it onto the next pass.
     */
    fun isNaturalEnd(reason: Int): Boolean =
        reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO ||
            reason == Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT

    /**
     * Stop-after-this-song was spent by a repeat-one loop while still playing: Media3 went
     * round before it applied the end-of-item pause, so pause now, at the top of the song.
     * Not for a move to another song, which #7295 leaves playing on purpose.
     */
    fun pauseOnLoop(edge: StopAfterEdge, repeatLoop: Boolean, playing: Boolean): Boolean =
        edge == StopAfterEdge.Spent && repeatLoop && playing
}
