"""Typed wire models for YiYu Data Service v1.

Models intentionally accept additive fields so a newer server can remain
compatible with an older client. Known fields stay typed and are never renamed
by the CLI or MCP layers.
"""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field


class WireModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class ApiMeta(WireModel):
    request_id: str
    server_knowledge: int


T = TypeVar("T")


class ApiResult(WireModel, Generic[T]):
    data: T
    meta: ApiMeta
    etag: str | None = None
    idempotency_replayed: bool | None = None


class Page(WireModel, Generic[T]):
    items: list[T] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class Dataset(WireModel):
    id: str
    name: str
    default_currency: str
    timezone: str
    schema_version: int = 1
    revision: int
    created_at: str
    updated_at: str
    deleted_at: str | None = None


class ReferenceEntity(WireModel):
    id: str
    dataset_id: str
    name: str
    archived: bool
    sort_order: int
    revision: int
    created_at: str
    updated_at: str
    deleted_at: str | None = None


class Book(ReferenceEntity):
    currency: str


class Account(ReferenceEntity):
    kind: str
    currency: str
    balance_minor: int | None = None
    opening_balance_minor: int | None = None
    credit_limit_minor: int | None = None
    note: str | None = None


class Category(ReferenceEntity):
    direction: Literal["income", "expense", "both"] | str
    parent_id: str | None = None


class Tag(ReferenceEntity):
    color: str | None = None


class TransactionSource(WireModel):
    kind: str
    client_id: str | None = None
    external_id: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    rule_id: str | None = None


TransactionType = Literal[
    "income",
    "expense",
    "transfer",
    "refund",
    "reimbursement",
    "receivable",
    "payable",
    "adjustment",
]


class TransactionCreate(WireModel):
    id: str | None = None
    type: TransactionType | str
    amount_minor: int = Field(gt=0)
    currency: str = Field(pattern="^[A-Z]{3}$")
    occurred_at: str
    book_id: str
    account_id: str | None = None
    from_account_id: str | None = None
    to_account_id: str | None = None
    category_id: str | None = None
    tag_ids: list[str] = Field(default_factory=list)
    payee: str | None = None
    note: str | None = None
    excluded_from_budget: bool = False
    excluded_from_income_expense: bool = False
    source: TransactionSource


class Transaction(TransactionCreate):
    id: str
    dataset_id: str
    revision: int
    created_at: str
    updated_at: str
    deleted_at: str | None = None


DraftOperation = Literal["create", "update", "delete"]


class DraftCreate(WireModel):
    operation: DraftOperation
    target_type: Literal["transaction"] = "transaction"
    proposal: dict[str, Any] = Field(default_factory=dict)
    target_id: str | None = None
    expected_revision: int | None = None
    expires_at: str | None = None


class Draft(DraftCreate):
    id: str
    dataset_id: str
    status: Literal["pending", "committed", "cancelled", "expired"] | str
    content_hash: str
    expires_at: str
    revision: int
    created_at: str
    updated_at: str
    deleted_at: str | None = None


class DraftPreview(WireModel):
    draft: Draft
    normalized: dict[str, Any] = Field(default_factory=dict)
    diff: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    confirmation_token: str | None = None
    confirmation_expires_at: str | None = None


class Change(WireModel):
    sequence: int
    entity: str
    operation: str
    id: str
    revision: int | None = None
    value: dict[str, Any] | None = None


class Conflict(WireModel):
    id: str
    dataset_id: str
    entity_type: str
    entity_id: str
    base_revision: int
    current_revision: int
    local_value: dict[str, Any]
    current_value: dict[str, Any]
    status: Literal["open", "resolved"] | str
    created_at: str
    resolved_at: str | None = None


class CapabilitySet(WireModel):
    api_version: str
    schema_version: int
    features: list[str] = Field(default_factory=list)
    supported_transaction_types: list[str] = Field(default_factory=list)
    supported_scopes: list[str] = Field(default_factory=list)
    limits: dict[str, int] = Field(default_factory=dict)
