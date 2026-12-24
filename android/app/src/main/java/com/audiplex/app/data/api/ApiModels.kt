package com.audiplex.app.data.api

import com.squareup.moshi.Json
import com.squareup.moshi.JsonClass

// #3714: a bed the sleep button can fade into (default first).
@JsonClass(generateAdapter = true)
data class SleepBed(
    val id: Int,
    val title: String,
    @Json(name = "stream_url") val streamUrl: String
)

// ----- Auth -----

@JsonClass(generateAdapter = true)
data class LoginRequest(
    val username: String,
    val password: String
)

@JsonClass(generateAdapter = true)
data class RegisterRequest(
    val username: String,
    val password: String,
    @Json(name = "display_name") val displayName: String? = null
)

@JsonClass(generateAdapter = true)
data class UserInfo(
    val id: Int,
    val username: String,
    @Json(name = "display_name") val displayName: String?,
    @Json(name = "is_admin") val isAdmin: Boolean
)

/** #5485: GET /api/files/{kind}/{id}, admin only. An album has a folder and no file name. */
@JsonClass(generateAdapter = true)
data class FileInfo(
    val folder: String,
    @Json(name = "file_name") val fileName: String?
)

@JsonClass(generateAdapter = true)
data class LoginResponse(
    val token: String,
    val user: UserInfo
)

// ----- Library -----

@JsonClass(generateAdapter = true)
data class BookSummary(
    val id: Int,
    val title: String,
    val author: String?,
    val narrator: String?,
    val series: String?,
    @Json(name = "series_sequence") val seriesSequence: String?,
    @Json(name = "duration_seconds") val durationSeconds: Double,
    @Json(name = "has_cover") val hasCover: Boolean,
    @Json(name = "added_at") val addedAt: String,
    val category: String? = null,
    val shelf: String? = null,  // #7333 'pantheon' = the Pantheon shelf; null/'books' = Audiobooks
    val collection: String? = null,  // #7333 its group on that shelf (D&D, Monthly Essays, ...)
)

/** #8514: what a library search found on one shelf. [total] counts every match; [books] holds the first ones. */
@JsonClass(generateAdapter = true)
data class ShelfHits(val shelf: String, val label: String, val total: Int, val books: List<BookSummary>)

@JsonClass(generateAdapter = true)
data class ChapterSchema(
    val index: Int,
    val title: String,
    @Json(name = "start_seconds") val startSeconds: Double,
    @Json(name = "end_seconds") val endSeconds: Double?
)

@JsonClass(generateAdapter = true)
data class BookDetail(
    val id: Int,
    val title: String,
    val author: String?,
    val narrator: String?,
    val series: String?,
    @Json(name = "series_sequence") val seriesSequence: String?,
    @Json(name = "duration_seconds") val durationSeconds: Double,
    @Json(name = "has_cover") val hasCover: Boolean,
    @Json(name = "added_at") val addedAt: String,
    @Json(name = "file_size") val fileSize: Long,
    val chapters: List<ChapterSchema> = emptyList(),
    val category: String? = null,
    @Json(name = "track_urls") val trackUrls: List<String> = emptyList(),
    // #4217: the moov index byte range, for the resume prefetch; null = unknown.
    @Json(name = "moov_offset") val moovOffset: Long? = null,
    @Json(name = "moov_size") val moovSize: Long? = null,
    val shelf: String? = null  // #8513 'scrape' = a YouTube channel
)

@JsonClass(generateAdapter = true)
data class ProgressSchema(
    @Json(name = "book_id") val bookId: Int,
    @Json(name = "position_seconds") val positionSeconds: Double,
    @Json(name = "chapter_index") val chapterIndex: Int,
    @Json(name = "updated_at") val updatedAt: String,
    @Json(name = "is_finished") val isFinished: Boolean,
    // #8630: the server's clock as it answered; null from a server that doesn't say.
    @Json(name = "server_now") val serverNow: String? = null
)

