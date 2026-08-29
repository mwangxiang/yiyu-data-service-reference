package me.yiyu.dataservice.reference

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

interface YiYuSyncTransport {
    suspend fun bootstrap(): BootstrapSnapshot

    /**
     * Dispatches outbox entries to real v1 endpoints. An implementation may
     * coalesce contiguous transaction CREATE/UPDATE/DELETE operations into
     * /transaction-batches. RESTORE and reference CRUD use their individual
     * routes from ContractRoute; there is no generic server push endpoint.
     */
    suspend fun push(operations: List<SyncOperation>): PushResult

    suspend fun pull(afterCursor: String, limit: Int = 500): ChangePage
}

interface YiYuDomainAdapter {
    suspend fun pendingOutbox(limit: Int): List<SyncOperation>
    suspend fun acknowledgeOutbox(operationIds: Set<java.util.UUID>)

    /**
     * Atomically merge the bootstrap and persist snapshot.nextCursor while
     * preserving unacknowledged local outbox commands.
     */
    suspend fun mergeBootstrap(snapshot: BootstrapSnapshot)

    /**
     * Apply every page item through normal domain services, suppressing new
     * outbox writes, and persist page.nextCursor in the same local transaction.
     */
    suspend fun applyRemotePage(page: ChangePage)

    /** Implementations mark these operations blocked so they are not re-pushed. */
    suspend fun recordConflicts(conflicts: List<SyncConflict>)

    /** Retryable failures remain scheduled; permanent failures require attention. */
    suspend fun recordRejected(rejected: List<RejectedOperation>)

    /** Null means this installation has not completed a v1 bootstrap. */
    suspend fun readCursor(): String?
}

class YiYuSyncEngine(
    private val transport: YiYuSyncTransport,
    private val domain: YiYuDomainAdapter,
) {
    private val mutex = Mutex()

    suspend fun syncOnce() = mutex.withLock {
        val savedCursor = domain.readCursor()
        var cursor = if (savedCursor == null) {
            val snapshot = transport.bootstrap()
            domain.mergeBootstrap(snapshot)
            snapshot.nextCursor
        } else {
            savedCursor
        }

        // Pull first so local writes are checked against the newest revisions.
        cursor = pullUntilCaughtUp(cursor)

        val operations = domain.pendingOutbox(limit = 200)
        if (operations.isNotEmpty()) {
            val result = transport.push(operations)
            domain.acknowledgeOutbox(result.acceptedOperationIds)
            domain.recordConflicts(result.conflicts)
            domain.recordRejected(result.rejected)

            // Accepted writes create feed entries; pull them back to converge on
            // server-assigned revisions and any domain-normalized representation.
            pullUntilCaughtUp(cursor)
        }
    }

    private suspend fun pullUntilCaughtUp(initialCursor: String): String {
        var cursor = initialCursor
        do {
            val page = transport.pull(afterCursor = cursor)
            domain.applyRemotePage(page)
            cursor = page.nextCursor
        } while (page.hasMore)
        return cursor
    }
}
