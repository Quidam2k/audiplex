package com.audiplex.app.playback

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.Timeline  // #8288
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSourceBitmapLoader
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.DefaultLoadControl  // #8288
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.session.CacheBitmapLoader
import androidx.media3.session.CommandButton
import androidx.media3.session.DefaultMediaNotificationProvider
import androidx.media3.session.MediaNotification
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import com.audiplex.app.MainActivity
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.MoreExecutors
import dagger.hilt.android.AndroidEntryPoint
import okhttp3.OkHttpClient
import java.util.concurrent.Executors
import javax.inject.Inject

@AndroidEntryPoint
class PlaybackService : MediaSessionService() {

    @Inject lateinit var okHttpClient: OkHttpClient
    @Inject lateinit var clientLog: ClientLogReporter  // #5834 focus fade timings
    @Inject lateinit var playbackManager: PlaybackManager  // #5428 brings the sleep bed back after a kill

    private var mediaSession: MediaSession? = null
    private var audioFocusManager: AudioFocusManager? = null

    // #8197 song <-> DJ-clip fades: the sink multiplies its output volume by the edge
    // level, which a main-thread ticker recomputes while playing.
    private var clipEdgeSink: ClipEdgeSink? = null
    private var lastClipEdge = 1f
    private val clipEdgeHandler = Handler(Looper.getMainLooper())
    private var clipEdgeTick: Runnable? = null
    private var musicLookahead: MusicLookahead? = null  // #8288
    private var lastMediaId: String? = null  // #5836 the item a transition leaves

    // #3249: when an audio output last came or went, so a headset's own PAUSE as it connects
    // or disconnects can't start music (MediaKeyRules.ROUTE_GUARD_MS).
    @Volatile private var lastRouteChangeMs: Long? = null
    private var routeCallback: AudioDeviceCallback? = null

    @OptIn(UnstableApi::class)
    override fun onCreate() {
        super.onCreate()

        val dataSourceFactory = OkHttpDataSource.Factory(okHttpClient)
        // #4217: audio goes through the disk cache (artwork keeps the plain authed source).
        val mediaSourceFactory = DefaultMediaSourceFactory(StreamCache.factory(this, dataSourceFactory))

        // Artwork (notification / lock screen) is fetched by the MediaSession's
        // BitmapLoader, which otherwise uses an unauthenticated HTTP data source and
        // 401s on the token-protected /cover endpoints. Route it through the same
        // authed OkHttp client used for audio.
        val bitmapLoader = CacheBitmapLoader(
            DataSourceBitmapLoader(
                MoreExecutors.listeningDecorator(Executors.newSingleThreadExecutor()),
                dataSourceFactory,
            )
        )

        val renderersFactory = object : DefaultRenderersFactory(this) {
            override fun buildAudioSink(
                context: Context, enableFloatOutput: Boolean, enableAudioTrackPlaybackParams: Boolean,
            ): AudioSink? = super.buildAudioSink(context, enableFloatOutput, enableAudioTrackPlaybackParams)
                ?.let { ClipEdgeSink(it).also { sink -> clipEdgeSink = sink } }  // #8197
        }

        val player = ExoPlayer.Builder(this, renderersFactory)
            .setMediaSourceFactory(mediaSourceFactory)
            .setLoadControl(lookaheadLoadControl())  // #8288
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    // #3099/#991: default MUSIC so agent speech DUCKS the music
                    // (talk-over) instead of pausing it. PlaybackManager overrides
                    // this to SPEECH per-kind for audiobooks; FocusPolicy reads the
                    // content type on each focus change and pauses SPEECH under a
                    // can-duck loss (narrator rule) while music ducks to ~5%.
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .build(),
                // Media3's built-in focus handling only ducks to ~20%, which bleeds
                // into the headset mic under agent TTS. AudioFocusManager below owns
                // focus instead (request on play, abandon on user pause / destroy).
                /* handleAudioFocus = */ false
            )
            .setHandleAudioBecomingNoisy(true)
            .build()

