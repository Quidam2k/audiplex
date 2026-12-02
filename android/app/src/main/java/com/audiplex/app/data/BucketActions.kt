package com.audiplex.app.data

import android.content.Context
import android.widget.Toast
import com.audiplex.app.data.api.BucketAddResult
import com.audiplex.app.data.api.BucketCreateBody
import com.audiplex.app.data.api.BucketSummary
import com.audiplex.app.data.api.BucketTracksBody
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import javax.inject.Inject
import javax.inject.Singleton

/**
 * #7295: DJ bucket calls shared by the Buckets tab and every "Add to bucket" button.
 * Songs come from the same entity resolver the playlist actions use ([MusicActions.resolveTrackIds]).
 */
@Singleton
class BucketActions @Inject constructor(
    private val apiHolder: ApiServiceHolder,
    private val musicActions: MusicActions,
    @ApplicationContext private val context: Context
) {
    suspend fun loadBuckets(): List<BucketSummary> =
        runCatching { apiHolder.api?.getBuckets().orEmpty() }.getOrDefault(emptyList())

    /** #7295 review: null when the load FAILED, so an emptied list is not mistaken for a failure. */
    suspend fun loadBucketsOrNull(): List<BucketSummary>? =
        runCatching { apiHolder.api?.getBuckets() }.getOrNull()

    /** Create a bucket; returns its name, or null with the reason already toasted. */
    suspend fun create(name: String, description: String = ""): String? {
        if ('/' in name) { say("A bucket name can't contain /."); return null }  // #7295 review: it could never be opened
        val api = apiHolder.api ?: return null
        return try {
            val resp = api.createBucket(BucketCreateBody(name, description))
            when {
                resp.isSuccessful -> resp.body()?.name ?: name
                resp.code() == 409 -> { say("A bucket called \"$name\" already exists."); null }
                else -> { say("Couldn't create the bucket (server said ${resp.code()})."); null }
            }
        } catch (e: Exception) {
            say("Couldn't create the bucket: ${e.message ?: "no connection"}")
            null
        }
    }

    /** Add everything [entityKind]/[entityKey] stands for to [bucketName] and say what happened. */
    suspend fun addEntity(entityKind: String, entityKey: String, bucketName: String) {
        val ids = musicActions.resolveTrackIds(entityKind, entityKey)
        if (ids.isEmpty()) { say("Nothing to add."); return }
        val api = apiHolder.api ?: return
        try {
            say(addedText(api.addToBucket(bucketName, BucketTracksBody(ids)), bucketName))
        } catch (e: Exception) {
            say("Couldn't add to \"$bucketName\": ${e.message ?: "no connection"}")
        }
    }

    suspend fun createAndAdd(entityKind: String, entityKey: String, name: String) {
        val made = create(name) ?: return
        addEntity(entityKind, entityKey, made)
    }

    private fun addedText(r: BucketAddResult, name: String): String {
        val dup = if (r.skippedDuplicates > 0) ", ${r.skippedDuplicates} already in it" else ""
        return "Added ${r.added} to $name$dup"
    }

    private suspend fun say(text: String) = withContext(Dispatchers.Main) {
        Toast.makeText(context, text, Toast.LENGTH_SHORT).show()
    }
}