@JsonClass(generateAdapter = true)
data class ProgressUpdate(
    @Json(name = "position_seconds") val positionSeconds: Double,
    @Json(name = "chapter_index") val chapterIndex: Int = 0,
    @Json(name = "is_finished") val isFinished: Boolean = false,
    // #7052 P3: when this position was sampled; the server refuses (409) one older than its row.
    // Null is omitted from the JSON.
    @Json(name = "client_updated_at") val clientUpdatedAt: String? = null,
    // #8630: true = the player really reached the end; without it the server refuses a "finished"
    // for a book saved far from its end. Null otherwise.
    @Json(name = "finish_confirmed") val finishConfirmed: Boolean? = null
)

@JsonClass(generateAdapter = true)
data class AuthorSchema(
    val name: String,
    @Json(name = "book_count") val bookCount: Int
)

@JsonClass(generateAdapter = true)
data class SeriesSchema(
    val name: String,
    @Json(name = "book_count") val bookCount: Int
)

@JsonClass(generateAdapter = true)
data class ScanResult(
    val added: Int,
    val updated: Int,
    val removed: Int,
    val errors: List<String>
)

@JsonClass(generateAdapter = true)
data class HealthResponse(
    val status: String
)

@JsonClass(generateAdapter = true)
data class AppVersionResponse(
    @Json(name = "versionCode") val versionCode: Int,
    @Json(name = "versionName") val versionName: String,
    @Json(name = "sizeBytes") val sizeBytes: Long,
    @Json(name = "mtime") val mtime: Long
)

// #4222: per-item playback gain; books may require a limiter.
@JsonClass(generateAdapter = true)
data class GainResponse(
    val kind: String,
    val id: Int,
    val lufs: Double?,
    @Json(name = "target_lufs") val targetLufs: Double,
    @Json(name = "gain_db") val gainDb: Double?,
    val mode: String,
    val ref: String? = null  // #5683 "album" | "track": what the gain was levelled against
)

// ----- Music Levels (#7109) -----

@JsonClass(generateAdapter = true)
data class MusicLevelsResponse(
    @Json(name = "normalize_music") val normalizeMusic: Boolean,
    @Json(name = "target_lufs") val targetLufs: Double,
    @Json(name = "fallback_lufs") val fallbackLufs: Double? = null,
    @Json(name = "max_boost_db") val maxBoostDb: Double = 0.0  // #4118: 0 = attenuate-only
)

// ----- Music -----

@JsonClass(generateAdapter = true)
data class MusicRoot(
    val path: String,
    val exists: Boolean
)

@JsonClass(generateAdapter = true)
data class MusicRootsResponse(
    val roots: List<MusicRoot> = emptyList()
)

@JsonClass(generateAdapter = true)
data class MusicRootsUpdate(
    val paths: List<String> = emptyList()
)

@JsonClass(generateAdapter = true)
data class GenreSchema(
    val name: String,
    @Json(name = "album_count") val albumCount: Int
)

@JsonClass(generateAdapter = true)
data class MusicArtistSchema(
    val id: Int,
    val name: String
)

@JsonClass(generateAdapter = true)
data class AlbumSummary(
    val id: Int,
    val title: String,
    @Json(name = "artist_id") val artistId: Int,
    @Json(name = "artist_name") val artistName: String?,
    val genre: String?,
    val year: Int?,
    @Json(name = "duration_seconds") val durationSeconds: Double,
    @Json(name = "track_count") val trackCount: Int,
    @Json(name = "has_cover") val hasCover: Boolean
)

@JsonClass(generateAdapter = true)
data class MusicArtistDetail(
    val id: Int,
    val name: String,
    val albums: List<AlbumSummary> = emptyList()
)

