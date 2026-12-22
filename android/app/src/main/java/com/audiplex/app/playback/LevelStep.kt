package com.audiplex.app.playback  // #7086

import kotlin.math.pow  // #7086

/**  #7086
 * Pantheon #7086: the Pantheon phone app has minus and plus buttons for Music, Book and Sleep.  #7086
 * Each press sends an explicit broadcast carrying a channel NAME and a DIRECTION (+1 or -1),  #7086
 * never a level, so no other app can set his ears to full in one message. Audiplex moves the  #7086
 * named channel's slider one step of [STEP_DB] decibels in that direction. Pure; no Android.  #7086
 * Floor: below [FLOOR_DB] a step down goes to 0 (silent) and a step up from 0 lands on the  #7086
 * floor. Cap 1 (the slider's top): a result is never above 1, even from a stored level past  #7086
 * full (the Sleep bed can be stored up to +12 dB).  #7086
 */  // #7086
object LevelStep {  // #7086
    const val ACTION = com.audiplex.app.SeamContract.LEVEL_STEP  // #7086
    const val EXTRA_CHANNEL = com.audiplex.app.SeamContract.LEVEL_STEP_EXTRA_CHANNEL  // #7086 values "music" | "book" | "sleep"
    const val EXTRA_DIR = com.audiplex.app.SeamContract.LEVEL_STEP_EXTRA_DIR  // #7086 int, +1 or -1
    const val STEP_DB = VoiceVote.STEP_DB  // #7086
    const val FLOOR_DB = -40.0  // #7086 the quietest non-zero level, matches MixLevels' slider floor
    // Pantheon #8500: the answer to an ordered LEVEL_STEP. Pantheon puts the headset's own volume change back
    // only when a dial really moved, so a press at the end of a slider still does something.
    const val RESULT_MOVED = 1  // Pantheon #8500
    const val RESULT_NOT_MOVED = 2  // Pantheon #8500 at full, off, nothing playing, or too fast after the last one
    const val EXTRA_PRESSED_AT = com.audiplex.app.SeamContract.LEVEL_STEP_EXTRA_PRESSED_AT  // Pantheon #8500 elapsedRealtime of the press; absent from an older Pantheon

    /** Pantheon #8500: judge "too fast" by when he pressed. Android can deliver two presses in the same moment. */
    fun pressTime(pressedAt: Long, nowMs: Long): Long = if (pressedAt in 1..nowMs) pressedAt else nowMs
    fun resultCode(moved: Boolean): Int = if (moved) RESULT_MOVED else RESULT_NOT_MOVED  // Pantheon #8500

    const val MIN_INTERVAL_MS = 80L  // #7086 at most ~12 steps a second per channel

    enum class Channel { MUSIC, BOOK, SLEEP }  // #7086

    private val floorLevel: Float = 10.0.pow(FLOOR_DB / 20.0).toFloat()  // #7086 0.01
    private val stepUp: Double = 10.0.pow(STEP_DB / 20.0)  // #7086
    private val stepDown: Double = 10.0.pow(-STEP_DB / 20.0)  // #7086

    /** The channel for a broadcast extra: exact lowercase name only, else null.  #7086 */  // #7086
    fun channelOf(name: String?): Channel? = when (name) {  // #7086
        "music" -> Channel.MUSIC  // #7086
        "book" -> Channel.BOOK  // #7086
        "sleep" -> Channel.SLEEP  // #7086
        else -> null  // #7086
    }  // #7086

    const val PLAYING = "playing"  // #7086 3B: "whatever is sounding now", resolved here because only Audiplex knows

    /** 3B: the channel a "playing" press moves: the book if one is playing, else the music, else the  #7086
     *  sleep bed if it is on, else none (the press is ignored).  #7086 */  // #7086
    fun resolvePlaying(playing: Boolean, isBook: Boolean, bedOn: Boolean): Channel? = when {  // #7086
        playing && isBook -> Channel.BOOK  // #7086
        playing -> Channel.MUSIC  // #7086 music and streams share the music dial
        bedOn -> Channel.SLEEP  // #7086
        else -> null  // #7086
    }  // #7086

    /** 3B: what the toast says after a "playing" press; [moved] false = the dial was already at that end.  #7086 */  // #7086
    fun toastText(channel: Channel, dir: Int, moved: Boolean): String {  // #7086
        val name = when (channel) { Channel.MUSIC -> "Music"; Channel.BOOK -> "Book"; Channel.SLEEP -> "Sleep sound" }  // #7086
        return when {  // #7086
            !moved && dir > 0 -> "$name is at full"  // #7086
            !moved -> "$name is off"  // #7086
            dir > 0 -> "$name louder"  // #7086
            else -> "$name quieter"  // #7086
        }  // #7086
    }  // #7086

    /** The direction for a broadcast extra: +1 or -1, anything else null.  #7086 */  // #7086
    fun dirOf(dir: Int): Int? = when (dir) {  // #7086
        1 -> 1  // #7086
        -1 -> -1  // #7086
        else -> null  // #7086
    }  // #7086

    /** The slider after one step of [dir] (+1 or -1) from [level]; always within 0..1.  #7086 */  // #7086
    fun step(level: Float, dir: Int): Float {  // #7086
        val start = if (level.isFinite()) level else 0f  // #7086
        return when (dir) {  // #7086
            1 -> if (start < floorLevel) floorLevel else (start * stepUp).toFloat().coerceIn(0f, 1f)  // #7086
            -1 -> {  // #7086
                val next = (start * stepDown).toFloat()  // #7086
                if (next < floorLevel) 0f else next.coerceIn(0f, 1f)  // #7086
            }  // #7086
            else -> start.coerceIn(0f, 1f)  // #7086
        }  // #7086
    }  // #7086

    /** Per-channel press limiter. Not thread-safe: called on the main thread only.  #7086 */  // #7086
    class Limiter(private val minIntervalMs: Long = MIN_INTERVAL_MS) {  // #7086
        private val last = HashMap<Channel, Long>()  // #7086

        /** True (and records [nowMs]) for the first press, 80 ms after the last accepted one, or a backwards clock.  #7086 */  // #7086
        fun allow(channel: Channel, nowMs: Long): Boolean {  // #7086
            val prev = last[channel]  // #7086
            if (prev == null || nowMs < prev || nowMs - prev >= minIntervalMs) {  // #7086
                last[channel] = nowMs  // #7086
                return true  // #7086
            }  // #7086
            return false  // #7086
        }  // #7086
    }  // #7086
}  // #7086
