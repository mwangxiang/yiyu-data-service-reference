#!/usr/bin/env python3
"""Offline validator for the public YiYu Data Service v1 contract."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, urlparse

try:
    from jsonschema import Draft202012Validator, FormatChecker
    from referencing import Registry, Resource
except ImportError as exc:  # pragma: no cover - exercised only on a bare host
    raise SystemExit(
        "jsonschema is required; install requirements-dev.txt before validation"
    ) from exc


CONTRACT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_ROOT = CONTRACT_ROOT / "schemas"
FIXTURE_ROOT = CONTRACT_ROOT / "fixtures"
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
MUTATING_METHODS = {"post", "put", "patch", "delete"}


class ContractError(AssertionError):
    """A deterministic validation failure."""


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot parse JSON syntax in {path}: {exc}") from exc


def pointer_get(document: Any, fragment: str, *, source: str) -> Any:
    if fragment in ("", "/"):
        return document
    if fragment.startswith("/"):
        current = document
        for encoded in fragment[1:].split("/"):
            token = unquote(encoded).replace("~1", "/").replace("~0", "~")
            try:
                current = current[int(token)] if isinstance(current, list) else current[token]
            except (KeyError, IndexError, ValueError, TypeError) as exc:
                raise ContractError(f"unresolved JSON pointer #{fragment} in {source}") from exc
        return current
    raise ContractError(f"unsupported non-pointer fragment #{fragment} in {source}")


def walk(value: Any) -> Iterable[Any]:
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def schema_documents() -> dict[Path, dict[str, Any]]:
    documents: dict[Path, dict[str, Any]] = {}
    for path in sorted(SCHEMA_ROOT.glob("*.schema.json")):
        document = load_json(path)
        Draft202012Validator.check_schema(document)
        documents[path.resolve()] = document
    if not documents:
        raise ContractError("no JSON Schema files found")
    return documents


def build_schema_registry(documents: dict[Path, dict[str, Any]]) -> Registry:
    registry = Registry()
    for path, document in documents.items():
        schema_id = document.get("$id")
        if not schema_id:
            raise ContractError(f"schema lacks $id: {path}")
        registry = registry.with_resource(schema_id, Resource.from_contents(document))
    return registry


def resolve_file_ref(
    ref: str,
    *,
    source_path: Path,
    documents: dict[Path, dict[str, Any]],
    id_to_path: dict[str, Path],
) -> tuple[Path, Any]:
    target, fragment = urldefrag(ref)
    if not target:
        target_path = source_path.resolve()
    elif target.startswith(("http://", "https://")):
        if target not in id_to_path:
            raise ContractError(f"external network $ref is not vendored: {ref} in {source_path}")
        target_path = id_to_path[target]
    elif target.startswith("file:"):
        target_path = Path(unquote(urlparse(target).path)).resolve()
    else:
        target_path = (source_path.parent / unquote(target)).resolve()
    if target_path not in documents:
        if not target_path.exists():
            raise ContractError(f"missing $ref target {target_path} from {source_path}")
        documents[target_path] = load_json(target_path)
    document = documents[target_path]
    return target_path, pointer_get(document, fragment, source=str(target_path))


def validate_all_refs(openapi: dict[str, Any], schemas: dict[Path, dict[str, Any]]) -> None:
    openapi_path = (CONTRACT_ROOT / "openapi.yaml").resolve()
    all_documents = dict(schemas)
    all_documents[openapi_path] = openapi
    id_to_path = {
        doc["$id"]: path for path, doc in schemas.items() if isinstance(doc.get("$id"), str)
    }
    for source_path, document in list(all_documents.items()):
        for node in walk(document):
            if isinstance(node, dict) and isinstance(node.get("$ref"), str):
                resolve_file_ref(
                    node["$ref"],
                    source_path=source_path,
                    documents=all_documents,
                    id_to_path=id_to_path,
                )


def operations(openapi: dict[str, Any]) -> Iterable[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    for path, path_item in openapi["paths"].items():
        for method, operation in path_item.items():
            if method in HTTP_METHODS:
                yield path, method, operation, path_item


def parameter_refs(operation: dict[str, Any], path_item: dict[str, Any]) -> set[str]:
    result: set[str] = set()
    for parameter in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
        if "$ref" in parameter:
            result.add(parameter["$ref"].rsplit("/", 1)[-1])
        elif "name" in parameter:
            result.add(parameter["name"])
    return result


def validate_openapi(openapi: dict[str, Any], scope_names: set[str]) -> None:
    if openapi.get("openapi") != "3.1.0":
        raise ContractError("openapi.yaml must declare OpenAPI 3.1.0")
    if openapi.get("jsonSchemaDialect") != "https://json-schema.org/draft/2020-12/schema":
        raise ContractError("OpenAPI must use JSON Schema 2020-12")
    if not isinstance(openapi.get("paths"), dict) or not openapi["paths"]:
        raise ContractError("OpenAPI paths are missing")

    operation_ids: set[str] = set()
    for path, method, operation, path_item in operations(openapi):
        operation_id = operation.get("operationId")
        if not operation_id or operation_id in operation_ids:
            raise ContractError(f"missing/duplicate operationId at {method.upper()} {path}")
        operation_ids.add(operation_id)

        path_parameters = set(re.findall(r"\{([^}]+)\}", path))
        declared = set()
        for parameter in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
            if "$ref" in parameter:
                component_name = parameter["$ref"].rsplit("/", 1)[-1]
                component = openapi["components"]["parameters"].get(component_name, {})
                if component.get("in") == "path":
                    declared.add(component.get("name"))
            elif parameter.get("in") == "path":
                declared.add(parameter.get("name"))
        if path_parameters != declared:
            raise ContractError(
                f"path parameters mismatch at {method.upper()} {path}: "
                f"template={sorted(path_parameters)} declared={sorted(declared)}"
            )

        referenced_scopes: list[str] = []
        for key in ("x-required-scopes", "x-optional-scopes", "x-policy-scopes"):
            referenced_scopes.extend(operation.get(key, []))
        for key in ("x-required-scopes-by-item", "x-command-scope-by-operation"):
            referenced_scopes.extend(operation.get(key, {}).values())
        unknown_scopes = set(referenced_scopes) - scope_names
        if unknown_scopes:
            raise ContractError(f"unknown scope(s) at {operation_id}: {sorted(unknown_scopes)}")

        params = parameter_refs(operation, path_item)
        idempotency = operation.get("x-yiyu-idempotency")
        if method in MUTATING_METHODS and idempotency is None:
            raise ContractError(f"mutating operation lacks x-yiyu-idempotency: {operation_id}")
        if idempotency and idempotency.get("required") and "IdempotencyKey" not in params:
            raise ContractError(f"required idempotency header missing at {operation_id}")
        if idempotency and not idempotency.get("required") and not (
            {"OptionalIdempotencyKey", "IdempotencyKey"} & params
        ):
            raise ContractError(f"supported idempotency header missing at {operation_id}")

        revision = operation.get("x-yiyu-revision")
        if revision and revision.get("required") and "IfMatch" not in params:
            raise ContractError(f"required If-Match header missing at {operation_id}")
        if method in {"patch", "delete"} and not (revision and revision.get("required")):
            raise ContractError(f"PATCH/DELETE must require revision at {operation_id}")

    required_operations = {
        "getCapabilities",
        "listDatasets",
        "createTransaction",
        "updateTransaction",
        "deleteTransaction",
        "restoreTransaction",
        "createDraft",
        "previewDraft",
        "commitDraft",
        "bootstrapDataset",
        "pullChanges",
    }
    missing = required_operations - operation_ids
    if missing:
        raise ContractError(f"required operations missing: {sorted(missing)}")


def validate_registries(openapi: dict[str, Any], schemas: dict[Path, dict[str, Any]]) -> tuple[set[str], set[str]]:
    error_registry = load_json(CONTRACT_ROOT / "registries" / "error-codes.json")
    scope_registry = load_json(CONTRACT_ROOT / "registries" / "scopes.json")
    error_codes = [item["code"] for item in error_registry["errors"]]
    scope_names = [item["name"] for item in scope_registry["scopes"]]
    if len(error_codes) != len(set(error_codes)):
        raise ContractError("duplicate error code in registry")
    if len(scope_names) != len(set(scope_names)):
        raise ContractError("duplicate scope in registry")

    common = schemas[(SCHEMA_ROOT / "common.schema.json").resolve()]
    schema_error_codes = common["$defs"]["ErrorCode"]["enum"]
    if set(error_codes) != set(schema_error_codes):
        raise ContractError("error registry and ErrorCode schema enum differ")

    response_error_codes: set[str] = set()
    for response in openapi["components"]["responses"].values():
        response_error_codes.update(response.get("x-error-codes", []))
    if not response_error_codes <= set(error_codes):
        raise ContractError("OpenAPI response refers to an unregistered error code")

    oauth_scopes = set(
        openapi["components"]["securitySchemes"]["oauth2"]["flows"]
        ["authorizationCode"]["scopes"]
    )
    non_reserved = {
        item["name"] for item in scope_registry["scopes"] if not item.get("reserved", False)
    }
    if oauth_scopes != non_reserved:
        raise ContractError("OAuth scopes and non-reserved scope registry entries differ")
    return set(error_codes), set(scope_names)


def schema_target(
    ref: str,
    schemas: dict[Path, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    target, fragment = urldefrag(ref)
    path = (FIXTURE_ROOT / target).resolve()
    root = schemas.get(path)
    if root is None:
        root = load_json(path)
    selected = pointer_get(root, fragment, source=str(path))
    return selected, root, path


def validate_fixtures(schemas: dict[Path, dict[str, Any]]) -> None:
    manifest = load_json(FIXTURE_ROOT / "manifest.json")
    registry = build_schema_registry(schemas)
    seen_files: set[str] = set()
    checker = FormatChecker()
    for entry in manifest["fixtures"]:
        fixture_file = entry["file"]
        if fixture_file in seen_files:
            raise ContractError(f"fixture appears twice in manifest: {fixture_file}")
        seen_files.add(fixture_file)
        instance = load_json(FIXTURE_ROOT / fixture_file)
        selected, root, schema_path = schema_target(entry["schema"], schemas)
        fragment = entry["schema"].split("#", 1)[1] if "#" in entry["schema"] else ""
        wrapper = {"$ref": f"{root['$id']}#{fragment}"}
        validator = Draft202012Validator(wrapper, registry=registry, format_checker=checker)
        errors = sorted(validator.iter_errors(instance), key=lambda item: list(item.absolute_path))
        if errors:
            first = errors[0]
            location = "/" + "/".join(str(part) for part in first.absolute_path)
            raise ContractError(
                f"fixture {fixture_file} fails {schema_path.name}{entry['schema'].split('#')[-1]} "
                f"at {location}: {first.message}"
            )

    json_fixtures = {
        str(path.relative_to(FIXTURE_ROOT)).replace("\\", "/")
        for path in FIXTURE_ROOT.rglob("*.json")
        if path.name not in {"manifest.json", "protocol-cases.json"}
    }
    if json_fixtures != seen_files:
        raise ContractError(
            f"fixture manifest mismatch; unlisted={sorted(json_fixtures - seen_files)}, "
            f"missing={sorted(seen_files - json_fixtures)}"
        )


def validate_protocol_cases(openapi: dict[str, Any]) -> None:
    protocol = load_json(FIXTURE_ROOT / "protocol-cases.json")
    operation_ids = {operation["operationId"] for _, _, operation, _ in operations(openapi)}
    names: set[str] = set()
    for case in protocol["cases"]:
        if case["name"] in names:
            raise ContractError(f"duplicate protocol case: {case['name']}")
        names.add(case["name"])
        if case["operation_id"] not in operation_ids:
            raise ContractError(f"unknown protocol case operation: {case['operation_id']}")

    frozen = next(item for item in protocol["cases"] if item["name"] == "change-window-is-frozen")
    pages = [load_json(FIXTURE_ROOT / name) for name in frozen["pages"]]
    boundaries = {page["data"]["until_knowledge"] for page in pages}
    if boundaries != {frozen["expected"]["until_knowledge"]}:
        raise ContractError("change fixture pages do not retain one frozen until_knowledge")
    sequences = [
        change["sequence"] for page in pages for change in page["data"]["changes"]
    ]
    if sequences != frozen["expected"]["ordered_sequences"]:
        raise ContractError("change fixture sequence ordering differs from protocol case")
    if len(sequences) != len(set(sequences)):
        raise ContractError("change fixture contains duplicate sequences")
    if pages[0]["data"]["has_more"] is not True or pages[-1]["data"]["has_more"] is not False:
        raise ContractError("change fixture has_more transition is invalid")


def validate_public_safety() -> None:
    email_pattern = re.compile(r"[A-Za-z0-9._%+-]+@(qq|163|126|gmail|outlook)\.com", re.I)
    credential_keys = {
        "password",
        "passwd",
        "webdav_password",
        "access_token",
        "refresh_token",
        "api_key",
        "client_secret",
    }
    for path in CONTRACT_ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".json", ".yaml", ".md", ".py", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8")
        if email_pattern.search(text):
            raise ContractError(f"public contract contains a personal-email-shaped literal: {path}")
        if path.suffix.lower() in {".json", ".yaml"}:
            document = load_json(path)
            for node in walk(document):
                if isinstance(node, dict):
                    for key, value in node.items():
                        if key.lower() in credential_keys and value not in (None, ""):
                            raise ContractError(f"credential-shaped value in {path}: {key}")
                        if key == "confirmation_token" and isinstance(value, str) and not value.startswith("fixture_"):
                            raise ContractError(f"non-fixture confirmation token in {path}")


def validate() -> list[str]:
    openapi = load_json(CONTRACT_ROOT / "openapi.yaml")
    schemas = schema_documents()
    validate_all_refs(openapi, schemas)
    _, scope_names = validate_registries(openapi, schemas)
    validate_openapi(openapi, scope_names)
    validate_fixtures(schemas)
    validate_protocol_cases(openapi)
    validate_public_safety()
    return [
        f"OpenAPI operations: {sum(1 for _ in operations(openapi))}",
        f"JSON Schema documents: {len(schemas)}",
        f"Golden fixtures: {len(load_json(FIXTURE_ROOT / 'manifest.json')['fixtures'])}",
        f"Protocol cases: {len(load_json(FIXTURE_ROOT / 'protocol-cases.json')['cases'])}",
        "Public-safety scan: passed",
    ]


def main() -> int:
    try:
        results = validate()
    except ContractError as exc:
        print(f"CONTRACT INVALID: {exc}", file=sys.stderr)
        return 1
    print("YiYu Data Service v1 contract is valid")
    for result in results:
        print(f"- {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