@JsonClass(generateAdapter = true)
data class TrackSchema(
    val id: Int,
    val title: String,
    @Json(name = "album_id") val albumId: Int,
    @Json(name = "artist_id") val artistId: Int,
    @Json(name = "artist_name") val artistName: String?,
    @Json(name = "disc_number") val discNumber: Int,
    @Json(name = "track_number") val trackNumber: Int,
    @Json(name = "duration_seconds") val durationSeconds: Double,
    @Json(name = "loudness_lufs") val loudnessLufs: Double? = null,  // #7109: EBU R128 integrated loudness for per-track gain
    // #6995/#5993: the stream-cache key, so a swapped file or a new end trim is never played stale
    @Json(name = "file_size") val fileSize: Long? = null,
    @Json(name = "end_trim_seconds") val endTrimSeconds: Double? = null,
    @Json(name = "tail_kind") val tailKind: String? = null  // #4921: 'cliff' = stops dead; a DJ-queued one fades out
)

@JsonClass(generateAdapter = true)
data class AlbumDetail(
    val id: Int,
    val title: String,
    @Json(name = "artist_id") val artistId: Int,
    @Json(name = "artist_name") val artistName: String?,
    val genre: String?,
    val year: Int?,
    @Json(name = "duration_seconds") val durationSeconds: Double,
    @Json(name = "track_count") val trackCount: Int,
    @Json(name = "has_cover") val hasCover: Boolean,
    val tracks: List<TrackSchema> = emptyList()
)

@JsonClass(generateAdapter = true)
data class PlaylistSummary(
    val id: Int,
    val name: String,
    @Json(name = "track_count") val trackCount: Int = 0
)

/** #7082: one source (lane) of a saved DJ set; only the label is shown. */
@JsonClass(generateAdapter = true)
data class MixSetSource(
    val kind: String? = null,
    val label: String? = null,
    val query: String? = null,
    val turns: Int? = null,  // #6730 songs this lane gets per round (1-5)
    val ids: List<Int>? = null  // kind "tracks": the picked songs
) {
    /** The lane's name, worked out the way the server does (label, else the folder's last part, else the kind). */
    fun laneLabel(): String {
        if (!label.isNullOrEmpty()) return label
        val last = query.orEmpty().trimEnd('/', (92).toChar()).replace("\\", "/").substringAfterLast('/')
        return last.ifEmpty { kind ?: "source" }
    }

    /** What the lane is, in plain words. */
    fun laneWhat(): String = when (kind) {
        "bucket" -> "bucket"
        "folder" -> "folder · ${query.orEmpty().trimEnd('/', (92).toChar()).replace("\\", "/").substringAfterLast('/')}"
        "folder_match" -> "folders matching \"$query\""
        "tracks" -> "${ids?.size ?: query.orEmpty().split(",").count { it.isNotBlank() }} picked songs"
        else -> kind ?: "source"
    }
}

/** #7295 B: PATCH api/playback/mix-specs/{name}; only the fields set are sent. */
@JsonClass(generateAdapter = true)
data class MixSetPatch(
    @Json(name = "lane_turns") val laneTurns: Map<String, Int>? = null,
    @Json(name = "remove_sources") val removeSources: List<String>? = null,
    @Json(name = "add_sources") val addSources: List<MixSetSource>? = null,
    @Json(name = "remove_exact") val removeExact: List<MixSetSource>? = null  // #7295 review: one lane, all fields
)

@JsonClass(generateAdapter = true)
data class MixSetPatched(val sources: List<MixSetSource> = emptyList())

/** #7295 B: POST api/playback/mix-specs (creates, or replaces one of the same name). */
@JsonClass(generateAdapter = true)
data class MixSetCreate(
    val name: String,
    @Json(name = "request_text") val requestText: String = "",
    val sources: List<MixSetSource>,
    @Json(name = "create_only") val createOnly: Boolean = true  // #7295 review: 409 instead of replacing a set
)

/** #7082: a saved DJ set (GET api/playback/mix-specs) for the Music app's Sets tab. */
@JsonClass(generateAdapter = true)
data class MixSetSummary(
    val name: String,
    @Json(name = "request_text") val requestText: String? = null,
    val sources: List<MixSetSource> = emptyList()
)

/** #7082: POST api/playback/mix-specs/{name}/start result; [message] names skipped lanes in plain words. */
@JsonClass(generateAdapter = true)
data class MixSetStarted(
    val started: Boolean = false,
    val name: String = "",
    val count: Int = 0,
    val skipped: List<String> = emptyList(),
    val message: String = ""
)

