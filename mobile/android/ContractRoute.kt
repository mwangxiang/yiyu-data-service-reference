package me.yiyu.dataservice.reference

enum class HttpMethod { POST, PATCH, DELETE }

/**
 * Concrete mapping to endpoints that actually exist in Data Service v1.
 * There is deliberately no generic `/outbox` or `/sync/push` endpoint.
 */
data class ContractRoute(
    val method: HttpMethod,
    val path: String,
    val transactionBatchEligible: Boolean,
    val requiresIdempotencyKey: Boolean,
    val requiresIfMatch: Boolean,
)

fun SyncOperation.contractRoute(): ContractRoute {
    val datasetRoot = "/datasets/$datasetId"
    if (entityType == EntityType.TRANSACTION) {
        val itemPath = "$datasetRoot/transactions/$entityId"
        return when (action) {
            OperationAction.CREATE -> ContractRoute(
                method = HttpMethod.POST,
                path = "$datasetRoot/transactions",
                transactionBatchEligible = true,
                requiresIdempotencyKey = true,
                requiresIfMatch = false,
            )
            OperationAction.UPDATE -> ContractRoute(
                method = HttpMethod.PATCH,
                path = itemPath,
                transactionBatchEligible = true,
                requiresIdempotencyKey = false,
                requiresIfMatch = true,
            )
            OperationAction.DELETE -> ContractRoute(
                method = HttpMethod.DELETE,
                path = itemPath,
                transactionBatchEligible = true,
                requiresIdempotencyKey = false,
                requiresIfMatch = true,
            )
            OperationAction.RESTORE -> ContractRoute(
                method = HttpMethod.POST,
                path = "$itemPath/restore",
                transactionBatchEligible = false,
                requiresIdempotencyKey = true,
                requiresIfMatch = true,
            )
        }
    }

    val collection = when (entityType) {
        EntityType.BOOK -> "books"
        EntityType.ACCOUNT -> "accounts"
        EntityType.CATEGORY -> "categories"
        EntityType.TAG -> "tags"
        EntityType.DATASET, EntityType.TRANSACTION_DRAFT,
        EntityType.CONFLICT, EntityType.TRANSACTION -> throw IllegalArgumentException(
            "${entityType.name} is not a generic outbox CRUD resource in Data Service v1",
        )
    }
    require(action != OperationAction.RESTORE) {
        "Reference resource restore has no Data Service v1 endpoint"
    }
    val collectionPath = "$datasetRoot/$collection"
    val itemPath = "$collectionPath/$entityId"
    return when (action) {
        OperationAction.CREATE -> ContractRoute(
            method = HttpMethod.POST,
            path = collectionPath,
            transactionBatchEligible = false,
            requiresIdempotencyKey = true,
            requiresIfMatch = false,
        )
        OperationAction.UPDATE -> ContractRoute(
            method = HttpMethod.PATCH,
            path = itemPath,
            transactionBatchEligible = false,
            requiresIdempotencyKey = false,
            requiresIfMatch = true,
        )
        OperationAction.DELETE -> ContractRoute(
            method = HttpMethod.DELETE,
            path = itemPath,
            transactionBatchEligible = false,
            requiresIdempotencyKey = false,
            requiresIfMatch = true,
        )
        OperationAction.RESTORE -> error("guarded above")
    }
}

fun transactionBatchRoute(datasetId: String): String =
    "/datasets/$datasetId/transaction-batches"
