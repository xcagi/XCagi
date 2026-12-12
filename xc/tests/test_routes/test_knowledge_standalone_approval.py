"""Original HTTP approval cannot replace inaccessible legacy standalone chunks."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import dataset_rag_app_service
from app.application.agent_orchestrator import run_repository
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.fastapi_routes.knowledge_v1 import router
from tests.fixtures.approved_capability_client import ApprovedCapabilityClient
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.fixtures.task_admission import admission_sessions as admission_sessions


@pytest.fixture
def trusted_actor(monkeypatch, admission_sessions):
    with admission_sessions() as db:
        engine = db.get_bind()
    yield from trusted_actors_on_engine(engine, monkeypatch)


@pytest.mark.parametrize(
    "scenario",
    [
        "foreign_cold",
        "foreign",
        "hidden",
        "unknown",
        "mixed",
        "owned",
        "new",
        "changed_after_preflight",
    ],
)
def test_original_http_approval_preserves_standalone_ownership(
    tmp_path,
    monkeypatch,
    trusted_actor,
    request,
    scenario,
):
    actor = trusted_actor(role="knowledge-writer", permissions=["dataset.read", "dataset.write"])
    store = tmp_path / "datasets.json"
    vectors = tmp_path / "vectors.sqlite"
    for key, value in {
        "XCAGI_DATA_DIR": str(tmp_path / "data"),
        "DATASET_RAG_STORE_PATH": str(store),
        "DATASET_RAG_VECTOR_INDEX_PATH": str(vectors),
        "DATASET_RAG_VECTOR_BACKEND": "sqlite",
        "XCAGI_TOOL_IDEMPOTENCY_PATH": str(tmp_path / "claims.sqlite"),
        "MODEL_USAGE_LEDGER_PATH": str(tmp_path / "usage.json"),
        "MODEL_USAGE_WALLET_BACKEND": "audit",
        "XCAGI_AGENT_RUN_REQUIRE_DURABLE": "1",
        "XCAGI_PRODUCT_SKU": "enterprise",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(dataset_rag_app_service, "_dataset_rag_app_service", None)
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(run_repository, "_agent_run_repository", repository)
    metadata = {"document_id": "original", "tenant_id": str(actor.tenant_id)}
    if scenario in {"foreign", "foreign_cold"}:
        metadata["tenant_id"] = "99"
    if scenario == "hidden":
        metadata["acl"] = {"allow_actors": ["another-owner"]}
    if scenario == "unknown":
        metadata.pop("tenant_id")
    if scenario == "owned":
        metadata["acl"] = {"allow_actors": [str(actor.user_id)]}
    rows = [] if scenario == "new" else [metadata]
    if scenario == "mixed":
        rows.append({**metadata, "acl": {"deny_actors": [str(actor.user_id)]}})
    chunks = [
        {
            "text": f"original archived chunk {index}",
            "source": "archive.txt",
            "char_start": 0,
            "char_end": 25,
            "chunk_index": index,
            "metadata": row,
        }
        for index, row in enumerate(rows)
    ]
    store.write_text(
        json.dumps(
            {
                "version": 1,
                "datasets": {
                    "approval-proof": {
                        "dataset_id": "approval-proof",
                        "documents": {},
                        "chunks": chunks,
                        "index": {},
                        "rebuild_jobs": {},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    if scenario == "foreign_cold":
        legacy = json.loads(store.read_text())
        legacy.pop("version")
        legacy["datasets"]["approval-proof"].pop("dataset_id")
        store.write_text(json.dumps(legacy), encoding="utf-8")
    else:
        # Freeze a fully initialized original projection; the execution worker is cold.
        service = dataset_rag_app_service.get_dataset_rag_app_service()
        with service._repository.lock:
            service._repository._persist_locked()
    before = store.read_bytes()
    vector_before = vectors.read_bytes() if vectors.is_file() else None
    base = "/api/knowledge/v1/datasets/approval-proof"
    body = {
        "document_id": "original",
        "source": "replacement.txt",
        "text": "Fresh reviewed retention policy.",
        "chunk_strategy": "fixed",
    }
    headers = {**actor.headers, "Idempotency-Key": "original-standalone-approval"}
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=actor.headers) as client:
        pending = client.post(f"{base}/documents", headers=headers, json=body)
        assert pending.status_code == 202, pending.text
        receipt = pending.json()
        assert receipt["pending_approval"] is True
        original = repository.get(receipt["run_id"])
        assert original.status == "waiting_user" and not original.tool_calls
        assert store.read_bytes() == before
        raced = []
        if scenario == "changed_after_preflight":
            request.getfixturevalue("local_tools")
            original_factory = dataset_rag_app_service.get_dataset_rag_app_service

            def commit_other_owner():
                nonlocal before
                current = original_factory()
                if not raced:
                    with current._repository.lock:
                        current._repository.datasets["approval-proof"].chunks[0].metadata[
                            "tenant_id"
                        ] = "99"
                        current._repository._persist_locked()
                    before = store.read_bytes()
                    raced.append(True)
                return current

            monkeypatch.setattr(
                dataset_rag_app_service, "get_dataset_rag_app_service", commit_other_owner
            )
        result = ApprovedCapabilityClient(client, repository, actor).post(
            f"{base}/documents",
            headers=headers,
            json=body,
        )
        allowed = scenario in {"owned", "new"}
        response = result.json()
        assert response.get("success") is allowed, result.text
        assert response["run_id"] == original.run_id
        if scenario == "changed_after_preflight":
            assert raced == [True]
        completed = repository.get(original.run_id)
        assert len(completed.tool_calls) == 1
        if not allowed:
            assert "dataset_document_conflict" in result.text
            after = store.read_bytes()

            def changed_paths(left, right, path=""):
                if isinstance(left, dict) and isinstance(right, dict):
                    return [
                        p
                        for key in left.keys() | right.keys()
                        for p in changed_paths(left.get(key), right.get(key), path + "/" + key)
                    ]
                return [] if left == right else [path]

            assert after == before, changed_paths(json.loads(before), json.loads(after))
            if vector_before is None:
                assert not vectors.exists()
            else:
                assert vectors.read_bytes() == vector_before
        else:
            assert result.status_code == 200, result.text
            recall = client.post(
                f"{base}/query",
                json={
                    "query": "reviewed retention policy",
                    "include_answer": False,
                },
            )
            assert recall.status_code == 200, recall.text
            assert any(row["text"] == body["text"] for row in recall.json()["chunks"])
            saved = json.loads(store.read_text())["datasets"]["approval-proof"]
            assert saved["documents"]["original"]["tenant_id"] == str(actor.tenant_id)
            assert saved["index"]["vector_backend_sync_status"] == "synced"
            assert vectors.is_file()
        # Reopen the source and vector backend, then read through the same route.
        monkeypatch.setattr(dataset_rag_app_service, "_dataset_rag_app_service", None)
        reopened = dataset_rag_app_service.get_dataset_rag_app_service()
        with reopened._repository.lock:
            state = reopened._repository.datasets["approval-proof"]
            if not allowed:
                assert not state.documents
                assert [chunk.text for chunk in state.chunks] == [row["text"] for row in chunks]
            else:
                assert state.documents["original"].tenant_id == str(actor.tenant_id)
        assert (
            client.post(f"{base}/documents", headers=headers, json=body).json()["run_id"]
            == original.run_id
        )
        assert len(repository.get(original.run_id).tool_calls) == 1


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("owned", [False, True])
def test_readonly_preflight_preserves_supported_legacy_snapshot(tmp_path, legacy, owned):
    from app.application.dataset_rag.document_acl import read_document_replacement_denial
    from app.application.dataset_rag.models import DatasetAccessContext
    from app.application.dataset_rag.repository import DatasetRepository

    path = tmp_path / "datasets.json"
    dataset = {
        "documents": {},
        "chunks": [
            {
                "text": "legacy original",
                "metadata": {
                    "document_id": "original",
                    "tenant_id": "7" if owned else "99",
                },
            }
        ],
        "index": {},
        "rebuild_jobs": {},
    }
    source = {"datasets": {"legacy": dataset}}
    if not legacy:
        source["version"] = 1
        dataset["dataset_id"] = "legacy"
    path.write_text(json.dumps(source), encoding="utf-8")
    before = path.read_bytes()

    def forbid_initialization(state):
        pytest.fail("read-only rejection initialized the writer")

    repository = DatasetRepository(path, prepare_loaded_state=forbid_initialization)
    context = DatasetAccessContext(
        actor_id="owner", tenant_id="7", permissions=frozenset({"dataset.read", "dataset.write"})
    )
    assert read_document_replacement_denial(
        repository,
        "legacy",
        "original",
        "7",
        context,
    ) == (None if owned else "dataset_document_conflict")
    assert path.read_bytes() == before
    assert not repository.datasets
