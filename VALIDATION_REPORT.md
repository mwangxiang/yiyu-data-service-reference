# Validation report

Date: 2026-08-29

All tests use synthetic data. No YiYu account, backup, WebDAV credential, real
transaction, attachment, or private source code was used by this reference
package.

## Contract

- OpenAPI 3.1 operations: **42**
- JSON Schema documents: **5**
- Golden fixtures: **12**
- Protocol cases: **6**
- Contract regression tests: **11 passed**
- Public-safety validator: **passed**

The validator checks local `$ref` resolution, operation IDs, scope/error
registry coverage, protocol headers, fixture/schema compatibility, and banned
sensitive literals.

## Data Service

- Server regression tests: **16 passed**
- PAT and scope denial: verified
- Create idempotency replay/mismatch: verified
- PATCH/DELETE `If-Match` and revision conflict (`412`): verified
- Soft delete, tombstone and restore: verified
- Signed cursor pagination and bootstrap: verified
- Draft create/update/delete, preview and confirmed commit: verified
- Single-use confirmation expiry, invalidation, actor/scope/content/revision binding: verified
- Notes/sensitive audit redaction: verified

## Client / CLI / MCP

- Client regression and cross-layer tests: **19 passed**
- Typed protocol errors and stable exit codes: verified
- Dangerous CLI writes require explicit `--execute`: verified
- MCP capability negotiation and structured errors: verified
- MCP create draft → preview → confirmed commit → transaction read against the
  real reference server: verified
- MCP tool behavior metadata: verified

## Mobile contract alignment

- Android/iOS source-level contract tests: **6 passed**
- Opaque cursor remains a signed string on both platforms: verified
- Bootstrap/pull/push/pull ordering and atomic cursor persistence boundary: verified
- Outbox command routing matches the public OpenAPI and does not invent a
  generic push endpoint: verified

## Real HTTP integration over synthetic data

The typed client was run against a live local Uvicorn instance:

```text
create revision 1
→ update revision 2
→ soft-delete revision 3
→ restore revision 4
```

- Replaying the same create with the same idempotency key returned the original
  result and did not create a second transaction.
- The change feed returned four ordered events.
- The restored final record was active.
- MCP created a draft, obtained a service-issued confirmation token, committed
  it once, and read the resulting real transaction from the reference server.

## Full regression count

- Temporary read-only bridge: **8 passed**
- Contract: **11 passed**
- Data Service: **16 passed**
- Client / CLI / MCP including cross-layer E2E: **19 passed**
- Mobile contract alignment: **6 passed**
- Total: **60 passed**

## Attachment package

- Windows ZIP extraction: passed
- Per-file SHA-256 manifest: all entries matched
- Forbidden binary/private file extensions: none
- Local paths, known credentials, account identifiers, and private backup
  compatibility details: none detected

## Not yet verified

- Docker image build/run: Docker is not installed on the validation host.
- Android Kotlin and iOS Swift adapter compilation: these are interface examples
  and cannot be integrated until the author provides the real repositories,
  domain services, minimum platform versions, and build rules.
- Reading and writing the ledger inside the released YiYu Android/iOS apps:
  this requires the author's repositories, domain mapping, official signing,
  and device-level acceptance tests.
- Production multi-tenant security, migrations, rate limits, attachment storage,
  and mobile background scheduling remain outside this alpha.
