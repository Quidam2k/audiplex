package com.audiplex.app.ui.common

import org.junit.Assert.assertEquals
import org.junit.Test

class ListOrder8514Test {
    private fun sorted(vararg names: String) = ListOrder.sorted(names.toList()) { it }

    @Test fun articlesCaseAccentsAndPunctuationDoNotCount() {
        assertEquals(
            listOf("Atomic Habits", "Élan", "The Ezra Klein Show", "qntm", "\"The Wild Shore\""),
            sorted("\"The Wild Shore\"", "qntm", "The Ezra Klein Show", "Élan", "Atomic Habits"),
        )
        assertEquals("wild shore", ListOrder.sortKey("\"The Wild Shore\""))
        assertEquals("elan", ListOrder.sortKey("Élan"))
    }

    @Test fun aNameThatIsOnlyAnArticleOrStartsWithItsLettersIsKept() {
        assertEquals("the", ListOrder.sortKey("The"))
        assertEquals("theo - t3.gg", ListOrder.sortKey("Theo - t3.gg"))
        assertEquals("anne leckie", ListOrder.sortKey("Anne Leckie"))
    }

    @Test fun numbersComeFirstUnderOneSign() {
        val list = sorted("Zoe", "3Blue1Brown", "Ada", "80,000 Hours")
        assertEquals(listOf("3Blue1Brown", "80,000 Hours", "Ada", "Zoe"), list)
        assertEquals(listOf('#' to 0, 'A' to 2, 'Z' to 3), ListOrder.letters(list) { it }.map { it.value to it.index })
    }
}
