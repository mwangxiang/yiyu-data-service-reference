from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from yiyu_data_service.app import create_app
from yiyu_data_service.config import DEFAULT_SCOPES, Settings
from yiyu_data_service.service import utc_now


TOKEN = "test-only-fictional-pat-never-use-outside-tests"
ALL_SCOPES = frozenset({*DEFAULT_SCOPES, "notes.read"})
DATASET_ID = "ds_demo001"
BOOK_ID = "book_daily001"
TAG_ID = "tag_demo001"


@pytest.fixture()
def app(tmp_path: Path):
    return create_app(
        Settings(
            database_path=tmp_path / "test.sqlite3",
            bootstrap_token=TOKEN,
            bootstrap_scopes=ALL_SCOPES,
            cursor_secret="test-only-fictional-cursor-secret",
            seed_demo=True,
        )
    )


@pytest.fixture()
def client(app):
    with TestClient(app) as current:
        yield current


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def fake_transaction(*, amount_minor: int = 1880, external_id: str = "fake-source-001") -> dict:
    return {
        "type": "expense",
        "amount_minor": amount_minor,
        "currency": "CNY",
        "occurred_at": "2026-08-29T12:00:00+08:00",
        "book_id": BOOK_ID,
        "account_id": "acc_demo_cash",
        "category_id": "cat_demo_food",
        "tag_ids": [TAG_ID],
        "note": "虚假午餐",
        "source": {
            "kind": "cli",
            "client_id": "fictional-test-client",
            "external_id": external_id,
            "confidence": 0.99,
        },
    }


def create(client: TestClient, *, key: str = "create-001", payload: dict | None = None):
    return client.post(
        f"/api/v1/datasets/{DATASET_ID}/transactions",
        headers={**auth(), "Idempotency-Key": key},
        json=payload or fake_transaction(),
    )


def create_draft(
    client: TestClient,
    *,
    key: str,
    operation: str = "create",
    target_id: str | None = None,
    expected_revision: int | None = None,
    proposal: dict | None = None,
    token: str = TOKEN,
):
    return client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts",
        headers={**auth(token), "Idempotency-Key": key},
        json={
            "operation": operation,
            "target_type": "transaction",
            "target_id": target_id,
            "expected_revision": expected_revision,
            "proposal": proposal if proposal is not None else fake_transaction(external_id=f"{key}-source"),
        },
    )


def test_health_and_authentication(client: TestClient):
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert "dataset" not in health.text.lower()

    missing = client.get("/api/v1/datasets")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    invalid = client.get("/api/v1/datasets", headers=auth("wrong-token"))
    assert invalid.status_code == 401


def test_scope_enforcement_and_note_redaction(app, client: TestClient):
    readonly_token = "test-only-read-token"
    app.state.database.add_pat(
        token=readonly_token,
        token_id="pat_readonly",
        name="readonly",
        scopes={"ledger.read"},
        now=utc_now(),
    )
    denied = client.post(
        f"/api/v1/datasets/{DATASET_ID}/transactions",
        headers={**auth(readonly_token), "Idempotency-Key": "denied-0001"},
        json=fake_transaction(),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "SCOPE_REQUIRED"
    assert denied.json()["error"]["details"]["required_scope"] == "transactions.create"

    created = create(client)
    transaction_id = created.json()["data"]["id"]
    redacted = client.get(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}", headers=auth(readonly_token)
    )
    assert redacted.status_code == 200
    assert "note" not in redacted.json()["data"]


