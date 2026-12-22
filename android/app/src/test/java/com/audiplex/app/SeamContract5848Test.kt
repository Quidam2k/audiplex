package com.audiplex.app

import com.audiplex.app.navigation.LevelsEntry
import com.audiplex.app.playback.ExternalDuckLevel
import com.audiplex.app.playback.LevelStep
import com.audiplex.app.playback.VoiceVote
import com.audiplex.app.ui.settings.PantheonVoices
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** #5848 A2: the app's seam names match contracts/pantheon_seam.json, which Pantheon checks too. */
class SeamContract5848Test {  // #5848
    private val contract: String by lazy {  // #5848 gradle runs unit tests from the module dir
        listOf("../../contracts/pantheon_seam.json", "../contracts/pantheon_seam.json", "contracts/pantheon_seam.json")
            .map(::File).first { it.exists() }.readText()
    }

    private fun quoted(name: String) = "\"$name\""  // #5848

    @Test fun everyBroadcastActionIsInTheContract() {  // #5848
        val actions = Regex("\"action\":\\s*\"([^\"]+)\"").findAll(contract).map { it.groupValues[1] }.toSet()
        assertEquals(setOf(SeamContract.DUCK_LEVEL, SeamContract.VOICE_VOTE, SeamContract.LEVEL_STEP, SeamContract.OPEN_LEVELS), actions)
    }

    @Test fun packagesAndExtrasMatch() {  // #5848
        assertTrue(contract.contains("\"audiplex_package\": ${quoted(SeamContract.AUDIPLEX_PACKAGE)}"))
        assertTrue(contract.contains("\"pantheon_package\": ${quoted(SeamContract.PANTHEON_PACKAGE)}"))
        for (extra in listOf(SeamContract.DUCK_LEVEL_EXTRA_LEVEL, SeamContract.VOICE_VOTE_EXTRA_BEFORE,
                SeamContract.VOICE_VOTE_EXTRA_AFTER, SeamContract.VOICE_VOTE_EXTRA_MAX,
                SeamContract.LEVEL_STEP_EXTRA_CHANNEL, SeamContract.LEVEL_STEP_EXTRA_DIR, SeamContract.LEVEL_STEP_EXTRA_PRESSED_AT)) {
            assertTrue("extra $extra", contract.contains("${quoted(extra)}:"))
        }
        val channels = Regex("\"channels\":\\s*\\[([^\\]]*)\\]").find(contract)!!.groupValues[1]
            .split(",").map { it.trim().trim('"') }
        assertEquals(SeamContract.LEVEL_STEP_CHANNELS, channels)
    }

    @Test fun theReceiversUseTheContractNames() {  // #5848 no behaviour change: same strings as before
        assertEquals(SeamContract.DUCK_LEVEL, ExternalDuckLevel.ACTION)
        assertEquals(SeamContract.VOICE_VOTE, VoiceVote.ACTION)
        assertEquals(SeamContract.LEVEL_STEP, LevelStep.ACTION)
        assertEquals(SeamContract.OPEN_LEVELS, LevelsEntry.ACTION_OPEN_LEVELS)
        assertEquals(SeamContract.PANTHEON_PACKAGE, PantheonVoices.PACKAGE)
        assertEquals(BuildConfig.APPLICATION_ID, SeamContract.AUDIPLEX_PACKAGE)
    }

    @Test fun theLevelStepReceiverAcceptsEveryContractChannel() {  // #5848 the receiver, not only the constant
        for (channel in SeamContract.LEVEL_STEP_CHANNELS) {
            if (channel == LevelStep.PLAYING) continue
            assertTrue("receiver ignores $channel", LevelStep.channelOf(channel) != null)
        }
        assertTrue(LevelStep.PLAYING in SeamContract.LEVEL_STEP_CHANNELS)
    }
}
