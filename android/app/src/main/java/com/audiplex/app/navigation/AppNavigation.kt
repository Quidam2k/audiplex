package com.audiplex.app.navigation

import android.net.Uri
import androidx.compose.runtime.Composable
import androidx.navigation.NavController
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.navArgument
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.LaunchedEffect
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.ui.auth.LoginScreen
import com.audiplex.app.ui.auth.LoginViewModel
import com.audiplex.app.ui.detail.BookDetailScreen
import com.audiplex.app.ui.downloads.DownloadsScreen
import com.audiplex.app.ui.library.LibraryScreen
import com.audiplex.app.ui.music.AlbumDetailScreen
import com.audiplex.app.ui.music.AlbumsScreen
import com.audiplex.app.ui.music.BucketDetailScreen
import com.audiplex.app.ui.music.SetEditorScreen
import com.audiplex.app.ui.music.ArtistDetailScreen
import com.audiplex.app.ui.music.LikelySkipsScreen
import com.audiplex.app.ui.music.MostPlayedScreen
import com.audiplex.app.ui.music.MusicScreen
import com.audiplex.app.ui.music.PlaylistDetailScreen
import com.audiplex.app.ui.music.RecentlyPlayedScreen
import com.audiplex.app.ui.music.ServerTrackList
import com.audiplex.app.ui.player.PlayerScreen
import com.audiplex.app.ui.settings.SettingsScreen

object Routes {
    const val LOGIN = "login"
    const val LIBRARY = "library"
    const val BOOK_DETAIL = "book/{bookId}"
    const val PLAYER = "player"
    const val SETTINGS = "settings"
    const val LEVELS = "levels"  // #7044
    const val DOWNLOADS = "downloads"

    const val PANTHEON_HOME = "pantheon"  // #7333 the third shelf: everything we've made

    const val MUSIC_HOME = "music"
    const val MUSIC_ARTIST = "music/artist/{artistId}"
    const val MUSIC_ALBUMS_FILTERED = "music/albums?genre={genre}&artistId={artistId}&title={title}"
    const val MUSIC_ALBUM = "music/album/{albumId}"
    const val MUSIC_PLAYLIST = "music/playlist/{playlistId}"
    const val MUSIC_BUCKET = "music/bucket/{bucketName}"  // #7295
    const val MUSIC_SET = "music/set/{setName}"  // #7295 B
    const val MUSIC_MOST_PLAYED = "music/most-played"
    const val MUSIC_LIKELY_SKIPS = "music/likely-skips"
    const val MUSIC_RECENTLY_PLAYED = "music/recently-played"
    const val MUSIC_RECENTLY_ADDED = "music/recently-added"  // #5336

    fun bookDetail(bookId: Int) = "book/$bookId"
    fun musicArtist(artistId: Int) = "music/artist/$artistId"
    fun musicAlbumsByGenre(genre: String) =
        "music/albums?genre=${Uri.encode(genre)}&artistId=&title=${Uri.encode(genre)}"
    fun musicAlbum(albumId: Int) = "music/album/$albumId"
    fun musicPlaylist(playlistId: Int) = "music/playlist/$playlistId"
    fun musicBucket(name: String) = "music/bucket/${Uri.encode(name)}"  // #7295
    fun musicSet(name: String) = "music/set/${Uri.encode(name)}"  // #7295 B
}

/**
 * #10702: open Now Playing without stacking a second copy. If a Player is already on the back stack,
 * everything above it is popped and that same Player is reused, so one back from it always returns
 * to the screen it was first opened from.
 */
fun NavController.openPlayer() = navigate(Routes.PLAYER) {
    popUpTo(Routes.PLAYER)
    launchSingleTop = true
}

/** #5396: Home is always Audiobooks > Books, with everything above it cleared. */
fun NavController.goHome() = navigate(Routes.LIBRARY) {
    popUpTo(graph.findStartDestination().id)
    launchSingleTop = true
}

