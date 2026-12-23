package com.audiplex.app.data.api

import okhttp3.ResponseBody
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.HTTP
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.Streaming

interface AudiplexApi {

    // ----- Auth -----

    @POST("api/auth/login")
    suspend fun login(@Body body: LoginRequest): LoginResponse

    @POST("api/auth/register")
    suspend fun register(@Body body: RegisterRequest): LoginResponse

    @GET("api/auth/me")
    suspend fun me(): UserInfo

    // ----- General -----

    @GET("api/health")
    suspend fun health(): HealthResponse

    @GET("api/app/version")
    suspend fun getAppVersion(): AppVersionResponse

    @Streaming
    @GET("api/app/download")
    suspend fun downloadApk(): Response<ResponseBody>

    @GET("api/library/books")
    suspend fun getBooks(
        @Query("author") author: String? = null,
        @Query("series") series: String? = null,
        @Query("category") category: String? = null,
        @Query("shelf") shelf: String? = null,  // #7333 'pantheon' | 'books'; older servers ignore it
    ): List<BookSummary>

    @GET("api/library/search")  // #8514 every shelf this account may see, grouped
    suspend fun searchLibrary(@Query("q") q: String, @Query("limit") limit: Int = 30): List<ShelfHits>

    @GET("api/library/books/{id}")
    suspend fun getBook(@Path("id") id: Int): BookDetail

    @GET("api/library/sleep-beds")
    suspend fun getSleepBeds(): List<SleepBed>  // #3714

    @GET("api/library/authors")
    suspend fun getAuthors(
        @Query("category") category: String? = null,
        @Query("shelf") shelf: String? = null,  // #7333
    ): List<AuthorSchema>

    @GET("api/library/series")
    suspend fun getSeries(
        @Query("category") category: String? = null,
        @Query("shelf") shelf: String? = null,  // #7333
    ): List<SeriesSchema>

    @POST("api/library/scan")
    suspend fun scanLibrary(): ScanResult

    @GET("api/files/{kind}/{id}") // #5485: admin only; 403 for anyone else
    suspend fun getFileInfo(@Path("kind") kind: String, @Path("id") id: Int): FileInfo

    @POST("api/library/scan/meditations") // #9295: any user, meditation family only
    suspend fun scanMeditations(): ScanResult

    @GET("api/progress")
    suspend fun getAllProgress(): List<ProgressSchema>

    @GET("api/progress/{bookId}")
    suspend fun getProgress(@Path("bookId") bookId: Int): ProgressSchema

    @PUT("api/progress/{bookId}")
    suspend fun updateProgress(
        @Path("bookId") bookId: Int,
        @Body update: ProgressUpdate
    ): ProgressSchema

    // ----- Music -----

    @GET("api/music/genres")
    suspend fun getGenres(): List<GenreSchema>

    @GET("api/music/artists")
    suspend fun getMusicArtists(): List<MusicArtistSchema>

    @GET("api/music/artists/{id}")
    suspend fun getArtist(@Path("id") id: Int): MusicArtistDetail

    @GET("api/music/artists/{id}/tracks")
    suspend fun getArtistTracks(@Path("id") id: Int): List<TrackSchema>

    @GET("api/music/albums")
    suspend fun getAlbums(
        @Query("genre") genre: String? = null,
        @Query("artist_id") artistId: Int? = null
    ): List<AlbumSummary>

    @GET("api/music/albums/{id}")
    suspend fun getAlbum(@Path("id") id: Int): AlbumDetail

    @GET("api/music/tracks/{id}")
    suspend fun getTrack(@Path("id") id: Int): TrackSchema

    /** #6999: fresh rows for many ids at once (comma-separated, at most 200), in the order asked. */
    @GET("api/music/tracks")
    suspend fun getTracks(@Query("ids") ids: String): List<TrackSchema>

    @GET("api/music/search")  // #7295 D whole-library song search, like the desktop's search box
    suspend fun searchMusic(@Query("q") q: String, @Query("limit") limit: Int = 50): MusicSearchResults

    @GET("api/music/levels")  // #7109: get music loudness normalization settings
    suspend fun getMusicLevels(): MusicLevelsResponse

