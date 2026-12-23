package com.audiplex.app.ui.common

import java.text.Normalizer

/**
 * #8514: how every long A-Z list is ordered: "The", "A" and "An" don't count, nor do accents, case or
 * punctuation around the name. Names that don't start with a letter come first, under '#'. Pure, so it is unit-tested.
 */
object ListOrder {
    private val ARTICLE = Regex("""^(the|an|a)\s+(?=\S)""")
    private val ACCENTS = Regex("""\p{M}+""")

    fun sortKey(name: String): String =
        ACCENTS.replace(Normalizer.normalize(name, Normalizer.Form.NFD), "")
            .lowercase()
            .trim { !it.isLetterOrDigit() }
            .replace(ARTICLE, "")

    private fun letterOfKey(key: String): Char =
        key.firstOrNull()?.takeIf { it in 'a'..'z' }?.uppercaseChar() ?: '#'

    fun <T> sorted(items: List<T>, name: (T) -> String): List<T> =
        items.map { sortKey(name(it)) to it }
            .sortedWith(compareBy({ letterOfKey(it.first) != '#' }, { it.first }))
            .map { it.second }

    /** Each letter present in an already [sorted] list, with the position of its first item. */
    fun <T> letters(items: List<T>, name: (T) -> String): List<IndexedValue<Char>> =
        items.mapIndexed { i, item -> IndexedValue(i, letterOfKey(sortKey(name(item)))) }
            .distinctBy { it.value }
}
