from __future__ import annotations

import json

from yiyu_client import MockTransport, TransportResponse, YiYuClient
from yiyu_client.cli import main

from test_client import META, envelope, transaction, transaction_create


def test_mutation_is_dry_run_without_execute(tmp_path, capsys):
    input_file = tmp_path / "transaction.json"
    input_file.write_text(json.dumps(transaction_create()), encoding="utf-8")

    def must_not_run(*_):
        raise AssertionError("dry-run must not call the transport")

    transport = MockTransport(must_not_run)
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)
    code = main(
        [
            "transaction",
            "create",
            "--file",
            str(input_file),
            "--idempotency-key",
            "notification:test:00000001",
            "--json",
        ],
        client=client,
    )
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["data"]["dry_run"] is True
    assert output["data"]["required_flag"] == "--execute"
    assert transport.requests == []


def test_execute_sends_create_and_outputs_envelope(tmp_path, capsys):
    input_file = tmp_path / "transaction.json"
    input_file.write_text(json.dumps(transaction_create()), encoding="utf-8")
    transport = MockTransport(lambda *_: TransportResponse(201, envelope(transaction())))
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)
    code = main(
        [
            "transaction",
            "create",
            "--file",
            str(input_file),
            "--idempotency-key",
            "notification:test:00000001",
            "--execute",
        ],
        client=client,
    )
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["data"]["id"] == "txn_test0001"
    assert output["meta"] == META
    assert len(transport.requests) == 1


def test_jsonl_has_items_then_page_control(capsys):
    payload = {
        "transactions": [transaction()],
        "next_cursor": None,
        "has_more": False,
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(200, envelope(payload))),
    )
    code = main(["transaction", "list", "--jsonl"], client=client)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0
    assert lines[0]["id"] == "txn_test0001"
    assert lines[1]["_page"]["next_cursor"] is None
    assert lines[1]["_meta"] == META


def test_cli_maps_revision_conflict_to_exit_20(capsys):
    response = {
        "error": {
            "code": "REVISION_CONFLICT",
            "message": "stale",
            "request_id": "req_conflict01",
            "details": {"current_revision": 4},
        }
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(412, response)),
    )
    code = main(["transaction", "get", "txn_test0001"], client=client)
    output = json.loads(capsys.readouterr().out)
    assert code == 20
    assert output["error"]["code"] == "REVISION_CONFLICT"


def test_cli_usage_errors_are_structured_json(capsys):
    code = main(["transaction", "get"])
    output = json.loads(capsys.readouterr().out)
    assert code == 2
    assert output["error"]["code"] == "CLI_USAGE_ERROR"


def test_cli_clearly_disables_unadvertised_draft_commands(capsys):
    capabilities = {
        "api_version": "v1",
        "schema_version": 1,
        "features": ["transaction_crud"],
        "supported_transaction_types": ["expense", "income"],
        "supported_scopes": ["ledger.read"],
        "limits": {
            "max_page_size": 500,
            "max_batch_operations": 100,
            "idempotency_retention_days": 30,
            "transaction_tombstone_retention_days": 90,
        },
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(
            lambda *_: TransportResponse(200, envelope(capabilities))
        ),
    )
    code = main(
        [
            "draft",
            "preview",
            "draft_test0001",
            "--idempotency-key",
            "preview:draft_test0001:1",
        ],
        client=client,
    )
    output = json.loads(capsys.readouterr().out)
    assert code == 30
    assert output["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    assert output["error"]["details"]["required_capability"] == "draft_confirmation"
