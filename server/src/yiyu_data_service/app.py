from __future__ import annotations

import json
import secrets
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .auth import Principal, authenticate, require_scope
from .config import Settings
from .cursor import ChangeCursor, CursorCodec, PageCursor
from .database import Database, row_to_dict
from .drafts import (
    build_diff,
    canonical_content_hash,
    confirmation_token_hash,
    draft_from_row,
    draft_has_expired,
    format_timestamp,
    scopes_hash,
    validate_proposal,
)
from .errors import APIError
from .models import (
    DraftCommit,
    DraftCreate,
    DraftPatch,
    RevisionCommand,
    TransactionCreate,
    TransactionFields,
    TransactionPatch,
)
from .service import (
    canonical_hash,
    get_idempotent_response,
    insert_transaction,
    new_id,
    record_audit,
    record_change,
    require_dataset,
    seed_demo,
    sqlite_conflict,
    store_idempotent_response,
    transaction_from_row,
    update_transaction_row,
    utc_now,
    validate_references,
)


PrincipalDependency = Annotated[Principal, Depends(authenticate)]


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", f"req_{uuid.uuid4().hex}")


def _error_payload(request: Request, code: str, message: str, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message, "request_id": _request_id(request)}
    if details is not None:
        error["details"] = details
    return {"error": error}


def _knowledge(database: Database, dataset_id: str | None = None, connection: sqlite3.Connection | None = None) -> int:
    return database.max_knowledge(dataset_id, connection)


