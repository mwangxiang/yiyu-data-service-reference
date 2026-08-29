from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from .errors import APIError
from .models import DeleteCommand, TransactionChanges, TransactionCreate


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def format_timestamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def draft_has_expired(row: sqlite3.Row, *, now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone.utc)
    return row["status"] == "pending" and parse_timestamp(row["expires_at"]) <= current


def canonical_content_hash(
    *,
    operation: str,
    target_type: str,
    target_id: str | None,
    expected_revision: int | None,
    proposal: dict[str, Any],
    expires_at: str,
) -> str:
    value = {
        "operation": operation,
        "target_type": target_type,
        "target_id": target_id,
        "expected_revision": expected_revision,
        "proposal": proposal,
        "expires_at": expires_at,
    }
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def scopes_hash(scopes: frozenset[str]) -> str:
    encoded = json.dumps(sorted(scopes), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def confirmation_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validate_proposal(operation: str, proposal: dict[str, Any]) -> dict[str, Any]:
    try:
        if operation == "create":
            normalized = TransactionCreate.model_validate(proposal).model_dump(mode="json")
            if normalized.get("id") is None:
                normalized.pop("id")
            return normalized
        if operation == "update":
            parsed = TransactionChanges.model_validate(proposal)
            if not parsed.model_fields_set:
                raise ValueError("update proposal must not be empty")
            return parsed.model_dump(mode="json", exclude_unset=True)
        if operation == "delete":
            return DeleteCommand.model_validate(proposal).model_dump(mode="json", exclude_none=True)
    except (ValidationError, ValueError) as error:
        details: list[dict[str, Any]] = []
        if isinstance(error, ValidationError):
            for item in error.errors():
                details.append(
                    {
                        "location": [str(part) for part in item.get("loc", ())],
                        "message": item.get("msg", "Invalid proposal"),
                    }
                )
        else:
            details.append({"location": ["proposal"], "message": str(error)})
        raise APIError(
            400,
            "VALIDATION_FAILED",
            "The draft proposal is invalid",
            {"errors": details},
        ) from error
    raise APIError(400, "VALIDATION_FAILED", "Unsupported draft operation")


def draft_from_row(row: sqlite3.Row, *, include_note: bool) -> dict[str, Any]:
    proposal = json.loads(row["proposal_json"])
    if not include_note:
        proposal.pop("note", None)
    status = "expired" if draft_has_expired(row) else row["status"]
    return {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "operation": row["operation"],
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "expected_revision": row["expected_revision"],
        "proposal": proposal,
        "status": status,
        "content_hash": row["content_hash"],
        "expires_at": row["expires_at"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }


def build_diff(
    *,
    operation: str,
    normalized: dict[str, Any],
    current: dict[str, Any] | None,
    include_note: bool,
) -> list[dict[str, Any]]:
    if operation == "create":
        return [
            {"path": f"/{field}", "before": None, "after": value}
            for field, value in sorted(normalized.items())
            if include_note or field != "note"
        ]
    if operation == "update":
        assert current is not None
        return [
            {"path": f"/{field}", "before": current.get(field), "after": value}
            for field, value in sorted(normalized.items())
            if current.get(field) != value and (include_note or field != "note")
        ]
    safe_current = dict(current or {})
    if not include_note:
        safe_current.pop("note", None)
    return [{"path": "/", "before": safe_current, "after": None}]
