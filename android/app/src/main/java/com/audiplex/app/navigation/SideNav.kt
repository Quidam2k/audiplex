package com.audiplex.app.navigation

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column  // #7333
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.height  // #7333
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn  // #7334
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome  // #7333
import androidx.compose.material.icons.filled.Book
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBarDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp

/** The navigation sides (#6781), Pantheon added by #7333: everything we've made, by collection. */
enum class Side(val root: String, val label: String, val icon: ImageVector) {
    AUDIOBOOKS(Routes.LIBRARY, "Audiobooks", Icons.Default.Book),
    MUSIC(Routes.MUSIC_HOME, "Music", Icons.Default.MusicNote),
    PANTHEON(Routes.PANTHEON_HOME, "Pantheon", Icons.Default.AutoAwesome),  // #7333
}

/**
 * #6781/#7333: a side other than Audiobooks is the side whenever its root is on the back stack.
 * Music and Pantheon homes are reached only through the bar, so they always sit right on Library,
 * and leaving one pops it (at most one is ever on the stack). Player, Settings and Downloads
 * therefore read as the side they were opened from.
 */
internal fun sideOf(onStack: (String) -> Boolean): Side =  // #7333
    Side.entries.firstOrNull { it != Side.AUDIOBOOKS && onStack(it.root) } ?: Side.AUDIOBOOKS  // #7333

/**
 * #6781: the bar is on every screen but Login, and only once Library is on the stack (not on a
 * Player opened from Login after a logout, where a tap could restore the old session's screens).
 */
internal fun showsSideBar(route: String?, libraryOnStack: Boolean): Boolean =
    route != null && route != Routes.LOGIN && libraryOnStack

/** Lists the possible results of tapping a side for #6781. */
internal enum class SideTap {
    NOTHING,
    POP_TO_ROOT,
    SWITCH,
}

/** Resolves a tap against the current destination and side for #6781. */
internal fun sideTap(currentRoute: String?, currentSide: Side, tapped: Side): SideTap = when {
    currentRoute == tapped.root -> SideTap.NOTHING
    tapped == currentSide -> SideTap.POP_TO_ROOT
    else -> SideTap.SWITCH
}

/**
 * #7333: what a SWITCH does to the back stack. [saveRoot]: pop this side root inclusively with
 * saveState first (Music or Pantheon being left; its screens come back on return). [enterRoot]:
 * then navigate to this root over Library with restoreState (null = going to Audiobooks, whose
 * Library screen is never popped). Library is the start destination, so state is never saved
 * under its id (that goes stale after Back, Home or logout and reopens an old book).
 */
internal data class SideSwitch(val saveRoot: String?, val enterRoot: String?)  // #7333

internal fun sideSwitch(current: Side, tapped: Side): SideSwitch = SideSwitch(  // #7333
    saveRoot = current.root.takeIf { current != Side.AUDIOBOOKS },  // #7333
    enterRoot = tapped.root.takeIf { tapped != Side.AUDIOBOOKS },  // #7333
)

/** Displays the compact bottom navigation bar for #6781 (icon over label since #7333's third side). */
@Composable
fun SideBar(selected: Side, onTap: (Side) -> Unit, modifier: Modifier = Modifier) {
    val colors = MaterialTheme.colorScheme

    Surface(
        modifier = modifier.fillMaxWidth(),
        color = colors.surfaceContainer,
        tonalElevation = 3.dp,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .windowInsetsPadding(  // #8576: upside down, the camera hole is at this end
                    NavigationBarDefaults.windowInsets.union(WindowInsets.displayCutout.only(WindowInsetsSides.Bottom))
                )
                .heightIn(min = 52.dp)  // #7334 grows with the Text size setting instead of clipping
                .selectableGroup(),
        ) {
            for (side in Side.entries) {
                val isSelected = side == selected
                val background = if (isSelected) colors.secondaryContainer else Color.Transparent
                val contentColor = if (isSelected) colors.onSecondaryContainer else colors.onSurfaceVariant

                Box(
                    modifier = Modifier
                        .weight(1f)
                        .heightIn(min = 52.dp)  // #7334 not fillMaxHeight: the row has no max height now
                        .selectable(
                            selected = isSelected,
                            role = Role.Tab,
                            onClick = { onTap(side) },
                        ),
                    contentAlignment = Alignment.Center,
                ) {
                    // #7333: icon over label, so three sides fit. Width math (no device on hand): "Audiobooks"
                    // is ~66 dp of 12 sp text, +16 dp padding = 82 < 113 dp a side on a 340 dp phone (side by
                    // side it needed ~133). At the 175% Text size (#7334) it is ~131 < 137 on a 411 dp phone;
                    // narrower than that it ellipsizes, as the two-side bar already did past its own limit.
                    Column(
                        modifier = Modifier
                            .background(background, RoundedCornerShape(16.dp))
                            .padding(horizontal = 8.dp, vertical = 4.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Icon(
                            imageVector = side.icon,
                            contentDescription = null,
                            modifier = Modifier.size(20.dp),
                            tint = contentColor,
                        )
                        Spacer(Modifier.height(2.dp))
                        Text(
                            text = side.label,
                            color = contentColor,
                            style = MaterialTheme.typography.labelMedium,
                            maxLines = 1,
                            overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,  // #7334
                        )
                    }
                }
            }
        }
    }
}
