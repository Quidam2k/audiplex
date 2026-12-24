package com.audiplex.app.playback

import android.os.SystemClock
import androidx.media3.common.ForwardingPlayer  // #7316
import androidx.media3.common.Player  // #7316
import androidx.media3.exoplayer.ExoPlayer
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * Same-process links between [PlaybackService], which owns the ExoPlayer, and
 * [PlaybackManager], which only holds a MediaController (#6913).
 *
 * - Pause source (#3552): whoever pauses notes why first; PlaybackManager's
 *   playWhenReady listener takes it and logs `pause_source` to the server, so
 *   a pause nobody admits to can be traced.
 * - Stop after this song (#3505): ExoPlayer's pauseAtEndOfMediaItems is not on
 *   the controller API, so the DJ's exact end-of-song stop goes through here.
 */
object PlayerHooks {
    @Volatile
    var exoPlayer: ExoPlayer? = null

    /** #4921: public DJ mode is live (PlaybackManager's #5697 poll); a cliff-ending song fades then. */
    @Volatile
    var publicDj = false

    /** #4118: run by the service just before it releases [exoPlayer], so audio effects detach. Main thread. */
    var onPlayerReleasing: (() -> Unit)? = null

    /** #7316: the service's teardown. The session holds a ForwardingPlayer around the ExoPlayer, so
     *  the old `exoPlayer === session.player` never matched and the #4118/#6913 cleanup never ran. */
    fun releaseIfCurrent(sessionPlayer: Player) {
        val real = (sessionPlayer as? ForwardingPlayer)?.wrappedPlayer ?: sessionPlayer
        val exo = exoPlayer ?: return
        if (exo !== real) return
        onPlayerReleasing?.invoke()  // #4118: free the boost effect
        exoPlayer = null  // #6913
    }

    @Volatile
    private var pauseSource: String? = null

    fun notePause(source: String) {
        pauseSource = source
    }

    @Volatile
    private var sessionSource: String? = null

    @Volatile
    private var sessionSourceAtMs = 0L

    /**
     * #3249: the session controller that asked for play/pause. It names a pause only when nobody
     * nearer has, and only briefly: a controller's play() while already playing must not label
     * some later focus pause.
     */
    fun noteSessionCommand(source: String, nowMs: Long = SystemClock.elapsedRealtime()) {
        sessionSource = source
        sessionSourceAtMs = nowMs
    }

    fun takePauseSource(nowMs: Long = SystemClock.elapsedRealtime()): String? {
        val session = sessionSource?.takeIf { nowMs - sessionSourceAtMs in 0..SESSION_SOURCE_TTL_MS }
        sessionSource = null
        playSource = null  // #8605: a play noted before this pause must not name the next start
        sessionPlaySource = null
        return (pauseSource ?: session).also { pauseSource = null }
    }

    /** #8605: who asked for the next start, as [notePause] does for a pause: (name, elapsedRealtime). */
    @Volatile
    private var playSource: Pair<String, Long>? = null

    /** #8605: the session controller that asked; it names a start only when nobody nearer has. */
    @Volatile
    private var sessionPlaySource: Pair<String, Long>? = null

    fun notePlay(source: String, nowMs: Long = SystemClock.elapsedRealtime()) {
        playSource = source to nowMs
    }

    fun noteSessionPlay(source: String, nowMs: Long = SystemClock.elapsedRealtime()) {
        sessionPlaySource = source to nowMs
    }

    fun takePlaySource(nowMs: Long = SystemClock.elapsedRealtime()): String? {
        val fresh = listOfNotNull(playSource, sessionPlaySource).firstOrNull { nowMs - it.second in 0..SESSION_SOURCE_TTL_MS }
        playSource = null
        sessionPlaySource = null
        return fresh?.first
    }

    /** #8630: the service itself starts the player again after a short focus pause; nobody pressed Play. */
    @Volatile
    private var selfResumeAtMs: Long? = null

    fun noteSelfResume(nowMs: Long = SystemClock.elapsedRealtime()) {
        selfResumeAtMs = nowMs
    }

    /** True once, for the start that follows [noteSelfResume]. */
    fun takeSelfResume(nowMs: Long = SystemClock.elapsedRealtime()): Boolean {
        val at = selfResumeAtMs
        selfResumeAtMs = null
        return at != null && nowMs - at in 0..SESSION_SOURCE_TTL_MS
    }

    /** #3249: the session applies a command right after asking us, so a second is plenty. */
    const val SESSION_SOURCE_TTL_MS = 1_000L

    /**
     * #7295 review: the media id a stop-after-this-song was set on, or null. Bound to that
     * item so a manual skip or a new source drops it (Media3's flag alone would stop at the
     * end of whatever plays next, even a book chapter). The player screen shows this.
     */
    private val _stopAfterId = MutableStateFlow<String?>(null)
    val stopAfterId: StateFlow<String?> = _stopAfterId

    /** Pause when the current song ends (one-shot). Main thread. False if no player. */
    fun stopAfterCurrent(): Boolean {
        val player = exoPlayer ?: return false
        player.pauseAtEndOfMediaItems = true
        _stopAfterId.value = player.currentMediaItem?.mediaId ?: STOP_AFTER_UNKNOWN
        return true
    }

    /**
     * #7295 review: the service saw a media-item transition. Leaving the requested item
     * by anything but its natural end (skip, seek to another item, a new queue or a book)
     * drops the request and its flag; a natural end is handled by the end-of-item pause.
     * Call BEFORE the DJ clip rules, which may arm the flag again for their own clip.
     */
    fun onItemTransition(player: ExoPlayer, from: String?, auto: Boolean, repeatLoop: Boolean = false) {
        val edge = stopAfterEdge(_stopAfterId.value, from, auto)
        if (RepeatRules.pauseOnLoop(edge, repeatLoop, player.playWhenReady)) {
            notePause("stop_after_current")  // #5336: Media3 looped the song before the end-of-item pause
            player.pause()
        }
        when (edge) {
            StopAfterEdge.Keep -> Unit
            // Spent clears the flag too: set near a boundary, Media3 may have advanced before it saw
            // the flag, and it must not pause the NEXT song (second review). DJ clip rules run after.
            StopAfterEdge.Spent, StopAfterEdge.Drop -> {
                player.pauseAtEndOfMediaItems = false
                _stopAfterId.value = null
            }
        }
    }

    /** #7295 review: the stop-after pause fired (or was cancelled): the request is spent. */
    fun stopAfterSpent() {
        _stopAfterId.value = null
    }

    const val STOP_AFTER_UNKNOWN = "?"

    /** #5836: the outro clip that must stop the player when it ends (announce then="pause"). */
    @Volatile
    var pauseAfterClip: DjClipRules.PauseAfter? = null

    /** Drop a pending stop-after-this-song. Main thread. */
    fun cancelStopAfterCurrent() {
        exoPlayer?.pauseAtEndOfMediaItems = false
        _stopAfterId.value = null
    }

    /** #5695: a real focus change (a persona line, a call) took over our overlay duck: stop the clip. Main thread. */
    var onOverlayPreempted: ((String) -> Unit)? = null

    /** #7528: the service's focus manager, so a level change can reach a duck. */
    @Volatile
    var focusManager: AudioFocusManager? = null

    /**
     * #7528: while ducked (or restoring), make [volume] the level the restore
     * lands on, and return true; the caller must not set the volume itself,
     * which would un-duck a Talk. False when not ducked. Main thread.
     */
    fun retargetRestore(volume: Float): Boolean = focusManager?.retargetRestore(volume) ?: false

    /**
     * #4018: the sleep bed's state, so PlaybackService keeps the process
     * foreground while the bed plays with the book paused. The service sets
     * [onBedStateChanged] to re-run its notification update. Main thread.
     */
    @Volatile
    var bedState: BedState = BedState.Off
        private set

    var onBedStateChanged: (() -> Unit)? = null

    fun setBedState(state: BedState) {
        bedState = state
        onBedStateChanged?.invoke()
    }
}

/** #7295 review: what a media-item transition does to a stop-after-this-song request. */
internal enum class StopAfterEdge { Keep, Spent, Drop }

/**
 * Keep: no request, or we did not leave the requested item. Spent: it ended naturally
 * (the end-of-item pause already did its job). Drop: the user or a new source left it
 * early, so the flag must not stop whatever plays next.
 */
internal fun stopAfterEdge(requested: String?, from: String?, auto: Boolean): StopAfterEdge = when {
    requested == null -> StopAfterEdge.Keep
    auto -> if (requested == from) StopAfterEdge.Spent else StopAfterEdge.Keep
    requested == from || requested == PlayerHooks.STOP_AFTER_UNKNOWN -> StopAfterEdge.Drop
    else -> StopAfterEdge.Keep
}
