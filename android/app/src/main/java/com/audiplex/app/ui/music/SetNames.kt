package com.audiplex.app.ui.music

/** #8514: how a DJ set's name reads on screen. The name itself stays the key for starting and editing it. */
object SetNames {
    private val capitals = setOf("dj", "pt")

    fun label(name: String): String {
        val plain = name.trim()
        // Only a name typed like a file name ("todd-ride-mix") is taken apart; one with spaces is as he wrote it.
        val words = if (' ' in plain) listOf(plain) else plain.split('-', '_').filter { it.isNotEmpty() }
        return (if (words.size > 1 && words[0].equals("todd", ignoreCase = true)) words.drop(1) else words)
            .joinToString(" ") { if (it.lowercase() in capitals) it.uppercase() else it }
            .replaceFirstChar { it.uppercase() }
            .ifEmpty { name }
    }
}
