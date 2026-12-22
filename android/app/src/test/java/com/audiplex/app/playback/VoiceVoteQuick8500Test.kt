package com.audiplex.app.playback

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pantheon #8500: two quick volume presses during a line must both count (8->9, then 9->10). */
class VoiceVoteQuick8500Test {
    @Test fun twoPressesTakeTheMusicDownTwice() {
        val once = VoiceVote.compensate(0.7673616f, 2.3)
        assertEquals(0.5888f, once, 0.001f)
        assertEquals(0.4518f, VoiceVote.compensate(once, 2.3), 0.001f)  // the log showed 0.5888 for both
    }

    @Test fun theCachedDialMovesBeforeTheSaveIsLaunched() {
        val src = File("src/main/java/com/audiplex/app/playback/PlaybackManager.kt").readText().replace("\r\n", "\n")
        val body = src.substringAfter("fun setChannelVolume(volume: Float) {").substringBefore("\n    }\n")
        val cached = body.indexOf("audiobookVolume = clamped else musicVolume = clamped")
        assertTrue(cached >= 0 && cached < body.indexOf("scope.launch"))
    }
}
