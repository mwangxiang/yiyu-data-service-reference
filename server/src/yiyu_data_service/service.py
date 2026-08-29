from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from .auth import Principal
from .database import Database, row_to_dict
from .errors import APIError
from .models import TransactionCreate, TransactionFields


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def key_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def require_dataset(connection: sqlite3.Connection, dataset_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise APIError(404, "NOT_FOUND", "Dataset not found", {"dataset_id": dataset_id})
    return row


def transaction_from_row(row: sqlite3.Row, *, include_note: bool = True) -> dict[str, Any]:
    value = {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "type": row["type"],
        "amount_minor": row["amount_minor"],
        "currency": row["currency"],
        "occurred_at": row["occurred_at"],
        "book_id": row["book_id"],
        "account_id": row["account_id"],
        "from_account_id": row["from_account_id"],
        "to_account_id": row["to_account_id"],
        "category_id": row["category_id"],
        "tag_ids": json.loads(row["tag_ids_json"]),
        "payee": row["payee"],
        "excluded_from_budget": bool(row["excluded_from_budget"]),
        "excluded_from_income_expense": bool(row["excluded_from_income_expense"]),
        "source": {
            "kind": row["source_kind"],
            "client_id": row["source_client_id"],
            "external_id": row["source_external_id"],
            "confidence": row["source_confidence"],
            "rule_id": row["source_rule_id"],
        },
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }
    if include_note:
        value["note"] = row["note"]
    return value


def _reference_exists(connection: sqlite3.Connection, table: str, dataset_id: str, entity_id: str) -> bool:
    return (
        connection.execute(
            f"SELECT 1 FROM {table} WHERE dataset_id = ? AND id = ? AND deleted_at IS NULL",
            (dataset_id, entity_id),
        ).fetchone()
        is not None
    )


def validate_references(connection: sqlite3.Connection, dataset_id: str, transaction: TransactionFields) -> None:
    missing: list[dict[str, str]] = []
    if not _reference_exists(connection, "books", dataset_id, transaction.book_id):
        missing.append({"entity": "book", "id": transaction.book_id})
    for account_id in {transaction.account_id, transaction.from_account_id, transaction.to_account_id} - {None}:
        if not _reference_exists(connection, "accounts", dataset_id, account_id):
            missing.append({"entity": "account", "id": account_id})
    if transaction.category_id and not _reference_exists(
        connection, "categories", dataset_id, transaction.category_id
    ):
        missing.append({"entity": "category", "id": transaction.category_id})
    for tag_id in transaction.tag_ids:
        if not _reference_exists(connection, "tags", dataset_id, tag_id):
            missing.append({"entity": "tag", "id": tag_id})
    if missing:
        raise APIError(400, "VALIDATION_FAILED", "One or more references do not exist", {"missing": missing})


def insert_transaction(
    connection: sqlite3.Connection,
    dataset_id: str,
    transaction_id: str,
    transaction: TransactionFields,
    now: str,
) -> sqlite3.Row:
    source = transaction.source
    connection.execute(
        """
        INSERT INTO transactions(
            id, dataset_id, type, amount_minor, currency, occurred_at, book_id,
            account_id, from_account_id, to_account_id, category_id, tag_ids_json,
            payee, note, excluded_from_budget, excluded_from_income_expense,
            source_kind, source_client_id, source_external_id, source_confidence, source_rule_id,
            revision, created_at, updated_at, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)
        """,
        (
            transaction_id,
            dataset_id,
            transaction.type,
            transaction.amount_minor,
            transaction.currency,
            transaction.occurred_at.isoformat(timespec="milliseconds"),
            transaction.book_id,
            transaction.account_id,
            transaction.from_account_id,
            transaction.to_account_id,
            transaction.category_id,
            json.dumps(transaction.tag_ids, ensure_ascii=False, separators=(",", ":")),
            transaction.payee,
            transaction.note,
            int(transaction.excluded_from_budget),
            int(transaction.excluded_from_income_expense),
            source.kind,
            source.client_id,
            source.external_id,
            source.confidence,
            source.rule_id,
            now,
            now,
        ),
    )
    return connection.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()


def update_transaction_row(
    connection: sqlite3.Connection, transaction_id: str, transaction: TransactionFields, now: str, revision: int
) -> sqlite3.Row:
    source = transaction.source
    connection.execute(
        """
        UPDATE transactions SET
            type = ?, amount_minor = ?, currency = ?, occurred_at = ?, book_id = ?,
            account_id = ?, from_account_id = ?, to_account_id = ?, category_id = ?,
            tag_ids_json = ?, payee = ?, note = ?, excluded_from_budget = ?, excluded_from_income_expense = ?,
            source_kind = ?, source_client_id = ?, source_external_id = ?, source_confidence = ?,
            source_rule_id = ?, revision = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            transaction.type,
            transaction.amount_minor,
            transaction.currency,
            transaction.occurred_at.isoformat(timespec="milliseconds"),
            transaction.book_id,
            transaction.account_id,
            transaction.from_account_id,
            transaction.to_account_id,
            transaction.category_id,
            json.dumps(transaction.tag_ids, ensure_ascii=False, separators=(",", ":")),
            transaction.payee,
            transaction.note,
            int(transaction.excluded_from_budget),
            int(transaction.excluded_from_income_expense),
            source.kind,
            source.client_id,
            source.external_id,
            source.confidence,
            source.rule_id,
            revision,
            now,
            transaction_id,
        ),
    )
    return connection.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()


def record_change(
    connection: sqlite3.Connection,
    *,
    dataset_id: str,
    operation: str,
    value: dict[str, Any],
    now: str,
) -> int:
    is_delete = operation == "delete"
    cursor = connection.execute(
        """
        INSERT INTO changes(dataset_id, entity, operation, entity_id, revision, value_json, deleted_at, occurred_at)
        VALUES (?, 'transaction', ?, ?, ?, ?, ?, ?)
        """,
        (
            dataset_id,
            operation,
            value["id"],
            value["revision"],
            None if is_delete else json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            value["deleted_at"] if is_delete else None,
            now,
        ),
    )
    return int(cursor.lastrowid)


def record_audit(
    connection: sqlite3.Connection,
    *,
    dataset_id: str,
    principal: Principal,
    action: str,
    entity_type: str = "transaction",
    entity_id: str,
    before_revision: int | None,
    after_revision: int | None,
    request_id: str,
    idempotency_key: str | None,
    source_kind: str,
    reason: str | None,
    changed_fields: list[str],
    now: str,
) -> None:
    # Intentionally store field names, not notes, token values, or full request bodies.
    connection.execute(
        """
        INSERT INTO audit_events(
            id, dataset_id, actor_type, actor_id, action, entity_type, entity_id,
            before_revision, after_revision, request_id, idempotency_key_hash,
            source_kind, reason, diff_json, occurred_at
        ) VALUES (?, ?, 'oauth_client', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id("audit"),
            dataset_id,
            principal.id,
            action,
            entity_type,
            entity_id,
            before_revision,
            after_revision,
            request_id,
            f"sha256:{key_hash(idempotency_key)}" if idempotency_key else None,
            source_kind,
            reason,
            json.dumps({"changed_fields": sorted(changed_fields)}, separators=(",", ":")),
            now,
        ),
    )


def get_idempotent_response(
    connection: sqlite3.Connection,
    *,
    principal_id: str,
    dataset_id: str,
    route: str,
    idempotency_key: str,
    request_hash: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT request_hash, response_json FROM idempotency_records
        WHERE principal_id = ? AND dataset_id = ? AND route = ? AND key_hash = ?
        """,
        (principal_id, dataset_id, route, key_hash(idempotency_key)),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise APIError(
            409,
            "IDEMPOTENCY_CONFLICT",
            "The Idempotency-Key was already used with a different request",
            {"route": route},
        )
    return json.loads(row["response_json"])


def store_idempotent_response(
    connection: sqlite3.Connection,
    *,
    principal_id: str,
    dataset_id: str,
    route: str,
    idempotency_key: str,
    request_hash: str,
    response: dict[str, Any],
    entity_id: str,
    now: str,
) -> None:
    connection.execute(
        """
        INSERT INTO idempotency_records(
            principal_id, dataset_id, route, key_hash, request_hash,
            status_code, response_json, entity_id, created_at
        ) VALUES (?, ?, ?, ?, ?, 200, ?, ?, ?)
        """,
        (
            principal_id,
            dataset_id,
            route,
            key_hash(idempotency_key),
            request_hash,
            json.dumps(response, ensure_ascii=False, separators=(",", ":")),
            entity_id,
            now,
        ),
    )


def seed_demo(database: Database) -> None:
    now = "2026-08-29T00:00:00.000Z"
    with database.write() as connection:
        if connection.execute("SELECT 1 FROM datasets LIMIT 1").fetchone() is not None:
            return
        connection.execute(
            """INSERT INTO datasets(
                   id, name, default_currency, timezone, schema_version, revision,
                   created_at, updated_at, deleted_at
               ) VALUES (?, ?, ?, ?, 1, 1, ?, ?, NULL)""",
            ("ds_demo001", "虚假演示账套", "CNY", "Asia/Shanghai", now, now),
        )
        connection.execute(
            """INSERT INTO books(
                   id, dataset_id, name, currency, archived, sort_order, created_at, updated_at
               ) VALUES (?, ?, ?, 'CNY', 0, 0, ?, ?)""",
            ("book_daily001", "ds_demo001", "虚假日常账本", now, now),
        )
        connection.executemany(
            """INSERT INTO accounts(id, dataset_id, name, type, currency, created_at, updated_at)
               VALUES (?, 'ds_demo001', ?, ?, 'CNY', ?, ?)""",
            [
                ("acc_demo_cash", "演示现金", "cash", now, now),
                ("acc_demo_card", "演示银行卡（尾号0000）", "bank", now, now),
            ],
        )
        connection.executemany(
            """INSERT INTO categories(id, dataset_id, name, kind, parent_id, created_at, updated_at)
               VALUES (?, 'ds_demo001', ?, ?, NULL, ?, ?)""",
            [
                ("cat_demo_food", "演示餐饮", "expense", now, now),
                ("cat_demo_salary", "演示收入", "income", now, now),
            ],
        )
        connection.execute(
            "INSERT INTO tags(id, dataset_id, name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("tag_demo001", "ds_demo001", "虚假标签", now, now),
        )


def sqlite_conflict(error: sqlite3.IntegrityError) -> APIError:
    message = str(error)
    if "uq_transaction_external_source" in message or "transactions.dataset_id" in message:
        return APIError(
            409,
            "IDEMPOTENCY_CONFLICT",
            "A transaction with the same external source already exists",
        )
    if "transactions.id" in message:
        return APIError(409, "IDEMPOTENCY_CONFLICT", "A transaction with this id already exists")
    return APIError(400, "VALIDATION_FAILED", "The transaction violates a data constraint")
