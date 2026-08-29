"""HTTP abstraction kept small enough for deterministic mock testing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

import httpx

from .errors import TransportError


@dataclass(frozen=True)
class TransportResponse:
    status_code: int
    payload: Any
    headers: Mapping[str, str] = field(default_factory=dict)


class Transport(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> TransportResponse: ...

    def close(self) -> None: ...


class HttpxTransport:
    def __init__(self, base_url: str, *, timeout: float = 30.0) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            timeout=timeout,
            follow_redirects=False,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> TransportResponse:
        try:
            response = self._client.request(
                method,
                path.lstrip("/"),
                headers=dict(headers or {}),
                params={key: value for key, value in (params or {}).items() if value is not None},
                json=json,
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise TransportError(
                    f"YiYu service returned non-JSON HTTP {response.status_code}"
                ) from exc
            return TransportResponse(response.status_code, payload, response.headers)
        except httpx.HTTPError as exc:
            raise TransportError(f"YiYu service request failed: {exc}") from exc

    def close(self) -> None:
        self._client.close()


class MockTransport:
    """Scriptable transport for examples and tests; it never opens a socket."""

    def __init__(
        self,
        handler: Callable[[str, str, Mapping[str, str], Mapping[str, Any], Any], TransportResponse],
    ) -> None:
        self.handler = handler
        self.requests: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> TransportResponse:
        call = {
            "method": method.upper(),
            "path": path,
            "headers": dict(headers or {}),
            "params": dict(params or {}),
            "json": json,
        }
        self.requests.append(call)
        return self.handler(
            call["method"], call["path"], call["headers"], call["params"], call["json"]
        )

    def close(self) -> None:
        return None
