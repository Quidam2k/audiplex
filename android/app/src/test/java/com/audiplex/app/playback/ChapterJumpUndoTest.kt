package com.audiplex.app.playback

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class ChapterJumpUndoTest {
    @Test
    fun offersUndoForARealJump() {
        val u = ChapterJumpUndo.decide(7, fromSeconds = 8104.3, toSeconds = 120.0, chapterTitle = "Chapter 2", nowMs = 1_000, gen = 4)
        assertNotNull(u)
        assertEquals(8104.3, u!!.fromSeconds, 0.0)
        assertEquals(7, u.bookId)
        assertEquals("Chapter 2", u.chapterTitle)
        assertEquals(4L, u.gen)
    }

    @Test
    fun twoJumpsAlikeInAllElseStayDistinct() {
        // Codex P3: the same book, place, title and millisecond must not merge two jumps.
        val a = ChapterJumpUndo.decide(7, 500.0, 120.0, "Part 1", 0, gen = 1)
        val b = ChapterJumpUndo.decide(7, 500.0, 120.0, "Part 1", 0, gen = 2)
        assertNotEquals(a, b)
    }

    @Test
    fun noUndoWithoutASavedPlace() {
        assertNull(ChapterJumpUndo.decide(7, null, 120.0, null, 0, 1))
        assertNull(ChapterJumpUndo.decide(7, 0.0, 120.0, null, 0, 1))
    }

    @Test
    fun noUndoForATinyMove() {
        assertNull(ChapterJumpUndo.decide(7, 125.0, 120.0, null, 0, 1))
        assertNotNull(ChapterJumpUndo.decide(7, 135.0, 120.0, null, 0, 1))
    }

    @Test
    fun forwardJumpsCountToo() {
        assertNotNull(ChapterJumpUndo.decide(7, 60.0, 3600.0, null, 0, 1))
    }

    @Test
    fun remainingCountsFromTheJump() {
        val u = JumpUndo(1, 100.0, null, atMs = 10_000, gen = 1)
        assertEquals(8_000L, ChapterJumpUndo.remainingMs(u, 10_000))
        assertEquals(5_000L, ChapterJumpUndo.remainingMs(u, 13_000))
        assertEquals(0L, ChapterJumpUndo.remainingMs(u, 30_000))
        assertEquals(8_000L, ChapterJumpUndo.remainingMs(u, 9_000))  // clock oddity: never longer than 8 s
    }
}
