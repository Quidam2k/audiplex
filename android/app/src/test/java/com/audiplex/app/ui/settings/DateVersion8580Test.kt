package com.audiplex.app.ui.settings

import com.audiplex.app.BuildConfig
import com.audiplex.app.data.api.AppVersionResponse
import com.squareup.moshi.Moshi
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** #8580: the name turns from 1.0.122 into the build date; a phone must still be offered each next build, once. */
class DateVersion8580Test {
    private fun served(name: String, code: Int) = Moshi.Builder().build().adapter(AppVersionResponse::class.java)
        .fromJson("""{"versionCode": $code, "versionName": "$name", "outputFile": "app-debug.apk", "sizeBytes": 1, "mtime": 1}""")!!

    @Test fun eachNextBuildIsOfferedAndNoneTwice() {
        val builds = listOf("1.0.122" to 122, "26.12.23" to 123, "26.12.23.2" to 124, "26.12.23.9" to 131, "26.12.23.10" to 132, "26.12.24" to 133, "27.01.05" to 134)
        for ((old, new) in builds.zipWithNext()) {
            val info = served(new.first, new.second)
            assertEquals(new.first, info.versionName)
            assertTrue("${old.first} -> ${new.first}", offersUpdate(info.versionCode, old.second))
            assertEquals("the same build again", false, offersUpdate(info.versionCode, new.second))
            assertEquals("never back", false, offersUpdate(old.second, new.second))
        }
    }

    @Test fun thisBuildIsDatedAndNewerThanTheLastNumberedOne() {
        assertTrue(BuildConfig.VERSION_NAME, Regex("""\d\d\.\d\d\.\d\d(\.\d+)?""").matches(BuildConfig.VERSION_NAME))
        assertTrue(offersUpdate(BuildConfig.VERSION_CODE, 122))
    }
}
