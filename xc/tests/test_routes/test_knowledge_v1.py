"""Compatibility receipts and governed reads through the mounted knowledge API."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.dataset_rag import repository
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.fastapi_routes import knowledge_v1
from app.fastapi_routes.knowledge_v1 import (
    IngestRequest,
    QueryRequest,
    health,
    status,
)
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


class TestIngestRequest:
    def test_defaults(self):
        req = IngestRequest(text="hello")
        assert req.source == "default"
        assert req.chunk_strategy == "semantic"
        assert req.chunk_size == 500
        assert req.chunk_overlap == 50

    def test_custom_values(self):
        req = IngestRequest(
            text="hello",
            source="custom",
            chunk_strategy="fixed",
            chunk_size=1000,
            chunk_overlap=100,
        )
        assert req.source == "custom"
        assert req.chunk_strategy == "fixed"


class TestQueryRequest:
    def test_defaults(self):
        req = QueryRequest(query="test")
        assert req.top_k == 5
        assert req.include_citations is True

    def test_custom_values(self):
        req = QueryRequest(query="test", top_k=10, include_citations=False)
        assert req.top_k == 10
        assert req.include_citations is False


@pytest.fixture
def knowledge_api(tmp_path, monkeypatch, trusted_actor):
    actor = trusted_actor(permissions=["dataset.read", "dataset.write"])
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )
    monkeypatch.setattr(knowledge_v1, "_dataset_service", lambda: service)
    app = FastAPI()
    app.include_router(knowledge_v1.router)
    with TestClient(app, headers=actor.headers) as client:
        yield client, service, actor


def test_legacy_ingest_receipt_reports_persy_outcome(knowledge_api):
    client, _, _ = knowledge_api
    route = "/api/knowledge/v1"
    payload = {"text": "退货审核由采购主管签字。", "source": "采购手册"}
    first = client.post(route + "/ingest", json=payload).json()
    assert first["success"] and first["chunk_count"] == 1
    duplicate = client.post(route + "/ingest", json={**payload, "source": "手册副本"}).json()
    assert duplicate["success"] and duplicate["chunk_count"] == 0
    assert duplicate["source"] == "手册副本" and "复用" in duplicate["message"]
    documents = client.get(route + "/datasets/persy-knowledge/status").json()["documents"]
    assert [doc["source"] for doc in documents] == ["采购手册"]
    for endpoint in ("/status", "/health"):
        status = client.get(route + endpoint).json()
        assert status["indexed_sources"] == status["dataset_document_count"] == 1
        assert status["indexed_chunks"] == status["dataset_chunk_count"] == 1


def test_failed_publication_leaves_no_searchable_chunk(knowledge_api, monkeypatch):
    client, _, _ = knowledge_api
    route = "/api/knowledge/v1"
    payload = {"text": "warranty return policy", "source": "handbook"}

    def unavailable(*args, **kwargs):
        raise OSError("private-storage-path")

    with monkeypatch.context() as patcher:
        patcher.setattr(repository, "write_dataset_snapshot", unavailable)
        rejected = client.post(route + "/ingest", json=payload)
        assert rejected.status_code == 503
        assert rejected.json()["success"] is False
        assert rejected.json()["chunk_count"] == 0
        assert "private-storage-path" not in rejected.text
    assert client.get(route + "/status").json()["indexed_chunks"] == 0
    assert client.post(route + "/query", json={"query": "warranty"}).json()["chunks"] == []
    assert client.post(route + "/ingest", json=payload).json()["chunk_count"] == 1


def test_legacy_query_observes_governed_acl_and_deletion(knowledge_api):
    client, service, actor = knowledge_api
    access = knowledge_v1._dataset_access_context_from_request(actor.request)
    dataset = "persy-knowledge"
    result = service.ingest_document(
        dataset_id=dataset, source="repairs", text="warranty return policy", access_context=access
    )
    document = result["document"]["document_id"]

    def hits():
        return client.post("/api/knowledge/v1/query", json={"query": "warranty"}).json()["chunks"]

    assert [row["source"] for row in hits()] == ["repairs"]
    assert service.update_document_acl(
        dataset, document, acl={"deny_actors": [str(actor.user_id)]}, access_context=access
    )["success"]
    assert hits() == []
    assert client.get("/api/knowledge/v1/status").json()["indexed_sources"] == 0
    assert service.update_document_acl(dataset, document, acl={}, access_context=access)["success"]
    assert hits()
    assert service.delete_document(dataset, document, access_context=access)["success"]
    assert hits() == []


def test_export_scope_is_checked_by_the_governed_service(knowledge_api, trusted_actor):
    client, service, actor = knowledge_api
    route = "/api/knowledge/v1/datasets/persy-knowledge/export"
    for tenant in (str(actor.tenant_id), "23"):
        assert service.ingest_document(
            dataset_id="persy-knowledge", tenant_id=tenant, text="return policy", source=tenant
        )["success"]
    assert client.get(route, params={"tenant_id": "23"}).json()["success"] is False
    admin = trusted_actor(tenant_id=None, role="admin", tier="admin")
    permitted = client.get(route, params={"tenant_id": "23"}, headers=admin.headers).json()
    assert permitted["tenant_id"] == "23"
    assert [row["source"] for row in permitted["documents"]] == ["23"]
    assert client.get(route, params={"tenant_id": "---"}, headers=admin.headers).status_code == 422


class TestStatusEndpoint:
    @patch(
        "app.fastapi_routes.knowledge_v1._knowledge_runtime_snapshot",
        return_value={
            "rag_enabled": True,
            "embedder_available": True,
            "indexed_sources": 2,
            "indexed_chunks": 10,
            "dataset_count": 1,
            "dataset_document_count": 2,
            "dataset_chunk_count": 10,
            "semantic_embedding_available": True,
            "recommended_dataset_id": "persy-knowledge",
        },
    )
    def test_status(self, _snap):
        result = status(request=MagicMock())
        assert result.rag_enabled is True
        assert result.indexed_sources == 2
        assert result.indexed_chunks == 10


class TestHealthEndpoint:
    @patch(
        "app.fastapi_routes.knowledge_v1._knowledge_runtime_snapshot",
        return_value={
            "rag_enabled": False,
            "embedder_available": False,
            "indexed_sources": 0,
            "indexed_chunks": 0,
            "dataset_count": 0,
            "dataset_document_count": 0,
            "dataset_chunk_count": 0,
            "semantic_embedding_available": False,
            "recommended_dataset_id": "persy-knowledge",
        },
    )
    def test_health(self, _snap):
        result = health(request=MagicMock())
        assert result["success"] is True
        assert result["rag_enabled"] is False


class TestDatasetReadTenantScope:
    def test_admin_sees_all_tenants_inside_dataset(self):
        from app.application.dataset_rag_app_service import (
            DATASET_ADMIN_PERMISSION,
            DatasetAccessContext,
        )
        from app.fastapi_routes.knowledge_v1 import _dataset_read_tenant_scope

        admin = DatasetAccessContext(
            actor_id="admin",
            tenant_id="platform",
            permissions=frozenset({DATASET_ADMIN_PERMISSION}),
            is_admin=True,
        )
        assert _dataset_read_tenant_scope(admin) == ""

    def test_non_admin_stays_tenant_scoped(self):
        from app.application.dataset_rag_app_service import (
            DATASET_READ_PERMISSION,
            DatasetAccessContext,
        )
        from app.fastapi_routes.knowledge_v1 import _dataset_read_tenant_scope

        user = DatasetAccessContext(
            actor_id="u1",
            tenant_id="tenant-a",
            permissions=frozenset({DATASET_READ_PERMISSION}),
            is_admin=False,
        )
        assert _dataset_read_tenant_scope(user) == "tenant-a"
