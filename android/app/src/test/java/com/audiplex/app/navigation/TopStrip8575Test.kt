package com.audiplex.app.navigation

import android.os.Looper
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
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
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(android.content.ComponentName(app, ComponentActivity::class.java))
        val controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        val activity = controller.get()
        var middle = 0f
        activity.enableEdgeToEdge()
        activity.setContent {
            AudiplexTheme {
                Scaffold(Modifier.fillMaxSize()) { inner ->
                    ScreenBox(inner) {
                        SearchTopBar(
                            titleContent = { Text("Audiplex", Modifier.onGloballyPositioned { middle = it.boundsInRoot().center.y }) },
                            searchQuery = "", onSearchQueryChange = {},
                        )
                    }
                }
            }
        }
        fun settle() = repeat(20) { shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(16)) }
        settle()
        val clock = WindowInsetsCompat.Builder().setInsets(WindowInsetsCompat.Type.statusBars(), Insets.of(0, 100, 0, 0)).build()
        ViewCompat.dispatchApplyWindowInsets(activity.findViewById(android.R.id.content), clock)
        settle()
        assertEquals("middle of a 64 dp bar under the clock", 132f, middle, 2f)
        controller.close()
    }

    @Test fun theRealFrameIsTheOneTested() =
        assertTrue("ScreenBox(innerPadding)" in File("src/main/java/com/audiplex/app/navigation/RootScaffold.kt").readText())
}
