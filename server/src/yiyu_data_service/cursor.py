from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass

from .errors import APIError


@dataclass(frozen=True, slots=True)
class ChangeCursor:
    dataset_id: str
    after: int
    until: int | None


@dataclass(frozen=True, slots=True)
class PageCursor:
    dataset_id: str
    resource: str
    offset: int
    filters_hash: str


class CursorCodec:
    def __init__(self, secret: str):
        self.secret = secret.encode("utf-8")

    @staticmethod
    def _encode_base64(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_base64(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    def encode(self, cursor: ChangeCursor) -> str:
        body = json.dumps(
            {"v": 1, "dataset_id": cursor.dataset_id, "after": cursor.after, "until": cursor.until},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        signature = hmac.new(self.secret, body, hashlib.sha256).digest()
        return f"{self._encode_base64(body)}.{self._encode_base64(signature)}"

    def decode(self, value: str, dataset_id: str) -> ChangeCursor:
        try:
            body_part, signature_part = value.split(".", 1)
            body = self._decode_base64(body_part)
            actual = self._decode_base64(signature_part)
            if self._encode_base64(body) != body_part or self._encode_base64(actual) != signature_part:
                raise ValueError("non-canonical encoding")
            expected = hmac.new(self.secret, body, hashlib.sha256).digest()
            if not hmac.compare_digest(actual, expected):
                raise ValueError("signature mismatch")
            payload = json.loads(body)
            if payload.get("v") != 1 or payload.get("dataset_id") != dataset_id:
                raise ValueError("cursor context mismatch")
            after = int(payload["after"])
            until_value = payload.get("until")
            until = None if until_value is None else int(until_value)
            if after < 0 or (until is not None and until < after):
                raise ValueError("invalid cursor range")
            return ChangeCursor(dataset_id=dataset_id, after=after, until=until)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise APIError(410, "CURSOR_EXPIRED", "The change cursor is invalid or no longer usable") from error

    def encode_page(self, cursor: PageCursor) -> str:
        body = json.dumps(
            {
                "v": 1,
                "kind": "page",
                "dataset_id": cursor.dataset_id,
                "resource": cursor.resource,
                "offset": cursor.offset,
                "filters_hash": cursor.filters_hash,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        signature = hmac.new(self.secret, body, hashlib.sha256).digest()
        return f"{self._encode_base64(body)}.{self._encode_base64(signature)}"

    def decode_page(
        self, value: str, *, dataset_id: str, resource: str, filters_hash: str
    ) -> PageCursor:
        try:
            body_part, signature_part = value.split(".", 1)
            body = self._decode_base64(body_part)
            actual = self._decode_base64(signature_part)
            if self._encode_base64(body) != body_part or self._encode_base64(actual) != signature_part:
                raise ValueError("non-canonical encoding")
            expected = hmac.new(self.secret, body, hashlib.sha256).digest()
            if not hmac.compare_digest(actual, expected):
                raise ValueError("signature mismatch")
            payload = json.loads(body)
            if (
                payload.get("v") != 1
                or payload.get("kind") != "page"
                or payload.get("dataset_id") != dataset_id
                or payload.get("resource") != resource
                or payload.get("filters_hash") != filters_hash
            ):
                raise ValueError("cursor context mismatch")
            offset = int(payload["offset"])
            if offset < 0:
                raise ValueError("invalid offset")
            return PageCursor(dataset_id, resource, offset, filters_hash)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise APIError(400, "VALIDATION_FAILED", "The page cursor is invalid") from error
