package com.audiplex.app

/**
 * #5848 A2: every name Pantheon's app uses to reach this one, in one place. The same names live in
 * contracts/pantheon_seam.json (Pantheon keeps a copy); SeamContract5848Test fails when they drift.
 */
object SeamContract {  // #5848
    const val AUDIPLEX_PACKAGE = "com.audiplex.app"  // #5848
    const val PANTHEON_PACKAGE = "com.pantheon.app"  // #5848

    const val DUCK_LEVEL = "com.audiplex.app.DUCK_LEVEL"  // #5848 extra level: float
    const val DUCK_LEVEL_EXTRA_LEVEL = "level"  // #5848
    const val VOICE_VOTE = "com.audiplex.app.VOICE_VOTE"  // #5848 extras before/after/max: int
    const val VOICE_VOTE_EXTRA_BEFORE = "before"  // #5848
    const val VOICE_VOTE_EXTRA_AFTER = "after"  // #5848
    const val VOICE_VOTE_EXTRA_MAX = "max"  // #5848
    const val LEVEL_STEP = "com.audiplex.app.LEVEL_STEP"  // #5848 extras channel: string, dir: int, pressed_at: long (Pantheon #8500)
    const val LEVEL_STEP_EXTRA_CHANNEL = "channel"  // #5848
    const val LEVEL_STEP_EXTRA_DIR = "dir"  // #5848
    const val LEVEL_STEP_EXTRA_PRESSED_AT = "pressed_at"  // Pantheon #8500
    val LEVEL_STEP_CHANNELS = listOf("music", "book", "sleep", "playing")  // #5848
    const val OPEN_LEVELS = "com.audiplex.app.OPEN_LEVELS"  // #5848
}
