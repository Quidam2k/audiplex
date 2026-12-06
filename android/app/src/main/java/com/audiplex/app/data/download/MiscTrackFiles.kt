// #7367: multi-file books download as one folder of tracks (drafted by Codex, reviewed).
package com.audiplex.app.data.download

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import kotlin.coroutines.cancellation.CancellationException
import okhttp3.OkHttpClient
import okhttp3.Request

object MiscTrackFiles {
    const val MANIFEST = "manifest.txt"

    private val trackPattern = Regex("/track/([0-9]+)\\z")

    fun trackIndex(url: String): Int? =
        trackPattern.find(url)?.groupValues?.get(1)?.toIntOrNull()

    fun finalFile(dir: File, index: Int): File = File(dir, "track_$index")

    fun partFile(dir: File, index: Int): File = File(dir, "track_$index.part")

    fun writeManifest(dir: File, trackUrls: List<String>, totalSize: Long) {
        val temporary = File(dir, "$MANIFEST.tmp")
        val contents = buildString {
            append("total=").append(totalSize).append('\n')
            append("count=").append(trackUrls.size).append('\n')
            for (url in trackUrls) {
                // An empty index makes the manifest unreadable if a URL is malformed.
                append("track=").append(trackIndex(url)?.toString().orEmpty()).append('\n')
            }
        }
        temporary.writeText(contents)
        Files.move(
            temporary.toPath(),
            File(dir, MANIFEST).toPath(),
            StandardCopyOption.ATOMIC_MOVE,
            StandardCopyOption.REPLACE_EXISTING,
        )
    }

    data class Manifest(val totalSize: Long, val indices: List<Int>)

    fun readManifest(dir: File): Manifest? {
        val lines = try {
            File(dir, MANIFEST).readLines()
        } catch (_: IOException) {
            return null
        }

        if (lines.size < 2 || !lines[0].startsWith("total=") || !lines[1].startsWith("count=")) {
            return null
        }
        val totalSize = lines[0].removePrefix("total=").toLongOrNull() ?: return null
        val count = lines[1].removePrefix("count=").toIntOrNull() ?: return null
        if (count != lines.size - 2) return null

        val indices = lines.drop(2).map { line ->
            if (!line.startsWith("track=")) return null
            val index = line.removePrefix("track=").toIntOrNull() ?: return null
            if (index < 0) return null
            index
        }
        return Manifest(totalSize, indices)
    }

    /** The folder was written for exactly this track list and total (else a fresh download wipes it). */
    fun matches(dir: File, trackUrls: List<String>, totalSize: Long): Boolean {
        val indices = trackUrls.map { trackIndex(it) ?: return false }
        return readManifest(dir) == Manifest(totalSize, indices)
    }

    fun isComplete(dir: File): Boolean {
        val manifest = readManifest(dir) ?: return false
        return manifest.indices.all { finalFile(dir, it).isFile }
    }

    fun localPaths(dir: File, trackUrls: List<String>, serverTotalSize: Long): List<String?> {
        val manifest = readManifest(dir)
        if (manifest == null || manifest.totalSize != serverTotalSize) {
            return List(trackUrls.size) { null }
        }

        val indices = manifest.indices.toSet()
        return trackUrls.map { url ->
            val index = trackIndex(url)
            if (index == null || index !in indices) {
                null
            } else {
                finalFile(dir, index).takeIf { it.isFile }?.absolutePath
            }
        }
    }

    fun deleteParts(dir: File): Int =
        dir.listFiles()?.count { it.name.endsWith(".part") && it.isFile && it.delete() } ?: 0
}

class MiscTrackDownloader(private val client: OkHttpClient) {
    sealed class Outcome {
        data class Completed(val bytes: Long) : Outcome()
        data class Stopped(val bytes: Long) : Outcome()
        data class Failed(val message: String, val bytes: Long) : Outcome()
    }

    suspend fun download(
        baseUrl: String,
        dir: File,
        trackUrls: List<String>,
        totalSize: Long,
        isStopped: () -> Boolean,
        onProgress: suspend (Long) -> Unit,
    ): Outcome {
        var bytes = 0L
        try {
            dir.mkdirs()
            MiscTrackFiles.writeManifest(dir, trackUrls, totalSize)

            bytes = trackUrls.mapNotNull(MiscTrackFiles::trackIndex)
                .sumOf { MiscTrackFiles.finalFile(dir, it).takeIf { file -> file.isFile }?.length() ?: 0L }
            var lastProgress = bytes
            val buffer = ByteArray(64 * 1024)
            val base = baseUrl.trimEnd('/')

            for (url in trackUrls) {
                val index = MiscTrackFiles.trackIndex(url)
                    ?: return Outcome.Failed("Bad track url $url", bytes)
                val final = MiscTrackFiles.finalFile(dir, index)
                if (final.exists()) continue
                // Codex: stop before a new .part exists, so a delete right after a cancel leaves none.
                if (isStopped()) return Outcome.Stopped(bytes)

                val part = MiscTrackFiles.partFile(dir, index)
                var existing = if (part.exists()) part.length() else 0L
                val request = Request.Builder().url(base + url).get()
                if (existing > 0L) {
                    request.header("Range", "bytes=$existing-")
                }

                client.newCall(request.build()).execute().use { response ->
                    // A .part already holding the whole track (stopped between its last write and
                    // the rename): the server answers 416 for a range past the end. Finish it.
                    if (response.code == 416 && existing > 0L) {
                        // Only when the server's length ("bytes */N") is exactly what we hold;
                        // a track that changed size starts over.
                        val serverLength = response.header("Content-Range")
                            ?.substringAfter("*/", "")?.trim()?.toLongOrNull()
                        if (serverLength != existing) {
                            part.delete()
                            return Outcome.Failed("Track $index changed on the server; it will start over", bytes)
                        }
                        bytes += existing
                        return@use
                    }
                    if (!response.isSuccessful) {
                        return Outcome.Failed("HTTP ${response.code}", bytes)
                    }
                    if (isStopped()) return Outcome.Stopped(bytes)
                    if (response.code != 206) existing = 0L

                    val input = response.body?.byteStream() ?: throw IOException("Missing response body")
                    FileOutputStream(part, existing > 0L).use { output ->  // after the stop check above
                        bytes += existing
                        while (true) {
                            val count = input.read(buffer)
                            if (count == -1) break
                            output.write(buffer, 0, count)
                            bytes += count

                            if (isStopped()) {
                                output.flush()
                                return Outcome.Stopped(bytes)
                            }
                            if (bytes - lastProgress >= 1024L * 1024L) {
                                onProgress(bytes)
                                lastProgress = bytes
                            }
                        }
                    }
                }

                if (!part.renameTo(final)) {
                    return Outcome.Failed("Could not finish track $index", bytes)
                }
            }

            onProgress(bytes)
            return Outcome.Completed(bytes)
        } catch (e: CancellationException) {
            throw e
        } catch (e: IOException) {
            return Outcome.Failed(e.message ?: "Network error", bytes)
        }
    }
}
