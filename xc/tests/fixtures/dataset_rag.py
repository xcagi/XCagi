from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import dataset_rag_app_service as dataset_rag_module
from app.application.agent_orchestrator import InMemoryAgentRunRepository
from app.application.dataset_rag_app_service import (
    DatasetRagApplicationService,
)
from app.fastapi_routes.knowledge_v1 import router as knowledge_router
from tests.fixtures.approved_capability_client import ApprovedCapabilityClient
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def make_dataset_service(tmp_path):
    def make(*, embedder=None, allowed_roots=None, **kwargs):
        return DatasetRagApplicationService(
            embedder=embedder,
            allowed_roots=[tmp_path] if allowed_roots is None else allowed_roots,
            storage_path=tmp_path / "dataset_store.json",
            **kwargs,
        )

    return make


@pytest.fixture
def dataset_http_actor(trusted_actor, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "dataset-claims.sqlite"))
    monkeypatch.setenv("DATASET_RAG_STORE_PATH", str(tmp_path / "dataset_store.json"))
    monkeypatch.setattr(dataset_rag_module, "_dataset_rag_app_service", None)
    return trusted_actor(
        tenant_id=7, role="dataset-writer", permissions=["dataset.read", "dataset.write"]
    )


@pytest.fixture
def dataset_client(monkeypatch):
    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    app = FastAPI()
    app.include_router(knowledge_router)

    def bind(actor):
        return ApprovedCapabilityClient(TestClient(app, raise_server_exceptions=False), repo, actor)

    return bind


def _admitted_job(client, response):
    body = response.json()
    assert response.status_code == 202 and body["execution_accepted"] is True, body
    assert body["success"] is False
    (call,) = client.repository.get(body["run_id"]).tool_calls
    verification = call.metadata["verification"]
    assert verification["accepted"] is True, verification
    return call.output["job"]
