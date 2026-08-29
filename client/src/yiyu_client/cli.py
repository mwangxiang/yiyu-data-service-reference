"""Machine-stable JSON/JSONL command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from pydantic import BaseModel, ValidationError

from .client import YiYuClient
from .errors import CapabilityUnavailableError, ValidationFailedError, YiYuClientError
from .models import ApiResult, DraftCreate


class CliUsageError(YiYuClientError):
    exit_code = 2

    def as_error(self) -> dict[str, Any]:
        return {
            "error": {
                "code": "CLI_USAGE_ERROR",
                "message": str(self),
                "request_id": None,
                "details": {},
            }
        }


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliUsageError(message)


def _parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(
        prog="yiyu",
        description="JSON CLI for YiYu Data Service v1 (stdout is machine data only)",
    )
    parser.add_argument("--server", default=os.getenv("YIYU_SERVER"))
    parser.add_argument("--dataset", default=os.getenv("YIYU_DATASET"))
    parser.add_argument(
        "--token-env",
        default="YIYU_TOKEN",
        help="environment variable containing the PAT; token values are never accepted as flags",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("health")

    capability = commands.add_parser("capability")
    capability.add_subparsers(dest="action", required=True).add_parser("get")

    dataset = commands.add_parser("dataset")
    dataset_actions = dataset.add_subparsers(dest="action", required=True)
    dataset_actions.add_parser("list")
    dataset_actions.add_parser("get")

    for name in ("book", "category", "tag"):
        entity = commands.add_parser(name)
        entity_actions = entity.add_subparsers(dest="action", required=True)
        _add_page_args(entity_actions.add_parser("list"), maximum=500)
        get = entity_actions.add_parser("get")
        get.add_argument(f"{name}_id")

    account = commands.add_parser("account")
    account_actions = account.add_subparsers(dest="action", required=True)
    account_list = account_actions.add_parser("list")
    _add_page_args(account_list, maximum=500)
    account_list.add_argument("--include-balances", action="store_true")
    account_get = account_actions.add_parser("get")
    account_get.add_argument("account_id")

    transaction = commands.add_parser("transaction")
    txn = transaction.add_subparsers(dest="action", required=True)
    txn_list = txn.add_parser("list")
    _add_page_args(txn_list, maximum=500)
    txn_list.add_argument("--from", dest="start")
    txn_list.add_argument("--to", dest="end")
    txn_list.add_argument("--book-id")
    txn_list.add_argument("--account-id")
    txn_list.add_argument("--category-id")
    txn_list.add_argument("--type", dest="transaction_type")
    txn_list.add_argument("--text")
    txn_list.add_argument("--include-deleted", action="store_true")
    txn_get = txn.add_parser("get")
    txn_get.add_argument("transaction_id")
    txn_create = txn.add_parser("create")
    _add_file(txn_create)
    txn_create.add_argument("--idempotency-key")
    _add_execute(txn_create)
    txn_patch = txn.add_parser("patch")
    txn_patch.add_argument("transaction_id")
    _add_file(txn_patch)
    _add_revision(txn_patch)
    txn_patch.add_argument("--idempotency-key")
    _add_execute(txn_patch)
    for action in ("delete", "restore"):
        leaf = txn.add_parser(action)
        leaf.add_argument("transaction_id")
        _add_revision(leaf)
        leaf.add_argument("--idempotency-key")
        _add_execute(leaf)

    draft = commands.add_parser("draft")
    drafts = draft.add_subparsers(dest="action", required=True)
    draft_list = drafts.add_parser("list")
    _add_page_args(draft_list)
    draft_list.add_argument("--status")
    draft_get = drafts.add_parser("get")
    draft_get.add_argument("draft_id")
    draft_create = drafts.add_parser("create")
    draft_create.add_argument("--operation", choices=("create", "update", "delete"), required=True)
    draft_create.add_argument("--target-id")
    draft_create.add_argument("--expected-revision", type=int)
    draft_create.add_argument("--idempotency-key")
    _add_file(draft_create)
    _add_execute(draft_create)
    draft_patch = drafts.add_parser("patch")
    draft_patch.add_argument("draft_id")
    _add_file(draft_patch)
    _add_revision(draft_patch)
    draft_patch.add_argument("--idempotency-key")
    _add_execute(draft_patch)
    draft_preview = drafts.add_parser("preview")
    draft_preview.add_argument("draft_id")
    draft_preview.add_argument("--idempotency-key", required=True)
    draft_commit = drafts.add_parser("commit")
    draft_commit.add_argument("draft_id")
    draft_commit.add_argument("--confirmation-token-env", default="YIYU_CONFIRMATION")
    draft_commit.add_argument("--idempotency-key")
    _add_revision(draft_commit)
    _add_execute(draft_commit)
    draft_cancel = drafts.add_parser("cancel")
    draft_cancel.add_argument("draft_id")
    _add_revision(draft_cancel)
    draft_cancel.add_argument("--idempotency-key")
    _add_execute(draft_cancel)

    changes = commands.add_parser("changes")
    pull = changes.add_subparsers(dest="action", required=True).add_parser("pull")
    _add_page_args(pull, maximum=500, cursor_required=True)

    bootstrap = commands.add_parser("bootstrap")
    bootstrap.add_subparsers(dest="action", required=True).add_parser("get")

    conflict = commands.add_parser("conflict")
    conflict_list = conflict.add_subparsers(dest="action", required=True).add_parser("list")
    _add_page_args(conflict_list, maximum=500)

    audit = commands.add_parser("audit")
    audit_list = audit.add_subparsers(dest="action", required=True).add_parser("list")
    _add_page_args(audit_list, maximum=500)
    audit_list.add_argument("--since")

    mcp = commands.add_parser("mcp")
    serve = mcp.add_subparsers(dest="action", required=True).add_parser("serve")
    serve.add_argument("--transport", choices=("stdio",), default="stdio")
    return parser


def _add_page_args(
    parser: argparse.ArgumentParser,
    *,
    maximum: int = 100,
    cursor_required: bool = False,
) -> None:
    parser.add_argument("--limit", type=int, default=min(100, maximum))
    parser.add_argument("--cursor", required=cursor_required)


def _add_file(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--file",
        required=True,
        help="JSON object path, or '-' to read it from stdin",
    )


def _add_revision(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--expected-revision", type=int, required=True)


def _add_execute(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--execute",
        action="store_true",
        help="send the state-changing request; without this flag only a dry-run plan is emitted",
    )


def _preprocess(argv: Sequence[str]) -> tuple[list[str], bool]:
    """Accept --json/--jsonl at any position while keeping JSON the default."""

    jsonl = "--jsonl" in argv
    clean = [arg for arg in argv if arg not in {"--json", "--jsonl"}]
    return clean, jsonl


def _client(args: argparse.Namespace) -> YiYuClient:
    if not args.server:
        raise ValueError("--server or YIYU_SERVER is required")
    token = os.getenv(args.token_env)
    if not token:
        raise ValueError(f"token environment variable {args.token_env!r} is empty")
    return YiYuClient(
        base_url=args.server,
        token=token,
        dataset_id=args.dataset,
        timeout=args.timeout,
    )


def _read_object(path: str) -> dict[str, Any]:
    try:
        content = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        value = json.loads(content)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read JSON object from {path!r}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("input JSON must be an object")
    return value


def _plan(args: argparse.Namespace, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    operation = f"{args.command}.{args.action}"
    safe_payload = payload
    if args.command == "draft" and args.action == "commit":
        safe_payload = {
            "confirmation_token_env": args.confirmation_token_env,
            "confirmation_token_present": bool(os.getenv(args.confirmation_token_env)),
        }
    return {
        "data": {
            "dry_run": True,
            "operation": operation,
            "dataset_id": args.dataset,
            "payload": safe_payload,
            "required_flag": "--execute",
            "notice": "No request was sent and no server-side validation was performed.",
        },
        "meta": {"request_id": None, "server_knowledge": None},
    }


def _dispatch(args: argparse.Namespace, client: YiYuClient) -> Any:
    if args.command == "health":
        return client.health()
    if args.command == "capability":
        return client.get_capabilities()
    if args.command == "dataset":
        if args.action == "list":
            return client.list_datasets()
        return client.get_dataset()
    if args.command == "book":
        if args.action == "get":
            return client.get_book(args.book_id)
        return client.list_books(limit=args.limit, cursor=args.cursor)
    if args.command == "account":
        if args.action == "get":
            return client.get_account(args.account_id)
        return client.list_accounts(
            include_balances=args.include_balances,
            limit=args.limit,
            cursor=args.cursor,
        )
    if args.command == "category":
        if args.action == "get":
            return client.get_category(args.category_id)
        return client.list_categories(limit=args.limit, cursor=args.cursor)
    if args.command == "tag":
        if args.action == "get":
            return client.get_tag(args.tag_id)
        return client.list_tags(limit=args.limit, cursor=args.cursor)
    if args.command == "transaction":
        if args.action == "list":
            return client.list_transactions(
                start=args.start,
                end=args.end,
                book_id=args.book_id,
                account_id=args.account_id,
                category_id=args.category_id,
                transaction_type=args.transaction_type,
                text=args.text,
                include_deleted=args.include_deleted,
                limit=args.limit,
                cursor=args.cursor,
            )
        if args.action == "get":
            return client.get_transaction(args.transaction_id)
        if args.action == "create":
            return client.create_transaction(
                _read_object(args.file),
                idempotency_key=_require_cli(args.idempotency_key, "--idempotency-key"),
            )
        if args.action == "patch":
            return client.update_transaction(
                args.transaction_id,
                _read_object(args.file),
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        if args.action == "delete":
            return client.delete_transaction(
                args.transaction_id,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        return client.restore_transaction(
            args.transaction_id,
            expected_revision=args.expected_revision,
            idempotency_key=_require_cli(args.idempotency_key, "--idempotency-key"),
        )
    if args.command == "draft":
        if args.action == "list":
            return client.list_drafts(status=args.status, limit=args.limit, cursor=args.cursor)
        if args.action == "get":
            return client.get_draft(args.draft_id)
        if args.action == "create":
            proposal = _read_object(args.file)
            return client.create_draft(
                DraftCreate(
                    operation=args.operation,
                    proposal=proposal,
                    target_id=args.target_id,
                    expected_revision=args.expected_revision,
                ),
                idempotency_key=_require_cli(args.idempotency_key, "--idempotency-key"),
            )
        if args.action == "patch":
            return client.update_draft(
                args.draft_id,
                _read_object(args.file),
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        if args.action == "preview":
            return client.preview_draft(
                args.draft_id,
                idempotency_key=args.idempotency_key,
            )
        if args.action == "commit":
            confirmation = os.getenv(args.confirmation_token_env)
            return client.commit_draft(
                args.draft_id,
                confirmation_token=_require_cli(
                    confirmation,
                    f"environment variable {args.confirmation_token_env}",
                ),
                expected_revision=args.expected_revision,
                idempotency_key=_require_cli(args.idempotency_key, "--idempotency-key"),
            )
        return client.cancel_draft(
            args.draft_id,
            expected_revision=args.expected_revision,
            idempotency_key=args.idempotency_key,
        )
    if args.command == "changes":
        return client.pull_changes(cursor=args.cursor, limit=args.limit)
    if args.command == "bootstrap":
        return client.bootstrap()
    if args.command == "conflict":
        return client.list_conflicts(cursor=args.cursor, limit=args.limit)
    if args.command == "audit":
        return client.list_audit_events(
            since=args.since,
            cursor=args.cursor,
            limit=args.limit,
        )
    raise AssertionError(f"unhandled command: {args.command}")


def _mutation_payload(args: argparse.Namespace) -> dict[str, Any] | None:
    if args.command == "transaction":
        if args.action == "create":
            return _read_object(args.file)
        if args.action == "patch":
            return {
                "transaction_id": args.transaction_id,
                "changes": _read_object(args.file),
                "expected_revision": args.expected_revision,
                "idempotency_key": args.idempotency_key,
            }
        if args.action in {"delete", "restore"}:
            return {
                "transaction_id": args.transaction_id,
                "expected_revision": args.expected_revision,
                "idempotency_key": getattr(args, "idempotency_key", None),
            }
    if args.command == "draft":
        if args.action == "create":
            return {
                "operation": args.operation,
                "proposal": _read_object(args.file),
                "target_id": args.target_id,
                "expected_revision": args.expected_revision,
                "idempotency_key": args.idempotency_key,
            }
        if args.action == "patch":
            return {
                "draft_id": args.draft_id,
                "changes": _read_object(args.file),
                "expected_revision": args.expected_revision,
                "idempotency_key": args.idempotency_key,
            }
        if args.action in {"commit", "cancel"}:
            return {
                "draft_id": args.draft_id,
                "expected_revision": getattr(args, "expected_revision", None),
                "idempotency_key": getattr(args, "idempotency_key", None),
            }
    return None


def _is_guarded_mutation(args: argparse.Namespace) -> bool:
    return (
        args.command == "transaction" and args.action in {"create", "patch", "delete", "restore"}
    ) or (
        args.command == "draft" and args.action in {"create", "patch", "commit", "cancel"}
    )


def _require_cli(value: str | None, label: str) -> str:
    if not value:
        raise ValueError(f"{label} is required with --execute")
    return value


def _require_capability(client: YiYuClient, capability: str) -> None:
    if capability not in client.get_capabilities().data.features:
        raise CapabilityUnavailableError(capability)


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=False)
    return value


def _emit(value: Any, *, jsonl: bool) -> None:
    payload = _jsonable(value)
    if jsonl and isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            for item in data["items"]:
                print(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
            control = {
                "_page": {"next_cursor": data.get("next_cursor")},
                "_meta": payload.get("meta"),
            }
            print(json.dumps(control, ensure_ascii=False, separators=(",", ":")))
            return
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def _validation_error(message: str) -> ValidationFailedError:
    return ValidationFailedError(message, status_code=0, details={})


def main(argv: Sequence[str] | None = None, *, client: YiYuClient | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    clean, jsonl = _preprocess(raw)
    owned_client = False
    try:
        args = _parser().parse_args(clean)
        if args.command == "mcp":
            active = client or _client(args)
            owned_client = client is None
            from .mcp_server import create_mcp_server

            create_mcp_server(active).run(transport=args.transport)
            return 0
        if args.command == "draft":
            active = client or _client(args)
            owned_client = client is None
            _require_capability(active, "draft_confirmation")
        if _is_guarded_mutation(args) and not args.execute:
            _emit(_plan(args, _mutation_payload(args)), jsonl=jsonl)
            return 0
        if "active" not in locals():
            active = client or _client(args)
            owned_client = client is None
        _emit(_dispatch(args, active), jsonl=jsonl)
        return 0
    except YiYuClientError as exc:
        _emit(exc.as_error(), jsonl=False)
        return exc.exit_code
    except (ValueError, ValidationError) as exc:
        error = _validation_error(str(exc))
        _emit(error.as_error(), jsonl=False)
        return error.exit_code
    finally:
        if owned_client and "active" in locals():
            active.close()


if __name__ == "__main__":
    raise SystemExit(main())
