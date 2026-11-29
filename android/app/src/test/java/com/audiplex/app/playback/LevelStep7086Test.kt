package com.audiplex.app.playback  // #7086

import org.junit.Assert.assertEquals  // #7086
import org.junit.Assert.assertFalse  // #7086
import org.junit.Assert.assertNull  // #7086
import org.junit.Assert.assertTrue  // #7086
import org.junit.Test  // #7086

/** #7086: a level step moves one channel's slider by 2.5 dB, floors at 0, caps at 1. */  // #7086
class LevelStep7086Test {  // #7086

    @Test  // #7086
    fun oneStepIsTwoPointFiveDb() {  // #7086
        assertEquals(0.6668f, LevelStep.step(0.5f, 1), 1e-3f)  // #7086
        assertEquals(0.3749f, LevelStep.step(0.5f, -1), 1e-3f)  // #7086
    }  // #7086

    @Test  // #7086
    fun upThenDownReturnsToTheStart() {  // #7086
        val back = LevelStep.step(LevelStep.step(0.5f, 1), -1)  // #7086
        assertEquals(0.5f, back, 1e-4f)  // #7086
    }  // #7086

    @Test  // #7086
    fun upIsCappedAtOne() {  // #7086
        assertEquals(1f, LevelStep.step(1f, 1), 0f)  // #7086
        assertEquals(1f, LevelStep.step(0.9f, 1), 0f)  // #7086
        assertEquals(1f, LevelStep.step(3.98f, 1), 0f)  // #7086
    }  // #7086

    @Test  // #7086
    fun downBelowTheFloorGoesToZero() {  // #7086
        assertEquals(0f, LevelStep.step(0.011f, -1), 0f)  // #7086
        assertEquals(0f, LevelStep.step(0f, -1), 0f)  // #7086
    }  // #7086

    @Test  // #7086
    fun upFromSilenceLandsOnTheFloor() {  // #7086
        assertEquals(0.01f, LevelStep.step(0f, 1), 1e-6f)  // #7086
        assertEquals(0.01f, LevelStep.step(0.005f, 1), 1e-6f)  // #7086
    }  // #7086

    @Test  // #7086
    fun nonFiniteLevelsAreTreatedAsZero() {  // #7086
        assertEquals(0.01f, LevelStep.step(Float.NaN, 1), 1e-6f)  // #7086
        assertEquals(0f, LevelStep.step(Float.NaN, -1), 0f)  // #7086
        assertEquals(0.01f, LevelStep.step(Float.POSITIVE_INFINITY, 1), 1e-6f)  // #7086
        assertEquals(0f, LevelStep.step(Float.NEGATIVE_INFINITY, -1), 0f)  // #7086
    }  // #7086

    @Test  // #7086
    fun aBadDirectionLeavesTheLevelAlone() {  // #7086
        assertEquals(0.5f, LevelStep.step(0.5f, 0), 0f)  // #7086
        assertEquals(0.5f, LevelStep.step(0.5f, 2), 0f)  // #7086
        assertEquals(0.5f, LevelStep.step(0.5f, -3), 0f)  // #7086
        assertEquals(1f, LevelStep.step(1.7f, 0), 0f)  // #7086
    }  // #7086

    @Test  // #7086
    fun channelNamesAreExactLowercase() {  // #7086
        assertEquals(LevelStep.Channel.MUSIC, LevelStep.channelOf("music"))  // #7086
        assertEquals(LevelStep.Channel.BOOK, LevelStep.channelOf("book"))  // #7086
        assertEquals(LevelStep.Channel.SLEEP, LevelStep.channelOf("sleep"))  // #7086
        assertNull(LevelStep.channelOf(null))  // #7086
        assertNull(LevelStep.channelOf(""))  // #7086
        assertNull(LevelStep.channelOf("Music"))  // #7086
        assertNull(LevelStep.channelOf("bed"))  // #7086
        assertNull(LevelStep.channelOf("voice"))  // #7086
    }  // #7086

    @Test  // #7086
    fun onlyPlusOrMinusOneIsADirection() {  // #7086
        assertEquals(1, LevelStep.dirOf(1))  // #7086
        assertEquals(-1, LevelStep.dirOf(-1))  // #7086
        assertNull(LevelStep.dirOf(0))  // #7086
        assertNull(LevelStep.dirOf(2))  // #7086
        assertNull(LevelStep.dirOf(Int.MIN_VALUE))  // #7086
    }  // #7086

    @Test  // #7086
    fun manyUpsEndAtExactlyOneAndManyDownsAtExactlyZero() {  // #7086
        var level = 0f  // #7086
        repeat(40) {  // #7086
            level = LevelStep.step(level, 1)  // #7086
            assertTrue(level <= 1f)  // #7086
        }  // #7086
        assertEquals(1f, level, 0f)  // #7086
        repeat(60) {  // #7086
            level = LevelStep.step(level, -1)  // #7086
            assertTrue(level >= 0f)  // #7086
        }  // #7086
        assertEquals(0f, level, 0f)  // #7086
    }  // #7086

    @Test  // #7086
    fun limiterAllowsTheFirstPressAndRefusesTooSoon() {  // #7086
        val lim = LevelStep.Limiter()  // #7086
        assertTrue(lim.allow(LevelStep.Channel.MUSIC, 1000L))  // #7086
        assertFalse(lim.allow(LevelStep.Channel.MUSIC, 1079L))  // #7086
        assertTrue(lim.allow(LevelStep.Channel.MUSIC, 1080L))  // #7086
    }  // #7086

