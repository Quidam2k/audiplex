package com.audiplex.app.data.download

import android.content.Context
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject

/**
 * #8630: when this version of the app was installed. A "finished" saved before that came from a
 * version that also believed the player's false "ended", so it is sent without finish_confirmed.
 */
class InstallTime(val ms: Long) {
    @Inject constructor(@ApplicationContext context: Context) : this(installedAt(context))
}

// Not inline above: runCatching inside a this(...) call takes the unfinished object as its receiver.
private fun installedAt(context: Context): Long =
    runCatching { context.packageManager.getPackageInfo(context.packageName, 0).lastUpdateTime }
        .getOrDefault(Long.MAX_VALUE)