/** #7295: a DJ bucket (GET api/dj/buckets): a themed song pool the DJ sets draw from. */
@JsonClass(generateAdapter = true)
data class BucketSummary(
    val name: String,
    val description: String? = null,
    @Json(name = "track_count") val trackCount: Int = 0
)

@JsonClass(generateAdapter = true)
data class BucketCreateBody(val name: String, val description: String = "")

@JsonClass(generateAdapter = true)
data class BucketDescriptionBody(val description: String)

@JsonClass(generateAdapter = true)
data class BucketTracksBody(@Json(name = "track_ids") val trackIds: List<Int>)

/** POST api/dj/buckets/{name}/tracks result. */
@JsonClass(generateAdapter = true)
data class BucketAddResult(
    val name: String = "",
    val added: Int = 0,
    @Json(name = "skipped_duplicates") val skippedDuplicates: Int = 0,
    @Json(name = "track_count") val trackCount: Int = 0
)

/** One song of a bucket; a song gone from the library has [missing] true and no album/artist ids. */
@JsonClass(generateAdapter = true)
data class BucketTrackRow(
    @Json(name = "track_id") val trackId: Int,
    val title: String = "",
    @Json(name = "artist_name") val artistName: String? = null,
    @Json(name = "album_id") val albumId: Int? = null,
    @Json(name = "artist_id") val artistId: Int? = null,
    @Json(name = "disc_number") val discNumber: Int = 1,
    @Json(name = "track_number") val trackNumber: Int = 1,
    @Json(name = "duration_seconds") val durationSeconds: Double = 0.0,
    @Json(name = "loudness_lufs") val loudnessLufs: Double? = null,
    @Json(name = "file_size") val fileSize: Long? = null,
    @Json(name = "end_trim_seconds") val endTrimSeconds: Double? = null,
    @Json(name = "tail_kind") val tailKind: String? = null,  // #4921
    val missing: Boolean = false
) {
    /** What the player needs, or null for a song that is no longer in the library. */
    fun toTrackSchema(): TrackSchema? {
        if (missing || albumId == null || artistId == null) return null
        return TrackSchema(
            id = trackId, title = title, albumId = albumId, artistId = artistId,
            artistName = artistName, discNumber = discNumber, trackNumber = trackNumber,
            durationSeconds = durationSeconds, loudnessLufs = loudnessLufs,
            fileSize = fileSize, endTrimSeconds = endTrimSeconds, tailKind = tailKind  // #4921
        )
    }
}

@JsonClass(generateAdapter = true)
data class BucketDetail(
    val name: String,
    val description: String? = null,
    val tracks: List<BucketTrackRow> = emptyList()
)

/** #7295 D: GET api/music/search (the songs part; the Songs tab shows only those). */
@JsonClass(generateAdapter = true)
data class MusicSearchResults(val tracks: List<TrackSchema> = emptyList())

@JsonClass(generateAdapter = true)
data class PlaylistDetail(
    val id: Int,
    val name: String,
    @Json(name = "track_count") val trackCount: Int = 0,
    val tracks: List<TrackSchema> = emptyList()
)

/** #5867: the same tracks, ordered so versions of one song stay apart. Request and response share the shape. */
@JsonClass(generateAdapter = true)
data class ShuffleOrder(@Json(name = "track_ids") val trackIds: List<Int>)

@JsonClass(generateAdapter = true)
data class PlayStatEvent(
    @Json(name = "track_id") val trackId: Int,
    val event: String,
    @Json(name = "played_seconds") val playedSeconds: Double = 0.0
)

@JsonClass(generateAdapter = true)
data class PlayStatSchema(
    val id: Int,
    @Json(name = "track_id") val trackId: Int,
    val event: String,
    @Json(name = "played_seconds") val playedSeconds: Double,
    val timestamp: String
)

