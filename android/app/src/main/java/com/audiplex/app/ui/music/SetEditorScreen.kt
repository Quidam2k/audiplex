package com.audiplex.app.ui.music

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.ApiServiceHolder
import com.audiplex.app.data.BucketActions
import com.audiplex.app.data.api.BucketSummary
import com.audiplex.app.data.api.MixSetCreate
import com.audiplex.app.data.api.MixSetPatch
import com.audiplex.app.data.api.MixSetSource
import com.audiplex.app.data.api.MixSetSummary
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

sealed class SetEditorUiState {
    data object Loading : SetEditorUiState()
    data class Success(val set: MixSetSummary, val buckets: List<BucketSummary>) : SetEditorUiState()
    data class Error(val message: String) : SetEditorUiState()
}

/** #7295 B: edit a saved DJ set from the phone: turns per lane, add/remove a bucket lane, make a new set. */
@HiltViewModel
class SetEditorViewModel @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val bucketActions: BucketActions
) : ViewModel() {
    private val _uiState = MutableStateFlow<SetEditorUiState>(SetEditorUiState.Loading)
    val uiState: StateFlow<SetEditorUiState> = _uiState

    /** What the last edit did, in plain words, or null. */
    private val _message = MutableStateFlow<String?>(null)
    val message: StateFlow<String?> = _message

    /** For the "new set" dialog. */
    private val _buckets = MutableStateFlow<List<BucketSummary>>(emptyList())
    val buckets: StateFlow<List<BucketSummary>> = _buckets

    fun loadBuckets() {
        viewModelScope.launch { _buckets.value = bucketActions.loadBuckets() }
    }

    fun load(name: String) {
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: throw IllegalStateException("No server configured")
                _uiState.value = SetEditorUiState.Success(api.getMixSet(name), bucketActions.loadBuckets())
            } catch (e: Exception) {
                _uiState.value = SetEditorUiState.Error(e.message ?: "Couldn't load the set")
            }
        }
    }

    fun setTurns(name: String, lane: MixSetSource, turns: Int) {
        val label = lane.laneLabel()
        patch(name, MixSetPatch(laneTurns = mapOf(label to turns))) { sources ->
            val kept = sources.firstOrNull { it.laneLabel() == label }
            // a server from before turns existed answers 200 but drops them: say so, don't claim "Saved"
            if (kept != null && (kept.turns ?: 1) == turns) null
            else "Not saved: the server needs a restart for turns."
        }
    }

    fun removeLane(name: String, lane: MixSetSource) {
        // #7295 review: remove exactly this lane (matching on a label removed every lane sharing it)
        patch(name, MixSetPatch(removeExact = listOf(lane))) { sources ->
            if (sources.count { it.sameLane(lane) } < lanesNow(name, lane)) null
            else "Not removed: the server needs a restart for this."
        }
    }

    private fun lanesNow(name: String, lane: MixSetSource): Int =
        ((_uiState.value as? SetEditorUiState.Success)?.set?.takeIf { it.name == name }?.sources.orEmpty())
            .count { it.sameLane(lane) }

    fun addBucketLane(name: String, bucket: String) {
        val src = MixSetSource(kind = "bucket", query = bucket, label = "bucket: $bucket")
        patch(name, MixSetPatch(addSources = listOf(src)))
    }

    private fun patch(name: String, body: MixSetPatch, check: ((List<MixSetSource>) -> String?)? = null) {
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: return@launch
                val resp = api.patchMixSet(name, body)
                if (resp.isSuccessful) {
                    _message.value = check?.invoke(resp.body()?.sources.orEmpty())
                    load(name)
                } else {
                    _message.value = "Couldn't save (server said ${resp.code()})."
                }
            } catch (e: Exception) {
                _message.value = "Couldn't save: ${e.message ?: "no connection"}"
            }
        }
    }

    /** Make a set from ticked buckets; refuses a name already in use (a save would replace that set). */
    private var creating = false

    fun createSet(name: String, bucketNames: List<String>, onCreated: (String) -> Unit, onRefused: (String) -> Unit) {
        if (creating) return  // #7295 review: one create at a time
        if ('/' in name) { onRefused("A set name can't contain /."); return }
        creating = true
        viewModelScope.launch {
            try {
                val api = apiHolder.api ?: return@launch
                // The server refuses a taken name itself (create_only, 409); this pre-check covers a server
                // that predates it, where a save would replace that set.
                if (api.getMixSets().any { it.name.trim().equals(name, ignoreCase = true) }) {
                    onRefused("A set called \"$name\" already exists.")
                    return@launch
                }
                val sources = bucketNames.map { MixSetSource(kind = "bucket", query = it, label = "bucket: $it") }
                val resp = api.createMixSet(MixSetCreate(name = name, sources = sources))
                when {
                    resp.isSuccessful -> onCreated(name)
                    resp.code() == 409 -> onRefused("A set called \"$name\" already exists.")
                    else -> onRefused("Couldn't create the set (server said ${resp.code()}).")
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                onRefused("Couldn't create the set: ${e.message ?: "no connection"}")
            } finally {
                creating = false
            }
        }
    }
}

