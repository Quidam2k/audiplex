package com.audiplex.app.playback

import com.audiplex.app.playback.BookPlace.Answer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #8630: a quick start must not finish a book, and an older place must not win at the next Play. */
class BookPlace8630Test {
    private var wall = 1_000_000L
    private var mono = 5_000L
    private val place = BookPlace(wallMs = { wall }, monoMs = { mono })

    private val bookS = 85_321.0
    private val bookMs = 85_321_000L

    private fun pass(ms: Long) { wall += ms; mono += ms }

    private fun open() {
        place.loaded(place.ask())
        place.ready()
    }

    private fun endedAt(positionMs: Long, durationMs: Long = bookMs) = place.ended(0, 1, 1, positionMs, durationMs)

    private fun server(positionS: Double, savedAt: Long, own: Boolean = false) = ServerPlace(positionS, savedAt, own)

    private fun press(server: ServerPlace, hereS: Double, afterMs: Long = 200): Answer {
        val start = place.starting()
        pass(afterMs)
        return place.answer(start, server, hereS, bookS)
    }

    // ---- the end of a book ----

    @Test fun `ended before the new book is loaded finishes nothing`() {
        open()                                    // the last book, played to its end
        place.ask()                               // All Clear is asked for; the player still holds the old one
        assertFalse(place.isLoaded)
        assertFalse(endedAt(bookMs))
    }

    @Test fun `ended after the load but before the book is ready finishes nothing`() {
        place.loaded(place.ask())
        assertFalse(endedAt(bookMs))
        assertFalse(endedAt(15_788_000, durationMs = 0))
    }

    @Test fun `quick start and switch finishes neither book`() {
        open()
        assertFalse(endedAt(15_788_000))          // the first one, at its saved place
        val second = place.ask()
        assertFalse(endedAt(bookMs))              // a late signal from the first
        place.loaded(second)
        assertFalse(endedAt(bookMs))              // "ended" again, the second not ready yet
        place.ready()
        assertFalse(endedAt(0))
    }

    @Test fun `ready from an earlier book does not count for the next`() {
        open()
        place.loaded(place.ask())
        assertFalse(endedAt(bookMs))
    }

    @Test fun `a book played to its end is finished`() {
        open()
        place.heard()
        assertTrue(endedAt(bookMs))
        assertTrue(endedAt(bookMs - 4_000))
        assertFalse(endedAt(bookMs - 6_000))
    }

    @Test fun `dragged to the end by hand is finished`() {
        open()
        place.moved()
        assertTrue(endedAt(bookMs))
    }

    @Test fun `a short book ends although the player never said it was ready`() {
        val gen = place.ask()
        place.lengthKnown(bookMs)              // the book before it: not this one's length
        place.loaded(gen)
        assertFalse(endedAt(bookMs))
        place.lengthKnown(0)                   // nothing loaded yet
        assertFalse(endedAt(bookMs))
        place.lengthKnown(bookMs)
        assertFalse(endedAt(10_000))           // stopped near the start
        assertTrue(endedAt(bookMs))
    }

    @Test fun `a book in parts ends on its last part only`() {
        open()
        assertFalse(place.ended(0, 3, 3, 600_000, 600_000))
        assertFalse(place.ended(1, 3, 3, 600_000, 600_000))
        assertTrue(place.ended(2, 3, 3, 600_000, 600_000))
    }

    @Test fun `a part with a wrong or missing length never finishes the book early`() {
        open()
        assertFalse(place.ended(0, 3, 3, 600_000, 0))          // no length on a middle part
        assertFalse(place.ended(2, 3, 3, 600_000, 0))          // no length on the last part
        assertFalse(place.ended(2, 3, 3, 10_000, 600_000))     // stopped at the start of the last part
        assertFalse(place.ended(0, 1, 3, 600_000, 600_000))    // only one of three parts in the player
    }

    // ---- Play on a book that is already loaded ----

