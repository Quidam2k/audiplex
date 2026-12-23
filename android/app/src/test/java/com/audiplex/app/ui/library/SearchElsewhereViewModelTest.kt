package com.audiplex.app.ui.library

import com.audiplex.app.data.api.ShelfHits
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.IOException

/** #8514: the answer on screen is always the one for the words in the box. */
@OptIn(ExperimentalCoroutinesApi::class)
class SearchElsewhereViewModelTest {
    private val main = StandardTestDispatcher()
    private val asked = mutableListOf<String>()
    private var online = true
    private val vm by lazy {
        SearchElsewhereViewModel { q ->
            asked += q
            if (!online) throw IOException("off")
            listOf(ShelfHits("books", "Books", q.length, emptyList()))
        }
    }

    @Before fun setUp() = Dispatchers.setMain(main)
    @After fun tearDown() = Dispatchers.resetMain()

    @Test fun asksOnceHePausesNotPerLetter() = runTest(main) {
        for (q in listOf("w", "wa", "wat", "watt")) { vm.search(q); advanceTimeBy(100) }
        advanceUntilIdle()
        assertEquals(listOf("watt"), asked)
        assertEquals("watt", vm.state.value.query)
    }

    @Test fun aLetterTakenBackKeepsTheAnswer() = runTest(main) {
        vm.search("watt"); advanceUntilIdle()
        vm.search("watts"); advanceTimeBy(100)
        vm.search("watt"); advanceUntilIdle()
        assertEquals("watt", vm.state.value.query)
        assertEquals(listOf("watt"), asked)
    }

    @Test fun aFailureIsSaidAndTriedAgain() = runTest(main) {
        online = false
        vm.search("watt"); advanceUntilIdle()
        assertTrue(vm.state.value.failed)
        online = true
        vm.search("watt"); advanceUntilIdle()
        assertEquals(1, vm.state.value.hits.size)
    }

    @Test fun oneLetterAsksNothing() = runTest(main) {
        vm.search("watt"); advanceUntilIdle()
        vm.search("w"); advanceUntilIdle()
        assertEquals(ElsewhereState(), vm.state.value)
        assertEquals(listOf("watt"), asked)
    }
}
