"""Structured exceptions and stable CLI exit-code mapping."""

from __future__ import annotations

from typing import Any


class YiYuClientError(Exception):
    exit_code = 1

    def as_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.__class__.__name__.upper(),
                "message": str(self),
                "request_id": None,
                "details": {},
            }
        }


class YiYuApiError(YiYuClientError):
    code = "API_ERROR"
    exit_code = 1

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id
        self.details = details or {}
        self.retry_after = retry_after

    def as_error(self) -> dict[str, Any]:
        error: dict[str, Any] = {
            "code": self.code,
            "message": str(self),
            "request_id": self.request_id,
            "details": self.details,
        }
        if self.retry_after is not None:
            error["retry_after"] = self.retry_after
        return {"error": error}


class ValidationFailedError(YiYuApiError):
    code = "VALIDATION_FAILED"
    exit_code = 13


class AuthenticationRequiredError(YiYuApiError):
    code = "AUTHENTICATION_REQUIRED"
    exit_code = 10


class ScopeRequiredError(YiYuApiError):
    code = "SCOPE_REQUIRED"
    exit_code = 11


class PolicyDeniedError(YiYuApiError):
    code = "POLICY_DENIED"
    exit_code = 11


class NotFoundError(YiYuApiError):
    code = "NOT_FOUND"
    exit_code = 12


class RevisionConflictError(YiYuApiError):
    code = "REVISION_CONFLICT"
    exit_code = 20


class IdempotencyConflictError(YiYuApiError):
    code = "IDEMPOTENCY_CONFLICT"
    exit_code = 21


class ConfirmationRequiredError(YiYuApiError):
    code = "CONFIRMATION_REQUIRED"
    exit_code = 22


class ConfirmationExpiredError(YiYuApiError):
    code = "CONFIRMATION_EXPIRED"
    exit_code = 22


class CursorExpiredError(YiYuApiError):
    code = "CURSOR_EXPIRED"
    exit_code = 23


class RateLimitedError(YiYuApiError):
    code = "RATE_LIMITED"
    exit_code = 24


class AttachmentAccessDeniedError(YiYuApiError):
    code = "ATTACHMENT_ACCESS_DENIED"
    exit_code = 11


class TransportError(YiYuClientError):
    exit_code = 30

    def as_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": "TRANSPORT_ERROR",
                "message": str(self),
                "request_id": None,
                "details": {},
            }
        }


class ProtocolError(YiYuClientError):
    exit_code = 30

    def as_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": "PROTOCOL_ERROR",
                "message": str(self),
                "request_id": None,
                "details": {},
            }
        }


class CapabilityUnavailableError(YiYuClientError):
    """Raised locally when capability negotiation says an operation is absent."""

    exit_code = 30

    def __init__(self, capability: str) -> None:
        super().__init__(f"Server does not advertise required capability: {capability}")
        self.capability = capability

    def as_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": "CAPABILITY_UNAVAILABLE",
                "message": str(self),
                "request_id": None,
                "details": {"required_capability": self.capability},
            }
        }


ERROR_TYPES: dict[str, type[YiYuApiError]] = {
    cls.code: cls
    for cls in (
        ValidationFailedError,
        AuthenticationRequiredError,
        ScopeRequiredError,
        PolicyDeniedError,
        NotFoundError,
        RevisionConflictError,
        IdempotencyConflictError,
        ConfirmationRequiredError,
        ConfirmationExpiredError,
        CursorExpiredError,
        RateLimitedError,
        AttachmentAccessDeniedError,
    )
}


def api_error_from_payload(
    payload: dict[str, Any],
    *,
    status_code: int,
    retry_after: str | None = None,
) -> YiYuApiError:
    raw = payload.get("error")
    if not isinstance(raw, dict):
        return YiYuApiError(
            f"YiYu service returned HTTP {status_code} without an error envelope",
            status_code=status_code,
            details={"response": payload},
            retry_after=retry_after,
        )
    code = str(raw.get("code") or "API_ERROR")
    error_type = ERROR_TYPES.get(code, YiYuApiError)
    error = error_type(
        str(raw.get("message") or code),
        status_code=status_code,
        request_id=raw.get("request_id"),
        details=raw.get("details") if isinstance(raw.get("details"), dict) else {},
        retry_after=retry_after,
    )
    if error_type is YiYuApiError:
        error.code = code
    return error