    @GET("api/music/genres/{name}/tracks")
    suspend fun getGenreTracks(@Path("name") name: String): List<TrackSchema>

    @GET("api/music/roots")
    suspend fun getMusicRoots(): MusicRootsResponse

    @PUT("api/music/roots")
    suspend fun setMusicRoots(@Body body: MusicRootsUpdate): MusicRootsResponse

    @GET("api/music/folders")
    suspend fun getFolders(@Query("path") path: String? = null): FolderListing

    @GET("api/music/folders/tracks")
    suspend fun getFolderTracks(@Query("path") path: String): List<TrackSchema>

    @GET("api/music/playlists")
    suspend fun getPlaylists(): List<PlaylistSummary>

    @PUT("api/music/playlists/{id}")  // #7295 C rename / reorder / remove a song
    suspend fun updatePlaylist(@Path("id") id: Int, @Body body: PlaylistUpdate): PlaylistDetail

    @DELETE("api/music/playlists/{id}")
    suspend fun deletePlaylist(@Path("id") id: Int): Response<ResponseBody>

    @GET("api/music/playlists/{id}")
    suspend fun getPlaylist(@Path("id") id: Int): PlaylistDetail

    // #7295 DJ buckets (the phone's Buckets tab and "Add to bucket")
    @GET("api/dj/buckets")
    suspend fun getBuckets(): List<BucketSummary>

    @POST("api/dj/buckets")
    suspend fun createBucket(@Body body: BucketCreateBody): Response<BucketSummary>

    @GET("api/dj/buckets/{name}")
    suspend fun getBucket(@Path("name") name: String): BucketDetail

    @POST("api/dj/buckets/{name}/tracks")
    suspend fun addToBucket(@Path("name") name: String, @Body body: BucketTracksBody): BucketAddResult

    @HTTP(method = "DELETE", path = "api/dj/buckets/{name}/tracks", hasBody = true)
    suspend fun removeFromBucket(@Path("name") name: String, @Body body: BucketTracksBody): Response<ResponseBody>

    @PUT("api/dj/buckets/{name}")
    suspend fun describeBucket(@Path("name") name: String, @Body body: BucketDescriptionBody): Response<ResponseBody>

    @DELETE("api/dj/buckets/{name}")
    suspend fun deleteBucket(@Path("name") name: String): Response<ResponseBody>

    @GET("api/playback/mix-specs")  // #7082 the Sets tab lists saved DJ sets
    suspend fun getMixSets(): List<MixSetSummary>

    @GET("api/playback/mix-specs/{name}")  // #7295 B
    suspend fun getMixSet(@Path("name") name: String): MixSetSummary

    @POST("api/playback/mix-specs")
    suspend fun createMixSet(@Body body: MixSetCreate): Response<ResponseBody>

    @retrofit2.http.PATCH("api/playback/mix-specs/{name}")
    suspend fun patchMixSet(@Path("name") name: String, @Body body: MixSetPatch): Response<MixSetPatched>

    @POST("api/playback/mix-specs/{name}/start")  // #7082 start a saved set like a playlist
    suspend fun startMixSet(@Path("name") name: String): Response<MixSetStarted>

    @GET("api/playback/public-mode")  // #5697 a skip fades only while public DJ mode is live
    suspend fun getPublicMode(): Map<String, Boolean>

    @POST("api/playback/pool/removed")  // #5684 a swiped-out song stays out of this DJ set
    suspend fun poolRemoved(@Body body: Map<String, Int>): Response<ResponseBody>

    @POST("api/music/playlists")
    suspend fun createPlaylist(@Body body: PlaylistCreate): PlaylistDetail

    @POST("api/music/playlists/{id}/tracks")
    suspend fun appendToPlaylist(
        @Path("id") id: Int,
        @Body body: PlaylistAppend
    ): PlaylistDetail

    @POST("api/music/shuffle-order")  // #5867 same tracks, versions of one song kept apart
    suspend fun shuffleOrder(@Body body: ShuffleOrder): ShuffleOrder

