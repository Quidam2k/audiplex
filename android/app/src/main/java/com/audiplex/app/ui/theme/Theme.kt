package com.audiplex.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider  // #7334
import androidx.compose.ui.platform.LocalDensity  // #7334
import androidx.compose.ui.unit.Density  // #7334

private val DarkColorScheme = darkColorScheme(
    primary = Amber,
    onPrimary = OnAmber,
    primaryContainer = AmberDark,
    onPrimaryContainer = AmberLight,
    secondary = Amber,
    onSecondary = OnAmber,
    background = DarkBackground,
    onBackground = TextPrimary,
    surface = DarkSurface,
    onSurface = TextPrimary,
    surfaceVariant = DarkSurfaceVariant,
    onSurfaceVariant = TextSecondary,
    error = ErrorRed,
    onError = DarkBackground
)

@Composable
fun AudiplexTheme(textScale: Float = 1f, content: @Composable () -> Unit) {  // #7334
    val base = LocalDensity.current  // #7334
    // #7334 Todd's Text size setting multiplies the system font scale, so every bit of text grows together.
    CompositionLocalProvider(LocalDensity provides Density(base.density, base.fontScale * textScale)) {  // #7334
        MaterialTheme(
            colorScheme = DarkColorScheme,
            content = content
        )
    }  // #7334
}
