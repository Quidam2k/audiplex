// #7367 tests for MiscTrackFiles / MiscTrackDownloader.
package com.audiplex.app.data.download

import com.audiplex.app.data.download.MiscTrackDownloader.Outcome
import java.io.File
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class MiscTrackDownloaderTest {
    @get:Rule
    val folder = TemporaryFolder()

    @get:Rule
    val server = MockWebServer()

    private val downloader = MiscTrackDownloader(OkHttpClient())
    private val trackZero = "/api/stream/1315/track/0"
    private val trackSeven = "/api/stream/1315/track/7"

    @Test
    fun parsesTrailingTrackIndex() {
        assertEquals(7, MiscTrackFiles.trackIndex(trackSeven))
        assertEquals(0, MiscTrackFiles.trackIndex(trackZero))
        assertNull(MiscTrackFiles.trackIndex("/api/stream/1315/track/nope"))
        assertNull(MiscTrackFiles.trackIndex("$trackSeven/extra"))
        assertNull(MiscTrackFiles.trackIndex("/api/stream/1315"))
        assertNull(MiscTrackFiles.trackIndex("/api/stream/1315/track/2147483648"))
    }

    @Test
    fun downloadsTwoTracksAndRecordsManifest() = runTest {
        val dir = File(folder.root, "book")
        server.enqueue(MockResponse().setBody("first"))
        server.enqueue(MockResponse().setBody("second"))
        val progress = mutableListOf<Long>()

        val outcome = downloader.download(
            server.url("/").toString(), dir, listOf(trackSeven, trackZero), 11L, { false },
        ) { progress.add(it) }

        assertEquals(Outcome.Completed(11L), outcome)
        assertEquals(listOf(11L), progress)
        assertEquals("first", MiscTrackFiles.finalFile(dir, 7).readText())
        assertEquals("second", MiscTrackFiles.finalFile(dir, 0).readText())
        assertTrue(MiscTrackFiles.isComplete(dir))
        assertEquals(MiscTrackFiles.Manifest(11L, listOf(7, 0)), MiscTrackFiles.readManifest(dir))
    }

    @Test
    fun resumesPartialTrackWithRange() = runTest {
        val dir = folder.newFolder()
        MiscTrackFiles.partFile(dir, 0).writeText("abc")
        server.enqueue(
            MockResponse().setResponseCode(206)
                .setHeader("Content-Range", "bytes 3-5/6")
                .setBody("def"),
        )

        val outcome = downloader.download(
            server.url("/").toString(), dir, listOf(trackZero), 6L, { false },
        ) {}

        assertEquals(Outcome.Completed(6L), outcome)
        assertEquals("bytes=3-", server.takeRequest(1, TimeUnit.SECONDS)?.getHeader("Range"))
        assertEquals("abcdef", MiscTrackFiles.finalFile(dir, 0).readText())
        assertFalse(MiscTrackFiles.partFile(dir, 0).exists())
    }

    @Test
    fun replacesPartialTrackWhenServerIgnoresRange() = runTest {
        val dir = folder.newFolder()
        MiscTrackFiles.partFile(dir, 0).writeText("abc")
        server.enqueue(MockResponse().setBody("abcdef"))

        val outcome = downloader.download(
            server.url("/").toString(), dir, listOf(trackZero), 6L, { false },
        ) {}

        assertEquals(Outcome.Completed(6L), outcome)
        assertEquals("bytes=3-", server.takeRequest(1, TimeUnit.SECONDS)?.getHeader("Range"))
        assertEquals("abcdef", MiscTrackFiles.finalFile(dir, 0).readText())
    }

    @Test
    fun stoppingAfterFirstChunkKeepsPartialFile() = runTest {
        val dir = folder.newFolder()
        val body = ByteArray(128 * 1024) { it.toByte() }
        server.enqueue(MockResponse().setBody(Buffer().write(body)))

        var checks = 0  // the two checks before the file opens pass; the one after the first chunk stops
        val outcome = downloader.download(
            server.url("/").toString(), dir, listOf(trackZero), body.size.toLong(), { checks++ >= 2 },
        ) {}

        val partial = MiscTrackFiles.partFile(dir, 0).readBytes()
        assertTrue(partial.size in 1..(64 * 1024))
        assertEquals(Outcome.Stopped(partial.size.toLong()), outcome)
        assertArrayEquals(body.copyOf(partial.size), partial)
        assertFalse(MiscTrackFiles.finalFile(dir, 0).exists())
    }

    @Test
    fun returnsFailedForHttp404() = runTest {
        val dir = folder.newFolder()
        server.enqueue(MockResponse().setResponseCode(404))

        val outcome = downloader.download(
            server.url("/").toString(), dir, listOf(trackZero), 6L, { false },
        ) {}

        assertEquals(Outcome.Failed("HTTP 404", 0L), outcome)
    }

    @Test
    fun localPathsChecksTotalAndPreservesUrlOrder() {
        val dir = folder.newFolder()
        val trackTwo = "/api/stream/1315/track/2"
        val urls = listOf(trackSeven, trackZero, trackTwo)
        MiscTrackFiles.writeManifest(dir, listOf(trackZero, trackTwo, trackSeven), 6L)
        val seven = MiscTrackFiles.finalFile(dir, 7).apply { writeText("ab") }
        val two = MiscTrackFiles.finalFile(dir, 2).apply { writeText("cd") }

        assertEquals(listOf(null, null, null), MiscTrackFiles.localPaths(dir, urls, 7L))
        assertEquals(
            listOf(seven.absolutePath, null, two.absolutePath),
            MiscTrackFiles.localPaths(dir, urls, 6L),
        )
    }

    @Test
    fun deletesOnlyPartFiles() {
        val dir = folder.newFolder()
        MiscTrackFiles.writeManifest(dir, listOf(trackZero), 1L)
        MiscTrackFiles.finalFile(dir, 0).writeText("a")
        MiscTrackFiles.partFile(dir, 0).writeText("a")
        MiscTrackFiles.partFile(dir, 7).writeText("b")
        File(dir, "notes.txt").writeText("keep")
        assertTrue(File(dir, "folder.part").mkdir())

        assertEquals(2, MiscTrackFiles.deleteParts(dir))
        assertEquals(
            setOf(MiscTrackFiles.MANIFEST, "track_0", "notes.txt", "folder.part"),
            dir.list()!!.toSet(),
        )
    }

    @Test
    fun wholePartFileFinishesOn416() = runTest {
        // Codex: stopped between the last write and the rename; the resume asks past the end.
        val dir = folder.newFolder()
        MiscTrackFiles.partFile(dir, 0).writeText("abcdef")
        server.enqueue(MockResponse().setResponseCode(416).setHeader("Content-Range", "bytes */6"))

        val outcome = downloader.download(server.url("/").toString(), dir, listOf(trackZero), 6L, { false }) {}

        assertEquals(Outcome.Completed(6L), outcome)
        assertEquals("abcdef", MiscTrackFiles.finalFile(dir, 0).readText())
    }

    @Test
    fun partFileOfAChangedTrackStartsOverOn416() = runTest {
        val dir = folder.newFolder()
        MiscTrackFiles.partFile(dir, 0).writeText("abcdefgh")
        server.enqueue(MockResponse().setResponseCode(416).setHeader("Content-Range", "bytes */6"))

        val outcome = downloader.download(server.url("/").toString(), dir, listOf(trackZero), 6L, { false }) {}

        assertTrue(outcome is Outcome.Failed)
        assertFalse(MiscTrackFiles.partFile(dir, 0).exists())
        assertFalse(MiscTrackFiles.finalFile(dir, 0).exists())
    }

    @Test
    fun stoppedBeforeATrackCreatesNoPartFile() = runTest {
        val dir = folder.newFolder()
        val outcome = downloader.download(server.url("/").toString(), dir, listOf(trackZero), 6L, { true }) {}

        assertEquals(Outcome.Stopped(0L), outcome)
        assertFalse(MiscTrackFiles.partFile(dir, 0).exists())
        assertEquals(0, server.requestCount)
    }

    @Test
    fun matchesOnlyTheTrackListItWasWrittenFor() {
        val dir = folder.newFolder()
        MiscTrackFiles.writeManifest(dir, listOf(trackZero, trackSeven), 11L)
        assertTrue(MiscTrackFiles.matches(dir, listOf(trackZero, trackSeven), 11L))
        assertFalse(MiscTrackFiles.matches(dir, listOf(trackZero, trackSeven), 12L))
        assertFalse(MiscTrackFiles.matches(dir, listOf(trackZero), 11L))
    }
}
