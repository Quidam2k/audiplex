package com.audiplex.app.navigation

import android.os.Looper
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.boundsInRoot
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.audiplex.app.ui.common.SearchTopBar
import com.audiplex.app.ui.theme.AudiplexTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.time.Duration

/** #8575: the title row sits right under a made-up 100 px status bar, not a second 100 px further down. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [33], qualifiers = "w525dp-h1166dp-mdpi", application = android.app.Application::class)
class TopStrip8575Test {
    @Test fun theTitleSitsRightUnderTheClock() {
        // The old frame is the control: 232 proves the made-up bar reached the screen, and was counted twice.
        assertEquals("the old frame", 232f, titleMiddle { inner, content -> Box(Modifier.padding(inner)) { content() } }, 2f)
        assertEquals("middle of a 64 dp bar under the clock", 132f, titleMiddle { inner, content -> ScreenBox(inner) { content() } }, 2f)
    }

    private fun titleMiddle(frame: @Composable (PaddingValues, @Composable () -> Unit) -> Unit): Float {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(android.content.ComponentName(app, ComponentActivity::class.java))
        val controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        val activity = controller.get()
        var middle = 0f
        activity.enableEdgeToEdge()
        activity.setContent {
            AudiplexTheme {
                Scaffold(Modifier.fillMaxSize()) { inner ->
                    frame(inner) {
                        SearchTopBar(
                            titleContent = { Text("Audiplex", Modifier.onGloballyPositioned { middle = it.boundsInRoot().center.y }) },
                            searchQuery = "", onSearchQueryChange = {},
                        )
                    }
                }
            }
        }
        val clock = WindowInsetsCompat.Builder().setInsets(WindowInsetsCompat.Type.statusBars(), Insets.of(0, 100, 0, 0)).build()
        repeat(40) { step ->
            // Sent again each frame: the window hands out its own empty bar whenever it lays out.
            if (step >= 10) ViewCompat.dispatchApplyWindowInsets(activity.findViewById(android.R.id.content), clock)
            Snapshot.sendApplyNotifications()  // no Compose test rule here to announce the change
            shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(16))
        }
        controller.close()
        return middle
    }

    @Test fun theRealFrameIsTheOneTested() =
        assertTrue("ScreenBox(innerPadding)" in File("src/main/java/com/audiplex/app/navigation/RootScaffold.kt").readText())
}
