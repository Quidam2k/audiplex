package com.audiplex.app.ui.downloads

import com.audiplex.app.data.db.DownloadEntity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** #7477: a finished download opens its book (which plays offline); anything else is not tappable. */
class DownloadsTap7477Test {
    private fun dl(status: String) = DownloadEntity(
        bookId = 42, title = "Book", author = null, fileSize = 1, status = status,
        localFilePath = "/x", bookMetadataJson = "{}",
    )

    @Test fun completedOpensItsBook() = assertEquals(42, DownloadsTap.target(dl(DownloadEntity.Status.COMPLETED)))

    @Test fun unfinishedRowsDoNotOpen() {
        for (s in listOf(DownloadEntity.Status.PENDING, DownloadEntity.Status.DOWNLOADING,
                         DownloadEntity.Status.PAUSED, DownloadEntity.Status.FAILED)) {
            assertNull(s, DownloadsTap.target(dl(s)))
        }
    }
}