    @POST("api/music/stats")
    suspend fun postPlayStat(@Body event: PlayStatEvent): PlayStatSchema

    @GET("api/music/ratings")
    suspend fun getTrackRatings(): List<TrackRatingSchema>

    @PUT("api/music/tracks/{id}/rating")
    suspend fun setTrackRating(
        @Path("id") trackId: Int,
        @Body body: TrackRatingCreate,
    ): TrackRatingSchema

    @DELETE("api/music/tracks/{id}/rating")
    suspend fun clearTrackRating(@Path("id") trackId: Int): Map<String, Int>

    @GET("api/music/favorites")
    suspend fun getFavorites(
        @Query("entity_type") entityType: String? = null
    ): List<FavoriteSchema>

    @POST("api/music/favorites")
    suspend fun addFavorite(@Body body: FavoriteCreate): FavoriteSchema

    @DELETE("api/music/favorites/{type}/{key}")
    suspend fun deleteFavorite(
        @Path("type") type: String,
        @Path("key") key: String
    ): Map<String, Int>

    @GET("api/music/most-played")
    suspend fun getMostPlayed(@Query("limit") limit: Int = 50): List<TrackSchema>

    // #5336: newest tracks in the library, clips left out.
    @GET("api/music/recently-added")
    suspend fun getRecentlyAdded(@Query("limit") limit: Int = 100): List<TrackSchema>

    @GET("api/music/likely-skips")
    suspend fun getLikelySkips(
        @Query("limit") limit: Int = 25,
        @Query("min_skips") minSkips: Int = 2
    ): List<SkipSuspectSchema>

    // #4222: audiobook gain, including boosts that need a limiter.
    @GET("api/playback/gain/{kind}/{id}")
    suspend fun getGain(@Path("kind") kind: String, @Path("id") id: Int,
                        @Query("album") album: Boolean = false): GainResponse  // #5683 album gain

    // ----- DJ playback command bus (remote control) -----

    /**
     * Long-poll for the next DJ command. The server blocks up to ~25s
     * (under our 30s read timeout) and returns HTTP 204 (empty body) on
     * timeout — the caller re-issues. Returns the command on 200.
     */
    @GET("api/playback/command/next")
    suspend fun getNextPlaybackCommand(): Response<DjCommandDto>

    /**
     * Tell the server what we did with a command.
     *
     * This is what stops redelivery, and what lets the DJ say "the device
     * acked" instead of "queued, hopefully" (#900).
     */
    @POST("api/playback/command/{id}/ack")
    suspend fun ackPlaybackCommand(
        @Path("id") id: Long,
        @Body ack: DjCommandAckDto,
    ): Response<Unit>

    /** Report current now-playing state up to the server for the agent to read. */
    @POST("api/playback/state")
    suspend fun postPlaybackState(@Body state: PlaybackStateDto): PlaybackStateDto

    /** #3601: the last music queue the server saw, to restore after an app kill. */
    @GET("api/playback/resume")
    suspend fun getResume(): ResumeSnapshotDto

    /** Ship a client-side diagnostic (playback error, process death) up. */
    @POST("api/playback/client-log")
    suspend fun postClientLog(@Body entry: ClientLogDto)

    /** #7052 P3: the export inventory for the Pantheon merge (raw JSON both ways). */
    @PUT("api/client/migration-inventory")
    suspend fun putMigrationInventory(@Body body: okhttp3.RequestBody): okhttp3.ResponseBody

    companion object {
        fun coverUrl(baseUrl: String, bookId: Int): String =
            "${baseUrl}api/library/books/$bookId/cover"

        fun streamUrl(baseUrl: String, bookId: Int): String =
            "${baseUrl}api/stream/$bookId"

        fun streamTrackUrl(baseUrl: String, bookId: Int, trackIndex: Int): String =
            "${baseUrl}api/stream/$bookId/track/$trackIndex"

        fun musicCoverUrl(baseUrl: String, albumId: Int): String =
            "${baseUrl}api/music/covers/album/$albumId"

        fun musicStreamUrl(baseUrl: String, trackId: Int): String =
            "${baseUrl}api/music/stream/track/$trackId"
    }
}
