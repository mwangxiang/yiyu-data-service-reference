import Foundation

enum HTTPMethod: String, Sendable, Equatable {
    case post = "POST"
    case patch = "PATCH"
    case delete = "DELETE"
}

enum ContractRoutingError: Error, Equatable {
    case unsupportedGenericResource(EntityType)
    case unsupportedRestore(EntityType)
}

/// Concrete mapping to endpoints that actually exist in Data Service v1.
/// There is deliberately no generic `/outbox` or `/sync/push` endpoint.
struct ContractRoute: Sendable, Equatable {
    let method: HTTPMethod
    let path: String
    let transactionBatchEligible: Bool
    let requiresIdempotencyKey: Bool
    let requiresIfMatch: Bool
}

extension SyncOperation {
    func contractRoute() throws -> ContractRoute {
        let datasetRoot = "/datasets/\(datasetId)"
        if entityType == .transaction {
            let itemPath = "\(datasetRoot)/transactions/\(entityId)"
            switch action {
            case .create:
                return ContractRoute(
                    method: .post,
                    path: "\(datasetRoot)/transactions",
                    transactionBatchEligible: true,
                    requiresIdempotencyKey: true,
                    requiresIfMatch: false
                )
            case .update:
                return ContractRoute(
                    method: .patch,
                    path: itemPath,
                    transactionBatchEligible: true,
                    requiresIdempotencyKey: false,
                    requiresIfMatch: true
                )
            case .delete:
                return ContractRoute(
                    method: .delete,
                    path: itemPath,
                    transactionBatchEligible: true,
                    requiresIdempotencyKey: false,
                    requiresIfMatch: true
                )
            case .restore:
                return ContractRoute(
                    method: .post,
                    path: "\(itemPath)/restore",
                    transactionBatchEligible: false,
                    requiresIdempotencyKey: true,
                    requiresIfMatch: true
                )
            }
        }

        let collection: String
        switch entityType {
        case .book:
            collection = "books"
        case .account:
            collection = "accounts"
        case .category:
            collection = "categories"
        case .tag:
            collection = "tags"
        case .dataset, .transactionDraft, .conflict, .transaction:
            throw ContractRoutingError.unsupportedGenericResource(entityType)
        }
        guard action != .restore else {
            throw ContractRoutingError.unsupportedRestore(entityType)
        }
        let collectionPath = "\(datasetRoot)/\(collection)"
        let itemPath = "\(collectionPath)/\(entityId)"
        switch action {
        case .create:
            return ContractRoute(
                method: .post,
                path: collectionPath,
                transactionBatchEligible: false,
                requiresIdempotencyKey: true,
                requiresIfMatch: false
            )
        case .update:
            return ContractRoute(
                method: .patch,
                path: itemPath,
                transactionBatchEligible: false,
                requiresIdempotencyKey: false,
                requiresIfMatch: true
            )
        case .delete:
            return ContractRoute(
                method: .delete,
                path: itemPath,
                transactionBatchEligible: false,
                requiresIdempotencyKey: false,
                requiresIfMatch: true
            )
        case .restore:
            throw ContractRoutingError.unsupportedRestore(entityType)
        }
    }
}

func transactionBatchRoute(datasetId: String) -> String {
    "/datasets/\(datasetId)/transaction-batches"
}
