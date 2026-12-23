package com.audiplex.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.audiplex.app.playback.MixCategory
import com.audiplex.app.playback.MixLevels
import com.audiplex.app.ui.common.HomeAction  // #5396
import com.audiplex.app.ui.player.PastFullSlider

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onBack: () -> Unit,
    onDownloadsClick: () -> Unit = {},
    onLevelsClick: () -> Unit = {},  // #7044
    onLogout: () -> Unit = {},
    viewModel: SettingsViewModel = hiltViewModel()
) {
    val serverUrl by viewModel.serverUrl.collectAsState()
    val testState by viewModel.testState.collectAsState()
    val saved by viewModel.saved.collectAsState()
    val updateState by viewModel.updateState.collectAsState()
    val downloadOnCellular by viewModel.downloadOnCellular.collectAsState()
    val autoDownloadMeditations by viewModel.autoDownloadMeditations.collectAsState()
    val djLinkEnabled by viewModel.djLinkEnabled.collectAsState()
    val restoreManualQueues by viewModel.restoreManualQueues.collectAsState()  // #3601
    val context = androidx.compose.ui.platform.LocalContext.current
    val totalStorageUsed by viewModel.totalStorageUsed.collectAsState()
    val username by viewModel.username.collectAsState()
    val textScale by viewModel.textScale.collectAsState()  // #7334
    val musicRoots by viewModel.musicRoots.collectAsState()
    val musicRootsState by viewModel.musicRootsState.collectAsState()
    val installedVersion = remember { "${viewModel.installedVersionName} (${viewModel.installedVersionCode})" }

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Settings") },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            },
            actions = { HomeAction() },  // #5396
            colors = TopAppBarDefaults.topAppBarColors(
                containerColor = MaterialTheme.colorScheme.surface
            )
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(16.dp)
        ) {
            TextSizeRow(saved = textScale, onPick = viewModel::setTextScale)  // #7334
            Spacer(Modifier.height(16.dp))  // #7334
            Text(
                "Server URL",
                style = MaterialTheme.typography.titleMedium
            )
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = serverUrl,
                onValueChange = { viewModel.setUrl(it) },
                label = { Text("Server URL") },
                placeholder = { Text("http://your-server:8000") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth()
            )

            Spacer(Modifier.height(16.dp))

            OutlinedButton(
                onClick = { viewModel.testConnection() },
                modifier = Modifier.fillMaxWidth(),
                enabled = testState !is ConnectionTestState.Testing && serverUrl.isNotBlank()
            ) {
                when (testState) {
                    is ConnectionTestState.Testing -> {
                        CircularProgressIndicator(
                            modifier = Modifier.height(20.dp),
                            strokeWidth = 2.dp
                        )
                    }
                    else -> Text("Test Connection")
                }
            }

            when (val state = testState) {
                is ConnectionTestState.Success -> {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        "Connected successfully!",
                        color = MaterialTheme.colorScheme.primary,
                        style = MaterialTheme.typography.bodyMedium
                    )
                }
                is ConnectionTestState.Failed -> {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        "Connection failed: ${state.message}",
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodyMedium
                    )
                }
                else -> {}
            }

            Spacer(Modifier.height(24.dp))

            Button(
                onClick = {
                    viewModel.save()
                    onBack()
                },
                modifier = Modifier.fillMaxWidth(),
                enabled = serverUrl.isNotBlank()
            ) {
                Text("Save")
            }

            if (saved) {
                Spacer(Modifier.height(8.dp))
                Text(
                    "Settings saved",
                    color = MaterialTheme.colorScheme.primary,
                    style = MaterialTheme.typography.bodySmall
                )
            }

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            MusicFoldersSection(
                roots = musicRoots,
                state = musicRootsState,
                onAdd = { viewModel.addMusicRoot(it) },
                onRemove = { viewModel.removeMusicRoot(it) }
            )

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            Text(
                "Downloads",
                style = MaterialTheme.typography.titleMedium
            )
            Spacer(Modifier.height(8.dp))
            OutlinedButton(
                onClick = onDownloadsClick,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Downloads · ${formatFileSize(totalStorageUsed)}")
            }
            Spacer(Modifier.height(12.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text("Download over cellular", style = MaterialTheme.typography.bodyMedium)
                Switch(
                    checked = downloadOnCellular,
                    onCheckedChange = { viewModel.toggleDownloadOnCellular() }
                )
            }
            Spacer(Modifier.height(12.dp))
            Row(  // #5462
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text("Auto-download new meditations (Wi-Fi)", style = MaterialTheme.typography.bodyMedium)
                Switch(
                    checked = autoDownloadMeditations,
                    onCheckedChange = { viewModel.toggleAutoDownloadMeditations() }
                )
            }
            Spacer(Modifier.height(12.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(Modifier.weight(1f)) {
                    Text("Keep DJ link alive", style = MaterialTheme.typography.bodyMedium)
                    Text(
                        "Runs a background service so DJ commands reach the app " +
                            "even when it's been closed for a while. Shows a permanent " +
                            "notification.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(Modifier.width(12.dp))
                Switch(
                    checked = djLinkEnabled,
                    onCheckedChange = { viewModel.toggleDjLink(context) }
                )
            }

            // #3601: DJ queues always come back after the app is closed; this
            // extends that to queues Todd started himself.
            Spacer(Modifier.height(16.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(Modifier.weight(1f)) {
                    Text("Bring back my own queues too", style = MaterialTheme.typography.bodyMedium)
                    Text(
                        "When the app was closed, a DJ's queue comes back paused where " +
                            "you left it. Turn this on to do the same for queues you started.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(Modifier.width(12.dp))
                Switch(
                    checked = restoreManualQueues,
                    onCheckedChange = { viewModel.toggleRestoreManualQueues() }
                )
            }

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            // #7044 (Todd 68920): the levels moved to their own Volumes screen, one tap from
            // every top bar; this row is how Settings still gets there.
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {  // #7044
                Column(Modifier.weight(1f)) {  // #7044
                    Text("Volumes", style = MaterialTheme.typography.titleMedium)  // #7044
                    Text(  // #7044
                        "Every volume slider on one screen. The sliders icon at the top of any screen opens it too.",  // #7044
                        style = MaterialTheme.typography.bodySmall,  // #7044
                        color = MaterialTheme.colorScheme.onSurfaceVariant  // #7044
                    )  // #7044
                }  // #7044
                Spacer(Modifier.width(12.dp))  // #7044
                OutlinedButton(onClick = onLevelsClick) { Text("Open") }  // #7044
            }  // #7044

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            Text(
                "Account",
                style = MaterialTheme.typography.titleMedium
            )
            Spacer(Modifier.height(8.dp))
            if (username.isNotBlank()) {
                Text(
                    "Logged in as $username",
                    style = MaterialTheme.typography.bodyMedium
                )
            }
            Spacer(Modifier.height(12.dp))
            OutlinedButton(
                onClick = { viewModel.logout(); onLogout() },
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Log Out")
            }

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            // #7052 P3: copy everything out before Audiplex moves into the Pantheon app.
            val exportState by viewModel.exportState.collectAsState()
            Text("Pantheon merge", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(4.dp))
            Text(
                "Sends your book positions and history to the server and copies downloaded books " +
                    "to Audiobooks/Audiplex. Nothing here is deleted; this app keeps working.",
                style = MaterialTheme.typography.bodySmall
            )
            Spacer(Modifier.height(8.dp))
            OutlinedButton(
                onClick = { viewModel.startMigrationExport() },
                enabled = !exportState.startsWith("Exporting"),
                modifier = Modifier.fillMaxWidth()
            ) { Text("Export for Pantheon") }
            if (exportState.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(exportState, style = MaterialTheme.typography.bodySmall)
            }

            Spacer(Modifier.height(32.dp))
            HorizontalDivider()
            Spacer(Modifier.height(16.dp))

            Text(
                "App version",
                style = MaterialTheme.typography.titleMedium
            )
            Spacer(Modifier.height(4.dp))
            Text(
                "Installed: Audiplex $installedVersion",
                style = MaterialTheme.typography.bodyMedium
            )
            Spacer(Modifier.height(12.dp))

            UpdateSection(
                state = updateState,
                onCheck = { viewModel.checkForUpdate() },
                onInstall = { viewModel.downloadAndInstall() }
            )
        }
    }
}

@Composable
private fun UpdateSection(
    state: UpdateState,
    onCheck: () -> Unit,
    onInstall: () -> Unit
) {
    when (state) {
        is UpdateState.Idle, is UpdateState.UpToDate, is UpdateState.Failed -> {
            OutlinedButton(
                onClick = onCheck,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Check for Update")
            }
        }
        is UpdateState.Checking -> {
            OutlinedButton(
                onClick = {},
                enabled = false,
                modifier = Modifier.fillMaxWidth()
            ) {
                CircularProgressIndicator(
                    modifier = Modifier.height(20.dp),
                    strokeWidth = 2.dp
                )
            }
        }
        is UpdateState.Available -> {
            Button(
                onClick = onInstall,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Download & install ${state.versionName} (${(state.sizeBytes / 1024 / 1024.0).format(1)} MB)")
            }
        }
        is UpdateState.Downloading -> {
            val progress = if (state.totalBytes > 0) {
                state.downloadedBytes.toFloat() / state.totalBytes.toFloat()
            } else 0f
            LinearProgressIndicator(
                progress = { progress },
                modifier = Modifier.fillMaxWidth()
            )
            Spacer(Modifier.height(4.dp))
            Text(
                "Downloading… ${(state.downloadedBytes / 1024 / 1024.0).format(1)} / ${(state.totalBytes / 1024 / 1024.0).format(1)} MB",
                style = MaterialTheme.typography.bodySmall
            )
        }
        is UpdateState.Installing -> {
            Text(
                "Launching installer…",
                style = MaterialTheme.typography.bodyMedium
            )
        }
    }

    when (state) {
        is UpdateState.UpToDate -> {
            Spacer(Modifier.height(8.dp))
            Text(
                "You're on the latest (${state.versionName}).",
                color = MaterialTheme.colorScheme.primary,
                style = MaterialTheme.typography.bodyMedium
            )
        }
        is UpdateState.Failed -> {
            Spacer(Modifier.height(8.dp))
            Text(
                "Update check failed: ${state.message}",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium
            )
        }
        else -> {}
    }
}

@Composable
private fun MusicFoldersSection(
    roots: List<com.audiplex.app.data.api.MusicRoot>,
    state: MusicRootsState,
    onAdd: (String) -> Unit,
    onRemove: (String) -> Unit
) {
    var newPath by remember { mutableStateOf("") }
    val busy = state is MusicRootsState.Saving

    Text("Music Folders", style = MaterialTheme.typography.titleMedium)
    Spacer(Modifier.height(4.dp))
    Text(
        "Folders scanned to populate the Music section.",
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant
    )
    Spacer(Modifier.height(8.dp))

    if (roots.isEmpty()) {
        Text(
            "No music folders configured.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
    roots.forEach { root ->
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(root.path, style = MaterialTheme.typography.bodyMedium)
                if (!root.exists) {
                    Text(
                        "Not found on server",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error
                    )
                }
            }
            IconButton(
                onClick = { onRemove(root.path) },
                enabled = !busy
            ) {
                Icon(Icons.Default.Close, contentDescription = "Remove folder")
            }
        }
    }

    Spacer(Modifier.height(8.dp))
    OutlinedTextField(
        value = newPath,
        onValueChange = { newPath = it },
        label = { Text("Add folder path") },
        placeholder = { Text("E:/Music") },
        singleLine = true,
        enabled = !busy,
        modifier = Modifier.fillMaxWidth()
    )
    Spacer(Modifier.height(8.dp))
    Button(
        onClick = {
            onAdd(newPath)
            newPath = ""
        },
        enabled = newPath.isNotBlank() && !busy,
        modifier = Modifier.fillMaxWidth()
    ) {
        Text("Add folder")
    }

    when (state) {
        is MusicRootsState.Saving -> {
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(
                    modifier = Modifier.height(20.dp),
                    strokeWidth = 2.dp
                )
                Spacer(Modifier.height(0.dp))
                Text(
                    "  Saving & rescanning library…",
                    style = MaterialTheme.typography.bodyMedium
                )
            }
        }
        is MusicRootsState.Failed -> {
            Spacer(Modifier.height(8.dp))
            Text(
                "Couldn't save folders: ${state.message}",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium
            )
        }
        else -> {}
    }
}

private val LEVEL_LABELS = listOf(
    MixCategory.MUSIC to "Music",
    MixCategory.BOOK to "Book",
    MixCategory.BED to "Sleep",  // Todd 53037
    MixCategory.DJ_VOICE to "DJ",
    MixCategory.CHIMES to "Chimes",
)

/**
 * #997/#3111, #5282 slice 2: a level for each category of sound. The mark is the sound's
 * own level; past it is his to choose and can distort (Todd 53042). Book at bedtime lives
 * in the sleep dialog. Live-committed on drag release (PlaybackManager collects the
 * store and applies them at once).
 */
@Composable
internal fun LevelsSection(  // #7044: shared with LevelsScreen
    levels: Map<MixCategory, Float>,
    bedtimeShiftCappedDb: Float,
    onChange: (MixCategory, Float) -> Unit,
    evenOut: Boolean,  // #5626
    onEvenOutChange: (Boolean) -> Unit,  // #5626
    onOpenVoices: (() -> Unit)? = null,  // #5422: null when the Pantheon app isn't installed
) {
    Text("Levels", style = MaterialTheme.typography.titleMedium)
    Spacer(Modifier.height(4.dp))
    Text(
        "Season each sound to taste, then use the phone's volume to raise them all together. " +
            "Past the Full mark a sound goes through a limiter and can distort. " +
            "Agent voices have their own level in the Pantheon app.",
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant
    )
    // #5626 (Todd 56733): one switch for the evened-out levels; the sliders below work either way.
    Spacer(Modifier.height(12.dp))
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text("Even out with our voices", style = MaterialTheme.typography.bodyMedium)
            Text(
                "Music and books about 6 dB quieter, level with Pantheon's voices. Off: as loud as before.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        Spacer(Modifier.width(12.dp))
        Switch(checked = evenOut, onCheckedChange = onEvenOutChange)
    }
    LEVEL_LABELS.forEach { (category, label) ->
        val level = levels[category] ?: return@forEach  // not loaded yet
        Spacer(Modifier.height(12.dp))
        VolumeSlider(label = label, level = level, onChange = { onChange(category, it) })
    }
    if (bedtimeShiftCappedDb >= 0.5f) {
        Spacer(Modifier.height(4.dp))
        Text(
            "Book at bedtime is at full, so the bed can sit up to " +
                "${bedtimeShiftCappedDb.toInt()} dB louder against the book than you set it. " +
                "Turn Sleep down if it does.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
    // #5422: the one sound not set here; this row takes him to its slider.
    Spacer(Modifier.height(12.dp))  // #5422
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {  // #5422
        Column(Modifier.weight(1f)) {  // #5422
            Text("Voices", style = MaterialTheme.typography.bodyMedium)  // #5422
            Text(  // #5422
                PantheonVoices.rowText(installed = onOpenVoices != null),  // #5422
                style = MaterialTheme.typography.bodySmall,  // #5422
                color = MaterialTheme.colorScheme.onSurfaceVariant  // #5422
            )  // #5422
        }  // #5422
        if (onOpenVoices != null) OutlinedButton(onClick = onOpenVoices) { Text("Open") }  // #5422
    }  // #5422
}

@Composable
private fun VolumeSlider(
    label: String,
    level: Float,
    onChange: (Float) -> Unit
) {
    // Local drag state so the thumb tracks the finger; commit on release only,
    // keeping DataStore writes off the drag path. Re-seeds if the stored value
    // changes underneath us (e.g. a DJ volume command).
    var position by remember(level) { mutableStateOf(MixLevels.levelToSlider(level)) }
    val current = MixLevels.sliderToLevel(position)
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Text(label, style = MaterialTheme.typography.bodyMedium)
        Text(
            MixLevels.levelText(current),
            style = MaterialTheme.typography.bodyMedium,
            color = if (current > 1f) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface
        )
    }
    PastFullSlider(
        position = position,
        onPosition = { position = it },
        onFinished = { onChange(MixLevels.sliderToLevel(position)) }
    )
}

private fun Double.format(decimals: Int): String = "%.${decimals}f".format(this)

private fun formatFileSize(bytes: Long): String {
    val gb = bytes / (1024.0 * 1024.0 * 1024.0)
    if (gb >= 1.0) return "%.1f GB".format(gb)
    val mb = bytes / (1024.0 * 1024.0)
    if (mb >= 1.0) return "%.0f MB".format(mb)
    return "0 MB"
}

// #7334: one multiplier for every bit of text in the app (on top of Android's own font size).
// Stepped slider; commits on release because each commit re-lays-out the whole app.
@Composable
private fun TextSizeRow(saved: Float, onPick: (Float) -> Unit) {  // #7334
    val steps = com.audiplex.app.data.TextScale.STEPS  // #7334
    var idx by remember(saved) { mutableStateOf(steps.indexOf(com.audiplex.app.data.TextScale.snap(saved)).toFloat()) }  // #7334
    val shown = steps[kotlin.math.round(idx).toInt().coerceIn(0, steps.lastIndex)]  // #7334
    Text("Text size: ${com.audiplex.app.data.TextScale.label(shown)}", style = MaterialTheme.typography.titleMedium)  // #7334
    Slider(  // #7334
        value = idx,  // #7334
        onValueChange = { idx = it },  // #7334
        onValueChangeFinished = { onPick(steps[kotlin.math.round(idx).toInt().coerceIn(0, steps.lastIndex)]) },  // #7334
        valueRange = 0f..steps.lastIndex.toFloat(),  // #7334
        steps = steps.size - 2,  // #7334
        modifier = Modifier.fillMaxWidth(),  // #7334
    )  // #7334
    Text("Makes all the text in the app bigger. Lift your finger to apply.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)  // #7334
}  // #7334