    /** 12/23, 23:24: the phone held 0:02, the place was put right with dj_set_book_position, he pressed Play. */
    @Test fun `a place set on the server wins at the next Play`() {
        open()
        place.heard()
        pass(120_000)
        val fixed = server(15_788.0, savedAt = wall)
        pass(60_000)
        assertEquals(Answer.JUMP, press(fixed, hereS = 2.0))
    }

    @Test fun `going back on purpose wins over an older server place`() {
        open()
        place.heard()
        val saved = server(15_788.0, savedAt = wall + 100)
        pass(10_000)
        place.moved()                              // dj_seek, a skip, a drag, the lock screen
        pass(3_000)
        assertEquals(Answer.KEEP, press(saved, hereS = 12_000.0))
    }

    /** Lock screen Play on a book parked at its end: the player itself goes to 0:00 first. */
    @Test fun `a place set after the end wins over the player's own restart`() {
        open()
        place.heard()
        pass(10_000)
        val fixed = server(20.0, savedAt = wall)
        pass(5_000)
        place.seekReported(0, restarted = true)
        assertEquals(Answer.JUMP, press(fixed, hereS = 0.0))
        place.seekReported(0)                      // the same seek as his own move
        assertEquals(Answer.KEEP, press(fixed, hereS = 0.0))
    }

    @Test fun `a server place set after he moved the book still wins`() {
        open()
        place.moved()
        pass(10_000)
        assertEquals(Answer.JUMP, press(server(15_788.0, savedAt = wall), hereS = 12_000.0))
    }

    @Test fun `the sleep timer's step back is kept`() {
        open()
        place.heard()
        val lastSave = server(15_800.0, savedAt = wall + 50)
        pass(5_000)
        place.moved()                              // the timer pauses and steps back
        pass(8 * 3_600_000L)
        assertEquals(Answer.KEEP, press(lastSave, hereS = 15_730.0))
    }

    @Test fun `our own last save never moves the book, whatever the clocks say`() {
        open()
        place.moved()
        assertEquals(Answer.KEEP, press(server(15_788.0, savedAt = wall + 600_000, own = true), hereS = 12_000.0))
    }

    @Test fun `a late answer never moves the book`() {
        open()
        pass(60_000)
        val elsewhere = server(15_788.0, savedAt = wall)
        assertEquals(Answer.TOO_LATE, press(elsewhere, hereS = 5.0, afterMs = 2_001))
    }

    @Test fun `a move or another book while the answer is on its way cancels it`() {
        open()
        pass(60_000)
        val elsewhere = server(15_788.0, savedAt = wall)
        val first = place.starting()
        place.moved()
        assertEquals(Answer.KEEP, place.answer(first, elsewhere, 2.0, bookS))
        val second = place.starting()
        place.ask()
        assertEquals(Answer.KEEP, place.answer(second, elsewhere, 2.0, bookS))
    }

    @Test fun `listening after Play does not hide a newer place`() {
        open()
        pass(60_000)
        val elsewhere = server(15_788.0, savedAt = wall)
        val start = place.starting()
        pass(500)
        place.heard()                              // it is already sounding when the answer comes
        assertEquals(Answer.JUMP, place.answer(start, elsewhere, 2.5, bookS))
    }

    /** Continue on a slow network plays this phone's row; loading it must not count as hearing it. */
    @Test fun `a book loaded from the phone's own row still yields to a newer place`() {
        val rowSavedAt = wall
        pass(60_000)
        val elsewhere = server(15_788.0, savedAt = wall)
        pass(60_000)
        open()
        val start = place.starting(rowSavedAt)
        pass(500)
        assertEquals(Answer.JUMP, place.answer(start, elsewhere, 2.0, bookS))
    }

