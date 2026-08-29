# YiYu Data Client reference implementation

This directory is an MIT-licensed, reviewable reference client for **YiYu Data
Service v1**. It contains three thin layers over the same HTTP contract:

1. a typed synchronous Python client;
2. a stdout-stable JSON/JSONL CLI named `yiyu`;
3. a stdio MCP server whose formal writes use draft → preview → commit.

It does not read an app database, decrypt backups, or duplicate bookkeeping
rules. Android, iOS, the CLI, and MCP are expected to use the same Data Service
as their authoritative sync plane.

## Status

The typed read and direct transaction CRUD methods target the alpha server.
Draft/preview/commit methods are implemented against the v1 contract. The CLI
checks `capability get` before every draft command and returns the structured
local error `CAPABILITY_UNAVAILABLE` when `draft_confirmation` is absent. The
MCP server negotiates capabilities at startup and does not register draft or
conflict tools the server has not advertised. Restart MCP after upgrading the
Data Service so it can renegotiate. No layer silently falls back to changing a
backup.

## Install

```console
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"       # Windows
# .venv/bin/pip install -e ".[dev]"         # Linux/macOS
pytest
```

Installing without `[dev]` keeps the runtime smaller; in that environment the
sibling FastAPI end-to-end module is explicitly skipped while transport-only
unit tests still run.

Runtime configuration is supplied through environment variables. Tokens are
deliberately not accepted as command-line values, so they do not land in shell
history.

```console
set YIYU_SERVER=https://ledger.example.com/api/v1
set YIYU_DATASET=ds_example
set YIYU_TOKEN=<a revocable PAT>
```

Use an OS credential helper or service manager secret in production. The shell
assignment above only illustrates the variable names.

## Typed client

```python
from yiyu_client import TransactionCreate, YiYuClient

with YiYuClient(
    base_url="https://ledger.example.com/api/v1",
    dataset_id="ds_example",
    token=get_token_from_os_keyring(),
) as client:
    page = client.list_transactions(start="2026-08-01", end="2026-08-31")
    created = client.create_transaction(
        TransactionCreate(
            type="expense",
            amount_minor=3880,
            currency="CNY",
            occurred_at="2026-08-29T12:30:00+08:00",
            book_id="book_demo",
            account_id="acc_demo",
            category_id="cat_food",
            note="test fixture lunch",
            source={"kind": "cli"},
        ),
        idempotency_key="demo:notification:0001",
    )
```

`ApiResult` retains the service `request_id`, `server_knowledge`, ETag, and
`Idempotency-Replayed` header. Protocol failures map to typed exceptions such as
`RevisionConflictError`, `ScopeRequiredError`, and
`ConfirmationExpiredError`; conflict details are never swallowed or retried as
a blind overwrite.

## JSON CLI

JSON is the default and `--json` may appear anywhere for compatibility. Use
`--jsonl` for paged commands: each item is one line and the final control record
is `{"_page": ..., "_meta": ...}`. Diagnostics go to stderr; protocol results
and structured errors go to stdout.

```console
yiyu transaction list --from 2026-08-01 --to 2026-08-31 --json
yiyu transaction list --limit 100 --jsonl
yiyu transaction get txn_demo --json

yiyu transaction create --file transaction.json \
  --idempotency-key notification:phone:message-001 --json
```

The last command is a **dry run by default**. It emits a request plan and sends
nothing. Every state-changing CLI command requires `--execute`:

```console
yiyu transaction create --file transaction.json \
  --idempotency-key notification:phone:message-001 --execute --json
yiyu transaction patch txn_demo --file patch.json \
  --expected-revision 42 --execute --json
yiyu transaction delete txn_demo --expected-revision 43 --execute --json
yiyu transaction restore txn_demo --expected-revision 44 \
  --idempotency-key restore:txn_demo:44 --execute --json
```

Input may be read from stdin with `--file -`. A draft commit reads its one-time
confirmation token from an environment variable rather than an argument:

```console
yiyu draft create --operation create --file proposal.json \
  --idempotency-key ai-proposal:001 --execute --json
yiyu draft preview draft_demo --idempotency-key preview:draft_demo:001 --json
yiyu draft commit draft_demo --confirmation-token-env YIYU_CONFIRMATION \
  --expected-revision 2 --idempotency-key commit:draft_demo:001 --execute --json
```

Stable non-zero exits include: authentication `10`, scope/policy `11`, not
found `12`, validation `13`, revision conflict `20`, idempotency conflict `21`,
confirmation `22`, expired cursor `23`, rate limit `24`, and transport/protocol
or unavailable negotiated capability `30`.

## MCP

```console
yiyu mcp serve --transport stdio
# or: yiyu-mcp
```

Read tools are annotated read-only. Draft creation/update is annotated as a
non-destructive write. Commit tools are idempotent writes, and delete commit is
explicitly annotated destructive. MCP deliberately exposes no raw transaction
PATCH/DELETE tool:

- `create_transaction_draft`
- `preview_transaction_draft`
- `commit_transaction_draft`
- `preview_transaction_update` / `confirm_transaction_update`
- `preview_transaction_delete` / `confirm_transaction_delete`
- `cancel_transaction_draft`

The server-issued confirmation token is bound to the preview. Natural-language
claims such as “the user already agreed” cannot replace it. A future
`auto_post_transaction` must require both `transactions.create` and the separate
`transactions.auto_post` scope plus a server-side amount/source policy; it is
intentionally not smuggled into this default MCP surface.

All `YiYuApiError` and local validation failures are returned as structured
`{"error":{"code", "message", "request_id", "details"}}` tool data. Expected
API failures therefore do not collapse into an opaque MCP
`UnexpectedToolError`. Protocol-level argument-schema failures remain normal
MCP validation errors.

## Tests and scope

Unit tests use `MockTransport` and fictitious `ds_test`, `acc_test`, and
`txn_test` records. The end-to-end test starts the sibling FastAPI reference
server against a temporary SQLite database, drives real CLI CRUD, verifies MCP
structured errors and capability gating, and automatically exercises the full
draft → preview → commit path whenever the server advertises
`draft_confirmation`. It never contacts a phone, WebDAV, or production service.
Run:

```console
pytest -q
```

Bank-card and identity-document images are outside this API and its MCP scopes.
They require a separate vault threat model and must not be added as ordinary
transaction attachments.