def test_complete_crud_idempotency_revision_tombstone_restore_and_audit(client: TestClient):
    first = create(client)
    assert first.status_code == 201
    assert first.headers["Idempotency-Replayed"] == "false"
    created = first.json()["data"]
    transaction_id = created["id"]
    assert created["revision"] == 1
    assert first.headers["ETag"] == f'"{transaction_id}:1"'

    replay = create(client)
    assert replay.status_code == 201
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == first.json()

    mismatch = create(client, payload=fake_transaction(amount_minor=1999))
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    listed = client.get(f"/api/v1/datasets/{DATASET_ID}/transactions", headers=auth())
    assert [item["id"] for item in listed.json()["data"]["transactions"]] == [transaction_id]

    patched = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}",
        headers={**auth(), "If-Match": f'"{transaction_id}:1"'},
        json={"amount_minor": 2080, "note": "虚假更正"},
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["revision"] == 2
    assert patched.json()["data"]["amount_minor"] == 2080

    stale = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}",
        headers={**auth(), "If-Match": f'"{transaction_id}:1"'},
        json={"amount_minor": 9999},
    )
    assert stale.status_code == 412
    assert stale.json()["error"]["code"] == "REVISION_CONFLICT"
    assert stale.json()["error"]["details"]["current_revision"] == 2

    deleted = client.request(
        "DELETE",
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}",
        headers={**auth(), "If-Match": f'"{transaction_id}:2"'},
    )
    assert deleted.status_code == 200
    assert deleted.json()["data"]["revision"] == 3
    assert deleted.json()["data"]["deleted_at"] is not None

    hidden = client.get(f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}", headers=auth())
    assert hidden.status_code == 404
    visible = client.get(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}?include_deleted=true", headers=auth()
    )
    assert visible.status_code == 200

    feed = client.get(f"/api/v1/datasets/{DATASET_ID}/changes", headers=auth()).json()["data"]
    assert [change["operation"] for change in feed["changes"]] == ["upsert", "upsert", "delete"]
    tombstone = feed["changes"][-1]
    assert tombstone["value"] is None
    assert tombstone["id"] == transaction_id
    assert tombstone["revision"] == 3
    assert tombstone["deleted_at"] is not None

    restored = client.post(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}/restore",
        headers={
            **auth(),
            "If-Match": f'"{transaction_id}:3"',
            "Idempotency-Key": "restore-001",
        },
        json={"reason": "虚假恢复原因"},
    )
    assert restored.status_code == 200
    assert restored.json()["data"]["revision"] == 4
    assert restored.json()["data"]["deleted_at"] is None

    restored_replay = client.post(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}/restore",
        headers={
            **auth(),
            "If-Match": f'"{transaction_id}:3"',
            "Idempotency-Key": "restore-001",
        },
        json={"reason": "虚假恢复原因"},
    )
    assert restored_replay.status_code == 200
    assert restored_replay.headers["Idempotency-Replayed"] == "true"
    assert restored_replay.json() == restored.json()

    audit = client.get(f"/api/v1/datasets/{DATASET_ID}/audit-events", headers=auth()).json()["data"]["audit_events"]
    assert [event["action"] for event in reversed(audit)] == [
        "transaction.create",
        "transaction.update",
        "transaction.delete",
        "transaction.restore",
    ]
    assert "虚假午餐" not in str(audit)
    assert "虚假更正" not in str(audit)


def test_change_cursor_freezes_page_and_picks_up_later_changes(client: TestClient):
    assert create(client, key="cursor-a", payload=fake_transaction(external_id="cursor-a")).status_code == 201
    assert create(client, key="cursor-b", payload=fake_transaction(external_id="cursor-b")).status_code == 201

    page_one = client.get(f"/api/v1/datasets/{DATASET_ID}/changes?limit=1", headers=auth()).json()["data"]
    assert page_one["has_more"] is True
    assert len(page_one["changes"]) == 1

    assert create(client, key="cursor-c", payload=fake_transaction(external_id="cursor-c")).status_code == 201

    page_two = client.get(
        f"/api/v1/datasets/{DATASET_ID}/changes",
        headers=auth(),
        params={"limit": 1, "cursor": page_one["next_cursor"]},
    ).json()["data"]
    assert page_two["has_more"] is False
    assert len(page_two["changes"]) == 1

    next_round = client.get(
        f"/api/v1/datasets/{DATASET_ID}/changes",
        headers=auth(),
        params={"limit": 10, "cursor": page_two["next_cursor"]},
    ).json()["data"]
    assert len(next_round["changes"]) == 1

    tampered = page_two["next_cursor"][:-1] + ("A" if page_two["next_cursor"][-1] != "A" else "B")
    invalid = client.get(
        f"/api/v1/datasets/{DATASET_ID}/changes", headers=auth(), params={"cursor": tampered}
    )
    assert invalid.status_code == 410
    assert invalid.json()["error"]["code"] == "CURSOR_EXPIRED"


