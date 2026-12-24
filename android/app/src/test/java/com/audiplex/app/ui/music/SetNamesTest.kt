package com.audiplex.app.ui.music

import org.junit.Assert.assertEquals
import org.junit.Test

class SetNamesTest {
    @Test fun fileStyleNamesReadAsWords() {
        assertEquals("Ride mix", SetNames.label("todd-ride-mix"))
        assertEquals("Friday DJ night", SetNames.label("friday_dj_night"))
    }

    @Test fun namesWithSpacesKeepTheirWords() {
        assertEquals("Room and board", SetNames.label("room and board"))
        assertEquals("Swings and Roundabouts", SetNames.label("Swings and Roundabouts"))
        assertEquals("Lo-fi for rain", SetNames.label("lo-fi for rain"))
    }

    @Test fun nothingIsEverBlank() {
        assertEquals("Todd", SetNames.label("todd"))
        assertEquals("--", SetNames.label("--"))
    }
}
