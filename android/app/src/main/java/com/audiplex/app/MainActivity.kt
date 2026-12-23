package com.audiplex.app

import android.Manifest
import android.content.Intent  // #7044
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.MotionEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf  // #7044
import androidx.compose.ui.Modifier
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.audiplex.app.data.SettingsStore
import com.audiplex.app.navigation.LevelsEntry  // #7044
import com.audiplex.app.navigation.RootScaffold
import com.audiplex.app.playback.ClientLogReporter
import com.audiplex.app.playback.DjLinkService
import com.audiplex.app.playback.PlaybackManager
import com.audiplex.app.ui.TurnWatch
import com.audiplex.app.ui.player.SleepModeScreen
import com.audiplex.app.ui.theme.AudiplexTheme
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {

    @Inject lateinit var settingsStore: SettingsStore
    @Inject lateinit var playbackManager: PlaybackManager
    @Inject lateinit var clientLog: ClientLogReporter

    // #8576: turns upside down with the phone
    private val turnWatch by lazy { TurnWatch(this) { clientLog.report("info", "turn", it, emptyMap()) } }

    // #7044: bumped on each OPEN_LEVELS intent (cold start or onNewIntent); RootScaffold navigates.
    private var openLevelsTick = mutableIntStateOf(0)  // #7044

    private val requestNotifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        turnWatch.open()  // #8576
        askForNotificationsIfNeeded()
        startDjLinkIfEnabled()
        if (savedInstanceState == null && LevelsEntry.wantsLevels(intent?.action)) openLevelsTick.intValue++  // #7044
        setContent {
            val textScale by settingsStore.textScale.collectAsState(initial = com.audiplex.app.data.TextScale.DEFAULT)  // #7334
            AudiplexTheme(textScale = textScale) {  // #7334
                Box(Modifier.fillMaxSize()) {
                    RootScaffold(openLevelsTick = openLevelsTick.intValue)  // #7044
                    val sleepMode by playbackManager.sleepMode.collectAsState()  // #5876
                    val bedState by playbackManager.bedState.collectAsState()
                    if (sleepMode) SleepModeScreen(bedState, onWake = { playbackManager.wakeFromSleep() })
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {  // #7044
        super.onNewIntent(intent)  // #7044
        setIntent(intent)  // #7044
        if (LevelsEntry.wantsLevels(intent.action)) openLevelsTick.intValue++  // #7044
    }  // #7044

    override fun onResume() {
        super.onResume()
        // Re-hydrate from the MediaController when returning to the activity,
        // so the UI stays in sync with what the MediaSession is playing (#3505).
        // This is idempotent and guarded to never clobber local state.
        playbackManager.refreshFromController()
        turnWatch.start()  // #8576
    }

    override fun onPause() {
        super.onPause()
        turnWatch.stop()  // #8576
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        turnWatch.touched(ev)  // #8576: no turn while a finger is down
        return super.dispatchTouchEvent(ev)
    }

    /**
     * Start the DJ link from here rather than from Application.onCreate.
     *
     * A foreground-service start is refused when the app is in the background,
     * and Application.onCreate also runs when the process is spun up for a
     * broadcast or a job — precisely the case where the start would be
     * illegal. An activity being created is unambiguously foreground. (The
     * other legal entry point, a reboot, is BootReceiver's job.)
     */
    private fun startDjLinkIfEnabled() {
        lifecycleScope.launch {
            if (settingsStore.djLinkEnabled.first()) {
                DjLinkService.start(this@MainActivity)
            }
        }
    }

    /**
     * The link's notification is its only visible surface and its liveness
     * readout, so ask once. Denial does not stop the service — a foreground
     * service still runs without the permission, the notification is just
     * suppressed — so nothing here blocks on the answer.
     */
    private fun askForNotificationsIfNeeded() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val granted = ContextCompat.checkSelfPermission(
            this, Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
        if (!granted) requestNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
    }
}
