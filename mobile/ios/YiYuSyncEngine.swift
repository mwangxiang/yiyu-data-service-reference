import Foundation

protocol YiYuSyncTransport: Sendable {
    func bootstrap() async throws -> BootstrapSnapshot

    /// Dispatch outbox entries to endpoints that exist in v1. Contiguous
    /// transaction create/update/delete entries may use `/transaction-batches`;
    /// restore and reference CRUD use individual `ContractRoute` values.
    func push(_ operations: [SyncOperation]) async throws -> PushResult

    func pull(after cursor: String, limit: Int) async throws -> ChangePage
}

protocol YiYuDomainStore: Sendable {
    func pendingOutbox(limit: Int) async throws -> [SyncOperation]
    func acknowledgeOutbox(_ operationIds: Set<UUID>) async throws

    /// Merge the snapshot and its opaque next cursor atomically while preserving
    /// unacknowledged local outbox commands.
    func mergeBootstrap(_ snapshot: BootstrapSnapshot) async throws

    /// Apply the entire page through normal domain services while suppressing a
    /// second outbox write, then persist nextCursor in the same local transaction.
    func applyRemotePage(_ page: ChangePage) async throws

    /// Conflict operations become blocked instead of being blindly retried.
    func recordConflicts(_ conflicts: [SyncConflict]) async throws

    /// Retryable failures remain scheduled; permanent failures require attention.
    func recordRejected(_ rejected: [RejectedOperation]) async throws

    /// nil means this installation has not completed a v1 bootstrap.
    func readCursor() async throws -> String?
}

actor YiYuSyncEngine {
    private let transport: YiYuSyncTransport
    private let domain: YiYuDomainStore

    init(transport: YiYuSyncTransport, domain: YiYuDomainStore) {
        self.transport = transport
        self.domain = domain
    }

    func syncOnce() async throws {
        var cursor: String
        if let existingCursor = try await domain.readCursor() {
            cursor = existingCursor
        } else {
            let snapshot = try await transport.bootstrap()
            try await domain.mergeBootstrap(snapshot)
            cursor = snapshot.nextCursor
        }

        // Pull first so local writes are checked against the newest revisions.
        cursor = try await pullUntilCaughtUp(from: cursor)

        let operations = try await domain.pendingOutbox(limit: 200)
        if !operations.isEmpty {
            let result = try await transport.push(operations)
            try await domain.acknowledgeOutbox(result.acceptedOperationIds)
            try await domain.recordConflicts(result.conflicts)
            try await domain.recordRejected(result.rejected)

            // Accepted writes create feed entries. Pull them back so both mobile
            // stores converge on server-assigned revisions and normalized values.
            _ = try await pullUntilCaughtUp(from: cursor)
        }
    }

    private func pullUntilCaughtUp(from initialCursor: String) async throws -> String {
        var cursor = initialCursor
        var hasMore = true
        while hasMore {
            let page = try await transport.pull(after: cursor, limit: 500)
            try await domain.applyRemotePage(page)
            cursor = page.nextCursor
            hasMore = page.hasMore
        }
        return cursor
    }
}

