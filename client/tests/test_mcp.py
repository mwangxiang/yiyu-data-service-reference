from __future__ import annotations

import asyncio

from yiyu_client import MockTransport, TransportResponse, YiYuClient
from yiyu_client.mcp_server import create_mcp_server

from test_client import envelope, transaction


def draft():
    return {
        "id": "draft_test0001",
        "dataset_id": "ds_test0001",
        "operation": "delete",
        "target_type": "transaction",
        "target_id": "txn_test0001",
        "expected_revision": 3,
        "proposal": {},
        "status": "pending",
        "content_hash": "sha256:" + "a" * 64,
        "expires_at": "2026-08-29T19:00:00+08:00",
        "revision": 1,
        "created_at": "2026-08-29T18:00:00+08:00",
        "updated_at": "2026-08-29T18:00:00+08:00",
        "deleted_at": None,
    }


def test_mcp_tools_publish_read_write_and_delete_semantics():
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(500, {})),
    )
    server = create_mcp_server(
        client,
        features={"transaction_crud", "draft_confirmation"},
    )
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    assert tools["search_transactions"].annotations.read_only_hint is True
    assert tools["create_transaction_draft"].annotations.read_only_hint is False
    assert tools["create_transaction_draft"].annotations.destructive_hint is False
    assert tools["commit_transaction_draft"].annotations.idempotent_hint is True
    assert tools["confirm_transaction_delete"].annotations.destructive_hint is True
    assert "update_transaction" not in tools
    assert "delete_transaction" not in tools
    assert "auto_post_transaction" not in tools


def test_preview_delete_creates_draft_then_previews_it():
    def handler(method, path, headers, params, body):
        if path.endswith("/drafts"):
            assert method == "POST"
            assert body["operation"] == "delete"
            assert body["target_type"] == "transaction"
            return TransportResponse(201, envelope(draft()))
        if path.endswith("/drafts/draft_test0001/preview"):
            return TransportResponse(
                200,
                envelope(
                    {
                        "draft": draft(),
                        "normalized": {},
                        "diff": [{"path": "/deleted_at", "before": None, "after": "pending"}],
                        "warnings": ["soft delete"],
                        "missing_fields": [],
                        "confirmation_token": "confirm_test_token_0000000001",
                        "confirmation_expires_at": "2026-08-29T18:05:00+08:00",
                    }
                ),
            )
        raise AssertionError(path)

    transport = MockTransport(handler)
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)
    server = create_mcp_server(
        client,
        features={"transaction_crud", "draft_confirmation"},
    )
    result = asyncio.run(
        server.call_tool(
            "preview_transaction_delete",
            {
                "transaction_id": "txn_test0001",
                "expected_revision": 3,
                "idempotency_key": "draft-delete:txn_test0001:3",
            },
        )
    )
    assert result.is_error is False
    assert len(transport.requests) == 2
    assert transport.requests[0]["headers"]["Idempotency-Key"] == "draft-delete:txn_test0001:3"


def test_commit_tool_passes_confirmation_only_to_commit_endpoint():
    transport = MockTransport(lambda *_: TransportResponse(200, envelope(transaction(revision=4))))
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)
    server = create_mcp_server(
        client,
        features={"transaction_crud", "draft_confirmation"},
    )
    result = asyncio.run(
        server.call_tool(
            "commit_transaction_draft",
            {
                "draft_id": "draft_test0001",
                "confirmation_token": "confirm_test_token_0000000001",
                "expected_revision": 1,
                "idempotency_key": "commit:draft_test0001:1",
            },
        )
    )
    assert result.is_error is False
    call = transport.requests[0]
    assert call["path"].endswith("/drafts/draft_test0001/commit")
    assert call["json"] == {"confirmation_token": "confirm_test_token_0000000001"}
    assert call["headers"]["Idempotency-Key"] == "commit:draft_test0001:1"


def test_unadvertised_draft_and_conflict_tools_are_hidden():
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(500, {})),
    )
    server = create_mcp_server(client, features={"transaction_crud"})
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert "get_transaction" in names
    assert "create_transaction_draft" not in names
    assert "preview_transaction_draft" not in names
    assert "commit_transaction_draft" not in names
    assert "list_conflicts" not in names


def test_api_errors_are_returned_as_structured_tool_results():
    response = {
        "error": {
            "code": "NOT_FOUND",
            "message": "Transaction not found",
            "request_id": "req_missing01",
            "details": {"transaction_id": "txn_missing0001"},
        }
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(404, response)),
    )
    server = create_mcp_server(client, features={"transaction_crud"})
    result = asyncio.run(
        server.call_tool(
            "get_transaction",
            {"transaction_id": "txn_missing0001"},
        )
    )
    assert result.is_error is False
    assert result.structured_content["error"]["code"] == "NOT_FOUND"
    assert result.structured_content["error"]["request_id"] == "req_missing01"
