package com.audiplex.app.data

import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.floatPreferencesKey
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * #7334 Todd's "bigger text" setting: one multiplier on top of the system font scale,
 * applied to the whole app by AudiplexTheme. Stored as a snapped step so a bad or
 * stale value can never produce an odd size.
 */
object TextScale {  // #7334
    val STEPS = listOf(1.0f, 1.15f, 1.3f, 1.5f, 1.75f)  // #7334
    const val DEFAULT = 1.0f  // #7334
    val KEY = floatPreferencesKey("text_scale")  // #7334

    /** Nearest step; null/NaN/garbage falls back to 100%. */
    fun snap(v: Float?): Float =  // #7334
        if (v == null || v.isNaN() || v.isInfinite()) DEFAULT else STEPS.minByOrNull { abs(it - v) } ?: DEFAULT  // #7334

    fun read(prefs: Preferences): Float = snap(prefs[KEY])  // #7334

    fun write(prefs: MutablePreferences, v: Float) { prefs[KEY] = snap(v) }  // #7334

    fun label(v: Float): String = "${(snap(v) * 100).roundToInt()}%"  // #7334
}
