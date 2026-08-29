from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator


CONTRACT_ROOT = Path(__file__).resolve().parents[1]
VALIDATOR_PATH = CONTRACT_ROOT / "scripts" / "validate_contract.py"
SPEC = importlib.util.spec_from_file_location("validate_contract", VALIDATOR_PATH)
assert SPEC and SPEC.loader
validator_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator_module)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_full_contract_validator_passes() -> None:
    results = validator_module.validate()
    assert "Public-safety scan: passed" in results


def test_transaction_money_rejects_float_and_zero() -> None:
    schemas = validator_module.schema_documents()
    root = schemas[(CONTRACT_ROOT / "schemas" / "requests.schema.json").resolve()]
    selected = {"$ref": f"{root['$id']}#/$defs/TransactionCreate"}
    schema_validator = Draft202012Validator(
        selected, registry=validator_module.build_schema_registry(schemas)
    )
    valid = load(CONTRACT_ROOT / "fixtures" / "create-transaction.request.json")

    floating = {**valid, "amount_minor": 25.8}
    zero = {**valid, "amount_minor": 0}
    assert not schema_validator.is_valid(floating)
    assert not schema_validator.is_valid(zero)


def test_transfer_requires_atomic_from_and_to_accounts() -> None:
    schemas = validator_module.schema_documents()
    root = schemas[(CONTRACT_ROOT / "schemas" / "requests.schema.json").resolve()]
    selected = {"$ref": f"{root['$id']}#/$defs/TransactionCreate"}
    schema_validator = Draft202012Validator(
        selected, registry=validator_module.build_schema_registry(schemas)
    )
    request = load(CONTRACT_ROOT / "fixtures" / "create-transaction.request.json")
    invalid_transfer = {
        **request,
        "type": "transfer",
        "account_id": None,
        "from_account_id": "acc_demo0001",
        "to_account_id": None,
    }
    assert not schema_validator.is_valid(invalid_transfer)


def test_error_registry_is_exactly_the_schema_enum() -> None:
    registry = load(CONTRACT_ROOT / "registries" / "error-codes.json")
    common = load(CONTRACT_ROOT / "schemas" / "common.schema.json")
    assert {entry["code"] for entry in registry["errors"]} == set(
        common["$defs"]["ErrorCode"]["enum"]
    )


def test_change_feed_fixture_freezes_boundary_and_orders_sequences() -> None:
    protocol = load(CONTRACT_ROOT / "fixtures" / "protocol-cases.json")
    case = next(item for item in protocol["cases"] if item["name"] == "change-window-is-frozen")
    pages = [load(CONTRACT_ROOT / "fixtures" / file) for file in case["pages"]]
    assert {page["data"]["until_knowledge"] for page in pages} == {108}
    assert [
        change["sequence"] for page in pages for change in page["data"]["changes"]
    ] == [106, 107, 108]
    assert pages[0]["data"]["has_more"] is True
    assert pages[-1]["data"]["has_more"] is False


@pytest.mark.parametrize(
    "operation_id,required_parameter",
    [
        ("createTransaction", "IdempotencyKey"),
        ("updateTransaction", "IfMatch"),
        ("deleteTransaction", "IfMatch"),
        ("restoreTransaction", "IfMatch"),
        ("previewDraft", "IdempotencyKey"),
        ("commitDraft", "IfMatch"),
    ],
)
def test_high_risk_operations_declare_protocol_headers(
    operation_id: str, required_parameter: str
) -> None:
    openapi = load(CONTRACT_ROOT / "openapi.yaml")
    found = None
    for _, _, operation, path_item in validator_module.operations(openapi):
        if operation["operationId"] == operation_id:
            found = validator_module.parameter_refs(operation, path_item)
            break
    assert found is not None
    assert required_parameter in found