def test_optional_idempotency_for_patch_and_delete(client: TestClient):
    created = create(
        client,
        key="optional-idem-create",
        payload=fake_transaction(external_id="optional-idem-create"),
    ).json()["data"]
    transaction_id = created["id"]

    patch_headers = {
        **auth(),
        "If-Match": f'"{transaction_id}:1"',
        "Idempotency-Key": "optional-idem-patch",
    }
    first_patch = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}",
        headers=patch_headers,
        json={"amount_minor": 4777},
    )
    patch_replay = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}",
        headers=patch_headers,
        json={"amount_minor": 4777},
    )
    assert first_patch.status_code == patch_replay.status_code == 200
    assert patch_replay.headers["Idempotency-Replayed"] == "true"
    assert first_patch.json() == patch_replay.json()

    delete_headers = {
        **auth(),
        "If-Match": f'"{transaction_id}:2"',
        "Idempotency-Key": "optional-idem-delete",
    }
    first_delete = client.delete(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}", headers=delete_headers
    )
    delete_replay = client.delete(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{transaction_id}", headers=delete_headers
    )
    assert first_delete.status_code == delete_replay.status_code == 200
    assert delete_replay.headers["Idempotency-Replayed"] == "true"
    assert first_delete.json() == delete_replay.json()


@pytest.mark.parametrize(
    "payload",
    [
        {**fake_transaction(), "amount_minor": 0},
        {**fake_transaction(), "occurred_at": "2026-08-29T12:00:00"},
        {**fake_transaction(), "account_id": "acc_missing"},
        {
            **fake_transaction(),
            "type": "transfer",
            "account_id": None,
            "from_account_id": "acc_demo_cash",
            "to_account_id": "acc_demo_cash",
        },
    ],
)
def test_validation_rejects_invalid_financial_data(client: TestClient, payload: dict):
    response = create(client, key=f"invalid-{hash(str(payload))}", payload=payload)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"


def test_bootstrap_contains_reference_data_and_cursor(client: TestClient):
    response = client.get(f"/api/v1/datasets/{DATASET_ID}/bootstrap", headers=auth())
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dataset"]["id"] == DATASET_ID
    assert data["books"][0]["id"] == BOOK_ID
    assert {item["id"] for item in data["accounts"]} == {"acc_demo_cash", "acc_demo_card"}
    assert data["next_cursor"]


def test_implemented_responses_match_public_contract(client: TestClient):
    contract_root = Path(__file__).resolve().parents[2] / "contract"
    schema_documents = {
        path.name: __import__("json").loads(path.read_text(encoding="utf-8"))
        for path in (contract_root / "schemas").glob("*.schema.json")
    }
    registry = Registry()
    for document in schema_documents.values():
        registry = registry.with_resource(document["$id"], Resource.from_contents(document))

    def validate(payload: dict, schema_file: str, definition: str) -> None:
        root = schema_documents[schema_file]
        validator = Draft202012Validator(
            {"$ref": f"{root['$id']}#/$defs/{definition}"},
            registry=registry,
            format_checker=FormatChecker(),
        )
        errors = sorted(validator.iter_errors(payload), key=lambda error: list(error.absolute_path))
        assert not errors, errors[0].message if errors else ""

    capabilities = client.get("/api/v1/capabilities", headers=auth()).json()
    validate(capabilities, "responses.schema.json", "CapabilitiesEnvelope")

    datasets = client.get("/api/v1/datasets", headers=auth()).json()
    validate(datasets, "responses.schema.json", "DatasetListEnvelope")

    for resource, definition in [
        ("books", "BookListEnvelope"),
        ("accounts", "AccountListEnvelope"),
        ("categories", "CategoryListEnvelope"),
        ("tags", "TagListEnvelope"),
    ]:
        payload = client.get(f"/api/v1/datasets/{DATASET_ID}/{resource}", headers=auth()).json()
        validate(payload, "responses.schema.json", definition)

    created = create(
        client,
        key="contract-create-001",
        payload=fake_transaction(external_id="contract-create-001"),
    )
    assert created.status_code == 201
    validate(created.json(), "responses.schema.json", "TransactionEnvelope")

    bootstrap_payload = client.get(f"/api/v1/datasets/{DATASET_ID}/bootstrap", headers=auth()).json()
    validate(bootstrap_payload, "change-feed.schema.json", "BootstrapEnvelope")

    changes_payload = client.get(f"/api/v1/datasets/{DATASET_ID}/changes", headers=auth()).json()
    validate(changes_payload, "change-feed.schema.json", "ChangeFeedEnvelope")

    audit_payload = client.get(f"/api/v1/datasets/{DATASET_ID}/audit-events", headers=auth()).json()
    validate(audit_payload, "responses.schema.json", "AuditListEnvelope")

    draft_response = create_draft(client, key="contract-draft-create")
    assert draft_response.status_code == 201
    validate(draft_response.json(), "responses.schema.json", "DraftEnvelope")
    draft_id = draft_response.json()["data"]["id"]
    draft_list = client.get(f"/api/v1/datasets/{DATASET_ID}/drafts", headers=auth()).json()
    validate(draft_list, "responses.schema.json", "DraftListEnvelope")
    draft_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/preview",
        headers={**auth(), "Idempotency-Key": "contract-draft-preview"},
    )
    assert draft_preview.status_code == 200
    validate(draft_preview.json(), "responses.schema.json", "DraftPreviewEnvelope")
    draft_commit = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/commit",
        headers={
            **auth(),
            "If-Match": f'"{draft_id}:1"',
            "Idempotency-Key": "contract-draft-commit",
        },
        json={"confirmation_token": draft_preview.json()["data"]["confirmation_token"]},
    )
    assert draft_commit.status_code == 200
    validate(draft_commit.json(), "responses.schema.json", "TransactionEnvelope")


