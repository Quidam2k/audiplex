package com.audiplex.app.ui.player

import android.os.SystemClock
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Snackbar
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.audiplex.app.playback.ChapterJumpUndo
import kotlinx.coroutines.delay

/**
 * #7382 extra (asg 15966): after a chapter tap, "Back to where you were" for 8 s from the jump.
 * Lives in the root Scaffold's snackbar slot, so it shows on the player and any other screen.
 */
@Composable
fun JumpUndoSnackbar(viewModel: PlayerViewModel) {
    val undo by viewModel.jumpUndo.collectAsState()
    val book by viewModel.currentBook.collectAsState()
    val u = undo ?: return
    if (book?.id != u.bookId) return  // something else is playing now

    LaunchedEffect(u) {
        delay(ChapterJumpUndo.remainingMs(u, SystemClock.elapsedRealtime()))
        viewModel.dismissJumpUndo(u)
    }
    Snackbar(
        // Codex: a bare Snackbar has no live region, so TalkBack would miss the timed action.
        modifier = Modifier.padding(12.dp).semantics { liveRegion = LiveRegionMode.Polite },
        action = {
            TextButton(onClick = { viewModel.undoJump(u) }) { Text("Back to where you were") }
        },
    ) {
        Text(
            u.chapterTitle?.let { "Jumped to $it" } ?: "Jumped to a chapter",
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
    }
}
