package com.audiplex.app.playback

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pantheon #8500: a level step says whether a dial moved, so a headset press is never eaten. */
class LevelStepAnswer8500Test {
    @Test fun codesPantheonReads() {  // Pantheon's HeadsetPutBack holds the same numbers
        assertEquals(1, LevelStep.resultCode(true))
        assertEquals(2, LevelStep.resultCode(false))
    }

    @Test fun sixQuickPressesAreSixStepsHoweverTheyArrive() {  // 12/21 12:35: six presses, three steps
        val presses = listOf(1_000L, 1_343L, 1_648L, 1_946L, 2_250L, 2_623L)
        val arrivals = listOf(1_845L, 1_846L, 2_448L, 2_449L, 3_050L, 3_051L)  // in pairs, as the log showed
        val old = LevelStep.Limiter(); val new = LevelStep.Limiter()
        assertEquals(3, arrivals.count { old.allow(LevelStep.Channel.BOOK, it) })  // what he got
        assertEquals(6, presses.zip(arrivals).count { (p, a) -> new.allow(LevelStep.Channel.BOOK, LevelStep.pressTime(p, a)) })
    }

    @Test fun aPressTimeWeCannotTrustFallsBackToArrival() {
        assertEquals(5_000L, LevelStep.pressTime(0L, 5_000L))  // an older Pantheon sends none
        assertEquals(5_000L, LevelStep.pressTime(9_000L, 5_000L))
    }

    @Test fun fullStaysFull() = assertEquals(1f, LevelStep.step(1f, 1), 0f)  // so the answer there is "not moved"

    @Test fun receiverAnswersOnlyAnOrderedBroadcastAndDefaultsToNotMoved() {
        val src = File("src/main/java/com/audiplex/app/playback/PlaybackManager.kt").readText()
        val body = src.substringAfter("private val levelStepReceiver").substringBefore("init {")
        val default = body.indexOf("if (isOrderedBroadcast) resultCode = LevelStep.RESULT_NOT_MOVED")
        assertTrue(default >= 0 && default < body.indexOf("applyLevelStep("))
        assertTrue(body.contains("if (isOrderedBroadcast) resultCode = LevelStep.resultCode(moved)"))
        assertTrue(body.contains("limited = !isOrderedBroadcast"))  // a headset press is never dropped as too fast
        assertTrue(src.contains("if (limited && !levelStepLimiter.allow("))
    }
}
