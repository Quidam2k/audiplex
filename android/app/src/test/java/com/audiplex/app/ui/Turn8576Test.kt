package com.audiplex.app.ui

import android.app.Activity
import android.content.Context
import android.content.pm.ActivityInfo
import android.view.Surface
import com.audiplex.app.ui.TurnDecider.Ask
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.File
import kotlin.math.cos
import kotlin.math.sin

/** #8576: Audiplex turns upside down with the phone and back, never sideways. The same file in both Audiplex copies. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], qualifiers = "w525dp-h1166dp", application = android.app.Application::class)
class Turn8576Test {
    /** Gravity for a phone rolled [roll] (0 upright, 180 upside down) and leaning [tilt] off vertical, in degrees. */
    private fun grav(roll: Double, tilt: Double): FloatArray {
        val r = Math.toRadians(roll); val t = Math.toRadians(tilt)
        return floatArrayOf((9.81 * cos(t) * sin(r)).toFloat(), (9.81 * cos(t) * cos(r)).toFloat(), (9.81 * sin(t)).toFloat())
    }

    private var now = 0L
    private fun TurnDecider.State.feed(v: FloatArray, ms: Long, finger: Boolean = false): List<Ask> =
        (0..ms / 200).mapNotNull { now += 200; TurnDecider.step(this, v[0], v[1], v[2], now, finger) }

    @Test fun upsideDownAtAnyStandAngleAsksOnce() {
        for (tilt in listOf(0.0, 52.0, 66.0, 75.0))
            assertEquals("tilt $tilt", listOf(Ask.REVERSE), TurnDecider.State().feed(grav(180.0, tilt), 3000))
    }

    @Test fun backUprightTurnsBack() {
        val s = TurnDecider.State()
        assertEquals(listOf(Ask.REVERSE), s.feed(grav(180.0, 60.0), 2000))
        assertEquals(listOf(Ask.UPRIGHT), s.feed(grav(0.0, 40.0), 2000))
    }

    @Test fun sidewaysFlatOrUnreadableChangesNothing() {
        val nothing = listOf(grav(90.0, 20.0), grav(270.0, 20.0), grav(180.0, 85.0), FloatArray(3), FloatArray(3) { Float.NaN })
        for (holding in listOf(false, true)) for (v in nothing) {
            val s = TurnDecider.State().apply { this.holding = holding }
            assertEquals(v.toList().toString(), emptyList<Ask>(), s.feed(v, 5000))
            assertEquals(holding, s.holding)
        }
    }

    @Test fun aBriefTiltChangesNothing() {
        assertEquals(emptyList<Ask>(), TurnDecider.State().feed(grav(180.0, 60.0), TurnDecider.SETTLE_MS - 200))
    }

    @Test fun nothingTurnsUnderAFinger() {
        val s = TurnDecider.State()
        assertEquals(emptyList<Ask>(), s.feed(grav(180.0, 60.0), 10_000, finger = true))
        assertEquals("settles again after the finger lifts", emptyList<Ask>(), s.feed(grav(180.0, 60.0), TurnDecider.SETTLE_MS - 200))
        assertEquals(listOf(Ask.REVERSE), s.feed(grav(180.0, 60.0), 2000))
    }

    private fun hold(on: Boolean, value: Int) {
        RuntimeEnvironment.getApplication().getSharedPreferences(HeldTurn.PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean(HeldTurn.KEY_ON, on).putInt(HeldTurn.KEY_VALUE, value).commit()
    }

    private fun activity(): Activity = Robolectric.buildActivity(Activity::class.java).setup().get()

    @Test fun pantheonsHoldSwitchIsRead() {
        val app = RuntimeEnvironment.getApplication()
        assertEquals("never set", null, HeldTurn.of(app))
        for (v in listOf(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT, ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT)) {
            hold(true, v); assertEquals(v, HeldTurn.of(app))
            hold(false, v); assertEquals(null, HeldTurn.of(app))
        }
        hold(true, ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE); assertEquals(null, HeldTurn.of(app))
    }

    @Test fun aHeldTurnWins() {
        hold(true, ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT)
        val a = activity()
        TurnWatch(a) {}.apply { open(); start() }
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT, a.requestedOrientation)
    }

    @Test fun opensUprightAndStaysSoWithoutAGravitySensor() {
        val a = activity()
        TurnWatch(a) {}.apply { open(); start(); stop() }
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT, a.requestedOrientation)
    }

    @Test fun opensUpsideDownWhenTheScreenAlreadyIs() {
        val a = activity()
        @Suppress("DEPRECATION") shadowOf(a.windowManager.defaultDisplay).setRotation(Surface.ROTATION_180)
        TurnWatch(a) {}.open()
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT, a.requestedOrientation)
    }

    @Test @Config(qualifiers = "sw800dp-w800dp-h1280dp")
    fun aTabletTurnsAsItAlwaysDid() {
        val a = activity()
        TurnWatch(a) {}.apply { open(); start() }
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED, a.requestedOrientation)
    }

    /** A turn must not rebuild the screen (that would lose his place), and each hook sits where it belongs. */
    @Test fun wiring() {
        val source = File("src/main/java/com/audiplex/app/MainActivity.kt").readLines().joinToString("\n") { it.substringBefore("//") }
        for ((hook, call) in mapOf("onCreate" to "open()", "onResume" to "start()", "onPause" to "stop()", "dispatchTouchEvent" to "touched(ev)")) {
            val body = source.substringAfter("override fun $hook(", "").substringBefore("\n    }")
            assertTrue("$hook: $call", "turnWatch.$call" in body)
        }
        val activity = File("src/main/AndroidManifest.xml").readText().substringAfter("android:name=\".MainActivity\"").substringBefore(">")
        for (change in listOf("orientation", "screenSize", "screenLayout", "smallestScreenSize"))
            assertTrue(change, change in activity.substringAfter("configChanges=\"").substringBefore("\"").split("|"))
    }
}
