# YiYu Data Service v1 contract

This directory is a public, implementation-neutral contract for a proposed
YiYu Data Service. It is intended to be attached to an upstream issue before
mobile or server implementation details are discussed.

The contract is deliberately independent from YiYu's current application
database and backup format. It contains no production data, credentials,
backup keys, private endpoints, or reverse-engineering details. Every fixture
is synthetic and uses reserved example names and identifiers.

## Contents

- `openapi.yaml` — OpenAPI 3.1 HTTP contract. The file uses JSON syntax, which
  is also valid YAML, so it can be read by both JSON-only and YAML tooling.
- `schemas/` — canonical JSON Schema 2020-12 models.
- `registries/error-codes.json` — stable machine-readable error registry.
- `registries/scopes.json` — OAuth/PAT scope registry and risk defaults.
- `SEMANTICS.md` — normative idempotency, optimistic concurrency, deletion,
  redaction, and change-feed rules.
- `fixtures/` — fully synthetic golden requests, responses, and sync pages.
- `scripts/validate_contract.py` — offline contract and fixture validator.
- `tests/test_contract.py` — regression tests for the public contract.

## Contract boundary

The v1 data plane supports:

- datasets, books, accounts, categories, tags, and transactions;
- transaction create/read/update/soft-delete/restore;
- transaction drafts, preview, confirmation, and commit;
- transaction batch preview/commit;
- full bootstrap and opaque-cursor incremental changes;
- explicit conflicts and append-only audit events;
- OAuth/PAT scopes, idempotency keys, ETags, and revisions.

The following are intentionally outside this first contract:

- direct access to Android/iOS private databases;
- WebDAV backup parsing or mutation;
- permanent public attachment URLs;
- bank-card or identity-document vault content;
- silent last-write-wins conflict resolution.

## Validation

From this directory:

```powershell
python scripts/validate_contract.py
python -m pytest tests/test_contract.py
```

On this workspace's Windows environment, use the repository virtualenv when
`python` is not on `PATH`:

```powershell
& ..\..\.venv\Scripts\python.exe scripts\validate_contract.py
& ..\..\.venv\Scripts\python.exe -m pytest tests\test_contract.py
```

The validator checks JSON/OpenAPI structure, every local `$ref`, registry
coverage, operation identifiers, required protocol annotations, sensitive
literal leakage, and every golden fixture against its declared JSON Schema.

## Compatibility policy

- `/api/v1` and schema major version `1` define the compatibility boundary.
- New optional fields and enum values may be added in a backwards-compatible
  minor release. Clients must retain unknown extension fields when forwarding
  records and must not reinterpret unknown enum values.
- Removing or changing a field's meaning requires a new API major version.
- Stable IDs are never reused inside a dataset.
- Monetary values are integers in the currency's minor unit; binary floating
  point values are never accepted for money.
- Timestamps are RFC 3339 strings with an explicit offset.

