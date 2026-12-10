package com.audiplex.app.navigation

import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.ViewModelStore
import androidx.navigation.NavDestination
import androidx.navigation.NavDestinationBuilder
import androidx.navigation.NavHostController
import androidx.navigation.Navigator
import androidx.navigation.createGraph
import androidx.navigation.get
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** #7759: taps on the side bar against a real NavController, not just the tap/switch tables. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = android.app.Application::class)
class SideTapNavTest {
    /** A destination with no UI and no transitions. */
    @Navigator.Name("plain")
    class PlainNavigator : Navigator<NavDestination>() {
        override fun createDestination() = NavDestination(this)
    }

    private class Host : LifecycleOwner {
        val registry = LifecycleRegistry.createUnsafe(this)
        override val lifecycle: Lifecycle get() = registry
    }

    private val host = Host()

    private fun controller(state: Lifecycle.State = Lifecycle.State.RESUMED): NavHostController {
        if (state != Lifecycle.State.INITIALIZED) host.registry.currentState = state
        val nav = NavHostController(RuntimeEnvironment.getApplication())
        nav.setLifecycleOwner(host)
        nav.setViewModelStore(ViewModelStore())
        nav.navigatorProvider.addNavigator(PlainNavigator())
        nav.graph = nav.createGraph(startDestination = Routes.LIBRARY) {
            listOf(
                Routes.LIBRARY, Routes.PLAYER, Routes.SETTINGS, Routes.LEVELS, Routes.DOWNLOADS,
                Routes.MUSIC_HOME, Routes.MUSIC_ALBUM, Routes.PANTHEON_HOME,
            ).forEach { route ->
                destination(NavDestinationBuilder(provider[PlainNavigator::class], route))
            }
        }
        return nav
    }

    private val NavHostController.route get() = currentDestination?.route

    /** What RootScaffold does on a tap. */
    private fun NavHostController.tap(side: Side) {
        val current = sideOf { runCatching { getBackStackEntry(it) }.isSuccess }
        tapSide(route, current, side)
    }

    @Test fun musicTapFromNowPlayingLandsOnMusic() {
        val nav = controller()
        nav.tap(Side.MUSIC)
        nav.openPlayer()
        nav.tap(Side.AUDIOBOOKS)
        nav.openPlayer()  // the mini-player, from the book side
        nav.tap(Side.MUSIC)
        assertEquals(Routes.MUSIC_HOME, nav.route)
    }

    @Test fun musicTapFromSettingsLandsOnMusic() {
        val nav = controller()
        nav.tap(Side.MUSIC)
        nav.navigate(Routes.SETTINGS)
        nav.tap(Side.AUDIOBOOKS)
        nav.navigate(Routes.SETTINGS)
        nav.tap(Side.MUSIC)
        assertEquals(Routes.MUSIC_HOME, nav.route)
    }

    /** Guard only: this passed before the fix too, so an empty saved state is not a known cause. */
    @Test fun musicTapStillWorksWhenTheSavedStateIsEmpty() {
        val nav = controller(Lifecycle.State.INITIALIZED)
        nav.tap(Side.MUSIC)
        nav.tap(Side.AUDIOBOOKS)
        host.registry.currentState = Lifecycle.State.RESUMED
        nav.tap(Side.MUSIC)
        assertEquals(Routes.MUSIC_HOME, nav.route)
    }

    @Test fun aSideSavedWithNowPlayingOnTopStillLandsOnMusic() {
        val nav = controller()
        nav.tap(Side.MUSIC)
        nav.openPlayer()
        nav.popBackStack(Routes.MUSIC_HOME, inclusive = true, saveState = true)  // as the old build did
        nav.tap(Side.MUSIC)
        assertEquals(Routes.MUSIC_HOME, nav.route)
    }

    @Test fun musicStillComesBackInsideTheAlbumAndNowPlayingStillOpens() {
        val nav = controller()
        nav.tap(Side.MUSIC)
        nav.navigate("music/album/7")
        nav.openPlayer()
        nav.tap(Side.AUDIOBOOKS)
        assertEquals(Routes.LIBRARY, nav.route)
        nav.tap(Side.MUSIC)
        assertEquals(Routes.MUSIC_ALBUM, nav.route)
        nav.openPlayer()
        assertEquals(Routes.PLAYER, nav.route)
        nav.popBackStack()
        assertEquals(Routes.MUSIC_ALBUM, nav.route)
    }
}
