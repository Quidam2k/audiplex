package com.audiplex.app.ui.common

import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp

/**
 * #8514: an "A–Z" button over a long list; it
 * opens big letters, and a letter jumps there. Not a thin letter strip down the right edge: that is
 * where a swipe goes back, and the letters would be tiny.
 */
@Composable
fun JumpToLetter(letters: List<IndexedValue<Char>>, onJump: (Int) -> Unit, modifier: Modifier = Modifier) {
    if (letters.size < 6) return  // short list: scrolling is quicker
    var open by remember { mutableStateOf(false) }
    ExtendedFloatingActionButton(
        containerColor = MaterialTheme.colorScheme.primary,  // dark on amber; the default pair is amber on amber
        contentColor = MaterialTheme.colorScheme.onPrimary,
        onClick = { open = true },
        modifier = modifier.semantics { contentDescription = "Jump to a letter" },
    ) { Text("A–Z", style = MaterialTheme.typography.titleMedium) }
    if (open) AlertDialog(
        onDismissRequest = { open = false },
        title = { Text("Jump to a letter") },
        text = {
            LazyVerticalGrid(columns = GridCells.Adaptive(minSize = 64.dp), modifier = Modifier.heightIn(max = 420.dp)) {
                items(letters) { (index, letter) ->
                    TextButton(onClick = { open = false; onJump(index) }, modifier = Modifier.heightIn(min = 56.dp)) {
                        Text(letter.toString(), style = MaterialTheme.typography.headlineSmall)
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = { open = false }) { Text("Close") } },
    )
}
