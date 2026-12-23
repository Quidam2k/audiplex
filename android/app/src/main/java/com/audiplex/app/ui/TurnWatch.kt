package com.audiplex.app.ui

import android.app.Activity
import android.content.Context
import android.content.pm.ActivityInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.view.MotionEvent
import android.view.Surface
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.sqrt

/**
 * #8576 (Todd msg 82000): with a mic in the USB-C port the phone stands upside down on the charger, and
 * Audiplex turns with it, as Pantheon does (#7030). Android's own sensor modes don't reach upside down on
 * his phone, so the app reads gravity itself. A copy of Pantheon's TurnDecider, because Audiplex can't
 * import from the app that contains it; AudiplexTurn8576Test in that app keeps the two equal.
 * This file is the same in both Audiplex copies.
 */
object TurnDecider {
    const val MAX_TILT_DEG = 80.0  // off vertical; flatter than this = no opinion (lying on a table)
    const val UPSIDE_DEG = 150.0  // |roll| from here up = upside down
    const val UPRIGHT_DEG = 40.0  // |roll| up to here = upright; in between nothing changes
    const val SETTLE_MS = 800L  // a pose must hold this long

    enum class Pose { UPSIDE, UPRIGHT, NONE }
    enum class Ask { REVERSE, UPRIGHT }

    /** Gravity as the accelerometer reads it at rest (m/s^2). Sideways, flat and unreadable are all NONE. */
    fun pose(x: Float, y: Float, z: Float): Pose {
        val inPlane = sqrt((x * x + y * y).toDouble())
        if (inPlane < 0.5) return Pose.NONE
        val tilt = Math.toDegrees(atan2(abs(z).toDouble(), inPlane))
        if (tilt > MAX_TILT_DEG) return Pose.NONE
        val roll = abs(Math.toDegrees(atan2(x.toDouble(), y.toDouble())))
        return when {
            roll >= UPSIDE_DEG -> Pose.UPSIDE
            roll <= UPRIGHT_DEG -> Pose.UPRIGHT
            else -> Pose.NONE
        }
    }

    class State {
        var candidate = Pose.NONE
        var since = 0L
        var holding = false  // we are asking for upside down
        fun reset() { candidate = Pose.NONE; since = 0L; holding = false }
    }

    /**
     * One sample in; what to ask the system for out, or null for no change. While a finger is on the
     * screen nothing turns, so a turn can't move a slider or a list under it.
     */
    fun step(s: State, x: Float, y: Float, z: Float, nowMs: Long, fingerDown: Boolean = false): Ask? {
        val p = if (fingerDown) Pose.NONE else pose(x, y, z)
        if (p == Pose.NONE) { s.candidate = Pose.NONE; return null }
        if (p != s.candidate) { s.candidate = p; s.since = nowMs; return null }
        if (nowMs - s.since < SETTLE_MS) return null
        return when {
            p == Pose.UPSIDE && !s.holding -> { s.holding = true; Ask.REVERSE }
            p == Pose.UPRIGHT && s.holding -> { s.holding = false; Ask.UPRIGHT }
            else -> null
        }
    }
}

/** Pantheon's "Hold this turn" switch (its OrientationHold), read only. The separate app has none, so it reads as off. */
object HeldTurn {
    const val PREFS = "orientation_hold"
    const val KEY_ON = "on"
    const val KEY_VALUE = "value"

    /** The held turn, or null when the switch is off or its value makes no sense. */
    fun of(context: Context): Int? = try {
        // Pantheon writes this file from another process, so look at the disk again each time.
        @Suppress("DEPRECATION")
        val p = context.getSharedPreferences(PREFS, Context.MODE_MULTI_PROCESS)
        p.getInt(KEY_VALUE, -1).takeIf {
            p.getBoolean(KEY_ON, false) &&
                (it == ActivityInfo.SCREEN_ORIENTATION_PORTRAIT || it == ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT)
        }
    } catch (_: Exception) { null }
}

/** #8576: the Android side. Phones only: upright or upside down, never sideways. A tablet turns as it always did. */
class TurnWatch(private val activity: Activity, private val log: (String) -> Unit) : SensorEventListener {
    private val state = TurnDecider.State()
    private var fingerDown = false
    private val phone by lazy { activity.resources.configuration.smallestScreenWidthDp < 600 }
    private val sensors by lazy { activity.getSystemService(Context.SENSOR_SERVICE) as? SensorManager }

    /** From onCreate. Opens the way the screen already is, so coming from an upside-down Pantheon doesn't flash upright. */
    fun open() {
        @Suppress("DEPRECATION")
        val upsideDown = activity.windowManager.defaultDisplay?.rotation == Surface.ROTATION_180
        activity.requestedOrientation = when {
            !phone -> ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            else -> HeldTurn.of(activity)
                ?: if (upsideDown) ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT else ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
        }
    }

    /** From onResume. No gravity sensor, no turning: the screen stays as it is. */
    fun start() {
        state.reset()
        fingerDown = false
        if (!phone) return
        HeldTurn.of(activity)?.let { activity.requestedOrientation = it; return }
        state.holding = activity.requestedOrientation == ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT
        val gravity = sensors?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) ?: return
        sensors?.registerListener(this, gravity, SensorManager.SENSOR_DELAY_NORMAL)
    }

    /** From onPause. */
    fun stop() { sensors?.unregisterListener(this) }

    /** From dispatchTouchEvent. */
    fun touched(e: MotionEvent) {
        fingerDown = e.actionMasked != MotionEvent.ACTION_UP && e.actionMasked != MotionEvent.ACTION_CANCEL
    }

    override fun onSensorChanged(e: SensorEvent) {
        val ask = TurnDecider.step(state, e.values[0], e.values[1], e.values[2], e.timestamp / 1_000_000L, fingerDown) ?: return
        try {
            activity.requestedOrientation = when (ask) {
                TurnDecider.Ask.REVERSE -> ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT
                TurnDecider.Ask.UPRIGHT -> ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
            }
            log(ask.name)
        } catch (_: Exception) { state.holding = ask != TurnDecider.Ask.REVERSE }  // refused: the next settled sample asks again
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
}