def test_create_draft_preview_commit_is_idempotent_and_single_use(client: TestClient):
    created_response = create_draft(client, key="draft-create-001")
    assert created_response.status_code == 201
    draft = created_response.json()["data"]
    draft_id = draft["id"]
    assert draft["status"] == "pending"
    assert draft["revision"] == 1
    assert draft["content_hash"].startswith("sha256:")
    assert created_response.headers["ETag"] == f'"{draft_id}:1"'

    replay = create_draft(client, key="draft-create-001")
    assert replay.status_code == 201
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == created_response.json()

    listed = client.get(f"/api/v1/datasets/{DATASET_ID}/drafts", headers=auth()).json()["data"]
    assert [item["id"] for item in listed["drafts"]] == [draft_id]

    preview_headers = {**auth(), "Idempotency-Key": "draft-preview-001"}
    preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/preview",
        headers=preview_headers,
    )
    assert preview.status_code == 200
    preview_data = preview.json()["data"]
    confirmation_token = preview_data["confirmation_token"]
    assert confirmation_token.startswith("ycf_")
    assert preview_data["confirmation_expires_at"]
    assert preview_data["diff"]

    preview_replay = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/preview",
        headers=preview_headers,
    )
    assert preview_replay.headers["Idempotency-Replayed"] == "true"
    assert preview_replay.json() == preview.json()

    commit_headers = {
        **auth(),
        "If-Match": f'"{draft_id}:1"',
        "Idempotency-Key": "draft-commit-001",
    }
    committed = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/commit",
        headers=commit_headers,
        json={"confirmation_token": confirmation_token},
    )
    assert committed.status_code == 200
    transaction = committed.json()["data"]
    assert transaction["revision"] == 1

    commit_replay = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/commit",
        headers=commit_headers,
        json={"confirmation_token": confirmation_token},
    )
    assert commit_replay.status_code == 200
    assert commit_replay.headers["Idempotency-Replayed"] == "true"
    assert commit_replay.json() == committed.json()

    reused = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}/commit",
        headers={
            **auth(),
            "If-Match": f'"{draft_id}:2"',
            "Idempotency-Key": "draft-commit-reuse",
        },
        json={"confirmation_token": confirmation_token},
    )
    assert reused.status_code in {403, 410}
    transactions = client.get(
        f"/api/v1/datasets/{DATASET_ID}/transactions", headers=auth()
    ).json()["data"]["transactions"]
    assert len(transactions) == 1

    committed_draft = client.get(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft_id}", headers=auth()
    ).json()["data"]
    assert committed_draft["status"] == "committed"
    assert committed_draft["revision"] == 2
    audit = client.get(
        f"/api/v1/datasets/{DATASET_ID}/audit-events", headers=auth()
    ).json()["data"]["audit_events"]
    assert confirmation_token not in str(audit)


