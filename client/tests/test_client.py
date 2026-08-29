from __future__ import annotations

import json

import pytest

from yiyu_client import (
    MockTransport,
    ProtocolError,
    RevisionConflictError,
    TransportResponse,
    YiYuClient,
)


META = {"request_id": "req_test0001", "server_knowledge": 12}


def envelope(data):
    return {"data": data, "meta": META}


def source(kind="cli"):
    return {
        "kind": kind,
        "client_id": "client_test",
        "external_id": "event_test0001",
        "confidence": 0.99,
        "rule_id": None,
    }


def transaction(*, revision=3, deleted_at=None):
    return {
        "id": "txn_test0001",
        "dataset_id": "ds_test0001",
        "type": "expense",
        "amount_minor": 3880,
        "currency": "CNY",
        "occurred_at": "2026-08-29T12:30:00+08:00",
        "book_id": "book_test0001",
        "account_id": "acc_test0001",
        "from_account_id": None,
        "to_account_id": None,
        "category_id": "cat_test0001",
        "tag_ids": ["tag_test0001"],
        "payee": "示例商户",
        "note": "纯虚假测试账单",
        "excluded_from_budget": False,
        "excluded_from_income_expense": False,
        "source": source(),
        "revision": revision,
        "created_at": "2026-08-29T12:31:00+08:00",
        "updated_at": "2026-08-29T12:31:00+08:00",
        "deleted_at": deleted_at,
    }


def transaction_create():
    data = transaction()
    for key in ("dataset_id", "revision", "created_at", "updated_at", "deleted_at"):
        data.pop(key)
    data.pop("id")
    return data


def test_transaction_page_normalization_and_authorization_header():
    def handler(method, path, headers, params, body):
        assert method == "GET"
        assert path == "/datasets/ds_test0001/transactions"
        assert headers["Authorization"] == "Bearer pat_fake"
        assert params["occurred_from"] == "2026-08-01"
        return TransportResponse(
            200,
            envelope(
                {
                    "transactions": [transaction()],
                    "next_cursor": "cursor_test_00000001",
                    "has_more": True,
                }
            ),
        )

    client = YiYuClient(
        token="pat_fake",
        dataset_id="ds_test0001",
        transport=MockTransport(handler),
    )
    result = client.list_transactions(start="2026-08-01")
    assert result.data.items[0].amount_minor == 3880
    assert result.data.next_cursor == "cursor_test_00000001"
    assert result.data.has_more is True
    assert result.meta.request_id == "req_test0001"


def test_create_sends_idempotency_key_and_preserves_null_contract_fields():
    transport = MockTransport(
        lambda *_: TransportResponse(
            201,
            envelope(transaction()),
            {"ETag": '"txn_test0001:3"', "Idempotency-Replayed": "false"},
        )
    )
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)
    result = client.create_transaction(
        transaction_create(),
        idempotency_key="notification:test:00000001",
    )
    call = transport.requests[0]
    assert call["headers"]["Idempotency-Key"] == "notification:test:00000001"
    assert "id" not in call["json"]
    assert call["json"]["from_account_id"] is None
    assert call["json"]["source"]["rule_id"] is None
    assert result.etag == '"txn_test0001:3"'
    assert result.idempotency_replayed is False


def test_update_delete_and_restore_use_contract_preconditions():
    transport = MockTransport(lambda *_: TransportResponse(200, envelope(transaction(revision=4))))
    client = YiYuClient(dataset_id="ds_test0001", transport=transport)

    client.update_transaction(
        "txn_test0001",
        {"note": "虚假新备注"},
        expected_revision=3,
    )
    client.delete_transaction("txn_test0001", expected_revision=4, reason="duplicate")
    client.restore_transaction(
        "txn_test0001",
        expected_revision=5,
        reason="mistake",
        idempotency_key="restore:txn_test0001:5",
    )

    patch, delete, restore = transport.requests
    assert patch["headers"]["If-Match"] == '"txn_test0001:3"'
    assert patch["json"] == {"note": "虚假新备注"}
    assert delete["headers"]["If-Match"] == '"txn_test0001:4"'
    assert delete["json"] is None
    assert restore["headers"]["If-Match"] == '"txn_test0001:5"'
    assert restore["headers"]["Idempotency-Key"] == "restore:txn_test0001:5"
    assert restore["json"] == {"reason": "mistake"}


def test_revision_conflict_is_typed_and_keeps_safe_details():
    payload = {
        "error": {
            "code": "REVISION_CONFLICT",
            "message": "stale revision",
            "request_id": "req_conflict01",
            "details": {"expected_revision": 2, "current_revision": 3},
        }
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(412, payload)),
    )
    with pytest.raises(RevisionConflictError) as caught:
        client.get_transaction("txn_test0001")
    assert caught.value.status_code == 412
    assert caught.value.request_id == "req_conflict01"
    assert caught.value.details["current_revision"] == 3
    assert caught.value.exit_code == 20


def test_success_without_envelope_is_protocol_error():
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(200, {"transactions": []})),
    )
    with pytest.raises(ProtocolError):
        client.list_transactions()


def test_error_serialization_is_stable_json_shape():
    payload = {
        "error": {
            "code": "REVISION_CONFLICT",
            "message": "stale revision",
            "request_id": "req_conflict01",
            "details": {"current_revision": 3},
        }
    }
    client = YiYuClient(
        dataset_id="ds_test0001",
        transport=MockTransport(lambda *_: TransportResponse(412, payload)),
    )
    with pytest.raises(RevisionConflictError) as caught:
        client.get_transaction("txn_test0001")
    serialized = json.loads(json.dumps(caught.value.as_error()))
    assert serialized["error"]["code"] == "REVISION_CONFLICT"
    assert serialized["error"]["request_id"] == "req_conflict01"
