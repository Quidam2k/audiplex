// #7052 P3: the export's pure rules (secrets, audio sniffing, 409 outcomes, null client_updated_at).
package com.audiplex.app.data

import com.audiplex.app.data.api.ProgressUpdate
import com.audiplex.app.data.db.PlaybackPositionEntity
import com.audiplex.app.data.migration.MigrationExport
import com.squareup.moshi.Moshi
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MigrationExport7052Test {

    @Test
    fun secretsAreNeverExported() {
        assertTrue(MigrationExport.isSecretKey("auth_token"))
        assertTrue(MigrationExport.isSecretKey("Password"))
        assertTrue(MigrationExport.isSecretKey("jwt"))
        assertFalse(MigrationExport.isSecretKey("server_url"))
        assertFalse(MigrationExport.isSecretKey("username"))
        assertTrue(MigrationExport.isSecretValue("http://x/api/stream/3?Token=abc"))
        assertFalse(MigrationExport.isSecretValue("http://203.0.113.7:8100"))
    }

    private fun head(vararg parts: Any): Pair<ByteArray, Int> {
        val out = java.io.ByteArrayOutputStream()
        for (p in parts) when (p) {
            is String -> out.write(p.toByteArray(Charsets.ISO_8859_1))
            is Int -> out.write(p)
        }
        val b = out.toByteArray().copyOf(12)
        return b to out.size()
    }

    @Test
    fun sniffsContainers() {
        val (m4a, n1) = head(0, 0, 0, 0x20, "ftypM4A ")
        assertEquals("m4a" to "audio/mp4", MigrationExport.sniff(m4a, n1))
        val (id3, n2) = head("ID3", 4)
        assertEquals("mp3" to "audio/mpeg", MigrationExport.sniff(id3, n2))
        val (frame, n3) = head(0xFF, 0xFB, 0x90)
        assertEquals("mp3" to "audio/mpeg", MigrationExport.sniff(frame, n3))
        val (ogg, n4) = head("OggS")
        assertEquals("ogg" to "audio/ogg", MigrationExport.sniff(ogg, n4))
        val (flac, n5) = head("fLaC")
        assertEquals("flac" to "audio/flac", MigrationExport.sniff(flac, n5))
        // a short read must not index past what was read
        val (short, _) = head("ftyp")
        assertEquals("mp3" to "audio/mpeg", MigrationExport.sniff(short, 3))
    }

    @Test
    fun conflictNeverReadsAsPushed() {
        val local = PlaybackPositionEntity(bookId = 4, positionSeconds = 100.0, chapterIndex = 2, isFinished = false)
        assertEquals("server_same", MigrationExport.conflictOutcome(local, 100.0, 2, false))
        assertEquals("server_newer", MigrationExport.conflictOutcome(local, 100.2, 2, false))  // sub-second counts
        assertEquals("server_newer", MigrationExport.conflictOutcome(local, 900.0, 2, false))
        assertEquals("server_newer", MigrationExport.conflictOutcome(local, 100.0, 3, false))
        assertEquals("server_newer", MigrationExport.conflictOutcome(local, 100.0, 2, true))
    }

    @Test
    fun ordinaryProgressPushOmitsClientUpdatedAt() {
        val adapter = Moshi.Builder().build().adapter(ProgressUpdate::class.java)
        val plain = adapter.toJson(ProgressUpdate(positionSeconds = 5.0))
        assertFalse(plain, "client_updated_at" in plain)
        val stamped = adapter.toJson(ProgressUpdate(positionSeconds = 5.0, clientUpdatedAt = "2026-12-11T20:00:00Z"))
        assertTrue(stamped, "\"client_updated_at\":\"2026-12-11T20:00:00Z\"" in stamped)
    }

    @Test
    fun redactsUrlSecretsWithoutBreakingJson() {
        // What org.json writes: a nested JSON string carries \" escapes.
        val json = """{"bed":"http://u:pw@host:8100/a?x=1&token=abc123&y=2","meta":"{\"url\":\"http://h/s?jwt=zzz\"}"}"""
        val out = MigrationExport.redact(json)
        assertEquals(
            """{"bed":"http://host:8100/a?x=1&token=REDACTED&y=2","meta":"{\"url\":\"http://h/s?jwt=REDACTED\"}"}""",
            out
        )
        // org.json escapes '/' as '\/'
        assertEquals("""{"u":"http:\/\/host\/a"}""", MigrationExport.redact("""{"u":"http:\/\/me:pw@host\/a"}"""))
    }

    @Test
    fun likeNameEscapesWildcards() {
        assertEquals("track\\_001.%", MigrationExport.likeName("track_001"))
        assertEquals("12.%", MigrationExport.likeName("12"))
    }
}