def test_update_and_delete_drafts_commit_with_target_revision_checks(client: TestClient):
    original = create(
        client,
        key="draft-target-create",
        payload=fake_transaction(external_id="draft-target-create"),
    ).json()["data"]
    transaction_id = original["id"]

    update_draft_response = create_draft(
        client,
        key="draft-update-create",
        operation="update",
        target_id=transaction_id,
        expected_revision=1,
        proposal={"amount_minor": 5666, "note": "虚假草稿更正"},
    )
    assert update_draft_response.status_code == 201
    update_draft = update_draft_response.json()["data"]
    update_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{update_draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-update-preview"},
    )
    assert update_preview.status_code == 200
    assert {item["path"] for item in update_preview.json()["data"]["diff"]} == {
        "/amount_minor",
        "/note",
    }
    updated = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{update_draft['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{update_draft["id"]}:1"',
            "Idempotency-Key": "draft-update-commit",
        },
        json={"confirmation_token": update_preview.json()["data"]["confirmation_token"]},
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["amount_minor"] == 5666
    assert updated.json()["data"]["revision"] == 2

    delete_draft_response = create_draft(
        client,
        key="draft-delete-create",
        operation="delete",
        target_id=transaction_id,
        expected_revision=2,
        proposal={"reason": "虚假重复账单"},
    )
    delete_draft = delete_draft_response.json()["data"]
    delete_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{delete_draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-delete-preview"},
    )
    deleted = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{delete_draft['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{delete_draft["id"]}:1"',
            "Idempotency-Key": "draft-delete-commit",
        },
        json={"confirmation_token": delete_preview.json()["data"]["confirmation_token"]},
    )
    assert deleted.status_code == 200
    assert deleted.json()["data"]["revision"] == 3
    assert deleted.json()["data"]["deleted_at"] is not None
    feed = client.get(f"/api/v1/datasets/{DATASET_ID}/changes", headers=auth()).json()["data"]
    assert feed["changes"][-1]["operation"] == "delete"


def test_draft_edit_invalidates_confirmation_and_cancel_is_revision_safe(client: TestClient):
    draft = create_draft(client, key="draft-invalidate-create").json()["data"]
    preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-invalidate-preview"},
    ).json()["data"]
    old_token = preview["confirmation_token"]

    patched = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}",
        headers={**auth(), "If-Match": f'"{draft["id"]}:1"'},
        json={"proposal": fake_transaction(amount_minor=7777, external_id="draft-edited")},
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["revision"] == 2

    invalidated = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{draft["id"]}:2"',
            "Idempotency-Key": "draft-invalidated-commit",
        },
        json={"confirmation_token": old_token},
    )
    assert invalidated.status_code == 410
    assert invalidated.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    stale_cancel = client.delete(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}",
        headers={**auth(), "If-Match": f'"{draft["id"]}:1"'},
    )
    assert stale_cancel.status_code == 412
    cancelled = client.delete(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}",
        headers={
            **auth(),
            "If-Match": f'"{draft["id"]}:2"',
            "Idempotency-Key": "draft-cancel-idem",
        },
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["data"]["status"] == "cancelled"
    assert cancelled.json()["data"]["deleted_at"] is not None


