"""Persy documents and their pending approvals survive a knowledge API restart."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.knowledge_v1 import router
from tests.fixtures.approved_capability_client import ApprovedCapabilityClient
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

DATASET = "persy-knowledge"
URL = f"/api/knowledge/v1/datasets/{DATASET}"
NEW_DOCUMENT = {"source": "release.txt", "text": "Release policy requires two reviewers."}


def _submit_until_pending(headers, receipt_path):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=headers) as client:
        response = client.post(f"{URL}/documents", json=NEW_DOCUMENT)
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["pending_approval"] is True
    receipt_path.write_text(receipt["run_id"], encoding="utf-8")


def test_original_approval_and_historical_persy_documents_survive_restart(
    tmp_path, monkeypatch, spawn_context, trusted_actor
):
    from app.application import dataset_rag_app_service
    from app.application.agent_orchestrator import run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    actor = trusted_actor(role="knowledge-writer", permissions=["dataset.read", "dataset.write"])
    store = tmp_path / "datasets.json"
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "app-data"))
    monkeypatch.setenv("DATASET_RAG_STORE_PATH", str(store))
    monkeypatch.setenv("DATASET_RAG_VECTOR_INDEX_PATH", str(tmp_path / "vectors.sqlite"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setenv("XCAGI_AGENT_RUN_REQUIRE_DURABLE", "1")
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setattr(dataset_rag_app_service, "_dataset_rag_app_service", None)

    # A persisted v1 document written by the old Persy mirror, before this server starts.
    old_id, source, text = "policy-archive", "archive.txt", "Archived retention lasts five years."
    tenant = str(actor.tenant_id)
    metadata = {"entrypoint": "legacy_ingest_mirror", "tenant_id": tenant}
    store.write_text(
        json.dumps(
            {
                "version": 1,
                "datasets": {
                    DATASET: {
                        "dataset_id": DATASET,
                        "documents": {
                            old_id: {
                                "document_id": old_id,
                                "source": source,
                                "parser": "text",
                                "text_length": len(text),
                                "chunk_count": 1,
                                "tenant_id": tenant,
                                "metadata": metadata,
                            }
                        },
                        "chunks": [
                            {
                                "text": text,
                                "source": source,
                                "char_start": 0,
                                "char_end": len(text),
                                "chunk_index": 0,
                                "metadata": {**metadata, "document_id": old_id},
                            }
                        ],
                        "index": {},
                        "rebuild_jobs": {},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    headers = {**actor.headers, "Idempotency-Key": "formal-knowledge-restart"}
    receipt_path = tmp_path / "pending-run.txt"
    submitting_process = spawn_context.Process(
        target=_submit_until_pending, args=(headers, receipt_path)
    )
    submitting_process.start()
    try:
        submitting_process.join(60)
        assert submitting_process.exitcode == 0
    finally:
        if submitting_process.is_alive():
            submitting_process.kill()
            submitting_process.join()
        submitting_process.close()

    run_id = receipt_path.read_text(encoding="utf-8")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(run_repository, "_agent_run_repository", repository)
    pending = repository.get(run_id)
    assert pending.status == "waiting_user" and pending.user_id == str(actor.user_id)
    assert not pending.tool_calls
    assert set(json.loads(store.read_text())["datasets"][DATASET]["documents"]) == {old_id}

    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=actor.headers) as client:
        historical = client.get(f"{URL}/documents/{old_id}/chunks")
        assert historical.status_code == 200, historical.text
        assert [chunk["text"] for chunk in historical.json()["chunks"]] == [text]
        approved = ApprovedCapabilityClient(client, repository, actor).post(
            f"{URL}/documents", headers=headers, json=NEW_DOCUMENT
        )
        assert approved.status_code == 200, approved.text
        receipt = approved.json()
        assert receipt["success"] and receipt["run_id"] == run_id
        document_id = receipt["document"]["document_id"]
        current = client.post(
            f"{URL}/query", json={"query": "Release policy", "include_answer": False}
        )
        assert current.status_code == 200, current.text
        assert any(
            chunk["text"] == NEW_DOCUMENT["text"]
            and chunk["metadata"]["document_id"] == document_id
            for chunk in current.json()["chunks"]
        )

    (call,) = repository.get(run_id).tool_calls
    assert call.action == "ingest_document" and call.metadata["verification"]["accepted"]
    assert set(json.loads(store.read_text())["datasets"][DATASET]["documents"]) == {
        old_id,
        document_id,
    }
