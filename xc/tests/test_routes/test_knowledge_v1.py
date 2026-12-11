"""Authorization, storage outcomes, health and status of the mounted knowledge API."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator import InMemoryAgentRunRepository
from app.application.dataset_rag import repository
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.fastapi_routes import knowledge_v1, platform_shell_routes
from app.fastapi_routes.knowledge_v1 import (
    QueryRequest,
    health,
    status,
)
from tests.fixtures.approved_capability_client import ApprovedCapabilityClient
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


class TestQueryRequest:
    def test_defaults(self):
        req = QueryRequest(query="test")
        assert req.top_k == 5
        assert req.include_citations is True

    def test_custom_values(self):
        req = QueryRequest(query="test", top_k=10, include_citations=False)
        assert req.top_k == 10
        assert req.include_citations is False


@pytest.mark.parametrize("legacy_path", ["/ingest", "/query"])
def test_retired_knowledge_endpoints_are_not_mounted(legacy_path):
    app = FastAPI()
    app.include_router(knowledge_v1.router)
    with TestClient(app) as client:
        assert client.post(f"/api/knowledge/v1{legacy_path}", json={}).status_code == 404


_DATASET = "persy-knowledge"
_BASE = f"/api/knowledge/v1/datasets/{_DATASET}"


@pytest.fixture
def knowledge_api(tmp_path, monkeypatch, trusted_actor, local_tools):
    actor = trusted_actor(tenant_id=7, permissions=["dataset.read", "dataset.write"])
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    store = tmp_path / "datasets.json"
    monkeypatch.setenv("DATASET_RAG_STORE_PATH", str(store))
    service = DatasetRagApplicationService(
        storage_path=store, rebuild_workers_enabled=False, vector_index_backend_name="sqlite"
    )
    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    # The write getter and independent durable readback share the same repository.
    monkeypatch.setattr("app.application.dataset_rag_app_service._dataset_rag_app_service", service)
    app = FastAPI()
    app.include_router(knowledge_v1.router)
    app.include_router(platform_shell_routes.router)
    with TestClient(app, headers=actor.headers) as client:
        yield ApprovedCapabilityClient(client, repo, actor), service, actor


def test_office_knowledge_write_moves_to_governed_documents(knowledge_api):
    client, _, _ = knowledge_api
    base = "/api/knowledge/v1/datasets/office-docking"
    retired = client.post(
        "/api/platform-shell/office/confirm",
        json={"intent": "knowledge_only", "source_name": "handbook", "knowledge_text": "policy"},
    )
    assert retired.status_code == 410
    assert base + "/documents" in retired.json()["detail"]
    assert client.get(base + "/status").json()["document_count"] == 0

    saved = client.post(base + "/documents", json={"source": "handbook", "text": "policy"})
    assert saved.status_code == 200 and saved.json()["success"], saved.text
    assert client.get(base + "/status").json()["document_count"] == 1


def test_stream_denied_read_reports_failure_and_empty_search_completes(
    knowledge_api, trusted_actor
):
    approved_client, _, reader = knowledge_api
    denied = trusted_actor(tenant_id=7, role="no-knowledge-access", permissions=[])
    endpoint = "/api/knowledge/v1/datasets/office-docking/query/stream"

    def query_events(actor):
        response = approved_client.client.post(
            endpoint, headers=actor.headers, json={"query": "warranty"}
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        events = []
        for block in response.text.strip().split("\n\n"):
            name, data = block.splitlines()
            events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        return events

    failed = query_events(denied)
    assert [name for name, _ in failed] == ["meta", "error"]
    assert failed[0][1]["success"] is False and failed[-1][1]["message"]

    empty = query_events(reader)
    assert [name for name, _ in empty] == ["meta", "delta", "done"]
    assert empty[0][1]["success"] is True and empty[-1][1]["no_answer"] is True


def test_desktop_viewer_stream_uses_read_permission(knowledge_api, trusted_actor, monkeypatch):
    from app.fastapi_routes import dataset_access

    monkeypatch.setattr(dataset_access, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(dataset_access, "resolve_product_sku", lambda: "enterprise")
    client, _, _ = knowledge_api
    viewer = trusted_actor(role="viewer", permissions=["dataset.read"])
    denied = trusted_actor(role="no-knowledge-access", permissions=[])
    endpoint = _BASE + "/query/stream"
    response = client.client.post(endpoint, headers=viewer.headers, json={"query": "warranty"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: meta" in response.text and "event: done" in response.text
    assert "event: error" not in response.text
    assert (
        client.client.post(endpoint, headers=denied.headers, json={"query": "warranty"}).status_code
        == 403
    )


@pytest.mark.parametrize("include_answer", [False, True])
def test_desktop_viewer_multi_query_uses_read_permission(
    knowledge_api, trusted_actor, monkeypatch, include_answer
):
    from app.fastapi_routes import dataset_access

    monkeypatch.setattr(dataset_access, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(dataset_access, "resolve_product_sku", lambda: "enterprise")
    client, _, _ = knowledge_api
    viewer = trusted_actor(role="viewer", permissions=["dataset.read"])
    denied = trusted_actor(role="no-knowledge-access", permissions=[])
    writer = trusted_actor(role="write-only-knowledge", permissions=["dataset.write"])
    endpoint = "/api/knowledge/v1/datasets/multi-query"
    payload = {
        "dataset_ids": [_DATASET, "second"],
        "query": "warranty",
        "include_answer": include_answer,
    }
    response = client.client.post(endpoint, headers=viewer.headers, json=payload)
    assert response.status_code == 200 and response.json()["success"], response.text
    for actor in (denied, writer):
        assert client.client.post(endpoint, headers=actor.headers, json=payload).status_code == 403
    for path in (_BASE + "/documents", _BASE + "/feedback"):
        assert client.client.post(path, headers=viewer.headers, json={}).status_code == 403
    assert (
        client.client.delete(_BASE + "/documents/example", headers=viewer.headers).status_code
        == 403
    )
    app = FastAPI()
    app.include_router(knowledge_v1.router)
    with TestClient(app) as anonymous:
        assert anonymous.post(endpoint, json=payload).status_code == 401
        assert (
            anonymous.post(_BASE + "/query/stream", json={"query": "warranty"}).status_code == 401
        )


def _sources(client):
    response = client.post(_BASE + "/query", json={"query": "warranty", "include_answer": False})
    assert response.status_code == 200 and response.json()["success"], response.text
    return [chunk["source"] for chunk in response.json()["chunks"]]


@pytest.mark.parametrize(
    ("hooks", "capture", "rag", "expected"),
    [
        (None, None, None, (True, True, True)),
        ("", None, None, (False, True, True)),
        ("true", "no", "off", (True, False, False)),
        ("0", "on", "yes", (False, True, True)),
    ],
)
def test_health_reports_effective_memory_and_knowledge_switches(
    knowledge_api, monkeypatch, hooks, capture, rag, expected
):
    client, _, _ = knowledge_api
    for name, value in (
        ("XCAGI_AGENT_RUNTIME_HOOKS", hooks),
        ("XCAGI_MEMORY_CAPTURE", capture),
        ("XCAGI_RAG_ENABLED", rag),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    response = client.get("/api/knowledge/v1/health")
    assert response.status_code == 200, response.text
    snapshot = response.json()
    assert (
        snapshot["terminal_memory_hooks_enabled"],
        snapshot["memory_capture_enabled"],
        snapshot["rag_enabled"],
    ) == expected


def test_failed_publication_leaves_no_searchable_document(knowledge_api, monkeypatch):
    client, _, _ = knowledge_api
    document = {"text": "warranty return policy", "source": "handbook", "chunk_strategy": "fixed"}

    def unavailable(*args, **kwargs):
        raise OSError("private-storage-path")

    with monkeypatch.context() as patcher:
        patcher.setattr(repository, "write_dataset_snapshot", unavailable)
        rejected = client.post(_BASE + "/documents", json=document)
        receipt = rejected.json()
        assert receipt["success"] is False
        check = client.repository.get(receipt["run_id"]).tool_calls[0]
        assert check.action == "ingest_document"
        assert check.output.get("error_code") == "dataset_storage_unavailable", str(check.output)
        assert "private-storage-path" not in rejected.text

    assert client.get(_BASE + "/status").json()["document_count"] == 0
    assert _sources(client) == []
    accepted = client.post(_BASE + "/documents", json=document)
    assert accepted.status_code == 200 and accepted.json()["success"], accepted.text
    assert _sources(client) == ["handbook"]


@pytest.mark.parametrize("empty_acl", [True, False])
def test_governed_query_reflects_current_document_acl_and_deletion(
    knowledge_api, trusted_actor, empty_acl
):
    client, service, actor = knowledge_api
    access = knowledge_v1._dataset_access_context_from_request(actor.request)
    result = service.ingest_document(
        dataset_id=_DATASET, source="repairs", text="warranty return policy", access_context=access
    )
    document_id = result["document"]["document_id"]
    assert _sources(client) == ["repairs"]
    assert service.update_document_acl(
        _DATASET, document_id, acl={"deny_actors": [str(actor.user_id)]}, access_context=access
    )["success"]
    assert _sources(client) == []
    assert client.get(_BASE + "/status").json()["document_count"] == 0
    # A revoked actor must not be able to restore their own visibility even
    # after a high-risk action is approved through the original HTTP path.
    replacement = {} if empty_acl else {"allow_actors": [str(actor.user_id)]}
    denied = client.post(_BASE + f"/documents/{document_id}/acl", json={"acl": replacement})
    assert denied.json()["success"] is False, denied.text
    assert "run_id" in denied.json(), denied.text
    run = client.repository.get(denied.json()["run_id"])
    assert run.tool_calls[0].output.get("error_code") == "dataset_document_not_found"
    assert _sources(client) == []

    maintainer = trusted_actor(tenant_id=7, permissions=["dataset.read", "dataset.write"])
    maintainer_access = knowledge_v1._dataset_access_context_from_request(maintainer.request)
    assert maintainer_access.actor_id != access.actor_id
    assert service.update_document_acl(
        _DATASET, document_id, acl={}, access_context=maintainer_access
    )["success"]
    assert _sources(client) == ["repairs"]
    assert service.delete_document(_DATASET, document_id, access_context=access)["success"]
    assert _sources(client) == []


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


_OMNISCIENT_QUERY = "/api/knowledge/v1/omniscient/query"


@pytest.mark.parametrize(
    ("query", "overview", "results", "expected"),
    [
        ("   ", {}, [], (False, False, False, 0, "empty_query", 0)),
        (
            "policy",
            {"success": False, "error_code": "dataset_permission_denied", "message": "private"},
            [],
            (False, False, False, 0, "dataset_permission_denied", 0),
        ),
        (
            "policy",
            {"success": False},
            [],
            (False, False, False, 0, "dataset_overview_unavailable", 0),
        ),
        (
            "policy",
            {"success": True},
            [],
            (False, False, False, 0, "dataset_overview_unavailable", 0),
        ),
        ("policy", {"success": True, "datasets": {}}, [], (True, True, False, 0, None, 0)),
        (
            "policy",
            {"success": True, "datasets": {"a": {}, "b": {}}},
            [{"success": False}, {"success": False}],
            (False, False, False, 2, "dataset_query_failed", 0),
        ),
        (
            "policy",
            {"success": True, "datasets": {"a": {}, "b": {}}},
            [{"success": False}, {"success": True, "chunks": [{"score": 0.5}]}],
            (True, False, True, 1, "dataset_query_incomplete", 1),
        ),
        (
            "policy",
            {"success": True, "datasets": {"a": {}}},
            [{"success": True, "chunks": []}],
            (True, True, False, 0, None, 0),
        ),
        (
            "policy",
            {"success": True, "datasets": {"a": {}}},
            [{"success": True, "chunks": [{"score": 0.5}]}],
            (True, True, False, 0, None, 1),
        ),
    ],
    ids=[
        "blank",
        "denied",
        "overview-failed",
        "invalid-overview",
        "empty",
        "all-failed",
        "partial",
        "no-hit",
        "hit",
    ],
)
def test_omniscient_query_receipt(knowledge_api, query, overview, results, expected):
    client, service, _actor = knowledge_api
    with (
        patch.object(service, "status", return_value=overview) as status_mock,
        patch.object(service, "query", side_effect=results) as query_mock,
    ):
        response = client.client.post(_OMNISCIENT_QUERY, json={"query": query})
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert (
            receipt["success"],
            receipt["complete"],
            receipt["partial"],
            receipt["failed_dataset_count"],
            receipt.get("error_code"),
            receipt["dataset_hits"],
        ) == expected
        assert query_mock.call_count == len(results)
        if query.strip():
            status_mock.assert_called_once()
            scope = status_mock.call_args.kwargs["access_context"]
            assert scope is not None
            for call in query_mock.call_args_list:
                assert call.kwargs["access_context"] is scope
        else:
            status_mock.assert_not_called()
        assert "private" not in str(receipt)
        if receipt["partial"]:
            assert receipt["chunks"][0]["dataset_id"] == "b"


def test_typed_metadata_filter_on_authenticated_query(knowledge_api):
    client, _, _ = knowledge_api
    for source, limit in (("old", 99), ("eligible", 100)):
        saved = client.post(
            _BASE + "/documents",
            json={
                "source": source,
                "text": f"warranty policy {source}",
                "metadata": {"limit": limit},
            },
        )
        assert saved.status_code == 200 and saved.json()["success"]
    params = {
        "query": "warranty",
        "include_answer": False,
        "metadata_filter": {"$where_v1": {"field": "limit", "op": "gte", "value": 100}},
    }
    response = client.post(_BASE + "/query", json=params)
    assert response.status_code == 200
    assert {r["metadata"]["source"] for r in response.json()["chunks"]} == {"eligible"}, (
        response.text
    )
    params["metadata_filter"]["$where_v1"]["value"] = "100"
    assert client.post(_BASE + "/query", json=params).status_code == 422


@pytest.mark.parametrize("kind", ["stream", "multi"])
def test_desktop_viewer_reads_only_current_tenant_and_visible_document(
    knowledge_api,
    trusted_actor,
    monkeypatch,
    kind,
):
    from app.application.dataset_rag_app_service import get_agent_dataset_access_context
    from app.fastapi_routes import dataset_access

    monkeypatch.setattr(dataset_access, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(dataset_access, "resolve_product_sku", lambda: "enterprise")
    client, service, owner = knowledge_api
    viewer = trusted_actor(role="viewer", permissions=["dataset.read"])
    foreign = trusted_actor(
        tenant_id=99, role="foreign-knowledge-writer", permissions=["dataset.read", "dataset.write"]
    )
    visible = "warranty visible allowed policy"
    private = ("warranty PRIVATE_ACL_RECORD", "warranty PRIVATE_TENANT_RECORD")
    for doc_id, text, actor, acl in (
        ("visible", visible, owner, {"allow_actors": [str(viewer.user_id)]}),
        ("hidden", private[0], owner, {"allow_actors": [str(owner.user_id)]}),
        ("foreign", private[1], foreign, {}),
    ):
        assert service.ingest_document(
            dataset_id=_DATASET,
            document_id=doc_id,
            text=text,
            source=doc_id + ".txt",
            tenant_id=str(actor.tenant_id),
            metadata={"acl": acl},
            chunk_strategy="fixed",
            access_context=get_agent_dataset_access_context(actor.context),
        )["success"]
    if kind == "multi":
        response = client.client.post(
            "/api/knowledge/v1/datasets/multi-query",
            headers=viewer.headers,
            json={
                "dataset_ids": [_DATASET, "second"],
                "query": "warranty",
                "include_answer": False,
                "retrieval_mode": "keyword",
            },
        )
    else:
        prompts = []
        original_stream = service.stream_answer

        async def deterministic_stream(query, prompt):
            prompts.append(prompt)
            yield "Visible warranty policy [1]."

        async def stream_with_local_model(**kwargs):
            async for event in original_stream(**kwargs, llm_stream=deterministic_stream):
                yield event

        monkeypatch.setattr(service, "stream_answer", stream_with_local_model)
        response = client.client.post(
            _BASE + "/query/stream",
            headers=viewer.headers,
            json={"query": "warranty", "retrieval_mode": "keyword", "min_relevance": 0},
        )
        assert "event: meta" in response.text and "event: done" in response.text
        assert "event: error" not in response.text
        assert len(prompts) == 1 and visible in prompts[0]
        assert all(value not in prompts[0] for value in private)
    assert response.status_code == 200, response.text
    assert visible in response.text
    assert all(value not in response.text for value in private)
