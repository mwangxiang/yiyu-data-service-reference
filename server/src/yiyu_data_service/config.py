from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_SCOPES = frozenset(
    {
        "ledger.read",
        "transactions.create",
        "transactions.update",
        "transactions.delete",
        "transactions.draft.write",
        "audit.read",
    }
)


def _as_bool(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: Path
    bootstrap_token: str | None = None
    bootstrap_scopes: frozenset[str] = DEFAULT_SCOPES
    cursor_secret: str = "development-only-cursor-secret"
    seed_demo: bool = False
    draft_ttl_seconds: int = 86_400
    confirmation_ttl_seconds: int = 600

    @classmethod
    def from_env(cls) -> "Settings":
        scopes = frozenset(
            item.strip()
            for item in os.getenv("YIYU_BOOTSTRAP_SCOPES", ",".join(sorted(DEFAULT_SCOPES))).split(",")
            if item.strip()
        )
        return cls(
            database_path=Path(os.getenv("YIYU_DATABASE_PATH", "./data/yiyu.sqlite3")),
            bootstrap_token=os.getenv("YIYU_BOOTSTRAP_TOKEN") or None,
            bootstrap_scopes=scopes,
            cursor_secret=os.getenv("YIYU_CURSOR_SECRET", "development-only-cursor-secret"),
            seed_demo=_as_bool(os.getenv("YIYU_SEED_DEMO")),
            draft_ttl_seconds=max(60, int(os.getenv("YIYU_DRAFT_TTL_SECONDS", "86400"))),
            confirmation_ttl_seconds=max(
                30, int(os.getenv("YIYU_CONFIRMATION_TTL_SECONDS", "600"))
            ),
        )