@Composable
fun AppNavigation(navController: NavHostController) {
    val loginViewModel: LoginViewModel = hiltViewModel()
    val isLoggedIn by loginViewModel.isLoggedIn.collectAsState()

    LaunchedEffect(isLoggedIn) {
        if (isLoggedIn == false) {
            navController.navigate(Routes.LOGIN) {
                popUpTo(0) { inclusive = true }
            }
        }
    }

    NavHost(
        navController = navController,
        startDestination = Routes.LIBRARY
    ) {
        composable(Routes.LOGIN) {
            LoginScreen(
                onLoginSuccess = {
                    navController.navigate(Routes.LIBRARY) {
                        popUpTo(Routes.LOGIN) { inclusive = true }
                    }
                }
            )
        }

        composable(Routes.LIBRARY) {
            LibraryScreen(
                onBookClick = { bookId -> navController.navigate(Routes.bookDetail(bookId)) },
                onSettingsClick = { navController.navigate(Routes.SETTINGS) },
                onPlayerClick = { navController.openPlayer() },
                onDownloadsClick = { navController.navigate(Routes.DOWNLOADS) { launchSingleTop = true } },  // #7477
            )
        }

        composable(
            route = Routes.BOOK_DETAIL,
            arguments = listOf(navArgument("bookId") { type = NavType.IntType })
        ) { backStackEntry ->
            val bookId = backStackEntry.arguments?.getInt("bookId") ?: return@composable
            BookDetailScreen(
                bookId = bookId,
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(Routes.PLAYER) {
            PlayerScreen(
                onBack = { navController.popBackStack() }
            )
        }

        composable(Routes.SETTINGS) {
            SettingsScreen(
                onBack = { navController.popBackStack() },
                onDownloadsClick = { navController.navigate(Routes.DOWNLOADS) },
                onLevelsClick = { navController.navigate(Routes.LEVELS) { launchSingleTop = true } },  // #7044
                onLogout = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(0) { inclusive = true }
                    }
                }
            )
        }

        composable(Routes.LEVELS) {  // #7044
            com.audiplex.app.ui.settings.LevelsScreen(onBack = { navController.popBackStack() })  // #7044
        }  // #7044

        composable(Routes.DOWNLOADS) {
            DownloadsScreen(
                onBack = { navController.popBackStack() },
                onBookClick = { bookId -> navController.navigate(Routes.bookDetail(bookId)) },  // #7477
            )
        }

        composable(Routes.PANTHEON_HOME) {  // #7333
            com.audiplex.app.ui.pantheon.PantheonScreen(  // #7333
                onBookClick = { bookId -> navController.navigate(Routes.bookDetail(bookId)) },  // #7333
                onPlayerClick = { navController.openPlayer() },  // #7333
            )  // #7333
        }  // #7333

        composable(Routes.MUSIC_HOME) {
            MusicScreen(
                onGenreClick = { genre -> navController.navigate(Routes.musicAlbumsByGenre(genre)) },
                onArtistClick = { artistId -> navController.navigate(Routes.musicArtist(artistId)) },
                onAlbumClick = { albumId -> navController.navigate(Routes.musicAlbum(albumId)) },
                onPlaylistClick = { playlistId -> navController.navigate(Routes.musicPlaylist(playlistId)) },
                onBucketClick = { name -> navController.navigate(Routes.musicBucket(name)) },  // #7295
                onEditSet = { name -> navController.navigate(Routes.musicSet(name)) },  // #7295 B
                onMostPlayedClick = { navController.navigate(Routes.MUSIC_MOST_PLAYED) },
                onLikelySkipsClick = { navController.navigate(Routes.MUSIC_LIKELY_SKIPS) },
                onRecentlyPlayedClick = { navController.navigate(Routes.MUSIC_RECENTLY_PLAYED) },
                onRecentlyAddedClick = { navController.navigate(Routes.MUSIC_RECENTLY_ADDED) },  // #5336
                onPlayerClick = { navController.openPlayer() }  // #7528
            )
        }

        composable(Routes.MUSIC_MOST_PLAYED) {
            MostPlayedScreen(
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(Routes.MUSIC_RECENTLY_ADDED) {  // #5336
            MostPlayedScreen(
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() },
                which = ServerTrackList.RECENTLY_ADDED
            )
        }

        composable(Routes.MUSIC_LIKELY_SKIPS) {
            LikelySkipsScreen(
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(Routes.MUSIC_RECENTLY_PLAYED) {
            RecentlyPlayedScreen(
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(
            route = Routes.MUSIC_ALBUMS_FILTERED,
            arguments = listOf(
                navArgument("genre") { type = NavType.StringType; nullable = true; defaultValue = null },
                navArgument("artistId") { type = NavType.StringType; nullable = true; defaultValue = null },
                navArgument("title") { type = NavType.StringType; defaultValue = "Albums" }
            )
        ) { backStackEntry ->
            val args = backStackEntry.arguments
            val rawGenre = args?.getString("genre")
            val genre = rawGenre?.takeIf { it.isNotEmpty() }
            val rawArtist = args?.getString("artistId")
            val artistId = rawArtist?.takeIf { it.isNotEmpty() }?.toIntOrNull()
            val title = args?.getString("title") ?: "Albums"
            AlbumsScreen(
                genre = genre,
                artistId = artistId,
                title = title,
                onBack = { navController.popBackStack() },
                onAlbumClick = { albumId -> navController.navigate(Routes.musicAlbum(albumId)) },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(
            route = Routes.MUSIC_ARTIST,
            arguments = listOf(navArgument("artistId") { type = NavType.IntType })
        ) { backStackEntry ->
            val artistId = backStackEntry.arguments?.getInt("artistId") ?: return@composable
            ArtistDetailScreen(
                artistId = artistId,
                onBack = { navController.popBackStack() },
                onAlbumClick = { albumId -> navController.navigate(Routes.musicAlbum(albumId)) },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(
            route = Routes.MUSIC_ALBUM,
            arguments = listOf(navArgument("albumId") { type = NavType.IntType })
        ) { backStackEntry ->
            val albumId = backStackEntry.arguments?.getInt("albumId") ?: return@composable
            AlbumDetailScreen(
                albumId = albumId,
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(
            route = Routes.MUSIC_SET,  // #7295 B
            arguments = listOf(navArgument("setName") { type = NavType.StringType })
        ) { backStackEntry ->
            val setName = backStackEntry.arguments?.getString("setName") ?: return@composable
            SetEditorScreen(name = setName, onBack = { navController.popBackStack() })
        }

        composable(
            route = Routes.MUSIC_BUCKET,  // #7295
            arguments = listOf(navArgument("bucketName") { type = NavType.StringType })
        ) { backStackEntry ->
            val bucketName = backStackEntry.arguments?.getString("bucketName") ?: return@composable
            BucketDetailScreen(
                name = bucketName,
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }

        composable(
            route = Routes.MUSIC_PLAYLIST,
            arguments = listOf(navArgument("playlistId") { type = NavType.IntType })
        ) { backStackEntry ->
            val playlistId = backStackEntry.arguments?.getInt("playlistId") ?: return@composable
            PlaylistDetailScreen(
                playlistId = playlistId,
                onBack = { navController.popBackStack() },
                onPlayerClick = { navController.openPlayer() }
            )
        }
    }
}