def _success(
    request: Request,
    database: Database,
    data: Any,
    *,
    dataset_id: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    return {
        "data": data,
        "meta": {
            "request_id": _request_id(request),
            "server_knowledge": _knowledge(database, dataset_id, connection),
        },
    }


def _parse_if_match(transaction_id: str, if_match: str | None) -> int | None:
    if if_match is None:
        return None
    value = if_match.strip()
    if value.startswith("W/"):
        value = value[2:]
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    prefix = f"{transaction_id}:"
    if not value.startswith(prefix):
        raise APIError(400, "VALIDATION_FAILED", "If-Match must contain the target transaction ETag")
    try:
        revision = int(value[len(prefix) :])
    except ValueError as error:
        raise APIError(400, "VALIDATION_FAILED", "If-Match contains an invalid revision") from error
    if revision <= 0:
        raise APIError(400, "VALIDATION_FAILED", "If-Match revision must be positive")
    return revision


def _expected_revision(transaction_id: str, body_revision: int | None, if_match: str | None) -> int:
    header_revision = _parse_if_match(transaction_id, if_match)
    if header_revision is None and body_revision is None:
        raise APIError(
            412,
            "REVISION_CONFLICT",
            "If-Match is required for this operation",
        )
    if header_revision is not None and header_revision != body_revision:
        if body_revision is None:
            return header_revision
        raise APIError(
            400,
            "VALIDATION_FAILED",
            "If-Match and expected_revision do not agree",
            {"if_match_revision": header_revision, "expected_revision": body_revision},
        )
    return header_revision if header_revision is not None else int(body_revision)


def _etag(transaction: dict[str, Any]) -> str:
    return f'"{transaction["id"]}:{transaction["revision"]}"'


def _require_idempotency_key(value: str | None) -> str:
    if value is None or not 8 <= len(value) <= 200 or any(ord(character) < 33 or ord(character) > 126 for character in value):
        raise APIError(
            400,
            "VALIDATION_FAILED",
            "Idempotency-Key must contain 8–200 visible ASCII characters",
        )
    return value


def _assert_revision(
    row: sqlite3.Row,
    expected_revision: int,
    *,
    include_note: bool,
) -> None:
    if int(row["revision"]) != expected_revision:
        raise APIError(
            412,
            "REVISION_CONFLICT",
            "Transaction was changed by another client",
            {
                "expected_revision": expected_revision,
                "current_revision": row["revision"],
                "current": transaction_from_row(row, include_note=include_note),
            },
        )


def _public_dataset(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "default_currency": row["default_currency"],
        "timezone": row["timezone"],
        "schema_version": row["schema_version"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }


def _public_reference(row: sqlite3.Row, entity: str) -> dict[str, Any]:
    common = {
        "id": row["id"],
        "dataset_id": row["dataset_id"],
        "name": row["name"],
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }
    if entity == "book":
        common.update(
            {"currency": row["currency"], "archived": bool(row["archived"]), "sort_order": row["sort_order"]}
        )
    elif entity == "account":
        common.update(
            {
                "kind": row["type"],
                "currency": row["currency"],
                "archived": bool(row["archived"]),
                "sort_order": row["sort_order"],
            }
        )
    elif entity == "category":
        common.update(
            {
                "direction": row["kind"],
                "parent_id": row["parent_id"],
                "archived": bool(row["archived"]),
                "sort_order": row["sort_order"],
            }
        )
    elif entity == "tag":
        common.update(
            {
                "color": row["color"],
                "archived": bool(row["archived"]),
                "sort_order": row["sort_order"],
            }
        )
    return common


def _redact_change_value(value: dict[str, Any] | None, principal: Principal) -> dict[str, Any] | None:
    if value is None:
        return None
    if "notes.read" not in principal.scopes and "note" in value:
        value = dict(value)
        value.pop("note", None)
    return value


def _page_offset(
    application: FastAPI,
    *,
    cursor: str | None,
    dataset_id: str,
    resource: str,
    filters: dict[str, Any],
) -> tuple[int, str]:
    filters_hash = canonical_hash(filters)
    if not cursor:
        return 0, filters_hash
    parsed = application.state.cursor_codec.decode_page(
        cursor, dataset_id=dataset_id, resource=resource, filters_hash=filters_hash
    )
    return parsed.offset, filters_hash


def _next_page_cursor(
    application: FastAPI,
    *,
    dataset_id: str,
    resource: str,
    offset: int,
    filters_hash: str,
    has_more: bool,
) -> str | None:
    if not has_more:
        return None
    return application.state.cursor_codec.encode_page(PageCursor(dataset_id, resource, offset, filters_hash))


def _require_pending_draft(row: sqlite3.Row, *, commit: bool = False) -> None:
    if draft_has_expired(row):
        raise APIError(
            410 if commit else 403,
            "CONFIRMATION_EXPIRED" if commit else "POLICY_DENIED",
            "The draft has expired",
        )
    if row["status"] != "pending":
        raise APIError(403, "POLICY_DENIED", f"Draft is {row['status']} and cannot be changed")


def _assert_draft_revision(row: sqlite3.Row, expected_revision: int, *, include_note: bool) -> None:
    if int(row["revision"]) != expected_revision:
        raise APIError(
            412,
            "REVISION_CONFLICT",
            "Draft was changed by another client",
            {
                "expected_revision": expected_revision,
                "current_revision": row["revision"],
                "current": draft_from_row(row, include_note=include_note),
            },
        )


def _prepare_draft(
    connection: sqlite3.Connection,
    *,
    dataset_id: str,
    row: sqlite3.Row,
    include_note: bool,
    commit: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None, TransactionFields | None, sqlite3.Row | None]:
    normalized = validate_proposal(row["operation"], json.loads(row["proposal_json"]))
    if row["operation"] == "create":
        create = TransactionCreate.model_validate(normalized)
        fields = TransactionFields.model_validate(create.model_dump(exclude={"id"}))
        validate_references(connection, dataset_id, fields)
        return normalized, None, fields, None

    target = connection.execute(
        "SELECT * FROM transactions WHERE dataset_id = ? AND id = ?",
        (dataset_id, row["target_id"]),
    ).fetchone()
    if target is None:
        if commit:
            raise APIError(
                412,
                "REVISION_CONFLICT",
                "The target transaction no longer exists",
                {"expected_revision": row["expected_revision"], "current": None},
            )
        raise APIError(404, "NOT_FOUND", "Target transaction not found")
    _assert_revision(target, int(row["expected_revision"]), include_note=include_note)
    if target["deleted_at"] is not None:
        raise APIError(403, "POLICY_DENIED", "The target transaction is already deleted")
    current = transaction_from_row(target)
    if row["operation"] == "update":
        merged = {field: current[field] for field in TransactionFields.model_fields}
        merged.update(normalized)
        fields = TransactionFields.model_validate(merged)
        validate_references(connection, dataset_id, fields)
        return normalized, current, fields, target
    return normalized, current, None, target


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings.from_env()
    database = Database(resolved.database_path)
    database.initialize()
    if resolved.seed_demo:
        seed_demo(database)
    if resolved.bootstrap_token:
        token_suffix = canonical_hash(resolved.bootstrap_token)[:16]
        database.add_pat(
            token=resolved.bootstrap_token,
            token_id=f"pat_bootstrap_{token_suffix}",
            name="bootstrap",
            scopes=resolved.bootstrap_scopes,
            now=utc_now(),
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield

    application = FastAPI(
        title="YiYu Data Service",
        version=__version__,
        description="Self-hosted alpha reference server. It never reads YiYu backup files.",
        lifespan=lifespan,
    )
    application.state.database = database
    application.state.settings = resolved
    application.state.cursor_codec = CursorCodec(resolved.cursor_secret)

    @application.middleware("http")
    async def assign_request_id(request: Request, call_next):
        incoming = request.headers.get("X-Request-ID", "")
        request.state.request_id = incoming if 1 <= len(incoming) <= 128 else f"req_{uuid.uuid4().hex}"
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @application.exception_handler(APIError)
    async def handle_api_error(request: Request, error: APIError):
        return JSONResponse(
            status_code=error.status_code,
            content=_error_payload(request, error.code, error.message, error.details),
            headers=error.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, error: RequestValidationError):
        details = []
        for item in error.errors():
            details.append(
                {
                    "location": [str(part) for part in item.get("loc", ())],
                    "message": item.get("msg", "Invalid value"),
                    "type": item.get("type", "value_error"),
                }
            )
        return JSONResponse(
            status_code=400,
            content=_error_payload(request, "VALIDATION_FAILED", "The request is invalid", {"errors": details}),
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, error: StarletteHTTPException):
        code = "NOT_FOUND" if error.status_code == 404 else "HTTP_ERROR"
        return JSONResponse(
            status_code=error.status_code,
            content=_error_payload(request, code, str(error.detail)),
        )

    @application.get("/healthz", tags=["system"])
    @application.get("/api/v1/healthz", tags=["system"], include_in_schema=False)
    def health() -> dict[str, str]:
        with database.connect() as connection:
            connection.execute("SELECT 1").fetchone()
        return {"status": "ok", "service": "yiyu-data-service", "version": __version__}

    @application.get("/api/v1/capabilities", tags=["system"])
    def capabilities(request: Request) -> dict[str, Any]:
        return _success(
            request,
            database,
            {
                "api_version": "v1",
                "schema_version": 1,
                "features": [
                    "transaction_crud",
                    "soft_delete_restore",
                    "draft_confirmation",
                    "change_feed",
                    "audit",
                ],
                "supported_transaction_types": [
                    "expense",
                    "income",
                    "transfer",
                    "refund",
                    "reimbursement",
                    "receivable",
                    "payable",
                    "adjustment",
                ],
                "supported_scopes": [
                    "ledger.read",
                    "notes.read",
                    "transactions.create",
                    "transactions.update",
                    "transactions.delete",
                    "transactions.draft.write",
                    "audit.read",
                ],
                "limits": {
                    "max_page_size": 500,
                    "max_batch_operations": 500,
                    "idempotency_retention_days": 30,
                    "transaction_tombstone_retention_days": 90,
                },
            },
        )

    @application.get("/api/v1/datasets", tags=["datasets"])
    def list_datasets(request: Request, principal: PrincipalDependency) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        with database.connect() as connection:
            rows = connection.execute("SELECT * FROM datasets ORDER BY id").fetchall()
        return _success(request, database, {"datasets": [_public_dataset(row) for row in rows]})

    @application.get("/api/v1/datasets/{dataset_id}", tags=["datasets"])
    def get_dataset(dataset_id: str, request: Request, principal: PrincipalDependency) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        with database.connect() as connection:
            row = require_dataset(connection, dataset_id)
        return _success(request, database, _public_dataset(row), dataset_id=dataset_id)

    def list_reference(
        dataset_id: str,
        request: Request,
        principal: Principal,
        *,
        table: str,
        entity: str,
        include_deleted: bool,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        filters = {"include_deleted": include_deleted}
        offset, filters_hash = _page_offset(
            application,
            cursor=cursor,
            dataset_id=dataset_id,
            resource=table,
            filters=filters,
        )
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            where = "dataset_id = ?" if include_deleted else "dataset_id = ? AND deleted_at IS NULL"
            rows = connection.execute(
                f"SELECT * FROM {table} WHERE {where} ORDER BY name, id LIMIT ? OFFSET ?",
                (dataset_id, limit + 1, offset),
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = _next_page_cursor(
            application,
            dataset_id=dataset_id,
            resource=table,
            offset=offset + len(page),
            filters_hash=filters_hash,
            has_more=has_more,
        )
        return _success(
            request,
            database,
            {
                table: [_public_reference(row, entity) for row in page],
                "next_cursor": next_cursor,
                "has_more": has_more,
            },
            dataset_id=dataset_id,
        )

    @application.get("/api/v1/datasets/{dataset_id}/books", tags=["references"])
    def list_books(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        include_deleted: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return list_reference(
            dataset_id,
            request,
            principal,
            table="books",
            entity="book",
            include_deleted=include_deleted,
            limit=limit,
            cursor=cursor,
        )

    @application.get("/api/v1/datasets/{dataset_id}/accounts", tags=["references"])
    def list_accounts(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        include_deleted: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return list_reference(
            dataset_id,
            request,
            principal,
            table="accounts",
            entity="account",
            include_deleted=include_deleted,
            limit=limit,
            cursor=cursor,
        )

    @application.get("/api/v1/datasets/{dataset_id}/categories", tags=["references"])
    def list_categories(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        include_deleted: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return list_reference(
            dataset_id,
            request,
            principal,
            table="categories",
            entity="category",
            include_deleted=include_deleted,
            limit=limit,
            cursor=cursor,
        )

    @application.get("/api/v1/datasets/{dataset_id}/tags", tags=["references"])
    def list_tags(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        include_deleted: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return list_reference(
            dataset_id,
            request,
            principal,
            table="tags",
            entity="tag",
            include_deleted=include_deleted,
            limit=limit,
            cursor=cursor,
        )

    @application.get("/api/v1/datasets/{dataset_id}/transactions", tags=["transactions"])
    def list_transactions(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        type: str | None = Query(
            default=None,
            pattern="^(expense|income|transfer|refund|reimbursement|receivable|payable|adjustment)$",
        ),
        book_id: str | None = None,
        account_id: str | None = None,
        category_id: str | None = None,
        occurred_from: str | None = None,
        occurred_to: str | None = None,
        text: str | None = Query(default=None, max_length=240),
        include_deleted: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        filters = {
            "type": type,
            "book_id": book_id,
            "account_id": account_id,
            "category_id": category_id,
            "from": occurred_from,
            "to": occurred_to,
            "text": text,
            "include_deleted": include_deleted,
        }
        offset, filters_hash = _page_offset(
            application,
            cursor=cursor,
            dataset_id=dataset_id,
            resource="transactions",
            filters=filters,
        )
        clauses = ["dataset_id = ?"]
        parameters: list[Any] = [dataset_id]
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if type:
            clauses.append("type = ?")
            parameters.append(type)
        if book_id:
            clauses.append("book_id = ?")
            parameters.append(book_id)
        if account_id:
            clauses.append("(account_id = ? OR from_account_id = ? OR to_account_id = ?)")
            parameters.extend([account_id, account_id, account_id])
        if category_id:
            clauses.append("category_id = ?")
            parameters.append(category_id)
        if occurred_from:
            clauses.append("occurred_at >= ?")
            parameters.append(occurred_from)
        if occurred_to:
            clauses.append("occurred_at < ?")
            parameters.append(occurred_to)
        if text:
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            if "notes.read" in principal.scopes:
                clauses.append("(payee LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\')")
                parameters.extend([f"%{escaped}%", f"%{escaped}%"])
            else:
                clauses.append("payee LIKE ? ESCAPE '\\'")
                parameters.append(f"%{escaped}%")
        parameters.extend([limit + 1, offset])
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            rows = connection.execute(
                f"SELECT * FROM transactions WHERE {' AND '.join(clauses)} "
                "ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?",
                parameters,
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = _next_page_cursor(
            application,
            dataset_id=dataset_id,
            resource="transactions",
            offset=offset + len(page),
            filters_hash=filters_hash,
            has_more=has_more,
        )
        include_note = "notes.read" in principal.scopes
        return _success(
            request,
            database,
            {
                "transactions": [transaction_from_row(row, include_note=include_note) for row in page],
                "next_cursor": next_cursor,
                "has_more": has_more,
            },
            dataset_id=dataset_id,
        )

    @application.post("/api/v1/datasets/{dataset_id}/transactions", tags=["transactions"], status_code=201)
    def create_transaction(
        dataset_id: str,
        payload: TransactionCreate,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.create")
        idempotency_key = _require_idempotency_key(idempotency_key)
        body = payload.model_dump(mode="json")
        body_hash = canonical_hash(body)
        route = "POST:/transactions"
        try:
            with database.write() as connection:
                require_dataset(connection, dataset_id)
                replay = get_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=body_hash,
                )
                if replay is not None:
                    response.headers["Idempotency-Replayed"] = "true"
                    response.headers["ETag"] = _etag(replay["data"])
                    return replay

                fields = TransactionFields.model_validate(payload.model_dump(exclude={"id"}))
                validate_references(connection, dataset_id, fields)
                transaction_id = payload.id or new_id("txn")
                now = utc_now()
                row = insert_transaction(connection, dataset_id, transaction_id, fields, now)
                full_value = transaction_from_row(row)
                record_change(connection, dataset_id=dataset_id, operation="upsert", value=full_value, now=now)
                value = _redact_change_value(full_value, principal)
                record_audit(
                    connection,
                    dataset_id=dataset_id,
                    principal=principal,
                    action="transaction.create",
                    entity_id=transaction_id,
                    before_revision=None,
                    after_revision=1,
                    request_id=_request_id(request),
                    idempotency_key=idempotency_key,
                    source_kind=fields.source.kind,
                    reason=None,
                    changed_fields=list(TransactionFields.model_fields),
                    now=now,
                )
                envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
                store_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=body_hash,
                    response=envelope,
                    entity_id=transaction_id,
                    now=now,
                )
        except sqlite3.IntegrityError as error:
            raise sqlite_conflict(error) from error
        response.headers["Idempotency-Replayed"] = "false"
        response.headers["ETag"] = _etag(value)
        response.headers["Location"] = f"/api/v1/datasets/{dataset_id}/transactions/{transaction_id}"
        return envelope

    @application.get("/api/v1/datasets/{dataset_id}/transactions/{transaction_id}", tags=["transactions"])
    def get_transaction(
        dataset_id: str,
        transaction_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        include_deleted: bool = False,
    ) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            row = connection.execute(
                "SELECT * FROM transactions WHERE dataset_id = ? AND id = ?", (dataset_id, transaction_id)
            ).fetchone()
        if row is None or (row["deleted_at"] is not None and not include_deleted):
            raise APIError(404, "NOT_FOUND", "Transaction not found", {"transaction_id": transaction_id})
        value = transaction_from_row(row, include_note="notes.read" in principal.scopes)
        response.headers["ETag"] = _etag(value)
        return _success(request, database, value, dataset_id=dataset_id)

    @application.patch("/api/v1/datasets/{dataset_id}/transactions/{transaction_id}", tags=["transactions"])
    def patch_transaction(
        dataset_id: str,
        transaction_id: str,
        payload: TransactionPatch,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.update")
        expected = _expected_revision(transaction_id, payload.expected_revision, if_match)
        if idempotency_key is not None:
            idempotency_key = _require_idempotency_key(idempotency_key)
        changes = payload.normalized_changes()
        request_hash = canonical_hash(
            {"transaction_id": transaction_id, "expected_revision": expected, "changes": changes}
        )
        route = "PATCH:/transactions/{id}"
        include_note = "notes.read" in principal.scopes
        try:
            with database.write() as connection:
                require_dataset(connection, dataset_id)
                if idempotency_key is not None:
                    replay = get_idempotent_response(
                        connection,
                        principal_id=principal.id,
                        dataset_id=dataset_id,
                        route=route,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                    )
                    if replay is not None:
                        response.headers["Idempotency-Replayed"] = "true"
                        response.headers["ETag"] = _etag(replay["data"])
                        return replay
                row = connection.execute(
                    "SELECT * FROM transactions WHERE dataset_id = ? AND id = ?", (dataset_id, transaction_id)
                ).fetchone()
                if row is None:
                    raise APIError(404, "NOT_FOUND", "Transaction not found", {"transaction_id": transaction_id})
                _assert_revision(row, expected, include_note=include_note)
                if row["deleted_at"] is not None:
                    raise APIError(
                        403,
                        "POLICY_DENIED",
                        "A deleted transaction must be restored before editing",
                    )

                current = transaction_from_row(row)
                mutable_fields = set(TransactionFields.model_fields)
                merged = {field: current[field] for field in mutable_fields}
                merged.update(changes)
                validated = TransactionFields.model_validate(merged)
                validate_references(connection, dataset_id, validated)
                now = utc_now()
                revision = int(row["revision"]) + 1
                updated = update_transaction_row(connection, transaction_id, validated, now, revision)
                full_value = transaction_from_row(updated)
                record_change(connection, dataset_id=dataset_id, operation="upsert", value=full_value, now=now)
                value = _redact_change_value(full_value, principal)
                record_audit(
                    connection,
                    dataset_id=dataset_id,
                    principal=principal,
                    action="transaction.update",
                    entity_id=transaction_id,
                    before_revision=row["revision"],
                    after_revision=revision,
                    request_id=_request_id(request),
                    idempotency_key=idempotency_key,
                    source_kind=validated.source.kind,
                    reason=None,
                    changed_fields=list(changes),
                    now=now,
                )
                envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
                if idempotency_key is not None:
                    store_idempotent_response(
                        connection,
                        principal_id=principal.id,
                        dataset_id=dataset_id,
                        route=route,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        response=envelope,
                        entity_id=transaction_id,
                        now=now,
                    )
        except sqlite3.IntegrityError as error:
            raise sqlite_conflict(error) from error
        response.headers["ETag"] = _etag(value)
        if idempotency_key is not None:
            response.headers["Idempotency-Replayed"] = "false"
        return envelope

    @application.delete("/api/v1/datasets/{dataset_id}/transactions/{transaction_id}", tags=["transactions"])
    def delete_transaction(
        dataset_id: str,
        transaction_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        payload: Annotated[RevisionCommand | None, Body()] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.delete")
        expected = _expected_revision(
            transaction_id, payload.expected_revision if payload is not None else None, if_match
        )
        if idempotency_key is not None:
            idempotency_key = _require_idempotency_key(idempotency_key)
        command = payload.model_dump(exclude_none=True) if payload is not None else {}
        request_hash = canonical_hash(
            {"transaction_id": transaction_id, "expected_revision": expected, **command}
        )
        route = "DELETE:/transactions/{id}"
        include_note = "notes.read" in principal.scopes
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            if idempotency_key is not None:
                replay = get_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if replay is not None:
                    response.headers["Idempotency-Replayed"] = "true"
                    response.headers["ETag"] = _etag(replay["data"])
                    return replay
            row = connection.execute(
                "SELECT * FROM transactions WHERE dataset_id = ? AND id = ?", (dataset_id, transaction_id)
            ).fetchone()
            if row is None:
                raise APIError(404, "NOT_FOUND", "Transaction not found", {"transaction_id": transaction_id})
            _assert_revision(row, expected, include_note=include_note)
            if row["deleted_at"] is not None:
                raise APIError(403, "POLICY_DENIED", "Transaction is already deleted")
            now = utc_now()
            revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE transactions SET deleted_at = ?, updated_at = ?, revision = ? WHERE id = ?",
                (now, now, revision, transaction_id),
            )
            updated = connection.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
            full_value = transaction_from_row(updated)
            record_change(connection, dataset_id=dataset_id, operation="delete", value=full_value, now=now)
            value = _redact_change_value(full_value, principal)
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="transaction.delete",
                entity_id=transaction_id,
                before_revision=row["revision"],
                after_revision=revision,
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind=row["source_kind"],
                reason=payload.reason if payload is not None else None,
                changed_fields=["deleted_at"],
                now=now,
            )
            envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
            if idempotency_key is not None:
                store_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response=envelope,
                    entity_id=transaction_id,
                    now=now,
                )
        response.headers["ETag"] = _etag(value)
        if idempotency_key is not None:
            response.headers["Idempotency-Replayed"] = "false"
        return envelope

    @application.post(
        "/api/v1/datasets/{dataset_id}/transactions/{transaction_id}/restore", tags=["transactions"]
    )
    def restore_transaction(
        dataset_id: str,
        transaction_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
        payload: Annotated[RevisionCommand | None, Body()] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.delete")
        idempotency_key = _require_idempotency_key(idempotency_key)
        expected = _expected_revision(
            transaction_id, payload.expected_revision if payload is not None else None, if_match
        )
        include_note = "notes.read" in principal.scopes
        command = payload.model_dump(exclude_none=True) if payload is not None else {}
        request_hash = canonical_hash({"transaction_id": transaction_id, **command})
        route = "POST:/transactions/{id}/restore"
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            replay = get_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            if replay is not None:
                response.headers["Idempotency-Replayed"] = "true"
                response.headers["ETag"] = _etag(replay["data"])
                return replay
            row = connection.execute(
                "SELECT * FROM transactions WHERE dataset_id = ? AND id = ?", (dataset_id, transaction_id)
            ).fetchone()
            if row is None:
                raise APIError(404, "NOT_FOUND", "Transaction not found", {"transaction_id": transaction_id})
            _assert_revision(row, expected, include_note=include_note)
            if row["deleted_at"] is None:
                raise APIError(403, "POLICY_DENIED", "Transaction is not deleted")
            now = utc_now()
            revision = int(row["revision"]) + 1
            connection.execute(
                "UPDATE transactions SET deleted_at = NULL, updated_at = ?, revision = ? WHERE id = ?",
                (now, revision, transaction_id),
            )
            restored = connection.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
            full_value = transaction_from_row(restored)
            record_change(connection, dataset_id=dataset_id, operation="upsert", value=full_value, now=now)
            value = _redact_change_value(full_value, principal)
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="transaction.restore",
                entity_id=transaction_id,
                before_revision=row["revision"],
                after_revision=revision,
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind=row["source_kind"],
                reason=payload.reason if payload is not None else None,
                changed_fields=["deleted_at"],
                now=now,
            )
            envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
            store_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response=envelope,
                entity_id=transaction_id,
                now=now,
            )
        response.headers["Idempotency-Replayed"] = "false"
        response.headers["ETag"] = _etag(value)
        return envelope

    @application.get("/api/v1/datasets/{dataset_id}/drafts", tags=["drafts"])
    def list_drafts(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        status: str | None = Query(
            default=None, pattern="^(pending|committed|cancelled|expired)$"
        ),
        limit: int = Query(default=100, ge=1, le=500),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        filters = {"status": status}
        offset, filters_hash = _page_offset(
            application,
            cursor=cursor,
            dataset_id=dataset_id,
            resource="drafts",
            filters=filters,
        )
        now = utc_now()
        clauses = ["dataset_id = ?"]
        params: list[Any] = [dataset_id]
        if status == "pending":
            clauses.append("status = 'pending' AND expires_at > ?")
            params.append(now)
        elif status == "expired":
            clauses.append("(status = 'expired' OR (status = 'pending' AND expires_at <= ?))")
            params.append(now)
        elif status is not None:
            clauses.append("status = ?")
            params.append(status)
        params.extend([limit + 1, offset])
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            rows = connection.execute(
                f"SELECT * FROM drafts WHERE {' AND '.join(clauses)} "
                "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = _next_page_cursor(
            application,
            dataset_id=dataset_id,
            resource="drafts",
            offset=offset + len(page),
            filters_hash=filters_hash,
            has_more=has_more,
        )
        include_note = "notes.read" in principal.scopes
        return _success(
            request,
            database,
            {
                "drafts": [draft_from_row(row, include_note=include_note) for row in page],
                "next_cursor": next_cursor,
                "has_more": has_more,
            },
            dataset_id=dataset_id,
        )

    @application.post("/api/v1/datasets/{dataset_id}/drafts", tags=["drafts"], status_code=201)
    def create_draft(
        dataset_id: str,
        payload: DraftCreate,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        idempotency_key = _require_idempotency_key(idempotency_key)
        normalized = validate_proposal(payload.operation, payload.proposal)
        request_hash = canonical_hash(payload.model_dump(mode="json", exclude_unset=True))
        route = "POST:/drafts"
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            replay = get_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            if replay is not None:
                response.headers["Idempotency-Replayed"] = "true"
                response.headers["ETag"] = _etag(replay["data"])
                return replay

            now_dt = datetime.now(timezone.utc)
            expires_dt = payload.expires_at or (
                now_dt + timedelta(seconds=resolved.draft_ttl_seconds)
            )
            if expires_dt <= now_dt:
                raise APIError(400, "VALIDATION_FAILED", "Draft expires_at must be in the future")
            now = format_timestamp(now_dt)
            expires_at = format_timestamp(expires_dt)
            draft_id = new_id("draft")
            content_hash = canonical_content_hash(
                operation=payload.operation,
                target_type=payload.target_type,
                target_id=payload.target_id,
                expected_revision=payload.expected_revision,
                proposal=normalized,
                expires_at=expires_at,
            )
            connection.execute(
                """
                INSERT INTO drafts(
                    id, dataset_id, operation, target_type, target_id, expected_revision,
                    proposal_json, status, content_hash, expires_at, revision,
                    created_at, updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, 1, ?, ?, NULL)
                """,
                (
                    draft_id,
                    dataset_id,
                    payload.operation,
                    payload.target_type,
                    payload.target_id,
                    payload.expected_revision,
                    json.dumps(normalized, ensure_ascii=False, separators=(",", ":")),
                    content_hash,
                    expires_at,
                    now,
                    now,
                ),
            )
            row = connection.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
            value = draft_from_row(row, include_note="notes.read" in principal.scopes)
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="draft.create",
                entity_type="transaction_draft",
                entity_id=draft_id,
                before_revision=None,
                after_revision=1,
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind="api",
                reason=None,
                changed_fields=["operation", "proposal", "expires_at"],
                now=now,
            )
            envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
            store_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response=envelope,
                entity_id=draft_id,
                now=now,
            )
        response.headers["Idempotency-Replayed"] = "false"
        response.headers["ETag"] = _etag(value)
        response.headers["Location"] = f"/api/v1/datasets/{dataset_id}/drafts/{draft_id}"
        return envelope

    @application.get("/api/v1/datasets/{dataset_id}/drafts/{draft_id}", tags=["drafts"])
    def get_draft(
        dataset_id: str,
        draft_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            row = connection.execute(
                "SELECT * FROM drafts WHERE dataset_id = ? AND id = ?", (dataset_id, draft_id)
            ).fetchone()
        if row is None:
            raise APIError(404, "NOT_FOUND", "Draft not found", {"draft_id": draft_id})
        value = draft_from_row(row, include_note="notes.read" in principal.scopes)
        response.headers["ETag"] = _etag(value)
        return _success(request, database, value, dataset_id=dataset_id)

    @application.patch("/api/v1/datasets/{dataset_id}/drafts/{draft_id}", tags=["drafts"])
    def patch_draft(
        dataset_id: str,
        draft_id: str,
        payload: DraftPatch,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        expected = _expected_revision(draft_id, None, if_match)
        if idempotency_key is not None:
            idempotency_key = _require_idempotency_key(idempotency_key)
        command = payload.model_dump(mode="json", exclude_unset=True)
        request_hash = canonical_hash(
            {"draft_id": draft_id, "expected_revision": expected, "patch": command}
        )
        route = "PATCH:/drafts/{id}"
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            if idempotency_key is not None:
                replay = get_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if replay is not None:
                    response.headers["Idempotency-Replayed"] = "true"
                    response.headers["ETag"] = _etag(replay["data"])
                    return replay
            row = connection.execute(
                "SELECT * FROM drafts WHERE dataset_id = ? AND id = ?", (dataset_id, draft_id)
            ).fetchone()
            if row is None:
                raise APIError(404, "NOT_FOUND", "Draft not found", {"draft_id": draft_id})
            _assert_draft_revision(
                row, expected, include_note="notes.read" in principal.scopes
            )
            _require_pending_draft(row)
            proposal = (
                validate_proposal(row["operation"], payload.proposal)
                if "proposal" in payload.model_fields_set
                else json.loads(row["proposal_json"])
            )
            expires_at = (
                format_timestamp(payload.expires_at)
                if "expires_at" in payload.model_fields_set
                else row["expires_at"]
            )
            if datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                raise APIError(400, "VALIDATION_FAILED", "Draft expires_at must be in the future")
            content_hash = canonical_content_hash(
                operation=row["operation"],
                target_type=row["target_type"],
                target_id=row["target_id"],
                expected_revision=row["expected_revision"],
                proposal=proposal,
                expires_at=expires_at,
            )
            now = utc_now()
            revision = int(row["revision"]) + 1
            connection.execute(
                """UPDATE drafts SET proposal_json = ?, expires_at = ?, content_hash = ?,
                   revision = ?, updated_at = ? WHERE id = ?""",
                (
                    json.dumps(proposal, ensure_ascii=False, separators=(",", ":")),
                    expires_at,
                    content_hash,
                    revision,
                    now,
                    draft_id,
                ),
            )
            connection.execute(
                """UPDATE confirmation_tokens SET invalidated_at = ?
                   WHERE dataset_id = ? AND draft_id = ? AND used_at IS NULL AND invalidated_at IS NULL""",
                (now, dataset_id, draft_id),
            )
            updated = connection.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
            value = draft_from_row(updated, include_note="notes.read" in principal.scopes)
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="draft.update",
                entity_type="transaction_draft",
                entity_id=draft_id,
                before_revision=row["revision"],
                after_revision=revision,
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind="api",
                reason=None,
                changed_fields=list(command),
                now=now,
            )
            envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
            if idempotency_key is not None:
                store_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response=envelope,
                    entity_id=draft_id,
                    now=now,
                )
        response.headers["ETag"] = _etag(value)
        if idempotency_key is not None:
            response.headers["Idempotency-Replayed"] = "false"
        return envelope

    @application.delete("/api/v1/datasets/{dataset_id}/drafts/{draft_id}", tags=["drafts"])
    def cancel_draft(
        dataset_id: str,
        draft_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        expected = _expected_revision(draft_id, None, if_match)
        if idempotency_key is not None:
            idempotency_key = _require_idempotency_key(idempotency_key)
        request_hash = canonical_hash(
            {"draft_id": draft_id, "expected_revision": expected}
        )
        route = "DELETE:/drafts/{id}"
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            if idempotency_key is not None:
                replay = get_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if replay is not None:
                    response.headers["Idempotency-Replayed"] = "true"
                    response.headers["ETag"] = _etag(replay["data"])
                    return replay
            row = connection.execute(
                "SELECT * FROM drafts WHERE dataset_id = ? AND id = ?", (dataset_id, draft_id)
            ).fetchone()
            if row is None:
                raise APIError(404, "NOT_FOUND", "Draft not found", {"draft_id": draft_id})
            _assert_draft_revision(
                row, expected, include_note="notes.read" in principal.scopes
            )
            _require_pending_draft(row)
            now = utc_now()
            revision = int(row["revision"]) + 1
            connection.execute(
                """UPDATE drafts SET status = 'cancelled', deleted_at = ?, updated_at = ?,
                   revision = ? WHERE id = ?""",
                (now, now, revision, draft_id),
            )
            connection.execute(
                """UPDATE confirmation_tokens SET invalidated_at = ?
                   WHERE dataset_id = ? AND draft_id = ? AND used_at IS NULL AND invalidated_at IS NULL""",
                (now, dataset_id, draft_id),
            )
            updated = connection.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
            value = draft_from_row(updated, include_note="notes.read" in principal.scopes)
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="draft.cancel",
                entity_type="transaction_draft",
                entity_id=draft_id,
                before_revision=row["revision"],
                after_revision=revision,
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind="api",
                reason=None,
                changed_fields=["status", "deleted_at"],
                now=now,
            )
            envelope = _success(request, database, value, dataset_id=dataset_id, connection=connection)
            if idempotency_key is not None:
                store_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response=envelope,
                    entity_id=draft_id,
                    now=now,
                )
        response.headers["ETag"] = _etag(value)
        if idempotency_key is not None:
            response.headers["Idempotency-Replayed"] = "false"
        return envelope

    @application.post("/api/v1/datasets/{dataset_id}/drafts/{draft_id}/preview", tags=["drafts"])
    def preview_draft(
        dataset_id: str,
        draft_id: str,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        idempotency_key = _require_idempotency_key(idempotency_key)
        route = "POST:/drafts/{id}/preview"
        include_note = "notes.read" in principal.scopes
        with database.write() as connection:
            require_dataset(connection, dataset_id)
            row = connection.execute(
                "SELECT * FROM drafts WHERE dataset_id = ? AND id = ?", (dataset_id, draft_id)
            ).fetchone()
            if row is None:
                raise APIError(404, "NOT_FOUND", "Draft not found", {"draft_id": draft_id})
            request_hash = canonical_hash(
                {
                    "draft_id": draft_id,
                    "revision": row["revision"],
                    "content_hash": row["content_hash"],
                }
            )
            replay = get_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            if replay is not None:
                response.headers["Idempotency-Replayed"] = "true"
                return replay
            _require_pending_draft(row)
            normalized, current, _, _ = _prepare_draft(
                connection,
                dataset_id=dataset_id,
                row=row,
                include_note=include_note,
            )
            required_scope = {
                "create": "transactions.create",
                "update": "transactions.update",
                "delete": "transactions.delete",
            }[row["operation"]]
            warnings = [f"This preview will {row['operation']} a committed transaction."]
            token: str | None = None
            token_expires_at: str | None = None
            now_dt = datetime.now(timezone.utc)
            now = format_timestamp(now_dt)
            if required_scope in principal.scopes:
                token = f"ycf_{secrets.token_urlsafe(32)}"
                expires_dt = min(
                    datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")),
                    now_dt + timedelta(seconds=resolved.confirmation_ttl_seconds),
                )
                token_expires_at = format_timestamp(expires_dt)
                connection.execute(
                    """
                    INSERT INTO confirmation_tokens(
                        token_hash, dataset_id, draft_id, principal_id, draft_content_hash,
                        draft_revision, target_expected_revision, scopes_hash, expires_at,
                        created_at, used_at, invalidated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                    """,
                    (
                        confirmation_token_hash(token),
                        dataset_id,
                        draft_id,
                        principal.id,
                        row["content_hash"],
                        row["revision"],
                        row["expected_revision"],
                        scopes_hash(principal.scopes),
                        token_expires_at,
                        now,
                    ),
                )
            else:
                warnings.append(f"Grant {required_scope} and preview again before commit.")

            public_normalized = dict(normalized)
            if not include_note:
                public_normalized.pop("note", None)
            preview = {
                "draft": draft_from_row(row, include_note=include_note),
                "normalized": public_normalized,
                "diff": build_diff(
                    operation=row["operation"],
                    normalized=normalized,
                    current=current,
                    include_note=include_note,
                ),
                "warnings": warnings,
                "missing_fields": [],
                "confirmation_token": token,
                "confirmation_expires_at": token_expires_at,
            }
            record_audit(
                connection,
                dataset_id=dataset_id,
                principal=principal,
                action="draft.preview",
                entity_type="transaction_draft",
                entity_id=draft_id,
                before_revision=row["revision"],
                after_revision=row["revision"],
                request_id=_request_id(request),
                idempotency_key=idempotency_key,
                source_kind="api",
                reason=None,
                changed_fields=[],
                now=now,
            )
            envelope = _success(request, database, preview, dataset_id=dataset_id, connection=connection)
            store_idempotent_response(
                connection,
                principal_id=principal.id,
                dataset_id=dataset_id,
                route=route,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response=envelope,
                entity_id=draft_id,
                now=now,
            )
        response.headers["Idempotency-Replayed"] = "false"
        return envelope

    @application.post("/api/v1/datasets/{dataset_id}/drafts/{draft_id}/commit", tags=["drafts"])
    def commit_draft(
        dataset_id: str,
        draft_id: str,
        payload: DraftCommit,
        request: Request,
        response: Response,
        principal: PrincipalDependency,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        require_scope(principal, "transactions.draft.write")
        if not payload.confirmation_token:
            raise APIError(428, "CONFIRMATION_REQUIRED", "A confirmation token is required")
        idempotency_key = _require_idempotency_key(idempotency_key)
        expected_draft_revision = _expected_revision(draft_id, None, if_match)
        request_hash = canonical_hash(
            {
                "draft_id": draft_id,
                "expected_revision": expected_draft_revision,
                "confirmation_token": payload.confirmation_token,
            }
        )
        route = "POST:/drafts/{id}/commit"
        include_note = "notes.read" in principal.scopes
        try:
            with database.write() as connection:
                require_dataset(connection, dataset_id)
                replay = get_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if replay is not None:
                    response.headers["Idempotency-Replayed"] = "true"
                    response.headers["ETag"] = _etag(replay["data"])
                    return replay
                draft_row = connection.execute(
                    "SELECT * FROM drafts WHERE dataset_id = ? AND id = ?", (dataset_id, draft_id)
                ).fetchone()
                if draft_row is None:
                    raise APIError(404, "NOT_FOUND", "Draft not found", {"draft_id": draft_id})
                _assert_draft_revision(
                    draft_row, expected_draft_revision, include_note=include_note
                )
                _require_pending_draft(draft_row, commit=True)
                confirmation = connection.execute(
                    "SELECT * FROM confirmation_tokens WHERE token_hash = ?",
                    (confirmation_token_hash(payload.confirmation_token),),
                ).fetchone()
                if confirmation is None:
                    raise APIError(428, "CONFIRMATION_REQUIRED", "The confirmation token is invalid")
                now_dt = datetime.now(timezone.utc)
                now = format_timestamp(now_dt)
                invalid_confirmation = (
                    confirmation["dataset_id"] != dataset_id
                    or confirmation["draft_id"] != draft_id
                    or confirmation["principal_id"] != principal.id
                    or confirmation["draft_content_hash"] != draft_row["content_hash"]
                    or int(confirmation["draft_revision"]) != int(draft_row["revision"])
                    or confirmation["target_expected_revision"] != draft_row["expected_revision"]
                    or confirmation["scopes_hash"] != scopes_hash(principal.scopes)
                    or confirmation["used_at"] is not None
                    or confirmation["invalidated_at"] is not None
                )
                if invalid_confirmation:
                    raise APIError(
                        410,
                        "CONFIRMATION_EXPIRED",
                        "The confirmation token was invalidated",
                    )
                if datetime.fromisoformat(
                    confirmation["expires_at"].replace("Z", "+00:00")
                ) <= now_dt:
                    raise APIError(410, "CONFIRMATION_EXPIRED", "The confirmation token expired")

                required_scope = {
                    "create": "transactions.create",
                    "update": "transactions.update",
                    "delete": "transactions.delete",
                }[draft_row["operation"]]
                require_scope(principal, required_scope)
                normalized, _, fields, target = _prepare_draft(
                    connection,
                    dataset_id=dataset_id,
                    row=draft_row,
                    include_note=include_note,
                    commit=True,
                )
                operation = draft_row["operation"]
                reason = normalized.get("reason") if operation == "delete" else None
                if operation == "create":
                    create = TransactionCreate.model_validate(normalized)
                    transaction_id = create.id or new_id("txn")
                    assert fields is not None
                    transaction_row = insert_transaction(
                        connection, dataset_id, transaction_id, fields, now
                    )
                    before_revision = None
                    transaction_action = "transaction.create"
                    source_kind = fields.source.kind
                elif operation == "update":
                    assert target is not None and fields is not None
                    transaction_id = target["id"]
                    before_revision = target["revision"]
                    transaction_row = update_transaction_row(
                        connection,
                        transaction_id,
                        fields,
                        now,
                        int(target["revision"]) + 1,
                    )
                    transaction_action = "transaction.update"
                    source_kind = fields.source.kind
                else:
                    assert target is not None
                    transaction_id = target["id"]
                    before_revision = target["revision"]
                    next_revision = int(target["revision"]) + 1
                    connection.execute(
                        """UPDATE transactions SET deleted_at = ?, updated_at = ?, revision = ?
                           WHERE id = ?""",
                        (now, now, next_revision, transaction_id),
                    )
                    transaction_row = connection.execute(
                        "SELECT * FROM transactions WHERE id = ?", (transaction_id,)
                    ).fetchone()
                    transaction_action = "transaction.delete"
                    source_kind = target["source_kind"]

                full_value = transaction_from_row(transaction_row)
                record_change(
                    connection,
                    dataset_id=dataset_id,
                    operation="delete" if operation == "delete" else "upsert",
                    value=full_value,
                    now=now,
                )
                record_audit(
                    connection,
                    dataset_id=dataset_id,
                    principal=principal,
                    action=transaction_action,
                    entity_id=transaction_id,
                    before_revision=before_revision,
                    after_revision=transaction_row["revision"],
                    request_id=_request_id(request),
                    idempotency_key=idempotency_key,
                    source_kind=source_kind,
                    reason=reason,
                    changed_fields=list(normalized),
                    now=now,
                )

                committed_revision = int(draft_row["revision"]) + 1
                connection.execute(
                    """UPDATE drafts SET status = 'committed', revision = ?, updated_at = ?
                       WHERE id = ?""",
                    (committed_revision, now, draft_id),
                )
                connection.execute(
                    "UPDATE confirmation_tokens SET used_at = ? WHERE token_hash = ?",
                    (now, confirmation["token_hash"]),
                )
                connection.execute(
                    """UPDATE confirmation_tokens SET invalidated_at = ?
                       WHERE dataset_id = ? AND draft_id = ? AND token_hash <> ?
                       AND used_at IS NULL AND invalidated_at IS NULL""",
                    (now, dataset_id, draft_id, confirmation["token_hash"]),
                )
                record_audit(
                    connection,
                    dataset_id=dataset_id,
                    principal=principal,
                    action="draft.commit",
                    entity_type="transaction_draft",
                    entity_id=draft_id,
                    before_revision=draft_row["revision"],
                    after_revision=committed_revision,
                    request_id=_request_id(request),
                    idempotency_key=idempotency_key,
                    source_kind="api",
                    reason=reason,
                    changed_fields=["status"],
                    now=now,
                )
                value = _redact_change_value(full_value, principal)
                envelope = _success(
                    request, database, value, dataset_id=dataset_id, connection=connection
                )
                store_idempotent_response(
                    connection,
                    principal_id=principal.id,
                    dataset_id=dataset_id,
                    route=route,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response=envelope,
                    entity_id=transaction_id,
                    now=now,
                )
        except sqlite3.IntegrityError as error:
            raise sqlite_conflict(error) from error
        response.headers["Idempotency-Replayed"] = "false"
        response.headers["ETag"] = _etag(value)
        return envelope

    @application.get("/api/v1/datasets/{dataset_id}/bootstrap", tags=["sync"])
    def bootstrap(dataset_id: str, request: Request, principal: PrincipalDependency) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        include_note = "notes.read" in principal.scopes
        with database.connect() as connection:
            dataset = _public_dataset(require_dataset(connection, dataset_id))
            books = connection.execute(
                "SELECT * FROM books WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id", (dataset_id,)
            ).fetchall()
            accounts = connection.execute(
                "SELECT * FROM accounts WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id", (dataset_id,)
            ).fetchall()
            categories = connection.execute(
                "SELECT * FROM categories WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id", (dataset_id,)
            ).fetchall()
            tags = connection.execute(
                "SELECT * FROM tags WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id", (dataset_id,)
            ).fetchall()
            transactions = connection.execute(
                "SELECT * FROM transactions WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id", (dataset_id,)
            ).fetchall()
            drafts = (
                connection.execute(
                    "SELECT * FROM drafts WHERE dataset_id = ? AND deleted_at IS NULL ORDER BY id",
                    (dataset_id,),
                ).fetchall()
                if "transactions.draft.write" in principal.scopes or "sync.client" in principal.scopes
                else []
            )
            knowledge = database.max_knowledge(dataset_id, connection)
            cursor = application.state.cursor_codec.encode(ChangeCursor(dataset_id, knowledge, None))
            data = {
                "dataset": dataset,
                "books": [_public_reference(row, "book") for row in books],
                "accounts": [_public_reference(row, "account") for row in accounts],
                "categories": [_public_reference(row, "category") for row in categories],
                "tags": [_public_reference(row, "tag") for row in tags],
                "transactions": [
                    transaction_from_row(row, include_note=include_note) for row in transactions
                ],
                "drafts": [draft_from_row(row, include_note=include_note) for row in drafts],
                "conflicts": [],
                "next_cursor": cursor,
                "until_knowledge": knowledge,
            }
            return _success(request, database, data, dataset_id=dataset_id, connection=connection)

    @application.get("/api/v1/datasets/{dataset_id}/changes", tags=["sync"])
    def changes(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        cursor: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        require_scope(principal, "ledger.read")
        codec: CursorCodec = application.state.cursor_codec
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            parsed = codec.decode(cursor, dataset_id) if cursor else ChangeCursor(dataset_id, 0, None)
            until = parsed.until if parsed.until is not None else database.max_knowledge(dataset_id, connection)
            rows = connection.execute(
                """
                SELECT * FROM changes
                WHERE dataset_id = ? AND sequence > ? AND sequence <= ?
                ORDER BY sequence LIMIT ?
                """,
                (dataset_id, parsed.after, until, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            page = rows[:limit]
            after = int(page[-1]["sequence"]) if page else until
            next_cursor = codec.encode(
                ChangeCursor(dataset_id, after, until if has_more else None)
            )
            items = []
            for row in page:
                value = json.loads(row["value_json"]) if row["value_json"] else None
                items.append(
                    {
                        "sequence": row["sequence"],
                        "commit_revision": row["sequence"],
                        "entity": row["entity"],
                        "operation": row["operation"],
                        "id": row["entity_id"],
                        "revision": row["revision"],
                        "value": _redact_change_value(value, principal),
                        "deleted_at": row["deleted_at"] if row["operation"] == "delete" else None,
                    }
                )
            data = {
                "changes": items,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "until_knowledge": until,
            }
            return _success(request, database, data, dataset_id=dataset_id, connection=connection)

    @application.get("/api/v1/datasets/{dataset_id}/audit-events", tags=["audit"])
    def audit_events(
        dataset_id: str,
        request: Request,
        principal: PrincipalDependency,
        limit: int = Query(default=100, ge=1, le=500),
        since: str | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        require_scope(principal, "audit.read")
        filters = {"since": since}
        offset, filters_hash = _page_offset(
            application,
            cursor=cursor,
            dataset_id=dataset_id,
            resource="audit-events",
            filters=filters,
        )
        with database.connect() as connection:
            require_dataset(connection, dataset_id)
            clauses = ["dataset_id = ?"]
            params: list[Any] = [dataset_id]
            if since:
                clauses.append("occurred_at >= ?")
                params.append(since)
            params.extend([limit + 1, offset])
            rows = connection.execute(
                f"SELECT * FROM audit_events WHERE {' AND '.join(clauses)} "
                "ORDER BY sequence DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
            has_more = len(rows) > limit
            page = rows[:limit]
            items = []
            for row in page:
                items.append(
                    {
                        "id": row["id"],
                        "dataset_id": row["dataset_id"],
                        "actor_type": row["actor_type"],
                        "actor_id": row["actor_id"],
                        "action": row["action"],
                        "entity_type": row["entity_type"],
                        "entity_id": row["entity_id"],
                        "before_revision": row["before_revision"],
                        "after_revision": row["after_revision"],
                        "request_id": row["request_id"],
                        "idempotency_key_hash": row["idempotency_key_hash"],
                        "source_kind": row["source_kind"],
                        "reason": row["reason"],
                        "occurred_at": row["occurred_at"],
                    }
                )
        next_cursor = _next_page_cursor(
            application,
            dataset_id=dataset_id,
            resource="audit-events",
            offset=offset + len(page),
            filters_hash=filters_hash,
            has_more=has_more,
        )
        return _success(
            request,
            database,
            {"audit_events": items, "next_cursor": next_cursor, "has_more": has_more},
            dataset_id=dataset_id,
        )

    return application


app = create_app()
