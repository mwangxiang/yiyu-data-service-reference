from __future__ import annotations

import json
import re
from pathlib import Path


MOBILE_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = MOBILE_ROOT.parent
CONTRACT_ROOT = PACKAGE_ROOT / "contract"


def text(relative: str) -> str:
    return (MOBILE_ROOT / relative).read_text(encoding="utf-8")


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def walk(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def test_cursor_is_opaque_string_on_both_platforms() -> None:
    kotlin_models = text("android/SyncModels.kt")
    kotlin_engine = text("android/YiYuSyncEngine.kt")
    swift_models = text("ios/SyncModels.swift")
    swift_engine = text("ios/YiYuSyncEngine.swift")

    assert "val nextCursor: String" in kotlin_models
    assert "readCursor(): String?" in kotlin_engine
    assert "pull(afterCursor: String" in kotlin_engine
    assert not re.search(r"(?:cursor|nextCursor|latestCursor)\s*:\s*Long", kotlin_models)

    assert "let nextCursor: String" in swift_models
    assert "readCursor() async throws -> String?" in swift_engine
    assert "pull(after cursor: String" in swift_engine
    assert not re.search(r"(?:cursor|nextCursor|latestCursor)\s*:\s*Int64", swift_models)


def test_change_items_use_numeric_ordering_but_have_no_cursor() -> None:
    kotlin = text("android/SyncModels.kt")
    swift = text("ios/SyncModels.swift")
    kotlin_change = kotlin.split("data class ChangeEvent(", 1)[1].split("\n)", 1)[0]
    swift_change = swift.split("struct ChangeEvent:", 1)[1].split("\n}", 1)[0]

    assert "sequence: Long" in kotlin_change
    assert "commitRevision: Long" in kotlin_change
    assert "cursor" not in kotlin_change.lower()
    assert "sequence: Int64" in swift_change
    assert "commitRevision: Int64" in swift_change
    assert "cursor" not in swift_change.lower()


def test_sync_engine_pulls_before_and_after_outbox_dispatch() -> None:
    for relative in ("android/YiYuSyncEngine.kt", "ios/YiYuSyncEngine.swift"):
        source = text(relative)
        first_pull = source.index("pullUntilCaughtUp")
        pending = source.index("pendingOutbox", first_pull)
        push = source.index("transport.push", pending)
        second_pull = source.index("pullUntilCaughtUp", push)
        assert first_pull < pending < push < second_pull
        assert "applyRemotePage" in source


def test_contract_has_no_generic_outbox_push_endpoint() -> None:
    openapi = load_json(CONTRACT_ROOT / "openapi.yaml")
    paths = set(openapi["paths"])
    assert not any(
        path.endswith(("/outbox", "/push", "/sync/operations")) for path in paths
    )
    assert "/datasets/{dataset_id}/transaction-batches" in paths
    assert "/datasets/{dataset_id}/transactions/{transaction_id}/restore" in paths


def test_transaction_batch_excludes_restore() -> None:
    requests = load_json(CONTRACT_ROOT / "schemas" / "requests.schema.json")
    batch_operation = requests["$defs"]["TransactionBatchOperation"]
    actions = {
        node["const"]
        for node in walk(batch_operation)
        if isinstance(node, dict)
        and set(node) == {"const"}
        and node["const"] in {"create", "update", "delete", "restore"}
    }
    assert actions == {"create", "update", "delete"}


def test_route_helpers_match_public_contract_paths() -> None:
    openapi = load_json(CONTRACT_ROOT / "openapi.yaml")
    paths = set(openapi["paths"])
    required = {
        "/datasets/{dataset_id}/transactions",
        "/datasets/{dataset_id}/transactions/{transaction_id}",
        "/datasets/{dataset_id}/transactions/{transaction_id}/restore",
        "/datasets/{dataset_id}/transaction-batches",
        "/datasets/{dataset_id}/books",
        "/datasets/{dataset_id}/books/{book_id}",
        "/datasets/{dataset_id}/accounts",
        "/datasets/{dataset_id}/accounts/{account_id}",
        "/datasets/{dataset_id}/categories",
        "/datasets/{dataset_id}/categories/{category_id}",
        "/datasets/{dataset_id}/tags",
        "/datasets/{dataset_id}/tags/{tag_id}",
    }
    assert required <= paths

    kotlin = text("android/ContractRoute.kt")
    swift = text("ios/ContractRoute.swift")
    for segment in (
        "transactions",
        "transaction-batches",
        "books",
        "accounts",
        "categories",
        "tags",
    ):
        assert segment in kotlin
        assert segment in swift
    assert "transactionBatchEligible = false" in kotlin
    assert "transactionBatchEligible: false" in swift

