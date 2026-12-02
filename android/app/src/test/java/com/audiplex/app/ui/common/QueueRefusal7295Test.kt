package com.audiplex.app.ui.common

import com.audiplex.app.playback.PlayerKind
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/** #7295 review: Play next / Add to queue never replaces a loaded book or stream. */
class QueueRefusal7295Test {
    @Test fun bookIsNeverReplaced() = assertNotNull(queueRefusal(PlayerKind.Audiobook))
    @Test fun streamIsNeverReplaced() = assertNotNull(queueRefusal(PlayerKind.Stream))
    @Test fun musicQueues() = assertNull(queueRefusal(PlayerKind.Music))
    @Test fun idleStarts() = assertNull(queueRefusal(null))
}