    @Test  // #7086
    fun aRefusedPressDoesNotPushTheWindowOut() {  // #7086
        val lim = LevelStep.Limiter()  // #7086
        assertTrue(lim.allow(LevelStep.Channel.BOOK, 1000L))  // #7086
        assertFalse(lim.allow(LevelStep.Channel.BOOK, 1050L))  // #7086
        assertTrue(lim.allow(LevelStep.Channel.BOOK, 1080L))  // #7086
    }  // #7086

    @Test  // #7086
    fun limiterChannelsAreIndependent() {  // #7086
        val lim = LevelStep.Limiter()  // #7086
        assertTrue(lim.allow(LevelStep.Channel.MUSIC, 1000L))  // #7086
        assertTrue(lim.allow(LevelStep.Channel.SLEEP, 1001L))  // #7086
        assertFalse(lim.allow(LevelStep.Channel.MUSIC, 1002L))  // #7086
    }  // #7086

    /** The receiver is wired, steps through LevelStep, and never reads a level from the message. */  // #7086
    @Test  // #7086
    fun theReceiverIsWiredAndTakesNoLevel() {  // #7086
        val src = java.io.File("src/main/java/com/audiplex/app/playback/PlaybackManager.kt").readText()  // #7086
        assertTrue(src.contains("context, levelStepReceiver, IntentFilter(LevelStep.ACTION), ContextCompat.RECEIVER_EXPORTED"))  // #7086
        val recv = src.substringAfter("private val levelStepReceiver").substringBefore("init {")  // #7086
        assertTrue(recv.contains("LevelStep.channelOf(") && recv.contains("LevelStep.dirOf("))  // #7086
        assertFalse("a level must never be read from the broadcast", recv.contains("getFloatExtra") || recv.contains("getDoubleExtra"))  // #7086
        val apply = src.substringAfter("private fun applyLevelStep(").substringBefore("\n    }  // #7086")  // #7086
        assertTrue(apply.contains("levelStepLimiter.allow(") && apply.contains("LevelStep.step(from, dir)"))  // #7086
    }  // #7086

    @Test  // #7086
    fun playingIsNeverAFixedChannel() {  // #7086
        assertNull(LevelStep.channelOf("playing"))  // #7086 resolved by resolvePlaying, not by name
        assertEquals("playing", LevelStep.PLAYING)  // #7086
    }  // #7086

    @Test  // #7086
    fun resolvePlayingPicksBookThenMusicThenSleep() {  // #7086
        for (bed in listOf(true, false)) {  // #7086
            assertEquals(LevelStep.Channel.BOOK, LevelStep.resolvePlaying(playing = true, isBook = true, bedOn = bed))  // #7086
            assertEquals(LevelStep.Channel.MUSIC, LevelStep.resolvePlaying(playing = true, isBook = false, bedOn = bed))  // #7086
        }  // #7086
        for (book in listOf(true, false)) {  // #7086
            assertEquals(LevelStep.Channel.SLEEP, LevelStep.resolvePlaying(playing = false, isBook = book, bedOn = true))  // #7086
            assertNull(LevelStep.resolvePlaying(playing = false, isBook = book, bedOn = false))  // #7086
        }  // #7086
    }  // #7086

    @Test  // #7086
    fun toastTextNamesTheChannelAndWhatHappened() {  // #7086
        assertEquals("Music louder", LevelStep.toastText(LevelStep.Channel.MUSIC, 1, true))  // #7086
        assertEquals("Music quieter", LevelStep.toastText(LevelStep.Channel.MUSIC, -1, true))  // #7086
        assertEquals("Music is at full", LevelStep.toastText(LevelStep.Channel.MUSIC, 1, false))  // #7086
        assertEquals("Music is off", LevelStep.toastText(LevelStep.Channel.MUSIC, -1, false))  // #7086
        assertEquals("Book louder", LevelStep.toastText(LevelStep.Channel.BOOK, 1, true))  // #7086
        assertEquals("Book quieter", LevelStep.toastText(LevelStep.Channel.BOOK, -1, true))  // #7086
        assertEquals("Book is at full", LevelStep.toastText(LevelStep.Channel.BOOK, 1, false))  // #7086
        assertEquals("Book is off", LevelStep.toastText(LevelStep.Channel.BOOK, -1, false))  // #7086
        assertEquals("Sleep sound louder", LevelStep.toastText(LevelStep.Channel.SLEEP, 1, true))  // #7086
        assertEquals("Sleep sound quieter", LevelStep.toastText(LevelStep.Channel.SLEEP, -1, true))  // #7086
        assertEquals("Sleep sound is at full", LevelStep.toastText(LevelStep.Channel.SLEEP, 1, false))  // #7086
        assertEquals("Sleep sound is off", LevelStep.toastText(LevelStep.Channel.SLEEP, -1, false))  // #7086
    }  // #7086

    @Test  // #7086
    fun aBackwardsClockIsAllowed() {  // #7086
        val lim = LevelStep.Limiter()  // #7086
        assertTrue(lim.allow(LevelStep.Channel.MUSIC, 5000L))  // #7086
        assertTrue(lim.allow(LevelStep.Channel.MUSIC, 100L))  // #7086
    }  // #7086
}  // #7086