def test_draft_scope_and_confirmation_expiry_are_enforced(app, client: TestClient):
    draft_only_token = "test-only-draft-scope-token"
    app.state.database.add_pat(
        token=draft_only_token,
        token_id="pat_draft_only",
        name="draft-only",
        scopes={"transactions.draft.write"},
        now=utc_now(),
    )
    draft = create_draft(
        client,
        key="draft-scope-create",
        token=draft_only_token,
    ).json()["data"]
    preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}/preview",
        headers={**auth(draft_only_token), "Idempotency-Key": "draft-scope-preview"},
    )
    assert preview.status_code == 200
    assert preview.json()["data"]["confirmation_token"] is None
    assert "transactions.create" in " ".join(preview.json()["data"]["warnings"])

    missing_confirmation = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{draft['id']}/commit",
        headers={
            **auth(draft_only_token),
            "If-Match": f'"{draft["id"]}:1"',
            "Idempotency-Key": "draft-scope-commit",
        },
        json={},
    )
    assert missing_confirmation.status_code == 428
    assert missing_confirmation.json()["error"]["code"] == "CONFIRMATION_REQUIRED"

    expiring = create_draft(client, key="draft-expiry-create").json()["data"]
    issued = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{expiring['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-expiry-preview"},
    ).json()["data"]
    with app.state.database.write() as connection:
        connection.execute(
            "UPDATE confirmation_tokens SET expires_at = ? WHERE token_hash = ?",
            (
                "2000-01-01T00:00:00.000Z",
                __import__("hashlib").sha256(issued["confirmation_token"].encode()).hexdigest(),
            ),
        )
    expired = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{expiring['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{expiring["id"]}:1"',
            "Idempotency-Key": "draft-expiry-commit",
        },
        json={"confirmation_token": issued["confirmation_token"]},
    )
    assert expired.status_code == 410
    assert expired.json()["error"]["code"] == "CONFIRMATION_EXPIRED"


def test_confirmation_is_bound_to_actor_scopes_and_target_revision(app, client: TestClient):
    second_token = "test-only-second-authorized-principal"
    app.state.database.add_pat(
        token=second_token,
        token_id="pat_second_principal",
        name="second",
        scopes=ALL_SCOPES,
        now=utc_now(),
    )
    actor_draft = create_draft(client, key="draft-actor-create").json()["data"]
    actor_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{actor_draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-actor-preview"},
    ).json()["data"]
    wrong_actor = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{actor_draft['id']}/commit",
        headers={
            **auth(second_token),
            "If-Match": f'"{actor_draft["id"]}:1"',
            "Idempotency-Key": "draft-wrong-actor-commit",
        },
        json={"confirmation_token": actor_preview["confirmation_token"]},
    )
    assert wrong_actor.status_code == 410
    assert wrong_actor.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    scope_draft = create_draft(client, key="draft-scope-bind-create").json()["data"]
    scope_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{scope_draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-scope-bind-preview"},
    ).json()["data"]
    with app.state.database.write() as connection:
        connection.execute(
            "UPDATE pats SET scopes_json = ? WHERE token_hash = ?",
            (
                __import__("json").dumps(sorted(ALL_SCOPES - {"audit.read"})),
                __import__("hashlib").sha256(TOKEN.encode()).hexdigest(),
            ),
        )
    changed_scope = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{scope_draft['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{scope_draft["id"]}:1"',
            "Idempotency-Key": "draft-scope-bind-commit",
        },
        json={"confirmation_token": scope_preview["confirmation_token"]},
    )
    assert changed_scope.status_code == 410

    # Restore the test principal's scopes for the target-revision part.
    with app.state.database.write() as connection:
        connection.execute(
            "UPDATE pats SET scopes_json = ? WHERE token_hash = ?",
            (
                __import__("json").dumps(sorted(ALL_SCOPES)),
                __import__("hashlib").sha256(TOKEN.encode()).hexdigest(),
            ),
        )
    target = create(
        client,
        key="draft-target-bind-create",
        payload=fake_transaction(external_id="draft-target-bind-create"),
    ).json()["data"]
    update_draft = create_draft(
        client,
        key="draft-target-bind-draft",
        operation="update",
        target_id=target["id"],
        expected_revision=1,
        proposal={"amount_minor": 6123},
    ).json()["data"]
    update_preview = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{update_draft['id']}/preview",
        headers={**auth(), "Idempotency-Key": "draft-target-bind-preview"},
    ).json()["data"]
    changed_target = client.patch(
        f"/api/v1/datasets/{DATASET_ID}/transactions/{target['id']}",
        headers={**auth(), "If-Match": f'"{target["id"]}:1"'},
        json={"amount_minor": 7000},
    )
    assert changed_target.status_code == 200
    stale_target = client.post(
        f"/api/v1/datasets/{DATASET_ID}/drafts/{update_draft['id']}/commit",
        headers={
            **auth(),
            "If-Match": f'"{update_draft["id"]}:1"',
            "Idempotency-Key": "draft-target-bind-commit",
        },
        json={"confirmation_token": update_preview["confirmation_token"]},
    )
    assert stale_target.status_code == 412
    assert stale_target.json()["error"]["code"] == "REVISION_CONFLICT"