        val focusManager = AudioFocusManager(this, player) { clientLog.report("info", "focus_fade", it) }  // #5834
        audioFocusManager = focusManager
        PlayerHooks.exoPlayer = player  // #6913
        PlayerHooks.focusManager = focusManager  // #7528
        val tick = object : Runnable {
            override fun run() {
                updateClipEdge(player)
                clipEdgeHandler.postDelayed(this, ClipEdgeFade.TICK_MS)
            }
        }
        clipEdgeTick = tick
        // #8288: keep the next ~15 min of music on disk so a dead zone doesn't stop the song.
        val lookahead = MusicLookahead(this, dataSourceFactory) { message, detail ->
            clientLog.report("info", "lookahead", message, detail)
        }
        musicLookahead = lookahead
        player.addListener(object : Player.Listener {
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = lookahead.onPlayerChanged(player)
            override fun onTimelineChanged(timeline: Timeline, reason: Int) = lookahead.onPlayerChanged(player)
            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (playWhenReady) lookahead.onPlayerChanged(player)
            }
            override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) = lookahead.onPlayerChanged(player)
            override fun onRepeatModeChanged(repeatMode: Int) = lookahead.onPlayerChanged(player)
        })
        player.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {  // #8197
                clipEdgeHandler.removeCallbacks(tick)
                if (isPlaying) tick.run()
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                updateClipEdge(player)  // #8197
                onDjClipEdge(player, focusManager, mediaItem?.mediaId, reason)  // #5836 #5837
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (playWhenReady) {
                    focusManager.onPlayRequested()  // #5837 a play ends a DJ clip hold
                    // Every play re-requests (idempotent); denied focus means we
                    // must not start over a call or another exclusive holder.
                    if (!focusManager.requestFocus()) {
                        PlayerHooks.notePause("audio_focus_denied")  // #3552
                        player.pause()
                    }
                } else if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) {
                    // #3505: the DJ's stop-after-this-song fired; it is one-shot.
                    player.pauseAtEndOfMediaItems = false
                    PlayerHooks.stopAfterSpent()  // #7295 review
                } else if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST) {
                    focusManager.onUserPause()
                }
            }
        })

        val forwardingPlayer = object : ForwardingPlayer(player) {
            override fun getSeekForwardIncrement(): Long = 30_000L
            override fun getSeekBackIncrement(): Long = 30_000L
        }

        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        val audioManager = getSystemService(AudioManager::class.java)
        // #3249: registering replays the devices already connected; that first call is not a change.
        val routes = object : AudioDeviceCallback() {
            private var primed = false
            override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) {
                if (primed) lastRouteChangeMs = SystemClock.elapsedRealtime()
                primed = true
            }

            override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
                lastRouteChangeMs = SystemClock.elapsedRealtime()
            }
        }
        audioManager.registerAudioDeviceCallback(routes, Handler(Looper.getMainLooper()))
        routeCallback = routes

        mediaSession = MediaSession.Builder(this, forwardingPlayer)
            .setSessionActivity(pendingIntent)
            .setCallback(
                MultiTapMediaSessionCallback(
                    forwardingPlayer,
                    audioManager,
                    msSinceRouteChange = { lastRouteChangeMs?.let { SystemClock.elapsedRealtime() - it } },
                    report = { message, detail -> clientLog.report("info", "media_key", message, detail) },
                )
            )
            .setBitmapLoader(bitmapLoader)
            .build()

        // #4018: Media3 re-decides foreground on its own when artwork arrives late
        // (MediaNotificationManager.onNotificationUpdated), bypassing
        // onUpdateNotification. While a bed plays, send that late update back
        // through onUpdateNotification instead; the artwork is cached by then.
        val notificationProvider = DefaultMediaNotificationProvider.Builder(this).build()
        setMediaNotificationProvider(object : MediaNotification.Provider {
            override fun createNotification(
                session: MediaSession,
                customLayout: ImmutableList<CommandButton>,
                actionFactory: MediaNotification.ActionFactory,
                onNotificationChangedCallback: MediaNotification.Provider.Callback,
            ): MediaNotification = notificationProvider.createNotification(session, customLayout, actionFactory) { late ->
                if (SleepBedRules.foregroundRequired(false, PlayerHooks.bedState)) {
                    onUpdateNotification(session, mediaForegroundRequired(session.player))
                } else {
                    onNotificationChangedCallback.onNotificationChanged(late)
                }
            }

            override fun handleCustomCommand(session: MediaSession, action: String, extras: Bundle): Boolean =
                notificationProvider.handleCustomCommand(session, action, extras)
        })

        // #4018: a bed starting or stopping re-decides foreground with the book unchanged.
        PlayerHooks.onBedStateChanged = {
            mediaSession?.let { onUpdateNotification(it, mediaForegroundRequired(it.player)) }
        }
    }

    /**
     * #5836 then="pause" and #5837 F hold, at each media-item transition (rules in
     * [DjClipRules]). Main thread.
     */
    private fun onDjClipEdge(player: ExoPlayer, focus: AudioFocusManager, to: String?, reason: Int) {
        val from = lastMediaId
        lastMediaId = to
        PlayerHooks.onItemTransition(player, from, RepeatRules.isNaturalEnd(reason),  // #7295 review, before the clip rules
            repeatLoop = reason == Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT)  // #5336
        val armed = PlayerHooks.pauseAfterClip
        val auto = reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO
        when (val edge = DjClipRules.onTransition(from, to, auto, armed, player.pauseAtEndOfMediaItems)) {
            DjClipRules.Edge.ArmPauseAtEnd -> player.pauseAtEndOfMediaItems = true
            DjClipRules.Edge.CancelPauseAtEnd -> player.pauseAtEndOfMediaItems = false
            is DjClipRules.Edge.FadeAndPause -> {
                player.pauseAtEndOfMediaItems = false
                focus.fadeOutAndStop(edge.fadeMs)
            }
            DjClipRules.Edge.None -> Unit
        }
        PlayerHooks.pauseAfterClip = DjClipRules.armedAfter(from, to, armed)
        focus.holdClipWhileDucked(to)
    }

    /** #8197: fade the song next to a DJ clip. Sends only on change, onto the playback thread. */
    @OptIn(UnstableApi::class)
    private fun updateClipEdge(player: ExoPlayer) {
        val count = player.mediaItemCount
        fun clipAt(i: Int) = i in 0 until count && ClipEdgeFade.isClip(player.getMediaItemAt(i).mediaId)
        val current = player.currentMediaItemIndex
        val level = if (current !in 0 until count) 1f else ClipEdgeFade.level(
            clipAt(player.previousMediaItemIndex), clipAt(current), clipAt(player.nextMediaItemIndex),
            player.currentPosition, player.duration,
            cliffOut(player, current, player.nextMediaItemIndex),  // #4921
        )
        if (level == lastClipEdge) return
        lastClipEdge = level
        val sink = clipEdgeSink ?: return
        player.createMessage { _, _ -> sink.setEdge(level) }.send()
    }

    /** #4921: should the current song's dead stop be faded (rule in [ClipEdgeFade.cliffFadeOut])? */
    private fun cliffOut(player: ExoPlayer, current: Int, next: Int): Boolean {
        val extras = player.getMediaItemAt(current).mediaMetadata.extras ?: return false
        if (extras.getString(EXTRA_TAIL_KIND) != "cliff") return false
        fun pos(i: Int): ClipEdgeFade.AlbumPos? {
            if (i !in 0 until player.mediaItemCount) return null
            val md = player.getMediaItemAt(i).mediaMetadata
            val x = md.extras ?: return null
            return ClipEdgeFade.AlbumPos(x.getInt("albumId"), x.getInt("discNumber"), md.trackNumber ?: 0)
        }
        val dj = PlayerHooks.publicDj || extras.getString(EXTRA_QUEUE_ORIGIN) == ORIGIN_DJ
        return ClipEdgeFade.cliffFadeOut("cliff", dj, pos(current), pos(next))
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? =
        mediaSession

    /**
     * #5428: a null intent is the system restarting a sticky service after it killed the process
     * (Android SIGKILLs us at foreground importance every few days). Bring the sleep bed back.
     */
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent == null) playbackManager.resumeBedAfterKill()
        return super.onStartCommand(intent, flags, startId)
    }

    /**
     * #4018: the sleep bed is a private player outside the session, so when the
     * sleep fade pauses the book Media3 would drop foreground and Android kills
     * the process (and the bed) minutes later. Stay foreground while it plays.
     */
    @OptIn(UnstableApi::class)
    override fun onUpdateNotification(session: MediaSession, startInForegroundRequired: Boolean) {
        super.onUpdateNotification(
            session,
            SleepBedRules.foregroundRequired(startInForegroundRequired, PlayerHooks.bedState),
        )
    }

    /** #4018: the book's own need for foreground, mirroring Media3's rule (playing or about to). */
    private fun mediaForegroundRequired(player: Player): Boolean =
        player.playWhenReady &&
            (player.playbackState == Player.STATE_READY || player.playbackState == Player.STATE_BUFFERING)

    override fun onTaskRemoved(rootIntent: Intent?) {
        // #4018: swiping Audiplex away must not kill a playing sleep bed.
        if (SleepBedRules.foregroundRequired(false, PlayerHooks.bedState)) return
        val player = mediaSession?.player
        if (player == null || !player.playWhenReady || player.mediaItemCount == 0) {
            stopSelf()
        }
    }

    /**
     * #8288: read ~10 min ahead instead of Media3's 50 s. The bytes land in the disk cache as they
     * stream, so a dead zone mid-song plays on from disk. The player holds the cache lock on the rest
     * of the song it plays, so only the player itself can fetch it ([MusicLookahead] takes the next
     * songs). The byte cap keeps a 320 kbps song inside ~32 MB of memory.
     */
    @OptIn(UnstableApi::class)
    private fun lookaheadLoadControl(): DefaultLoadControl = DefaultLoadControl.Builder()
        .setBufferDurationsMs(
            /* minBufferMs = */ READ_AHEAD_MS,
            /* maxBufferMs = */ READ_AHEAD_MS,
            DefaultLoadControl.DEFAULT_BUFFER_FOR_PLAYBACK_MS,
            DefaultLoadControl.DEFAULT_BUFFER_FOR_PLAYBACK_AFTER_REBUFFER_MS,
        )
        .setTargetBufferBytes(READ_AHEAD_BYTES)
        .build()

    override fun onDestroy() {
        PlayerHooks.onBedStateChanged = null  // #4018
        musicLookahead?.release()  // #8288
        musicLookahead = null
        clipEdgeTick?.let(clipEdgeHandler::removeCallbacks)  // #8197
        routeCallback?.let { getSystemService(AudioManager::class.java).unregisterAudioDeviceCallback(it) }  // #3249
        routeCallback = null
        audioFocusManager?.abandonFocus()
        if (PlayerHooks.focusManager === audioFocusManager) PlayerHooks.focusManager = null  // #7528
        audioFocusManager = null
        PlayerHooks.stopAfterSpent()  // #7295 review: no armed indicator outlives the player
        mediaSession?.run {
            PlayerHooks.releaseIfCurrent(player)  // #7316: unwraps the session's ForwardingPlayer
            player.release()
            release()
        }
        mediaSession = null
        super.onDestroy()
    }
}