    /** The book's page had fetched the newer place, then the server went quiet. */
    @Test fun `a newer place already on this phone wins, and a still newer one on the server after it`() {
        open()
        pass(60_000)
        val onPhone = server(12_000.0, savedAt = wall)
        pass(60_000)
        val onServer = server(15_788.0, savedAt = wall)
        pass(60_000)
        assertEquals(Answer.JUMP, place.answer(place.starting(), onPhone, 2.0, bookS))
        place.moved()                              // the jump itself
        val again = place.starting(onPhone.savedAtMs)
        pass(300)
        assertEquals(Answer.JUMP, place.answer(again, onServer, 12_000.0, bookS))
    }

    // ---- the server's answer is late or missing: a short listen must not replace the newer place ----

    /** The position loop: four times a second while it plays. */
    private fun listen(ms: Long) = repeat((ms / 250).toInt()) { pass(250); place.heard() }

    /** Paused here at 0:02, then moved elsewhere, then Play. */
    private fun playAtTheOldPlace(): Pair<BookPlace.Start, ServerPlace> {
        open()
        listen(2_000)
        pass(60_000)
        val elsewhere = server(15_788.0, savedAt = wall)
        pass(60_000)
        return place.starting() to elsewhere
    }

    @Test fun `a late answer and a short listen save nothing, and the next Play goes to the newer place`() {
        val (start, elsewhere) = playAtTheOldPlace()
        listen(3_000)
        assertEquals(Answer.TOO_LATE, place.serverAnswer(start, elsewhere, 5.0, bookS))
        listen(5_000)
        assertTrue(place.savesHeld)
        pass(40_000)                               // paused; the 30 s save comes by
        assertTrue(place.savesHeld)
        val again = place.starting()
        pass(200)
        assertEquals(Answer.JUMP, place.serverAnswer(again, elsewhere, 10.0, bookS))
        place.moved(15_788_000)                    // the jump itself
        assertFalse(place.savesHeld)
    }

    @Test fun `no answer at all is the same`() {
        val (_, elsewhere) = playAtTheOldPlace()
        listen(20_000)
        assertTrue(place.savesHeld)
        pass(40_000)
        val again = place.starting()
        pass(200)
        assertEquals(Answer.JUMP, place.serverAnswer(again, elsewhere, 22.0, bookS))
    }

    @Test fun `a minute of listening counts, over several short ones too`() {
        playAtTheOldPlace()
        listen(40_000)
        assertTrue(place.savesHeld)
        pass(3_600_000)                            // an hour's pause is not listening
        place.starting()
        listen(15_000)
        assertTrue(place.savesHeld)
        listen(10_000)
        assertFalse(place.savesHeld)
    }

    @Test fun `nothing newer on the server lets the saves go on at once`() {
        open()
        listen(2_000)
        val mine = server(2.0, savedAt = wall)
        pass(60_000)
        val start = place.starting()
        assertTrue(place.savesHeld)
        assertEquals(Answer.KEEP, place.serverAnswer(start, mine, 2.0, bookS))
        assertFalse(place.savesHeld)
        place.serverAnswer(place.starting(), null, 2.0, bookS)      // it holds no place for this book
        assertFalse(place.savesHeld)
    }

    @Test fun `his own move ends the wait, and an answer from before it changes nothing`() {
        val (start, elsewhere) = playAtTheOldPlace()
        place.moved(600_000)
        assertFalse(place.savesHeld)
        assertEquals(Answer.KEEP, place.serverAnswer(start, elsewhere, 600.0, bookS))
        place.starting()
        place.serverAnswer(start, null, 600.0, bookS)               // the first Play's answer, after the second
        assertTrue(place.savesHeld)
    }

