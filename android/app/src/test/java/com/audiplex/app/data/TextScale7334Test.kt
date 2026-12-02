package com.audiplex.app.data

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.edit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** #7334 Todd's Text size setting: snapped steps, and it survives an app restart. */
class TextScale7334Test {  // #7334
    @get:Rule val tmp = TemporaryFolder()

    @Test fun snapsToNearestStepAndRejectsGarbage() {
        assertEquals(1.0f, TextScale.snap(null))
        assertEquals(1.0f, TextScale.snap(Float.NaN))
        assertEquals(1.75f, TextScale.snap(9f))
        assertEquals(1.0f, TextScale.snap(0.2f))
        assertEquals(1.3f, TextScale.snap(1.31f))
        assertEquals("150%", TextScale.label(1.5f))
    }

    /** A fresh DataStore on the same file = the app process restarting. */
    @Test fun choicePersistsAcrossRestart() = runBlocking {
        val file = tmp.newFile("settings.preferences_pb").also { it.delete() }
        val s1 = CoroutineScope(Dispatchers.IO + SupervisorJob())
        val first = PreferenceDataStoreFactory.create(scope = s1) { file }
        assertEquals(1.0f, TextScale.read(first.data.first()))  // default before he picks
        first.edit { TextScale.write(it, 1.5f) }
        s1.coroutineContext[Job]!!.cancelAndJoin()  // the store must be fully closed before the 'restart'

        val s2 = CoroutineScope(Dispatchers.IO + SupervisorJob())
        val second = PreferenceDataStoreFactory.create(scope = s2) { file }
        assertEquals(1.5f, TextScale.read(second.data.first()))
        s2.coroutineContext[Job]!!.cancelAndJoin()
    }
}
