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
