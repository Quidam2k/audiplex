package com.audiplex.app.ui.music

import com.audiplex.app.data.api.MixSetSource
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #7295 review: a lane is matched on kind, query and label, never on the label alone. */
class SetLane7295Test {
    private val a = MixSetSource(kind = "bucket", query = "a", label = "shared")

    @Test fun sameFieldsMatch() = assertTrue(a.sameLane(a.copy(turns = 3)))
    @Test fun sharedLabelIsNotTheSameLane() = assertFalse(a.sameLane(a.copy(query = "b")))
    @Test fun kindMatters() = assertFalse(a.sameLane(a.copy(kind = "folder")))
}
