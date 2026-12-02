package com.audiplex.app.navigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** #6781: the Audiobooks / Music switch on every screen; #7333 adds Pantheon. */
class SideNavTest {
    @Test fun sideFollowsTheRootOnTheStack() {  // #7333 three sides
        assertEquals(Side.MUSIC, sideOf { it == Routes.LIBRARY || it == Routes.MUSIC_HOME })
        assertEquals(Side.PANTHEON, sideOf { it == Routes.LIBRARY || it == Routes.PANTHEON_HOME })
        assertEquals(Side.AUDIOBOOKS, sideOf { it == Routes.LIBRARY })
        assertEquals(Side.AUDIOBOOKS, sideOf { false })  // a Player opened from Login
    }

    @Test fun threeSidesInBarOrder() {  // #7333
        assertEquals(listOf(Side.AUDIOBOOKS, Side.MUSIC, Side.PANTHEON), Side.entries.toList())
        assertEquals(Routes.PANTHEON_HOME, Side.PANTHEON.root)
    }

    @Test fun switchSavesTheSideBeingLeftAndRestoresTheOneEntered() {  // #7333
        // Music -> Audiobooks: save Music, Library needs no navigate (it is never popped).
        assertEquals(SideSwitch(Routes.MUSIC_HOME, null), sideSwitch(Side.MUSIC, Side.AUDIOBOOKS))
        assertEquals(SideSwitch(Routes.PANTHEON_HOME, null), sideSwitch(Side.PANTHEON, Side.AUDIOBOOKS))
        // Audiobooks -> another side: nothing saved under Library's id (#6781).
        assertEquals(SideSwitch(null, Routes.MUSIC_HOME), sideSwitch(Side.AUDIOBOOKS, Side.MUSIC))
        assertEquals(SideSwitch(null, Routes.PANTHEON_HOME), sideSwitch(Side.AUDIOBOOKS, Side.PANTHEON))
        // Music <-> Pantheon: save the one left, so it comes back where it was.
        assertEquals(SideSwitch(Routes.MUSIC_HOME, Routes.PANTHEON_HOME), sideSwitch(Side.MUSIC, Side.PANTHEON))
        assertEquals(SideSwitch(Routes.PANTHEON_HOME, Routes.MUSIC_HOME), sideSwitch(Side.PANTHEON, Side.MUSIC))
    }

    @Test fun barIsEverywhereButLogin() {
        listOf(Routes.LIBRARY, Routes.PLAYER, Routes.SETTINGS, Routes.DOWNLOADS, Routes.MUSIC_ALBUM,
            Routes.BOOK_DETAIL).forEach { assertTrue(it, showsSideBar(it, libraryOnStack = true)) }
        assertFalse(showsSideBar(Routes.LOGIN, libraryOnStack = true))
        assertFalse(showsSideBar(null, libraryOnStack = true))
    }

    @Test fun noBarOnAPlayerOpenedFromLogin() {
        assertFalse(showsSideBar(Routes.PLAYER, libraryOnStack = false))
    }

    @Test fun tapResolution() {
        assertEquals(SideTap.NOTHING, sideTap(Routes.MUSIC_HOME, Side.MUSIC, Side.MUSIC))
        assertEquals(SideTap.NOTHING, sideTap(Routes.LIBRARY, Side.AUDIOBOOKS, Side.AUDIOBOOKS))
        assertEquals(SideTap.POP_TO_ROOT, sideTap(Routes.MUSIC_ALBUM, Side.MUSIC, Side.MUSIC))
        assertEquals(SideTap.POP_TO_ROOT, sideTap(Routes.PLAYER, Side.AUDIOBOOKS, Side.AUDIOBOOKS))
        assertEquals(SideTap.SWITCH, sideTap(Routes.PLAYER, Side.MUSIC, Side.AUDIOBOOKS))
        assertEquals(SideTap.SWITCH, sideTap(Routes.LIBRARY, Side.AUDIOBOOKS, Side.MUSIC))
        // #7333: from a book opened on the Pantheon side (BOOK_DETAIL over Pantheon home).
        assertEquals(SideTap.POP_TO_ROOT, sideTap(Routes.BOOK_DETAIL, Side.PANTHEON, Side.PANTHEON))
        assertEquals(SideTap.NOTHING, sideTap(Routes.PANTHEON_HOME, Side.PANTHEON, Side.PANTHEON))
        assertEquals(SideTap.SWITCH, sideTap(Routes.BOOK_DETAIL, Side.PANTHEON, Side.MUSIC))
    }
}
