"""Real in-process client <-> reference server <-> CLI/MCP smoke tests.

Unlike the unit tests, these execute the sibling FastAPI alpha against a fresh
SQLite database. Draft write assertions activate automatically when the server
advertises ``draft_confirmation``.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

pytest.importorskip(
    "fastapi",
    reason="Install the client development extra to run reference-server E2E tests",
)

from fastapi.testclient import TestClient


SERVER_SRC = Path(__file__).resolve().parents[2] / "server" / "src"
if str(SERVER_SRC) not in sys.path:
    sys.path.insert(0, str(SERVER_SRC))

# Importing the sibling app module constructs its default ASGI app. Keep that
# import-time instance in memory so tests never create client/data/*.sqlite3.
os.environ.setdefault("YIYU_DATABASE_PATH", ":memory:")

from yiyu_data_service.app import create_app  # noqa: E402
from yiyu_data_service.config import DEFAULT_SCOPES, Settings  # noqa: E402

from yiyu_client import TransportResponse, YiYuClient  # noqa: E402
from yiyu_client.cli import main as cli_main  # noqa: E402
from yiyu_client.mcp_server import create_mcp_server  # noqa: E402


TOKEN = "fictional-client-server-e2e-pat"
DATASET_ID = "ds_demo001"


class ASGITransport:
    """Adapt FastAPI TestClient to the public YiYu client transport protocol."""

    def __init__(self, test_client: TestClient) -> None:
        self.test_client = test_client
        self.requests: list[tuple[str, str]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> TransportResponse:
        self.requests.append((method, path))
        kwargs: dict[str, Any] = {
            "headers": dict(headers or {}),
            "params": dict(params or {}),
        }
        if json is not None:
            kwargs["json"] = json
        response = self.test_client.request(method, f"/api/v1{path}", **kwargs)
        return TransportResponse(response.status_code, response.json(), response.headers)

    def close(self) -> None:
        return None


def transaction_payload(external_id: str) -> dict[str, Any]:
    return {
        "type": "expense",
        "amount_minor": 1880,
        "currency": "CNY",
        "occurred_at": "2026-08-29T12:00:00+08:00",
        "book_id": "book_daily001",
        "account_id": "acc_demo_cash",
        "from_account_id": None,
        "to_account_id": None,
        "category_id": "cat_demo_food",
        "tag_ids": ["tag_demo001"],
        "payee": "虚假联调商户",
        "note": "纯虚假端到端数据",
        "excluded_from_budget": False,
        "excluded_from_income_expense": False,
        "source": {
            "kind": "mcp",
            "client_id": "fictional-e2e-client",
            "external_id": external_id,
            "confidence": 0.99,
            "rule_id": None,
        },
    }


def make_client(tmp_path: Path) -> tuple[TestClient, YiYuClient, ASGITransport]:
    app = create_app(
        Settings(
            database_path=tmp_path / "e2e.sqlite3",
            bootstrap_token=TOKEN,
            bootstrap_scopes=frozenset({*DEFAULT_SCOPES, "notes.read"}),
            cursor_secret="fictional-client-server-e2e-cursor-secret",
            seed_demo=True,
        )
    )
    test_client = TestClient(app)
    test_client.__enter__()
    transport = ASGITransport(test_client)
    return (
        test_client,
        YiYuClient(token=TOKEN, dataset_id=DATASET_ID, transport=transport),
        transport,
    )


def invoke_cli(client: YiYuClient, args: list[str], stdin: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    previous_stdin = sys.stdin
    sys.stdin = io.StringIO(json.dumps(stdin) if stdin is not None else "")
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output):
            code = cli_main(args, client=client)
    finally:
        sys.stdin = previous_stdin
    return code, json.loads(output.getvalue())


def test_cli_full_transaction_lifecycle_against_real_server(tmp_path: Path):
    test_client, client, transport = make_client(tmp_path)
    try:
        payload = transaction_payload("cli-e2e-event-0001")
        dry_code, dry = invoke_cli(
            client,
            [
                "transaction",
                "create",
                "--file",
                "-",
                "--idempotency-key",
                "cli-e2e-create-0001",
            ],
            payload,
        )
        assert dry_code == 0
        assert dry["data"]["dry_run"] is True
        assert transport.requests == []

        create_code, created = invoke_cli(
            client,
            [
                "transaction",
                "create",
                "--file",
                "-",
                "--idempotency-key",
                "cli-e2e-create-0001",
                "--execute",
            ],
            payload,
        )
        transaction_id = created["data"]["id"]
        assert create_code == 0
        assert created["data"]["revision"] == 1

        patch_code, patched = invoke_cli(
            client,
            [
                "transaction",
                "patch",
                transaction_id,
                "--file",
                "-",
                "--expected-revision",
                "1",
                "--idempotency-key",
                "cli-e2e-patch-0001",
                "--execute",
            ],
            {"amount_minor": 2880},
        )
        assert patch_code == 0
        assert patched["data"]["revision"] == 2

        delete_code, deleted = invoke_cli(
            client,
            [
                "transaction",
                "delete",
                transaction_id,
                "--expected-revision",
                "2",
                "--idempotency-key",
                "cli-e2e-delete-0001",
                "--execute",
            ],
        )
        assert delete_code == 0
        assert deleted["data"]["revision"] == 3
        assert deleted["data"]["deleted_at"] is not None

        restore_code, restored = invoke_cli(
            client,
            [
                "transaction",
                "restore",
                transaction_id,
                "--expected-revision",
                "3",
                "--idempotency-key",
                "cli-e2e-restore-0001",
                "--execute",
            ],
        )
        assert restore_code == 0
        assert restored["data"]["revision"] == 4
        assert restored["data"]["deleted_at"] is None

        stale_code, stale = invoke_cli(
            client,
            [
                "transaction",
                "patch",
                transaction_id,
                "--file",
                "-",
                "--expected-revision",
                "1",
                "--execute",
            ],
            {"amount_minor": 3999},
        )
        assert stale_code == 20
        assert stale["error"]["code"] == "REVISION_CONFLICT"
        assert stale["error"]["details"]["current_revision"] == 4
    finally:
        test_client.__exit__(None, None, None)


def test_mcp_real_server_capability_gating_errors_and_draft_flow(tmp_path: Path):
    test_client, client, _ = make_client(tmp_path)
    try:
        capabilities = client.get_capabilities().data
        server = create_mcp_server(client)
        names = {tool.name for tool in asyncio.run(server.list_tools())}

        missing = asyncio.run(
            server.call_tool(
                "get_transaction",
                {"transaction_id": "txn_missing0001"},
            )
        )
        assert missing.is_error is False
        assert missing.structured_content["error"]["code"] == "NOT_FOUND"
        assert missing.structured_content["error"]["request_id"].startswith("req_")

        draft_tools = {
            "create_transaction_draft",
            "preview_transaction_draft",
            "commit_transaction_draft",
        }
        if "draft_confirmation" not in capabilities.features:
            assert names.isdisjoint(draft_tools)
            return

        assert draft_tools <= names
        created = asyncio.run(
            server.call_tool(
                "create_transaction_draft",
                {
                    "operation": "create",
                    "proposal": transaction_payload("mcp-e2e-event-0001"),
                    "idempotency_key": "mcp-e2e-draft-create-0001",
                },
            )
        )
        assert created.is_error is False
        assert "error" not in created.structured_content
        draft_id = created.structured_content["data"]["id"]

        preview = asyncio.run(
            server.call_tool(
                "preview_transaction_draft",
                {
                    "draft_id": draft_id,
                    "idempotency_key": "mcp-e2e-draft-preview-0001",
                },
            )
        )
        assert preview.is_error is False
        preview_data = preview.structured_content["data"]
        assert preview_data["confirmation_token"]

        committed = asyncio.run(
            server.call_tool(
                "commit_transaction_draft",
                {
                    "draft_id": draft_id,
                    "confirmation_token": preview_data["confirmation_token"],
                    "expected_revision": preview_data["draft"]["revision"],
                    "idempotency_key": "mcp-e2e-draft-commit-0001",
                },
            )
        )
        assert committed.is_error is False
        assert "error" not in committed.structured_content
        transaction_id = committed.structured_content["data"]["id"]
        assert client.get_transaction(transaction_id).data.source.kind == "mcp"
    finally:
        test_client.__exit__(None, None, None)
