package com.audiplex.app.ui.detail

/**
 * #7382: an edge swipe-back (the system gesture) that lands on a chapter row was read as a tap, so
 * playback restarted at that chapter and the saved place was lost. A tap whose finger went down
 * inside the edge band on either side is not a tap on the row.
 */
object ChapterTapGuard {
    /** A touch this close to the left or right edge belongs to the system back gesture. */
    const val EDGE_DP = 28f

    fun inEdgeBand(downX: Float, rowWidth: Float, edgePx: Float): Boolean =
        downX < edgePx || downX > rowWidth - edgePx
}
