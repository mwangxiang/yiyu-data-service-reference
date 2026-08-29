from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    default_currency TEXT NOT NULL,
    timezone TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS books (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    name TEXT NOT NULL,
    currency TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    currency TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS categories (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    parent_id TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS tags (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    name TEXT NOT NULL,
    color TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    type TEXT NOT NULL CHECK(type IN ('expense', 'income', 'transfer', 'refund', 'reimbursement', 'receivable', 'payable', 'adjustment')),
    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
    currency TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    book_id TEXT NOT NULL,
    account_id TEXT,
    from_account_id TEXT,
    to_account_id TEXT,
    category_id TEXT,
    tag_ids_json TEXT NOT NULL DEFAULT '[]',
    payee TEXT,
    note TEXT,
    excluded_from_budget INTEGER NOT NULL DEFAULT 0,
    excluded_from_income_expense INTEGER NOT NULL DEFAULT 0,
    source_kind TEXT NOT NULL,
    source_client_id TEXT,
    source_external_id TEXT,
    source_confidence REAL,
    source_rule_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_transaction_external_source
ON transactions(dataset_id, source_kind, source_client_id, source_external_id)
WHERE source_client_id IS NOT NULL AND source_external_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_transactions_dataset_occurred
ON transactions(dataset_id, occurred_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS changes (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL,
    entity TEXT NOT NULL,
    operation TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    value_json TEXT,
    deleted_at TEXT,
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_changes_dataset_sequence
ON changes(dataset_id, sequence);

CREATE TABLE IF NOT EXISTS audit_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    dataset_id TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    before_revision INTEGER,
    after_revision INTEGER,
    request_id TEXT NOT NULL,
    idempotency_key_hash TEXT,
    source_kind TEXT NOT NULL,
    reason TEXT,
    diff_json TEXT,
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_dataset_sequence
ON audit_events(dataset_id, sequence DESC);

CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    operation TEXT NOT NULL CHECK(operation IN ('create', 'update', 'delete')),
    target_type TEXT NOT NULL DEFAULT 'transaction',
    target_id TEXT,
    expected_revision INTEGER,
    proposal_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'committed', 'cancelled', 'expired')),
    content_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_drafts_dataset_status_updated
ON drafts(dataset_id, status, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS confirmation_tokens (
    token_hash TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    draft_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    draft_content_hash TEXT NOT NULL,
    draft_revision INTEGER NOT NULL,
    target_expected_revision INTEGER,
    scopes_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_at TEXT,
    invalidated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_confirmation_draft
ON confirmation_tokens(dataset_id, draft_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pats (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS idempotency_records (
    principal_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    route TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    entity_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(principal_id, dataset_id, route, key_hash)
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            self._migrate_alpha(connection)

    @staticmethod
    def _migrate_alpha(connection: sqlite3.Connection) -> None:
        """Keep early alpha databases usable while the public v1 contract settles.

        These additive migrations contain no legacy YiYu/backup knowledge; they
        only upgrade databases previously created by this reference server.
        """

        additions: dict[str, dict[str, str]] = {
            "datasets": {
                "default_currency": "TEXT NOT NULL DEFAULT 'CNY'",
                "schema_version": "INTEGER NOT NULL DEFAULT 1",
                "revision": "INTEGER NOT NULL DEFAULT 1",
                "updated_at": "TEXT NOT NULL DEFAULT '1970-01-01T00:00:00.000Z'",
                "deleted_at": "TEXT",
            },
            "books": {
                "currency": "TEXT NOT NULL DEFAULT 'CNY'",
                "archived": "INTEGER NOT NULL DEFAULT 0",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
            },
            "accounts": {
                "archived": "INTEGER NOT NULL DEFAULT 0",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
            },
            "categories": {
                "archived": "INTEGER NOT NULL DEFAULT 0",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
            },
            "tags": {
                "color": "TEXT",
                "archived": "INTEGER NOT NULL DEFAULT 0",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
            },
            "transactions": {"payee": "TEXT"},
            "audit_events": {
                "source_kind": "TEXT NOT NULL DEFAULT 'api'",
                "reason": "TEXT",
            },
        }
        for table, columns in additions.items():
            existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

        dataset_columns = {row["name"] for row in connection.execute("PRAGMA table_info(datasets)")}
        if "currency" in dataset_columns:
            connection.execute(
                "UPDATE datasets SET default_currency = currency WHERE currency IS NOT NULL"
            )
        connection.execute(
            "UPDATE datasets SET updated_at = created_at WHERE updated_at = '1970-01-01T00:00:00.000Z'"
        )

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
        finally:
            connection.close()

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()

    def max_knowledge(self, dataset_id: str | None = None, connection: sqlite3.Connection | None = None) -> int:
        query = "SELECT COALESCE(MAX(sequence), 0) AS value FROM changes"
        params: tuple[Any, ...] = ()
        if dataset_id is not None:
            query += " WHERE dataset_id = ?"
            params = (dataset_id,)
        if connection is not None:
            return int(connection.execute(query, params).fetchone()["value"])
        with self.connect() as current:
            return int(current.execute(query, params).fetchone()["value"])

    def add_pat(self, *, token: str, token_id: str, name: str, scopes: set[str] | frozenset[str], now: str) -> None:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self.write() as connection:
            connection.execute(
                """
                INSERT INTO pats(id, name, token_hash, scopes_json, active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(token_hash) DO UPDATE SET
                    name = excluded.name,
                    scopes_json = excluded.scopes_json,
                    active = 1
                """,
                (token_id, name, token_hash, json.dumps(sorted(scopes)), now),
            )


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}