@JsonClass(generateAdapter = true)
data class FavoriteCreate(
    @Json(name = "entity_type") val entityType: String,
    @Json(name = "entity_key") val entityKey: String
)

@JsonClass(generateAdapter = true)
data class TrackRatingCreate(
    // #6117: send `stars` (halves). `rating` is what builds before 1.0.51 sent.
    val rating: Int? = null,
    val stars: Double? = null,
    val note: String = "",
)

@JsonClass(generateAdapter = true)
data class TrackRatingSchema(
    val id: Int,
    @Json(name = "track_id") val trackId: Int,
    val rating: Int,  // whole star, for old builds
    val stars: Double? = null,  // #6117: exact, halves included
    val note: String,
    @Json(name = "updated_at") val updatedAt: String,
)

@JsonClass(generateAdapter = true)
data class FavoriteSchema(
    val id: Int,
    @Json(name = "entity_type") val entityType: String,
    @Json(name = "entity_key") val entityKey: String,
    @Json(name = "created_at") val createdAt: String
)

@JsonClass(generateAdapter = true)
data class PlaylistCreate(
    val name: String,
    @Json(name = "track_ids") val trackIds: List<Int> = emptyList()
)

/** #7295 C: PUT api/music/playlists/{id}; a field left null stays as it is. */
@JsonClass(generateAdapter = true)
data class PlaylistUpdate(
    val name: String? = null,
    @Json(name = "track_ids") val trackIds: List<Int>? = null
)

@JsonClass(generateAdapter = true)
data class PlaylistAppend(
    @Json(name = "track_ids") val trackIds: List<Int>
)

@JsonClass(generateAdapter = true)
data class SkipSuspectSchema(
    val track: TrackSchema,
    @Json(name = "early_skip_count") val earlySkipCount: Int,
    @Json(name = "total_starts") val totalStarts: Int
)

@JsonClass(generateAdapter = true)
data class FolderNode(
    val name: String,
    val path: String,
    @Json(name = "album_count") val albumCount: Int,
    @Json(name = "track_count") val trackCount: Int
)

@JsonClass(generateAdapter = true)
data class FolderListing(
    val path: String? = null,
    val parent: String? = null,
    val folders: List<FolderNode> = emptyList(),
    val albums: List<AlbumSummary> = emptyList()
)

// ----- DJ playback command bus (remote control) -----

@JsonClass(generateAdapter = true)
data class DjCommandPayload(
    // 'play_now'/'queue'/'play_next' carry track_ids; 'reorder' carries indices.
    @Json(name = "track_ids") val trackIds: List<Int>? = null,
    @Json(name = "from_index") val fromIndex: Int? = null,
    @Json(name = "to_index") val toIndex: Int? = null,
    // 'seek' carries position_ms; 'volume' carries volume (0.0-1.0).
    @Json(name = "position_ms") val positionMs: Long? = null,
    val volume: Float? = null,
    // 'play_stream' carries an external HTTP audio stream URL + display title.
    val url: String? = null,
    val title: String? = null,
    // 'announce' carries a synthesized DJ voice-break clip (item #431).
    // clipId is an epoch-ms id, so it must be a Long — it does NOT fit in Int.
    @Json(name = "clip_id") val clipId: Long? = null,
    @Json(name = "clip_url") val clipUrl: String? = null,
    @Json(name = "duration_seconds") val durationSeconds: Double? = null,
    // 'next' (play after the current track) or 'now' (interrupt).
    val mode: String? = null,
    // #5836: 'announce' then="pause" = stop when the clip ends (the outro); fade_ms is the
    // fade used only if the next song has already started.
    val then: String? = null,
    @Json(name = "fade_ms") val fadeMs: Long? = null,
    // #5695 'overlay_clip': the clip plays OVER [for_track_id] from start_at_ms into it (the
    // phone's own position), the music ducked to duck_to of its level. Uses clip_id/clip_url/duration_seconds too.
    @Json(name = "for_track_id") val forTrackId: Int? = null,
    @Json(name = "start_at_ms") val startAtMs: Long? = null,
    @Json(name = "duck_to") val duckTo: Float? = null,
    // 'sleep_timer' (#1728): fade the main player out after `minutes`, ramping
    // over the last `fade_seconds` of that.
    val minutes: Float? = null,
    @Json(name = "fade_seconds") val fadeSeconds: Int? = null,
    // 'sleep_timer' (#3367): when set, the bed layer ramps UP to this volume
    // (0.0-1.0) over the same fade window, so the book crossfades into the bed.
    @Json(name = "bed_fade_to") val bedFadeTo: Float? = null,
    // 'activate' (#2021 transfer handoff): resume playing, or hold paused.
    val playing: Boolean? = null,
    // 'play_book' (#3713): the audiobook to start; position_ms above is optional.
    @Json(name = "book_id") val bookId: Int? = null
)

