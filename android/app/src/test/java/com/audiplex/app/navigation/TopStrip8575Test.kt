package com.audiplex.app.navigation

import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.audiplex.app.ui.common.SearchTopBar
import com.audiplex.app.ui.theme.AudiplexTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.ExternalResource
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

/** #8575: the title row sits right under a made-up 100 px status bar, not a second 100 px further down. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [33], qualifiers = "w525dp-h1166dp-mdpi", application = android.app.Application::class)
class TopStrip8575Test {
    /** The test's bare activity, made known here: a manifest entry for it would ship in the app. */
    @get:Rule(order = 0) val known = object : ExternalResource() {
        override fun before() {
            val app = RuntimeEnvironment.getApplication()
            shadowOf(app.packageManager).addActivityIfNotPresent(android.content.ComponentName(app, ComponentActivity::class.java))
        }
    }

    @get:Rule(order = 1) val rule = createAndroidComposeRule<ComponentActivity>()

    @Test fun theTitleSitsRightUnderTheClock() =
        assertEquals("middle of a 64 dp bar under the clock", 132f, titleMiddle { inner, content -> ScreenBox(inner) { content() } }, 2f)

    /** The control: 232 proves the made-up bar reached the screen, and that the old frame counted it twice. */
    @Test fun theOldFrameLeftAStrip() =
        assertEquals("the old frame", 232f, titleMiddle { inner, content -> Box(Modifier.padding(inner)) { content() } }, 2f)

    private fun titleMiddle(frame: @Composable (PaddingValues, @Composable () -> Unit) -> Unit): Float {
        rule.runOnUiThread { rule.activity.enableEdgeToEdge() }
        rule.setContent {
            AudiplexTheme {
                Scaffold(Modifier.fillMaxSize()) { inner ->
                    frame(inner) { SearchTopBar(titleContent = { Text("Audiplex") }, searchQuery = "", onSearchQueryChange = {}) }
                }
            }
        }
        val clock = WindowInsetsCompat.Builder().setInsets(WindowInsetsCompat.Type.statusBars(), Insets.of(0, 100, 0, 0)).build()
        rule.runOnUiThread { ViewCompat.dispatchApplyWindowInsets(rule.activity.findViewById(android.R.id.content), clock) }
        rule.waitForIdle()
        val title = rule.onNodeWithText("Audiplex").getUnclippedBoundsInRoot()
        return (title.top.value + title.bottom.value) / 2  // mdpi: 1 px is 1 dp
    }

    @Test fun theRealFrameIsTheOneTested() =
        assertTrue("ScreenBox(innerPadding)" in File("src/main/java/com/audiplex/app/navigation/RootScaffold.kt").readText())
}
