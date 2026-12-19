package com.audiplex.app.playback

import kotlin.math.abs

/**
 * #8158: save a book's place only when it has moved. A loaded-but-paused book re-saved the same
 * spot every 30 s with a fresh timestamp, so an idle app rewound the app he was listening on.
 */
internal object ProgressSaveRule {
    const val MOVE_EPSILON_S = 1.0

    fun moved(last: Pair<Int, Double>?, bookId: Int, posSeconds: Double): Boolean =
        last == null || last.first != bookId || abs(last.second - posSeconds) >= MOVE_EPSILON_S
}
