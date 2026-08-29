# Mobile sync adapter reference

These Android/Kotlin and iOS/Swift files define a compile-level seam between
YiYu's real domain repositories and YiYu Data Service v1. They do not read Room,
Core Data, SQLite, or backup files directly, and they are not yet integrated
into the author's applications.

## Opaque cursor rule

The change cursor is an opaque, signed, versioned **string**. Both platforms
persist it as `String` and send it back unchanged. They must never decode it,
cast it to `Long`/`Int64`, replace it with `server_knowledge`, or derive it from
a change sequence.

Numeric fields have separate meanings:

- `sequence` orders items within the feed;
- `commit_revision` groups changes from one server commit;
- resource `revision` protects an entity from stale updates;
- `server_knowledge` and `until_knowledge` are waterline metadata;
- `next_cursor` is the only persisted continuation token.

A cursor exists on `bootstrap` and `changes` responses, not on each change.
`applyRemotePage` / `mergeBootstrap` must apply data and persist `nextCursor` in
one local transaction. A crash can then safely replay a whole page.

## Sync order

Both engines use the same order:

1. If no cursor exists, fetch `/bootstrap` and merge it without discarding
   unacknowledged local outbox commands.
2. Pull all remote change pages first so local commands use current revisions.
3. Dispatch at most 200 pending outbox commands.
4. Acknowledge only accepted commands; block conflicts; retain/surface rejected
   commands according to retryability.
5. Pull again so server-assigned revisions and normalized values return through
   the same authoritative change feed.

Remote application must use YiYu's normal domain service while suppressing a
second outbox record. Updates and deletes never use silent last-write-wins.

## Outbox is a client concept, not one server endpoint

Data Service v1 deliberately has no generic `/outbox`, `/push`, or
`/sync/operations` endpoint. `YiYuSyncTransport.push` is a **client-side
dispatcher**. `ContractRoute` documents its exact routing:

| Outbox command | Contract endpoint | Preconditions |
|---|---|---|
| transaction create | `POST /datasets/{id}/transactions` | `Idempotency-Key` |
| transaction update | `PATCH /datasets/{id}/transactions/{txn}` | `If-Match` |
| transaction delete | `DELETE /datasets/{id}/transactions/{txn}` | `If-Match` |
| transaction restore | `POST /datasets/{id}/transactions/{txn}/restore` | `If-Match` + `Idempotency-Key` |
| book/account/category/tag create | collection `POST` | `Idempotency-Key` |
| book/account/category/tag update | item `PATCH` | `If-Match` |
| book/account/category/tag delete | item `DELETE` | `If-Match` |

Contiguous transaction create/update/delete commands for the same dataset may
be coalesced into:

```text
POST /datasets/{dataset_id}/transaction-batches
```

The dispatcher serializes `operationId` as each item's
`client_operation_id`, sends `expected_revision` for batch update/delete, and
uses a stable top-level `Idempotency-Key` for the batch. Transaction restore is
not batch eligible. Reference resources have no batch endpoint. Reference
restore, generic dataset writes, draft CRUD, and conflict resolution cannot be
invented by the dispatcher; the route helper rejects them until a dedicated
domain command/contract mapping is implemented.

Dependency order matters. A production dispatcher must not move an operation
ahead of an unresolved `dependsOnOperationIds` entry. It may only coalesce a
safe contiguous run, and it must map per-item validation/policy failures into
`RejectedOperation` rather than acknowledging the whole input list.

## What the author must wire up

`YiYuDomainAdapter` / `YiYuDomainStore` must be implemented against the real
repositories on both platforms:

- local command + outbox insertion in one database transaction;
- stable protocol ID mapping rather than assuming every ID is a UUID;
- atomic bootstrap/page application and cursor persistence;
- outbox suppression for remote-origin domain commands;
- blocked conflict and retry/permanent-failure states;
- Keychain/Keystore device credentials;
- background scheduling within Android/iOS platform limits;
- feature-flagged shadow comparison before the service becomes primary.

The reference package has no Gradle module or Xcode project because minimum OS
versions, serialization stack, networking library, repository protocols, and
build settings must come from the private applications. Consequently these
files are source-level integration examples, not a claim that either mobile app
has been compiled or release-tested. `tests/test_mobile_contract_alignment.py`
guards the cross-platform cursor and route assumptions against the public
contract until real repository tests are available.

