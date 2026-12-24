package com.audiplex.app.playback

import kotlin.math.abs

/** A book's place as the server holds it. [savedAtMs] is on this phone's clock. */
data class ServerPlace(
    val positionSeconds: Double,
    val savedAtMs: Long,
    /** This app wrote that row itself, so nobody else has moved the book since. */
    val ownSave: Boolean,
)

/**
 * #8630: which place of the loaded audiobook counts. Two faults cost him his place in All Clear:
 * the player says "ended" before a new book has loaded, and a book already loaded never asked
 * whether its place had moved elsewhere. No Android in here, so both can be tested. Main thread.
 */
internal class BookPlace(
    private val wallMs: () -> Long = System::currentTimeMillis,
    private val monoMs: () -> Long,
) {
    /** play() requests, numbered (#7382 extra); [loadedGen] is the one the player holds. */
    var askedGen = 0L
        private set
    var loadedGen = 0L
        private set
    private var readyGen = -1L
    /** When he last heard or moved the loaded book here: the time its place was last true. */
    var touchedAtMs = 0L
        private set
    private var moves = 0L

    val isLoaded: Boolean get() = loadedGen == askedGen

    /** A book was asked for at a chosen place. Returns the request's number. */
    fun ask(): Long {
        moved()
        return ++askedGen
    }

    fun loaded(gen: Long) {
        loadedGen = gen
    }

    /** The player can play the loaded book. */
    fun ready() {
        if (isLoaded) readyGen = loadedGen
    }

    /** The loaded book is sounding. */
    fun heard() {
        touchedAtMs = wallMs()
    }

    /** He moved the book: a skip, a drag, a chapter, dj_seek, the step back of the sleep timer. */
    fun moved() {
        heard()
        moves++
    }

    /**
     * The player said "ended": is it the end of this whole book? Only for the book that is loaded
     * and became ready, on its last part, near that part's own end. An unknown length is a no.
     */
    fun ended(part: Int, partsInPlayer: Int, partsInBook: Int, positionMs: Long, durationMs: Long): Boolean =
        isLoaded && readyGen == askedGen &&
            partsInPlayer == partsInBook && part == partsInBook - 1 &&
            durationMs > 0 && positionMs >= durationMs - END_SLACK_MS

    /** What was true when Play was pressed; the server's answer is judged against it. */
    data class Start(val gen: Long, val moves: Long, val touchedAtMs: Long, val atMs: Long)

    /** [touchedAtMs] differs only when the book was just loaded from this phone's own row. */
    fun starting(touchedAtMs: Long = this.touchedAtMs) = Start(askedGen, moves, touchedAtMs, monoMs())

    enum class Answer { KEEP, JUMP, TOO_LATE }

    /**
     * The server's place arrived after a loaded book was started. JUMP when somebody else saved a
     * different one after he last heard or moved the book here. After [ANSWER_WAIT_MS] he is
     * listening, so a late answer never moves the book.
     */
    fun answer(start: Start, server: ServerPlace, hereSeconds: Double, bookSeconds: Double): Answer = when {
        start.gen != askedGen || start.moves != moves -> Answer.KEEP
        server.ownSave || server.savedAtMs <= start.touchedAtMs -> Answer.KEEP
        abs(server.positionSeconds - hereSeconds) <= SAME_PLACE_S -> Answer.KEEP
        bookSeconds > 0 && server.positionSeconds >= bookSeconds - SAME_PLACE_S -> Answer.KEEP  // finished elsewhere
        monoMs() - start.atMs > ANSWER_WAIT_MS -> Answer.TOO_LATE
        else -> Answer.JUMP
    }

    companion object {
        const val END_SLACK_MS = 5_000L
        const val SAME_PLACE_S = 5.0
        const val ANSWER_WAIT_MS = 2_000L
    }
}
