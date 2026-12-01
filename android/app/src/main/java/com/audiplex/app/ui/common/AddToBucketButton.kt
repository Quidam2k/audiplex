package com.audiplex.app.ui.common

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Inventory2
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.audiplex.app.data.BucketActions
import com.audiplex.app.data.api.BucketSummary
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

/** #7295: the bucket picker's state; adds go through [BucketActions], which toasts the result. */
@HiltViewModel
class AddToBucketViewModel @Inject constructor(
    private val bucketActions: BucketActions
) : ViewModel() {
    private val _buckets = MutableStateFlow<List<BucketSummary>>(emptyList())
    val buckets: StateFlow<List<BucketSummary>> = _buckets

    fun load() {
        viewModelScope.launch { _buckets.value = bucketActions.loadBuckets() }
    }

    fun add(kind: String, key: String, bucket: String) {
        viewModelScope.launch { bucketActions.addEntity(kind, key, bucket) }
    }

    fun createAndAdd(kind: String, key: String, name: String) {
        viewModelScope.launch { bucketActions.createAndAdd(kind, key, name) }
    }
}

/**
 * The bucket picker plus its "new bucket" dialog for an entity (album / artist / genre /
 * folder / track / playlist). Shown while the host keeps it composed; [onClose] fires when done.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AddToBucketFlow(
    entityType: String,
    entityKey: String,
    suggestedName: String,
    onClose: () -> Unit,
    viewModel: AddToBucketViewModel = hiltViewModel()
) {
    val buckets by viewModel.buckets.collectAsState()
    var showNew by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { viewModel.load() }

    if (!showNew) {
        ModalBottomSheet(
            onDismissRequest = onClose,
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        ) {
            Column(modifier = Modifier.padding(bottom = 24.dp)) {
                Text(
                    "Add to bucket",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(horizontal = 24.dp, vertical = 8.dp)
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { showNew = true }
                        .padding(horizontal = 24.dp, vertical = 16.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(Icons.Default.Add, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                    Spacer(Modifier.width(16.dp))
                    Text("New bucket…", style = MaterialTheme.typography.bodyLarge)
                }
                if (buckets.isEmpty()) {
                    Text(
                        "No buckets yet — make one above.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 24.dp, vertical = 8.dp)
                    )
                } else {
                    LazyColumn(modifier = Modifier.heightIn(max = 480.dp)) {
                        items(buckets, key = { it.name }) { b ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable {
                                        viewModel.add(entityType, entityKey, b.name)
                                        onClose()
                                    }
                                    .padding(horizontal = 24.dp, vertical = 14.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Icon(
                                    Icons.Default.Inventory2,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Spacer(Modifier.width(16.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(b.name, style = MaterialTheme.typography.bodyLarge)
                                    Text(
                                        "${b.trackCount} tracks",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    } else {
        NewPlaylistDialog(
            title = "New bucket",
            suggestedName = suggestedName,
            onDismiss = onClose,
            onConfirm = { name ->
                viewModel.createAndAdd(entityType, entityKey, name)
                onClose()
            }
        )
    }
}

/** Icon button for a top bar or row: opens [AddToBucketFlow] for the entity. */
@Composable
fun AddToBucketButton(entityType: String, entityKey: String, suggestedName: String) {
    var open by remember { mutableStateOf(false) }
    IconButton(onClick = { open = true }) {
        Icon(Icons.Default.Inventory2, contentDescription = "Add to bucket")
    }
    if (open) {
        AddToBucketFlow(entityType, entityKey, suggestedName, onClose = { open = false })
    }
}