    /** After a cold start our own row can look a little newer than it is, once the clock is measured again. */
    @Test fun `the place he started from never pulls him back, at the second Play either`() {
        open()
        val rowSavedAt = wall
        pass(60_000)
        val ownRow = server(15_788.0, savedAt = rowSavedAt + 40)
        val start = place.starting(rowSavedAt, hereSeconds = 15_788.0)
        listen(8_000)
        place.starting(hereSeconds = 15_796.0)
        assertTrue(place.savesHeld)
        assertEquals(Answer.KEEP, place.serverAnswer(start, ownRow, 15_796.0, bookS))
        assertFalse(place.savesHeld)

        val first = place.starting(rowSavedAt, hereSeconds = 15_788.0)
        val second = place.starting(hereSeconds = 15_796.0)         // inside the same wait
        assertEquals(first.fromSeconds, second.fromSeconds)
        assertEquals(Answer.KEEP, place.serverAnswer(second, ownRow, 15_796.0, bookS))
    }

    @Test fun `another book starts without the wait of the last one`() {
        playAtTheOldPlace()
        place.loaded(place.ask())
        assertFalse(place.savesHeld)
    }

    // ---- a spoken line, a talk or a call paused the book, and the service starts it again ----

    @Test fun `a place set during a talk wins when the book starts again by itself`() {
        open()
        listen(10_000)
        pass(120_000)                              // the talk; his place is put right meanwhile
        val fixed = server(15_788.0, savedAt = wall)
        pass(30_000)
        val start = place.resuming(12.0)
        pass(200)
        assertEquals(Answer.JUMP, place.serverAnswer(start, fixed, 12.0, bookS))
    }

    @Test fun `a newer place that came too late does not pull him away after a spoken line`() {
        val (start, elsewhere) = playAtTheOldPlace()
        listen(3_000)
        assertEquals(Answer.TOO_LATE, place.serverAnswer(start, elsewhere, 5.0, bookS))
        listen(20_000)
        pass(4_000)                                // the spoken line
        val again = place.resuming(25.0)
        pass(200)
        assertEquals(Answer.KEEP, place.serverAnswer(again, elsewhere, 25.0, bookS))
        assertTrue(place.savesHeld)                // still not replaced: his own next Play goes there
        val pressed = place.starting(hereSeconds = 25.0)
        pass(200)
        assertEquals(Answer.JUMP, place.serverAnswer(pressed, elsewhere, 25.0, bookS))
    }

    @Test fun `a place set during a talk wins inside a wait too`() {
        playAtTheOldPlace()
        listen(20_000)
        pass(60_000)
        val fixed = server(40_000.0, savedAt = wall)
        pass(10_000)
        val start = place.resuming(22.0)
        pass(200)
        assertEquals(Answer.JUMP, place.serverAnswer(start, fixed, 22.0, bookS))
    }

    // ---- the player reports a seek twice ----

    @Test fun `the player's echo of our own jump is not his move`() {
        open()
        pass(60_000)
        place.moved(12_000_000)
        val start = place.starting(wall - 30_000)
        val onServer = server(15_788.0, savedAt = wall)
        pass(300)
        place.seekReported(12_000_250)
        assertTrue(place.savesHeld)
        assertEquals(Answer.JUMP, place.serverAnswer(start, onServer, 12_000.0, bookS))
    }

    @Test fun `a seek from the lock screen is his move`() {
        open()
        place.moved(12_000_000)
        place.starting()
        pass(300)
        place.seekReported(11_970_000)             // another place, right after ours
        assertFalse(place.savesHeld)
        place.starting()
        pass(5_000)
        place.seekReported(12_000_000)             // the same place, but later
        assertFalse(place.savesHeld)
    }

    @Test fun `this phone's own saves never move the book`() {
        open()
        place.heard()
        val saved = server(90.0, savedAt = place.touchedAtMs)   // a save carries the time it was last heard
        pass(60_000)
        assertEquals(Answer.KEEP, press(saved, hereS = 100.0))
    }

    @Test fun `the same place, or finished elsewhere, does not move the book`() {
        open()
        pass(60_000)
        assertEquals(Answer.KEEP, press(server(15_788.0, savedAt = wall), hereS = 15_785.0))
        assertEquals(Answer.KEEP, press(server(bookS, savedAt = wall), hereS = 15_785.0))
    }
}
