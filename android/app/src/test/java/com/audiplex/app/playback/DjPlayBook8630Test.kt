package com.audiplex.app.playback

import com.audiplex.app.data.download.ResumeInfo
import org.junit.Assert.assertEquals
import org.junit.Test

/** #8630: play_book without a position is a tap on Play; with one, that position wins. */
class DjPlayBook8630Test {
    private val length = 36_000.0
    private fun startOf(chosen: Double?, channel: Boolean, resume: ResumeInfo?, live: Double?, playing: Boolean = false) =
        djBookStart(chosen, channel, resume, live, playing, length)
    private fun at(seconds: Double, finished: Boolean = false) =
        ResumeInfo(seconds, 3, isFinished = finished, hasProgress = true)

    @Test fun `a finished book starts at the top, not at its end`() {
        assertEquals(DjBookStart.At(0.0), startOf(null, false, at(length, finished = true), null))
        // also when it is still in the player, parked at its end
        assertEquals(DjBookStart.At(0.0), startOf(null, false, at(length, finished = true), length))
    }

    @Test fun `a podcast channel goes to its own episode rule, never to the book's place`() {
        assertEquals(DjBookStart.Channel, startOf(null, true, null, null))
        assertEquals(DjBookStart.Channel, startOf(null, true, null, 500.0))
    }

    @Test fun `a position in the command wins, for a book and for a channel`() {
        assertEquals(DjBookStart.At(90.0), startOf(90.0, false, null, 500.0))
        assertEquals(DjBookStart.At(0.0), startOf(0.0, false, null, 500.0))
        assertEquals(DjBookStart.At(90.0), startOf(90.0, true, null, 500.0))
    }

    @Test fun `a started book goes on from its place, and a new one from the top`() {
        assertEquals(DjBookStart.At(1234.5), startOf(null, false, at(1234.5), null))
        assertEquals(DjBookStart.At(0.0), startOf(null, false, ResumeInfo.NONE, null))
    }

    @Test fun `a book paused in the player carries on from where it is, unless that is its end`() {
        assertEquals(DjBookStart.CarryOn, startOf(null, false, at(1200.0), 1234.5))
        assertEquals(DjBookStart.At(1200.0), startOf(null, false, at(1200.0), length - 2))
        // not saved yet, or heard again after it was finished: still from where it is
        assertEquals(DjBookStart.CarryOn, startOf(null, false, ResumeInfo.NONE, 1234.5))
        assertEquals(DjBookStart.CarryOn, startOf(null, false, at(length, finished = true), 1234.5))
    }

    @Test fun `a book that is playing loads again from its saved place, so a place set by voice counts`() {
        assertEquals(DjBookStart.At(5000.0), startOf(null, false, at(5000.0), 1234.5, playing = true))
    }
}
