package com.audiplex.app.playback

/**
 * #7382 extra (asg 15966): a tap on a chapter row moves the book. For about 8 s after,
 * a "Back to where you were" snackbar puts it back, so a stray tap no longer loses the place.
 */
data class JumpUndo(
    val bookId: Int,
    val fromSeconds: Double,
    val chapterTitle: String?,
    val atMs: Long,  // SystemClock.elapsedRealtime() of the jump
    val gen: Long,  // the play() request that made the jump; unique per jump
)

object ChapterJumpUndo {
    const val SHOW_MS = 8_000L

    /** A jump this short loses nothing worth an undo. */
    const val MIN_GAP_SECONDS = 15.0

    /**
     * The undo to offer for a jump from [fromSeconds] to [toSeconds], or null when there is no
     * place to go back to (nothing saved, or the book was finished) or the jump barely moved.
     */
    fun decide(
        bookId: Int,
        fromSeconds: Double?,
        toSeconds: Double,
        chapterTitle: String?,
        nowMs: Long,
        gen: Long,
    ): JumpUndo? {
        if (fromSeconds == null || fromSeconds <= 0.0) return null
        if (kotlin.math.abs(fromSeconds - toSeconds) < MIN_GAP_SECONDS) return null
        return JumpUndo(bookId, fromSeconds, chapterTitle, nowMs, gen)
    }

    /** How long the snackbar still has, so it ends 8 s after the jump wherever it is shown. */
    fun remainingMs(undo: JumpUndo, nowMs: Long): Long =
        (SHOW_MS - (nowMs - undo.atMs)).coerceIn(0L, SHOW_MS)
}
