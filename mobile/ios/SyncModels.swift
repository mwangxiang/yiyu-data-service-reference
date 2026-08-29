import Foundation

enum EntityType: String, Codable, Sendable, Equatable {
    case dataset
    case transaction
    case book
    case account
    case category
    case tag
    case transactionDraft = "transaction_draft"
    case conflict
}

enum OperationAction: String, Codable, Sendable, Equatable {
    case create, update, delete, restore
}

enum ChangeOperation: String, Codable, Sendable, Equatable {
    case upsert, delete
}

/// A locally committed domain command awaiting delivery.
///
/// Resource identifiers are protocol strings such as `txn_...`; they are not
/// assumed to be UUIDs. `operationId` maps to `client_operation_id` in a
/// transaction batch and to `Idempotency-Key` where the contract requires it.
struct SyncOperation: Codable, Sendable {
    let operationId: UUID
    let datasetId: String
    let deviceId: String
    let entityType: EntityType
    let entityId: String
    let action: OperationAction
    let expectedRevision: Int64?
    let payloadJSON: Data?
    let dependsOnOperationIds: Set<UUID>
}

/// A change item has numeric ordering fields, but no cursor. The opaque cursor
/// belongs to `ChangePage` and is persisted without parsing.
struct ChangeEvent: Codable, Sendable {
    let sequence: Int64
    let commitRevision: Int64
    let entityType: EntityType
    let operation: ChangeOperation
    let entityId: String
    let revision: Int64
    let deletedAt: String?
    let payloadJSON: Data?
}

struct SyncConflict: Codable, Sendable {
    let operationId: UUID
    let entityId: String
    let expectedRevision: Int64?
    let currentRevision: Int64
    let currentPayloadJSON: Data
}

struct RejectedOperation: Codable, Sendable {
    let operationId: UUID
    let errorCode: String
    let message: String
    let retryable: Bool
}

/// `serverKnowledge` is numeric response metadata, not a change cursor.
struct PushResult: Codable, Sendable {
    let acceptedOperationIds: Set<UUID>
    let conflicts: [SyncConflict]
    let rejected: [RejectedOperation]
    let serverKnowledge: Int64
}

struct BootstrapSnapshot: Codable, Sendable {
    let payloadJSON: Data
    let nextCursor: String
    let untilKnowledge: Int64
    let serverKnowledge: Int64
}

struct ChangePage: Codable, Sendable {
    let changes: [ChangeEvent]
    let nextCursor: String
    let hasMore: Bool
    let untilKnowledge: Int64
    let serverKnowledge: Int64
}
