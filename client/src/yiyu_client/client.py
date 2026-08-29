"""High-level synchronous client for YiYu Data Service v1."""

from __future__ import annotations

from typing import Any, Callable, Mapping, TypeVar
from urllib.parse import quote

from pydantic import TypeAdapter, ValidationError

from .errors import ProtocolError, api_error_from_payload
from .models import (
    Account,
    ApiMeta,
    ApiResult,
    Book,
    CapabilitySet,
    Category,
    Change,
    Conflict,
    Dataset,
    Draft,
    DraftCreate,
    DraftPreview,
    Page,
    Tag,
    Transaction,
    TransactionCreate,
)
from .transport import HttpxTransport, Transport, TransportResponse


R = TypeVar("R")


def _header(headers: Mapping[str, str], name: str) -> str | None:
    target = name.casefold()
    for key, value in headers.items():
        if key.casefold() == target:
            return value
    return None


def _replayed(value: str | None) -> bool | None:
    if value is None:
        return None
    return value.casefold() == "true"


def _id(value: str) -> str:
    if not value or value in {".", ".."}:
        raise ValueError("resource ID must be non-empty")
    return quote(value, safe="_-.:~")


class YiYuClient:
    """Stable client shared by the JSON CLI and MCP semantic adapter.

    The client handles protocol mechanics only. Financial validation and policy
    decisions remain on the Data Service.
    """

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8765/api/v1",
        token: str | None = None,
        dataset_id: str | None = None,
        transport: Transport | None = None,
        timeout: float = 30.0,
        user_agent: str = "yiyu-data-client/0.1.0",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.dataset_id = dataset_id
        self.user_agent = user_agent
        self.transport = transport or HttpxTransport(self.base_url, timeout=timeout)

    def __enter__(self) -> "YiYuClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self.transport.close()

    def health(self) -> dict[str, Any]:
        response = self.transport.request("GET", "/healthz", headers={"Accept": "application/json"})
        if not 200 <= response.status_code < 300:
            payload = response.payload if isinstance(response.payload, dict) else {}
            raise api_error_from_payload(payload, status_code=response.status_code)
        if not isinstance(response.payload, dict):
            raise ProtocolError("health endpoint returned a non-object JSON value")
        return response.payload

    def get_capabilities(self) -> ApiResult[CapabilitySet]:
        return self._request("GET", "/capabilities", TypeAdapter(CapabilitySet))

    def list_datasets(self) -> ApiResult[Page[Dataset]]:
        return self._page_request(
            "GET",
            "/datasets",
            Dataset,
            item_keys=("datasets", "items"),
        )

    def get_dataset(self, dataset_id: str | None = None) -> ApiResult[Dataset]:
        dataset = self._dataset(dataset_id)
        return self._request("GET", f"/datasets/{_id(dataset)}", TypeAdapter(Dataset))

    def list_books(self, *, dataset_id: str | None = None, limit: int = 200, cursor: str | None = None) -> ApiResult[Page[Book]]:
        return self._reference_page("books", Book, dataset_id, limit, cursor)

    def get_book(self, book_id: str, *, dataset_id: str | None = None) -> ApiResult[Book]:
        return self._get_reference("books", book_id, Book, dataset_id)

    def list_accounts(self, *, dataset_id: str | None = None, include_balances: bool = False, limit: int = 200, cursor: str | None = None) -> ApiResult[Page[Account]]:
        result = self._reference_page(
            "accounts",
            Account,
            dataset_id,
            limit,
            cursor,
        )
        if not include_balances:
            for account in result.data.items:
                account.balance_minor = None
                account.opening_balance_minor = None
                account.credit_limit_minor = None
        return result

    def get_account(self, account_id: str, *, dataset_id: str | None = None) -> ApiResult[Account]:
        return self._get_reference("accounts", account_id, Account, dataset_id)

    def list_categories(self, *, dataset_id: str | None = None, limit: int = 200, cursor: str | None = None) -> ApiResult[Page[Category]]:
        return self._reference_page("categories", Category, dataset_id, limit, cursor)

    def get_category(self, category_id: str, *, dataset_id: str | None = None) -> ApiResult[Category]:
        return self._get_reference("categories", category_id, Category, dataset_id)

    def list_tags(self, *, dataset_id: str | None = None, limit: int = 200, cursor: str | None = None) -> ApiResult[Page[Tag]]:
        return self._reference_page("tags", Tag, dataset_id, limit, cursor)

    def get_tag(self, tag_id: str, *, dataset_id: str | None = None) -> ApiResult[Tag]:
        return self._get_reference("tags", tag_id, Tag, dataset_id)

    def list_transactions(
        self,
        *,
        dataset_id: str | None = None,
        start: str | None = None,
        end: str | None = None,
        book_id: str | None = None,
        account_id: str | None = None,
        category_id: str | None = None,
        transaction_type: str | None = None,
        text: str | None = None,
        include_deleted: bool = False,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ApiResult[Page[Transaction]]:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/transactions",
            Transaction,
            params={
                "occurred_from": start,
                "occurred_to": end,
                "book_id": book_id,
                "account_id": account_id,
                "category_id": category_id,
                "type": transaction_type,
                "text": text,
                "include_deleted": str(include_deleted).lower(),
                "limit": _limit(limit, maximum=500),
                "cursor": cursor,
            },
            item_keys=("transactions", "items"),
        )

    def get_transaction(self, transaction_id: str, *, dataset_id: str | None = None) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "GET",
            f"/datasets/{_id(dataset)}/transactions/{_id(transaction_id)}",
            TypeAdapter(Transaction),
        )

    def create_transaction(
        self,
        transaction: TransactionCreate | Mapping[str, Any],
        *,
        idempotency_key: str,
        dataset_id: str | None = None,
    ) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        body = TransactionCreate.model_validate(transaction).model_dump(mode="json", exclude_none=False)
        if body.get("id") is None:
            body.pop("id", None)
        return self._request(
            "POST",
            f"/datasets/{_id(dataset)}/transactions",
            TypeAdapter(Transaction),
            headers={"Idempotency-Key": _required(idempotency_key, "idempotency_key")},
            json=body,
        )

    def update_transaction(
        self,
        transaction_id: str,
        changes: Mapping[str, Any],
        *,
        expected_revision: int,
        idempotency_key: str | None = None,
        dataset_id: str | None = None,
    ) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "PATCH",
            f"/datasets/{_id(dataset)}/transactions/{_id(transaction_id)}",
            TypeAdapter(Transaction),
            headers=_mutation_headers(
                transaction_id,
                expected_revision,
                idempotency_key=idempotency_key,
            ),
            json=dict(changes),
        )

    def delete_transaction(
        self,
        transaction_id: str,
        *,
        expected_revision: int,
        reason: str | None = None,
        idempotency_key: str | None = None,
        dataset_id: str | None = None,
    ) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "DELETE",
            f"/datasets/{_id(dataset)}/transactions/{_id(transaction_id)}",
            TypeAdapter(Transaction),
            headers=_mutation_headers(
                transaction_id,
                expected_revision,
                idempotency_key=idempotency_key,
            ),
        )

    def restore_transaction(
        self,
        transaction_id: str,
        *,
        expected_revision: int,
        idempotency_key: str,
        reason: str | None = None,
        dataset_id: str | None = None,
    ) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "POST",
            f"/datasets/{_id(dataset)}/transactions/{_id(transaction_id)}/restore",
            TypeAdapter(Transaction),
            headers={
                "If-Match": _etag(transaction_id, expected_revision),
                "Idempotency-Key": _required(idempotency_key, "idempotency_key"),
            },
            json={"reason": reason} if reason is not None else {},
        )

    def list_drafts(
        self,
        *,
        dataset_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ApiResult[Page[Draft]]:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/drafts",
            Draft,
            params={"status": status, "limit": _limit(limit), "cursor": cursor},
            item_keys=("drafts", "items"),
        )

    def get_draft(self, draft_id: str, *, dataset_id: str | None = None) -> ApiResult[Draft]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "GET",
            f"/datasets/{_id(dataset)}/drafts/{_id(draft_id)}",
            TypeAdapter(Draft),
        )

    def create_draft(
        self,
        draft: DraftCreate | Mapping[str, Any],
        *,
        idempotency_key: str,
        dataset_id: str | None = None,
    ) -> ApiResult[Draft]:
        dataset = self._dataset(dataset_id)
        body = DraftCreate.model_validate(draft).model_dump(mode="json", exclude_none=False)
        if body.get("expires_at") is None:
            body.pop("expires_at", None)
        return self._request(
            "POST",
            f"/datasets/{_id(dataset)}/drafts",
            TypeAdapter(Draft),
            headers={"Idempotency-Key": _required(idempotency_key, "idempotency_key")},
            json=body,
        )

    def update_draft(
        self,
        draft_id: str,
        changes: Mapping[str, Any],
        *,
        expected_revision: int,
        idempotency_key: str | None = None,
        dataset_id: str | None = None,
    ) -> ApiResult[Draft]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "PATCH",
            f"/datasets/{_id(dataset)}/drafts/{_id(draft_id)}",
            TypeAdapter(Draft),
            headers=_mutation_headers(
                draft_id,
                expected_revision,
                idempotency_key=idempotency_key,
            ),
            json=dict(changes),
        )

    def preview_draft(
        self,
        draft_id: str,
        *,
        idempotency_key: str,
        dataset_id: str | None = None,
    ) -> ApiResult[DraftPreview]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "POST",
            f"/datasets/{_id(dataset)}/drafts/{_id(draft_id)}/preview",
            TypeAdapter(DraftPreview),
            headers={"Idempotency-Key": _required(idempotency_key, "idempotency_key")},
        )

    def commit_draft(
        self,
        draft_id: str,
        *,
        confirmation_token: str,
        expected_revision: int,
        idempotency_key: str,
        dataset_id: str | None = None,
    ) -> ApiResult[Transaction]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "POST",
            f"/datasets/{_id(dataset)}/drafts/{_id(draft_id)}/commit",
            TypeAdapter(Transaction),
            headers=_mutation_headers(
                draft_id,
                expected_revision,
                idempotency_key=_required(idempotency_key, "idempotency_key"),
            ),
            json={"confirmation_token": _required(confirmation_token, "confirmation_token")},
        )

    def cancel_draft(
        self,
        draft_id: str,
        *,
        expected_revision: int,
        idempotency_key: str | None = None,
        dataset_id: str | None = None,
    ) -> ApiResult[Draft]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "DELETE",
            f"/datasets/{_id(dataset)}/drafts/{_id(draft_id)}",
            TypeAdapter(Draft),
            headers=_mutation_headers(
                draft_id,
                expected_revision,
                idempotency_key=idempotency_key,
            ),
        )

    def pull_changes(
        self,
        *,
        dataset_id: str | None = None,
        cursor: str,
        limit: int = 500,
    ) -> ApiResult[Page[Change]]:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/changes",
            Change,
            params={
                "cursor": _required(cursor, "cursor"),
                "limit": _limit(limit, maximum=500),
            },
            item_keys=("changes", "items"),
        )

    def bootstrap(self, *, dataset_id: str | None = None) -> ApiResult[dict[str, Any]]:
        dataset = self._dataset(dataset_id)
        return self._request(
            "GET",
            f"/datasets/{_id(dataset)}/bootstrap",
            TypeAdapter(dict[str, Any]),
        )

    def list_conflicts(
        self,
        *,
        dataset_id: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ApiResult[Page[Conflict]]:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/conflicts",
            Conflict,
            params={"limit": _limit(limit, maximum=500), "cursor": cursor},
            item_keys=("conflicts", "items"),
        )

    def list_audit_events(
        self,
        *,
        dataset_id: str | None = None,
        since: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> ApiResult[Page[dict[str, Any]]]:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/audit-events",
            dict[str, Any],
            params={"occurred_from": since, "limit": _limit(limit, maximum=500), "cursor": cursor},
            item_keys=("audit_events", "items"),
        )

    def _dataset(self, dataset_id: str | None) -> str:
        value = dataset_id or self.dataset_id
        if not value:
            raise ValueError("dataset_id is required (argument, --dataset, or YIYU_DATASET)")
        return value

    def _reference_page(
        self,
        resource: str,
        item_type: Any,
        dataset_id: str | None,
        limit: int,
        cursor: str | None,
        **params: Any,
    ) -> Any:
        dataset = self._dataset(dataset_id)
        return self._page_request(
            "GET",
            f"/datasets/{_id(dataset)}/{resource}",
            item_type,
            params={"limit": _limit(limit, maximum=500), "cursor": cursor, **params},
            item_keys=(resource, "items"),
        )

    def _get_reference(
        self,
        resource: str,
        entity_id: str,
        item_type: Any,
        dataset_id: str | None,
    ) -> Any:
        dataset = self._dataset(dataset_id)
        return self._request(
            "GET",
            f"/datasets/{_id(dataset)}/{resource}/{_id(entity_id)}",
            TypeAdapter(item_type),
        )

    def _page_request(
        self,
        method: str,
        path: str,
        item_type: Any,
        *,
        params: Mapping[str, Any] | None = None,
        item_keys: tuple[str, ...] = ("items",),
    ) -> Any:
        adapter = TypeAdapter(Page[item_type])

        def normalize(data: Any) -> Any:
            if isinstance(data, list):
                return {"items": data, "next_cursor": None, "has_more": False}
            if isinstance(data, dict):
                for key in item_keys:
                    if key in data:
                        normalized = dict(data)
                        if key != "items":
                            normalized["items"] = normalized.pop(key)
                        normalized.setdefault("next_cursor", None)
                        normalized.setdefault("has_more", normalized.get("next_cursor") is not None)
                        return normalized
            return data

        return self._request(method, path, adapter, params=params, normalize=normalize)

    def _request(
        self,
        method: str,
        path: str,
        adapter: TypeAdapter[R],
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        normalize: Callable[[Any], Any] | None = None,
    ) -> ApiResult[R]:
        request_headers = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if self.token:
            request_headers["Authorization"] = f"Bearer {self.token}"
        request_headers.update(headers or {})
        response = self.transport.request(
            method,
            path,
            headers=request_headers,
            params=params,
            json=json,
        )
        return self._decode(response, adapter, normalize=normalize)

    def _decode(
        self,
        response: TransportResponse,
        adapter: TypeAdapter[R],
        *,
        normalize: Callable[[Any], Any] | None = None,
    ) -> ApiResult[R]:
        payload = response.payload
        if not isinstance(payload, dict):
            raise ProtocolError("YiYu service response must be a JSON object")
        if not 200 <= response.status_code < 300:
            raise api_error_from_payload(
                payload,
                status_code=response.status_code,
                retry_after=_header(response.headers, "Retry-After"),
            )
        if "data" not in payload or not isinstance(payload.get("meta"), dict):
            raise ProtocolError("YiYu success response is missing data/meta envelope fields")
        data = normalize(payload["data"]) if normalize else payload["data"]
        try:
            parsed = adapter.validate_python(data)
            meta = ApiMeta.model_validate(payload["meta"])
        except ValidationError as exc:
            raise ProtocolError(f"YiYu response does not match the v1 contract: {exc}") from exc
        return ApiResult[R](
            data=parsed,
            meta=meta,
            etag=_header(response.headers, "ETag"),
            idempotency_replayed=_replayed(
                _header(response.headers, "Idempotency-Replayed")
            ),
        )


def _etag(entity_id: str, revision: int) -> str:
    if revision < 0:
        raise ValueError("expected_revision must be non-negative")
    return f'"{entity_id}:{revision}"'


def _idempotency_header(idempotency_key: str | None) -> dict[str, str]:
    if idempotency_key is None:
        return {}
    return {"Idempotency-Key": _required(idempotency_key, "idempotency_key")}


def _mutation_headers(
    entity_id: str,
    expected_revision: int,
    *,
    idempotency_key: str | None = None,
) -> dict[str, str]:
    return {
        "If-Match": _etag(entity_id, expected_revision),
        **_idempotency_header(idempotency_key),
    }


def _required(value: str, name: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{name} must be non-empty")
    return value


def _limit(value: int, *, maximum: int = 500) -> int:
    if value < 1 or value > maximum:
        raise ValueError(f"limit must be between 1 and {maximum}")
    return value