@JsonClass(generateAdapter = true)
data class DjCommandDto(
    val id: Long,
    val type: String,
    val payload: DjCommandPayload? = null,
    @Json(name = "created_at") val createdAt: Double? = null,
    // >1 means the server never heard our ack for this command and is offering
    // it again. Delivery is at-least-once, so the client dedupes on id (#900).
    @Json(name = "delivery_count") val deliveryCount: Int = 1
)

/**
 * What we did with a command (#900 Phase 3a).
 *
 * `status` is "ok" when it was carried out, otherwise a short machine-readable
 * reason ("no_tracks", "bad_payload", "unknown_type", "error"). Reporting a
 * FAILURE matters as much as reporting success: on 2026-08-14 a command was
 * taken off the queue and silently dropped, and nothing anywhere could tell
 * that apart from one still in flight.
 */
@JsonClass(generateAdapter = true)
data class DjCommandAckDto(
    val status: String,
    val detail: String = ""
)

@JsonClass(generateAdapter = true)
data class NowPlayingTrackDto(
    val id: Int,
    val title: String?,
    val artist: String?
)

@JsonClass(generateAdapter = true)
data class QueueTrackDto(
    val index: Int,
    val id: Int,
    val title: String?,
    val artist: String?
)

/**
 * A diagnostic shipped up to the server (#2961). The phone isn't reachable over
 * adb from the server host, so a playback error or a process death is invisible
 * unless the app reports it itself.
 */
@JsonClass(generateAdapter = true)
data class ClientLogDto(
    val level: String,
    val event: String,
    val message: String = "",
    val detail: Map<String, String> = emptyMap(),
    val at: Double? = null
)

@JsonClass(generateAdapter = true)
data class PlaybackStateDto(
    val playing: Boolean,
    val track: NowPlayingTrackDto?,
    @Json(name = "position_ms") val positionMs: Long,
    @Json(name = "duration_ms") val durationMs: Long,
    @Json(name = "queue_length") val queueLength: Int,
    @Json(name = "queue_index") val queueIndex: Int,
    val queue: List<QueueTrackDto> = emptyList(),
    val volume: Float? = null,
    @Json(name = "app_version_name") val appVersionName: String = "",
    @Json(name = "app_version_code") val appVersionCode: Int = 0,
    // #3601: "dj" or "manual" — lets the server-side resume snapshot say who
    // built the queue, so only DJ queues come back on their own after a kill.
    @Json(name = "queue_origin") val queueOrigin: String? = null,
    // #3713: the audiobook playing, if any, so the DJ can confirm a play_book
    // started (the PC reports the same shape). position_ms is book-global.
    val book: NowPlayingBookDto? = null
)

@JsonClass(generateAdapter = true)
data class NowPlayingBookDto(val id: Int, val title: String?)

/** The last music queue the server saw this phone play (#3601, GET api/playback/resume). */
@JsonClass(generateAdapter = true)
data class ResumeSnapshotDto(
    @Json(name = "track_ids") val trackIds: List<Int> = emptyList(),
    val index: Int = 0,
    @Json(name = "position_ms") val positionMs: Long = 0L,
    val origin: String? = null,
    @Json(name = "age_seconds") val ageSeconds: Double = 0.0
)