/** #7295 B: pick a name and tick the buckets that become the set's lanes. */
@Composable
fun NewSetDialog(
    onDismiss: () -> Unit,
    onCreated: (String) -> Unit,
    viewModel: SetEditorViewModel = hiltViewModel()
) {
    val buckets by viewModel.buckets.collectAsState()
    var name by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    val ticked = remember { mutableStateListOf<String>() }
    LaunchedEffect(Unit) { viewModel.loadBuckets() }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("New set") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = name, onValueChange = { name = it; error = null }, singleLine = true,
                    label = { Text("Name") }, modifier = Modifier.fillMaxWidth()
                )
                Text("Buckets to include", style = MaterialTheme.typography.labelLarge)
                if (buckets.isEmpty()) {
                    Text("No buckets yet. Make one on the Buckets tab.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                } else {
                    LazyColumn(modifier = Modifier.weight(1f, fill = false)) {
                        items(buckets, key = { it.name }) { b ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { if (b.name in ticked) ticked.remove(b.name) else ticked.add(b.name) },
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Checkbox(checked = b.name in ticked, onCheckedChange = null,
                                    modifier = Modifier.padding(end = 8.dp))
                                Text("${b.name} (${b.trackCount})", style = MaterialTheme.typography.bodyLarge)
                            }
                        }
                    }
                }
                error?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val n = name.trim()
                when {
                    n.isEmpty() -> error = "Give the set a name."
                    ticked.isEmpty() -> error = "Tick at least one bucket."
                    else -> viewModel.createSet(n, ticked.toList(), onCreated = onCreated, onRefused = { error = it })
                }
            }) { Text("Create") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

/** #7295 B: one saved set: how many turns each lane gets, remove a lane, add a bucket as a lane. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SetEditorScreen(
    name: String,
    onBack: () -> Unit,
    viewModel: SetEditorViewModel = hiltViewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val message by viewModel.message.collectAsState()
    var confirmRemove by remember { mutableStateOf<MixSetSource?>(null) }
    LaunchedEffect(name) { viewModel.load(name) }

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text(SetNames.label(name), maxLines = 1, overflow = TextOverflow.Ellipsis) },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
            }
        )
        when (val state = uiState) {
            is SetEditorUiState.Loading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(color = MaterialTheme.colorScheme.primary)
            }
            is SetEditorUiState.Error -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(state.message, color = MaterialTheme.colorScheme.error,
                    textAlign = TextAlign.Center, modifier = Modifier.padding(32.dp))
            }
            is SetEditorUiState.Success -> {
                val lanes = state.set.sources
                val inSet = lanes.filter { it.kind == "bucket" }.mapNotNull { it.query }.toSet()
                val free = state.buckets.filter { it.name !in inSet }
                var addMenu by remember { mutableStateOf(false) }
                LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    item {
                        Text(
                            "Turns: how many songs a lane gets each time round. 1 everywhere means plain rotation. " +
                                "Changes reach the set right away if it is playing.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        message?.let {
                            Text(it, color = MaterialTheme.colorScheme.error,
                                style = MaterialTheme.typography.bodyMedium,
                                modifier = Modifier.padding(top = 8.dp))
                        }
                    }
                    if (lanes.isEmpty()) {
                        item {
                            Text("No lanes yet.", style = MaterialTheme.typography.bodyMedium,
                                modifier = Modifier.padding(vertical = 16.dp))
                        }
                    }
                    itemsIndexed(lanes, key = { i, l -> "$i:${l.laneLabel()}" }) { _, lane ->  // #7295 review: labels can repeat
                        var turnsMenu by remember { mutableStateOf(false) }
                        val turns = (lane.turns ?: 1).coerceIn(1, 5)
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(lane.laneLabel(), style = MaterialTheme.typography.bodyLarge,
                                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(lane.laneWhat(), style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            Box {
                                TextButton(onClick = { turnsMenu = true }) {
                                    Text(if (turns == 1) "1 turn" else "$turns turns")
                                }
                                DropdownMenu(expanded = turnsMenu, onDismissRequest = { turnsMenu = false }) {
                                    (1..5).forEach { n ->
                                        DropdownMenuItem(
                                            text = { Text(if (n == 1) "1 turn" else "$n turns") },
                                            onClick = {
                                                turnsMenu = false
                                                if (n != turns) viewModel.setTurns(name, lane, n)
                                            }
                                        )
                                    }
                                }
                            }
                            IconButton(onClick = { confirmRemove = lane }) {
                                Icon(Icons.Default.Close, contentDescription = "Remove this lane")
                            }
                        }
                    }
                    item {
                        if (free.isEmpty()) {
                            Text("Every bucket is already in this set.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 12.dp))
                        } else {
                            Box(Modifier.padding(top = 8.dp)) {
                                TextButton(onClick = { addMenu = true }) { Text("Add a bucket as a lane…") }
                                DropdownMenu(expanded = addMenu, onDismissRequest = { addMenu = false }) {
                                    free.forEach { b ->
                                        DropdownMenuItem(
                                            text = { Text("${b.name} (${b.trackCount})") },
                                            onClick = { addMenu = false; viewModel.addBucketLane(name, b.name) }
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    confirmRemove?.let { lane ->
        AlertDialog(
            onDismissRequest = { confirmRemove = null },
            title = { Text("Remove \"${lane.laneLabel()}\"?") },
            text = { Text("It leaves $name. The songs stay in your library.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmRemove = null
                    viewModel.removeLane(name, lane)
                }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirmRemove = null }) { Text("Cancel") } }
        )
    }
}

/** #7295 review: the same lane, as the server matches remove_exact (kind, query, label). */
internal fun MixSetSource.sameLane(other: MixSetSource): Boolean =
    kind == other.kind && query == other.query && label == other.label
