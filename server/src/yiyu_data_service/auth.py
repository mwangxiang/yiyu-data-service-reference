from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Request

from .errors import APIError


@dataclass(frozen=True, slots=True)
class Principal:
    id: str
    name: str
    scopes: frozenset[str]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def authenticate(request: Request) -> Principal:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise APIError(
            401,
            "AUTHENTICATION_REQUIRED",
            "A Bearer personal access token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    database = request.app.state.database
    with database.connect() as connection:
        row = connection.execute(
            "SELECT id, name, token_hash, scopes_json FROM pats WHERE token_hash = ? AND active = 1",
            (token_hash,),
        ).fetchone()
        if row is None or not hmac.compare_digest(row["token_hash"], token_hash):
            raise APIError(
                401,
                "AUTHENTICATION_REQUIRED",
                "The personal access token is invalid or revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )
        connection.execute("UPDATE pats SET last_used_at = ? WHERE id = ?", (utc_now(), row["id"]))
    return Principal(id=row["id"], name=row["name"], scopes=frozenset(json.loads(row["scopes_json"])))


def require_scope(principal: Principal, scope: str) -> None:
    if scope not in principal.scopes:
        raise APIError(
            403,
            "SCOPE_REQUIRED",
            f"This operation requires the {scope} scope",
            {"required_scope": scope},
        )

