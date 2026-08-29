# YiYu Data Service v1 normative semantics

The keywords **MUST**, **MUST NOT**, **REQUIRED**, **SHOULD**, and **MAY** are
normative.

## 1. Success and error envelopes

Every JSON success response MUST contain `data` and `meta`. `meta.request_id`
identifies the request and `meta.server_knowledge` is the dataset's latest
committed knowledge visible to this response. A response that does not operate
on one dataset MAY use `0` when no single waterline exists.

Every failure MUST use the `ErrorEnvelope` schema and a stable code from
`registries/error-codes.json`. Human messages may be localized; clients MUST
branch on `error.code`, never on the message text.

## 2. Idempotency

Operations marked `x-yiyu-idempotency.required: true` in OpenAPI require an
`Idempotency-Key` header.

1. The key namespace is `(dataset_id, authenticated principal, route ID)`.
2. A key MUST be 8–200 visible ASCII characters and MUST NOT contain secrets.
3. The server stores a canonical request hash and the complete first result for
   at least 30 days.
4. Repeating the same key and canonical request returns the original status,
   body, resource ID, and revision without executing the command again.
5. A successful replay returns `Idempotency-Replayed: true`; a first execution
   returns `false`.
6. Reusing the key with different canonical content fails with
   `409 IDEMPOTENCY_CONFLICT`.
7. After an ambiguous network failure, a client MUST retry with the same key.
8. Each batch item has a distinct `client_operation_id`; retrying a partial
   batch cannot duplicate an already committed item.
9. `source.external_id`, scoped by dataset, source kind, and client ID, is an
   independent duplicate barrier for messages, notifications, and imports.

Canonical request content excludes authorization, tracing, transport headers,
and the `Idempotency-Key` itself. It includes the normalized route, principal,
dataset, command body, and precondition revision where applicable.

## 3. Revision and ETag

Every mutable resource has a positive, monotonically increasing `revision`.
Every single-resource response carries:

```text
ETag: "<resource_id>:<revision>"
```

Operations marked `x-yiyu-revision.required: true` require `If-Match` in this
form. A stale or mismatched precondition MUST NOT modify data and returns
`412 REVISION_CONFLICT`, including only the current representation fields that
the caller's scopes permit. A server MUST NOT leak notes, balances, attachment
metadata, or other protected fields through conflict details.

A client may send `expected_revision` in a JSON command object as an SDK
convenience, but it MUST agree with `If-Match` when both are present. The HTTP
contract uses `If-Match` as the canonical precondition.

The server MUST NOT silently retry a semantic patch on a newer revision. A
client must re-read, create a new preview/diff, and make an explicit decision.

## 4. Soft deletion and restore

Delete operations produce a new revision with `deleted_at` and append a
change-feed tombstone. IDs are never reused. Transaction tombstones MUST remain
restorable for at least 90 days and MUST remain available at least as long as
the maximum change-log retention window.

Restore is an explicit idempotent command with both `Idempotency-Key` and
`If-Match`. Restoring a deleted transaction produces an `upsert` change and a
new revision; it does not erase the deletion audit event.

Reference entities with live dependants cannot be silently deleted. The server
returns an impact preview or `POLICY_DENIED`; cascade behavior requires a
separate, explicit plan and is not implied by HTTP `DELETE`.

## 5. Transaction domain invariants

- `amount_minor` is a strictly positive integer in the stated ISO 4217
  currency's minor unit.
- Expense, income, refund, reimbursement, receivable, payable, and adjustment
  transactions use `account_id`.
- Transfer transactions atomically use different `from_account_id` and
  `to_account_id`; they never expose two independently editable legs.
- Balances are derived from transactions, opening-balance events, and explicit
  reconciliation commands. A generic account patch cannot overwrite a derived
  balance.
- A committed write validates that referenced entities exist in the same
  dataset and are eligible for the transaction at its occurrence time.

## 6. Scope filtering

The registry in `registries/scopes.json` is canonical. `ledger.read` does not
implicitly grant `balances.read`, `notes.read`, attachment content, audit data,
device synchronization, or vault access.

Protected optional fields are omitted, not returned as redacted placeholder
strings. Scope filtering applies to success bodies, error details, conflict
representations, change values, audit diffs, exports, logs, and previews.

`transactions.auto_post` is a policy gate, not a standalone write permission.
Direct automatic posting requires both `transactions.create` and
`transactions.auto_post`, plus a server-side policy that accepts the source,
account, amount, confidence, and rate limits. Otherwise the request fails or is
converted to a draft according to the caller's explicit policy configuration.
Automatic clients MUST NOT delete transactions by default.

Vault scopes are reserved in v1 but no vault content endpoint exists in this
contract. They are never implied by `sync.client` or a normal MCP grant.

## 7. Change feed

Each dataset maintains monotonically increasing `server_knowledge`. A committed
domain transaction receives one knowledge value; all changes produced by that
commit share `commit_revision` and have deterministic ascending `sequence`.

`GET /datasets/{dataset_id}/bootstrap` returns one consistent snapshot and a
cursor positioned immediately after it. A client persists that cursor only
after atomically applying the complete bootstrap.

`GET /datasets/{dataset_id}/changes` uses an opaque, signed, versioned cursor:

1. At the first page, the server freezes `until_knowledge`.
2. Every next cursor retains the same frozen boundary.
3. Changes committed later are left for a subsequent pull.
4. Pages are sorted by `(commit_revision, sequence)` and contain no duplicates.
5. Reapplying a page or change is safe when keyed by resource ID and revision.
6. A client saves `next_cursor` only after atomically applying the whole page.
7. `has_more: true` means the next request continues the same frozen window.
8. An expired/invalidated retained cursor returns `410 CURSOR_EXPIRED`; the
   client performs a new bootstrap instead of guessing a sequence number.
9. Delete changes contain a tombstone and no pre-deletion value.
10. Change `value` objects are filtered to the caller's scopes.

Push, SSE, WebSocket, or webhook mechanisms may announce only that a newer
waterline exists. The authoritative content is always fetched from this feed.

## 8. Draft confirmation

A draft may propose transaction create, update, or delete. Preview normalizes
the proposal, calculates an allowed-field diff, reports missing fields and risk
warnings, and may issue a single-use confirmation token.

The token is bound to the draft ID, content hash, actor, expected revision, and
expiry. Editing the draft or target, changing scope, revoking the connection, or
passing expiry invalidates it. Commit requires `Idempotency-Key` and the token;
an update/delete commit also rechecks the current target revision.

Model text such as “the user confirmed” is never equivalent to a service-issued
confirmation token.

## 9. Audit and privacy

Every successful write appends an immutable audit event with actor, action,
resource ID, before/after revision, request ID, source kind, and a hash—not the
plaintext—of the idempotency key. Logs and audit events MUST NOT contain access
tokens, confirmation tokens, attachment bytes, full document images, backup
keys, or raw credential headers.

