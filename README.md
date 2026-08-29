# YiYu Data Service — public reference package

This package is a clean-room, synthetic-data-only reference implementation for
an upstream YiYu Data Service proposal. It is intended to accompany an RFC or
Issue and to be adapted inside the author's real Android and iOS repositories.

It does **not** contain:

- user backups, transactions, account names, images, or credentials;
- YiYu private source code;
- extracted APK code, encryption constants, or reverse-engineering details;
- production signing material or cloud endpoints.

## Intended architecture

```text
Android local database ─ outbox/inbox ┐
                                      ├─ YiYu Data Service
iOS local database ───── outbox/inbox ┘          │
                                                  ├─ typed client
                                                  ├─ JSON CLI
                                                  └─ MCP / automation

WebDAV remains backup and disaster recovery only.
```

## Package layout

- `contract/` — OpenAPI, JSON Schema, scopes, errors, and synthetic fixtures.
- `server/` — self-hostable FastAPI/SQLite reference service.
- `client/` — typed client, JSON CLI, and MCP tools.
- `mobile/` — platform adapter boundaries and sync-loop examples.

## Status

Reference alpha. The contract tests and server/client tests must pass before
publishing an upstream attachment. Android/iOS examples cannot be integrated or
release-tested until the author provides access to the real repositories and
domain services.

The project may claim that it reads and writes the real YiYu ledger only after
passing the Android/iOS/CLI/MCP end-to-end gates in
[`REAL_APP_READ_WRITE_ACCEPTANCE_ZH.md`](REAL_APP_READ_WRITE_ACCEPTANCE_ZH.md).
Reading a backup or writing this reference server alone does not satisfy that
definition.

## Safety model

- Local-first clients remain usable while the service is offline.
- Creates require an idempotency key.
- Updates/deletes require an expected revision.
- Deletes create tombstones and can be restored.
- Every successful mutation produces a monotonic change cursor and audit event.
- AI writes use draft/preview/commit or an explicitly scoped automation token.
- Card/document images are outside the v1 accounting API.
