from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


TransactionType = Literal[
    "expense",
    "income",
    "transfer",
    "refund",
    "reimbursement",
    "receivable",
    "payable",
    "adjustment",
]
SourceKind = Literal["android_app", "ios_app", "cli", "mcp", "automation", "import", "api", "system"]


class SourceInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SourceKind = "api"
    client_id: str | None = Field(default=None, max_length=128)
    external_id: str | None = Field(default=None, max_length=256)
    confidence: float | None = Field(default=None, ge=0, le=1)
    rule_id: str | None = Field(default=None, max_length=120)


class TransactionFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: TransactionType
    amount_minor: int = Field(gt=0)
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    occurred_at: datetime
    book_id: str = Field(min_length=1, max_length=120)
    account_id: str | None = Field(default=None, max_length=120)
    from_account_id: str | None = Field(default=None, max_length=120)
    to_account_id: str | None = Field(default=None, max_length=120)
    category_id: str | None = Field(default=None, max_length=120)
    tag_ids: list[str] = Field(default_factory=list, max_length=64)
    payee: str | None = Field(default=None, max_length=240)
    note: str | None = Field(default=None, max_length=4000)
    excluded_from_budget: bool = False
    excluded_from_income_expense: bool = False
    source: SourceInfo = Field(default_factory=SourceInfo)

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_requires_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a UTC offset")
        return value

    @field_validator("tag_ids")
    @classmethod
    def tags_must_be_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("tag_ids must be unique")
        return value

    @model_validator(mode="after")
    def validate_accounts(self) -> "TransactionFields":
        if self.type == "transfer":
            if not self.from_account_id or not self.to_account_id:
                raise ValueError("transfer requires from_account_id and to_account_id")
            if self.from_account_id == self.to_account_id:
                raise ValueError("transfer accounts must be different")
            if self.account_id is not None:
                raise ValueError("transfer must not set account_id")
        else:
            if not self.account_id:
                raise ValueError("income and expense require account_id")
            if self.from_account_id is not None or self.to_account_id is not None:
                raise ValueError("income and expense must not set transfer accounts")
        return self


class TransactionCreate(TransactionFields):
    id: str | None = Field(default=None, pattern=r"^txn_[A-Za-z0-9][A-Za-z0-9_-]{5,63}$")


class TransactionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: TransactionType | None = None
    amount_minor: int | None = Field(default=None, gt=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    occurred_at: datetime | None = None
    book_id: str | None = Field(default=None, min_length=1, max_length=120)
    account_id: str | None = Field(default=None, max_length=120)
    from_account_id: str | None = Field(default=None, max_length=120)
    to_account_id: str | None = Field(default=None, max_length=120)
    category_id: str | None = Field(default=None, max_length=120)
    tag_ids: list[str] | None = Field(default=None, max_length=64)
    payee: str | None = Field(default=None, max_length=240)
    note: str | None = Field(default=None, max_length=4000)
    excluded_from_budget: bool | None = None
    excluded_from_income_expense: bool | None = None
    @field_validator("occurred_at")
    @classmethod
    def occurred_at_requires_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("occurred_at must include a UTC offset")
        return value

    @field_validator("tag_ids")
    @classmethod
    def tags_must_be_unique(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(value) != len(set(value)):
            raise ValueError("tag_ids must be unique")
        return value


class TransactionPatch(TransactionChanges):
    model_config = ConfigDict(extra="forbid")

    # Compatibility fields for early JSON clients. The v1 HTTP contract uses a
    # flat patch and If-Match; these two fields are not emitted by new clients.
    expected_revision: int | None = Field(default=None, gt=0)
    changes: TransactionChanges | None = None

    @model_validator(mode="after")
    def changes_must_not_be_empty(self) -> "TransactionPatch":
        flat_fields = self.model_fields_set - {"expected_revision", "changes"}
        nested_fields = self.changes.model_fields_set if self.changes is not None else set()
        if not flat_fields and not nested_fields:
            raise ValueError("changes must not be empty")
        if flat_fields and nested_fields:
            raise ValueError("use either a flat patch or the legacy changes wrapper, not both")
        return self

    def normalized_changes(self) -> dict[str, Any]:
        if self.changes is not None:
            return self.changes.model_dump(mode="json", exclude_unset=True)
        return self.model_dump(mode="json", exclude_unset=True, exclude={"expected_revision", "changes"})


class RevisionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=240)
    # Accepted for compatibility; If-Match is the canonical v1 precondition.
    expected_revision: int | None = Field(default=None, gt=0)


class DeleteCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=240)


class DraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["create", "update", "delete"]
    target_type: Literal["transaction"]
    target_id: str | None
    expected_revision: int | None = Field(default=None, gt=0)
    proposal: dict[str, Any]
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def expires_at_requires_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("expires_at must include a UTC offset")
        return value

    @model_validator(mode="after")
    def operation_target_must_agree(self) -> "DraftCreate":
        if self.operation == "create":
            if self.target_id is not None or self.expected_revision is not None:
                raise ValueError("create draft requires null target_id and expected_revision")
        elif self.target_id is None or self.expected_revision is None:
            raise ValueError("update/delete draft requires target_id and expected_revision")
        return self


class DraftPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal: dict[str, Any] | None = None
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def expires_at_requires_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("expires_at must include a UTC offset")
        return value

    @model_validator(mode="after")
    def patch_must_not_be_empty(self) -> "DraftPatch":
        if not self.model_fields_set:
            raise ValueError("draft patch must not be empty")
        if "proposal" in self.model_fields_set and self.proposal is None:
            raise ValueError("proposal cannot be null")
        if "expires_at" in self.model_fields_set and self.expires_at is None:
            raise ValueError("expires_at cannot be null")
        return self


class DraftCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_token: str | None = Field(default=None, min_length=24, max_length=4096)


class TransactionQuery(BaseModel):
    type: TransactionType | None = None
    book_id: str | None = None
    account_id: str | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    include_deleted: bool = False
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody
