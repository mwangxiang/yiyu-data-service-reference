package me.yiyu.dataservice.reference

import java.util.UUID

/** Resource kinds emitted by the v1 change feed. */
enum class EntityType(val wireValue: String) {
    DATASET("dataset"),
    TRANSACTION("transaction"),
    BOOK("book"),
    ACCOUNT("account"),
    CATEGORY("category"),
    TAG("tag"),
    TRANSACTION_DRAFT("transaction_draft"),
    CONFLICT("conflict"),
}

enum class OperationAction(val wireValue: String) {
    CREATE("create"), UPDATE("update"), DELETE("delete"), RESTORE("restore"),
}

enum class ChangeOperation(val wireValue: String) {
    UPSERT("upsert"), DELETE("delete"),
}

/**
 * One locally committed domain command awaiting delivery.
 *
 * IDs are protocol resource IDs (for example `txn_...`), not UUID database
 * assumptions. operationId is serialized as client_operation_id when the
 * transaction batch endpoint is used and as Idempotency-Key where required.
 */
data class SyncOperation(
    val operationId: UUID,
    val datasetId: String,
    val deviceId: String,
    val entityType: EntityType,
    val entityId: String,
    val action: OperationAction,
    val expectedRevision: Long?,
    val payloadJson: String?,
    val dependsOnOperationIds: Set<UUID> = emptySet(),
)

/**
 * A change-feed item. The item has numeric ordering fields but no cursor.
 * The opaque cursor belongs to ChangePage and must never be parsed.
 */
data class ChangeEvent(
    val sequence: Long,
    val commitRevision: Long,
    val entityType: EntityType,
    val operation: ChangeOperation,
    val entityId: String,
    val revision: Long,
    val deletedAt: String?,
    val payloadJson: String?,
)

data class SyncConflict(
    val operationId: UUID,
    val entityId: String,
    val expectedRevision: Long?,
    val currentRevision: Long,
    val currentPayloadJson: String,
)

data class RejectedOperation(
    val operationId: UUID,
    val errorCode: String,
    val message: String,
    val retryable: Boolean,
)

/**
 * Aggregate result from the transport dispatcher. serverKnowledge is numeric
 * response metadata; it is not a change cursor and must not be persisted as one.
 */
data class PushResult(
    val acceptedOperationIds: Set<UUID>,
    val conflicts: List<SyncConflict>,
    val rejected: List<RejectedOperation>,
    val serverKnowledge: Long,
)

data class BootstrapSnapshot(
    val payloadJson: String,
    val nextCursor: String,
    val untilKnowledge: Long,
    val serverKnowledge: Long,
)

data class ChangePage(
    val changes: List<ChangeEvent>,
    val nextCursor: String,
    val hasMore: Boolean,
    val untilKnowledge: Long,
    val serverKnowledge: Long,
)
