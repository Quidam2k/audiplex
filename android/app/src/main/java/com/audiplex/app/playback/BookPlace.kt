package com.audiplex.app.playback

import kotlin.math.abs

/** A book's place as the server holds it. [savedAtMs] is on this phone's clock. */
data class ServerPlace(
    val positionSeconds: Double,
    val savedAtMs: Long,
    /** This app wrote that row itself, so nobody else has moved the book since. */
    val ownSave: Boolean,
)

/** What came of asking the server for a book's place. Answered without a [place]: it holds none. */
data class ServerReply(val answered: Boolean, val place: ServerPlace?)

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

    /**
     * Play was pressed and the server has not said yet whether a newer place exists, or said so too
     * late to go there. Holds the time the place here was last true BEFORE that press. While it is
     * set nothing is saved: a few seconds of the wrong place must not replace the right one, and
     * the next Play is judged against the old time, so it still goes to the newer place. Ends when
     * the server has nothing newer, when he moves the book, or after [HOLD_LISTEN_MS] of listening.
     */
    private var heldSince: Long? = null
    private var heldFromSeconds: Double? = null  // where he was at that press
    private var heldHeardMs = 0L
    private var lastHeardMono = 0L
    val savesHeld: Boolean get() = heldSince != null

    // Where this app itself last sent the player: the player reports such a seek again afterwards.
    private var sentToMs = 0L
    private var sentAtMono: Long? = null

    val isLoaded: Boolean get() = loadedGen == askedGen

    /** A book was asked for at a chosen place. Returns the request's number. */
    fun ask(): Long {
        moved()
        return ++askedGen
    }

    fun loaded(gen: Long, startMs: Long? = null) {
        loadedGen = gen
        sentTo(startMs)
    }

    /** The player can play the loaded book. */
    fun ready() {
        if (isLoaded) readyGen = loadedGen
    }

    /**
     * The player knows the length of what it holds, so the loaded book did become ready. Its own word
     * for that can go missing: an update that comes while a command is still open waits for the next
     * one, and a short book that is loaded whole sends no other before it ends.
     */
    fun lengthKnown(durationMs: Long) {
        if (durationMs > 0) ready()
    }

    /** The loaded book is sounding; called a few times a second. */
    fun heard() {
        touchedAtMs = wallMs()
        val now = monoMs()
        if (heldSince != null) {
            heldHeardMs += (now - lastHeardMono).coerceIn(0, HEARD_STEP_MAX_MS)  // a pause in between is not listening
            if (heldHeardMs >= HOLD_LISTEN_MS) heldSince = null
        }
        lastHeardMono = now
    }

    /**
     * He moved the book: a skip, a drag, a chapter, dj_seek, the step back of the sleep timer.
     * [toMs] when this app sent the player there itself.
     */
    fun moved(toMs: Long? = null) {
        touchedAtMs = wallMs()
        moves++
        heldSince = null
        sentTo(toMs)
    }

    /**
     * The player reports a seek to [atMs]: a move, unless it only repeats the one this app just made.
     * [restarted]: Play on a book parked at its end; the player goes to the start itself, he did not choose it.
     */
    fun seekReported(atMs: Long, restarted: Boolean = false) {
        if (restarted) return
        val sent = sentAtMono
        if (sent != null && monoMs() - sent <= ECHO_WAIT_MS && atMs - sentToMs in -ECHO_BACK_MS..ECHO_AHEAD_MS) return
        moved()
    }

    private fun sentTo(ms: Long?) {
        sentToMs = ms ?: return
        sentAtMono = monoMs()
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
    data class Start(val gen: Long, val moves: Long, val touchedAtMs: Long, val atMs: Long, val fromSeconds: Double? = null,
        /** False for a start that is not his: its answer leaves a wait already under way alone. */
        val endsHold: Boolean = true)

    /**
     * Play was pressed: saves are held until the server's answer. [touchedAtMs] is given only when
     * the book was just loaded from this phone's own row; [hereSeconds] is where the book stands.
     */
    fun starting(touchedAtMs: Long = heldSince ?: this.touchedAtMs, hereSeconds: Double? = null): Start {
        if (heldSince == null) {
            heldHeardMs = 0
            heldFromSeconds = hereSeconds
        }
        heldSince = touchedAtMs
        return Start(askedGen, moves, touchedAtMs, monoMs(), heldFromSeconds)
    }

    /**
     * The service itself started the book again after a spoken line, a talk or a call. He was
     * listening until then, so only a place saved during that pause may move the book.
     */
    fun resuming(hereSeconds: Double? = null): Start =
        if (heldSince == null) starting(hereSeconds = hereSeconds)
        else Start(askedGen, moves, touchedAtMs, monoMs(), hereSeconds, endsHold = false)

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
        // The place he started from: our own row, read again with a slightly different clock.
        start.fromSeconds != null && abs(server.positionSeconds - start.fromSeconds) <= SAME_PLACE_S -> Answer.KEEP
        bookSeconds > 0 && server.positionSeconds >= bookSeconds - SAME_PLACE_S -> Answer.KEEP  // finished elsewhere
        monoMs() - start.atMs > ANSWER_WAIT_MS -> Answer.TOO_LATE
        else -> Answer.JUMP
    }

    /** [answer] for the server's own reply (null: it holds no place). Nothing newer there: saves go on. */
    fun serverAnswer(start: Start, server: ServerPlace?, hereSeconds: Double, bookSeconds: Double): Answer {
        val answer = if (server == null) Answer.KEEP else answer(start, server, hereSeconds, bookSeconds)
        if (answer == Answer.KEEP && start.endsHold && start.gen == askedGen && start.moves == moves) heldSince = null
        return answer
    }

    companion object {
        const val END_SLACK_MS = 5_000L
        const val SAME_PLACE_S = 5.0
        const val ANSWER_WAIT_MS = 2_000L
        const val HOLD_LISTEN_MS = 60_000L
        const val HEARD_STEP_MAX_MS = 1_000L
        const val ECHO_WAIT_MS = 2_000L
        const val ECHO_BACK_MS = 1_000L
        const val ECHO_AHEAD_MS = 5_000L
    }
}
