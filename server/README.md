# YiYu Data Service alpha

This directory is a runnable, self-hosted reference implementation of the proposed YiYu Data Service. It proves the server-side behavior needed by a real CLI/MCP integration: scoped personal access tokens, reference-data reads, transaction CRUD, retry-safe creation, optimistic concurrency, recoverable deletion, an incremental change feed, and append-only audit events.

It is deliberately independent from the current YiYu application and legacy backup format. It does **not** read `.penny` files, contain a backup decryption key, use a real account, or require a WebDAV credential. The optional seed contains fictional names, IDs, dates, accounts, and amounts only.

This is an alpha reference implementation for design review, not a production release. In particular, PAT administration, tenant-level ACLs, formal migrations, rate limiting, retention jobs, PostgreSQL, attachments, and mobile synchronization still need production hardening.

## Implemented surface

Base URL: `/api/v1`

| Capability | Endpoint / behavior |
|---|---|
| Health | `GET /healthz`, never leaks ledger information |
| PAT authentication | `Authorization: Bearer …`; only a SHA-256 digest is stored |
| Capability discovery | `GET /capabilities` |
| Reference reads | datasets, books, accounts, categories, tags |
| Transaction reads | filtered list and single-item read with `ETag` |
| Transaction writes | create, patch, soft-delete, restore |
| Retry safety | mandatory `Idempotency-Key` for create and restore |
| Concurrency | canonical `If-Match: "txn_id:revision"`; stale writes return `412 REVISION_CONFLICT` |
| Sync | `GET /bootstrap` and HMAC-signed opaque cursors from `GET /changes` |
| Deletion | delete change contains a tombstone; restore produces an upsert |
| Safe AI writes | draft list/create/get/update/cancel, preview, and confirmed commit for create/update/delete |
| Confirmation safety | opaque single-use token bound to actor, scope set, draft content/revision, target revision, and expiry |
| Audit | append-only, field-name-only diffs; tokens, request bodies, and note contents are not stored |

Stable response envelope:

```json
{
  "data": {},
  "meta": {
    "request_id": "req_…",
    "server_knowledge": 12
  }
}
```

Stable failure envelope:

```json
{
  "error": {
    "code": "REVISION_CONFLICT",
    "message": "Transaction was changed by another client",
    "request_id": "req_…",
    "details": {}
  }
}
```

Scopes used by this alpha:

- `ledger.read`
- `notes.read` (without it, reads and change-feed values omit `note`)
- `transactions.create`
- `transactions.update`
- `transactions.delete` (also controls restore)
- `transactions.draft.write` (draft lifecycle and preview; commit additionally requires the matching create/update/delete scope)
- `audit.read`

The safe MCP write path is:

```text
create draft -> preview -> service-issued confirmation token -> commit
```

Editing or cancelling a draft invalidates earlier confirmation tokens. Commit rechecks the draft `If-Match`, the target transaction revision for update/delete, the issuing principal, its exact scope set, token expiry, and single-use state. Create, preview, and commit require independent idempotency keys.

## Run locally

Python 3.11 or newer is required.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
$env:YIYU_DATABASE_PATH = "$PWD\data\yiyu.sqlite3"
$env:YIYU_BOOTSTRAP_TOKEN = "generate-a-long-random-development-token"
$env:YIYU_CURSOR_SECRET = "generate-an-independent-long-random-secret"
$env:YIYU_SEED_DEMO = "true"
.venv\Scripts\python -m uvicorn yiyu_data_service.app:app --host 127.0.0.1 --port 8080
```

Generate secrets locally, for example:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Do not put the token in a URL, shell history on a shared machine, source control, a support ticket, or an Issue attachment. `YIYU_BOOTSTRAP_TOKEN` is read on startup, hashed, and upserted as the bootstrap PAT. A production implementation should replace this bootstrap mechanism with a one-time admin flow and OS/secret-manager storage.

The fictional demo dataset ID is `ds_demo001`. Example creation request:

```bash
curl -X POST http://127.0.0.1:8080/api/v1/datasets/ds_demo001/transactions \
  -H "Authorization: Bearer $YIYU_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: fictional-example-001" \
  -d '{
    "type":"expense",
    "amount_minor":1880,
    "currency":"CNY",
    "occurred_at":"2026-08-29T12:00:00+08:00",
    "book_id":"book_daily001",
    "account_id":"acc_demo_cash",
    "category_id":"cat_demo_food",
    "tag_ids":["tag_demo001"],
    "note":"虚假午餐",
    "source":{"kind":"cli","client_id":"fictional-client","external_id":"fictional-001"}
  }'
```

For update, send the flat merge patch:

```json
{"amount_minor": 2080}
```

with `If-Match: "txn_<id>:1"`. Delete has no body and requires `If-Match`. Restore accepts an optional `{"reason":"…"}` body and requires both `If-Match` and a new `Idempotency-Key`. The server temporarily accepts the earlier `expected_revision`/`changes` wrapper as an alpha compatibility extension, but new clients should not emit it.

## Run with Docker

Copy `.env.example` to `.env`, replace both values with independent random secrets, then:

```bash
docker compose up --build -d
```

The example binds the service to `127.0.0.1:8080`. Put a TLS reverse proxy in front before allowing another host to connect. The SQLite database lives in the named `yiyu-data` volume.

## Tests

```powershell
python -m pytest -q
```

Tests create a fresh temporary SQLite database for every case and use only the fictional demo dataset. They cover auth/scope denial, all transaction and draft state transitions, create/update/delete draft commits, idempotent replay and mismatch, revision conflicts, cursor paging, deletion tombstones, note redaction, confirmation expiry/invalidation/actor/scope/target binding, audit redaction, public JSON Schema validation, and validation failures.

## Security boundaries

- SQLite is never exposed directly to CLI or MCP clients; those clients call the HTTP contract.
- The cursor is opaque and HMAC protected. Rotating `YIYU_CURSOR_SECRET` invalidates old cursors and requires a bootstrap.
- Notes require an extra read scope. Audit records only changed field names.
- A PAT is not a WebDAV password and must never reuse one.
- The alpha assumes a trusted self-hosted operator. Before multi-user hosting, add per-principal dataset grants, encrypted secret storage, PAT creation/revocation UI, abuse controls, formal migrations, backups, and an external security review.

Licensed under the [MIT License](LICENSE).
