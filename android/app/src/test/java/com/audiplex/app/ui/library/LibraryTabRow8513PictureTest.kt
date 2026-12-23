package com.audiplex.app.ui.library

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Looper
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density
import com.audiplex.app.data.TextScale
import com.audiplex.app.ui.theme.AudiplexTheme
import com.audiplex.app.ui.theme.TextPrimary
import org.junit.Assert.assertEquals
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

/** #8513: the tab row drawn 525 dp wide with system font 1.3; an arrow shows at each side that has more tabs. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [33], qualifiers = "w525dp-h1166dp-329dpi", application = android.app.Application::class)
class LibraryTabRow8513PictureTest {

    private fun picture(name: String, scale: Float, selected: Int): Bitmap {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
        val controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        val activity = controller.get()
        activity.setContent {
            CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, 1.3f)) {
                AudiplexTheme(textScale = scale) {
                    Surface(color = MaterialTheme.colorScheme.background) { Column { LibraryTabRow(selected) {} } }
                }
            }
        }
        repeat(60) { shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(16)) }  // the row slides to the open tab
        val view = activity.window.decorView.rootView
        val bmp = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bmp))
        controller.close()
        File("build/outputs").mkdirs()
        File("build/outputs/layout-8513-$name-$scale.png").outputStream().use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
        return bmp
    }

    /** The arrow is the only thing in the row drawn in this colour; the tabs' own words are amber. */
    private fun Bitmap.arrowAt(xs: IntRange) =
        xs.sumOf { x -> (0 until 300).count { y -> getPixel(x, y) == TextPrimary.toArgb() } } > 20

    private fun Bitmap.arrows(): Pair<Boolean, Boolean> {
        val band = 48 * 329 / 160
        return arrowAt(0 until band) to arrowAt(width - band until width)
    }

    @Test fun anArrowOnTheRightAtEveryTextSize() {
        for (step in TextScale.STEPS) assertEquals("[$step] left, right", false to true, picture("sep-tabs-525dp", step, 0).arrows())
    }

    @Test fun anArrowOnTheLeftAtTheEndOfTheRow() {
        val end = picture("sep-tabs-end-525dp", TextScale.STEPS.last(), LibraryTab.values().lastIndex)
        assertEquals("left, right", true to false, end.arrows())
    }
}
