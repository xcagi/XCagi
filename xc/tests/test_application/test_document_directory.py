"""Native authorized document directory, original host HTTP and persistent snapshots."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import dataset_rag_app_service as services
from app.application.dataset_rag.models import DatasetDocument, _DatasetState
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.db.models.local_file import LocalFileDocument, LocalFileGrant
from app.db.models.permission import Role
from app.fastapi_routes.knowledge_v1 import router
from app.infrastructure.tenant_scope import owned_tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def directory(tmp_path, monkeypatch, trusted_actor):
    a = trusted_actor(tenant_id=7, role="directory-read", permissions=["dataset.read"])
    b = trusted_actor(tenant_id=7, role="directory-read", permissions=["dataset.read"])
    c = trusted_actor(tenant_id=8, role="directory-read", permissions=["dataset.read"])
    denied = trusted_actor(tenant_id=7, role="directory-no-read", permissions=[])
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "directory.json", rebuild_workers_enabled=False
    )
    state = _DatasetState(dataset_id="docs")
    for i in range(5000):
        key = f"doc-{i:05d}"
        state.documents[key] = DatasetDocument(
            document_id=key,
            source=f"合同-{i:05d}.pdf",
            parser="text",
            text_length=10,
            chunk_count=0,
            tenant_id="7",
            metadata={"tags": ["末页" if i == 4999 else "常规"]},
        )
    for key, tenant, metadata in (
        ("other-tenant", "8", {"tags": ["机密"]}),
        ("other-actor", "7", {"tags": ["机密"], "acl": {"allow_actors": [str(b.user_id)]}}),
    ):
        state.documents[key] = DatasetDocument(
            document_id=key,
            source="目标机密.pdf",
            parser="text",
            text_length=1,
            chunk_count=0,
            tenant_id=tenant,
            metadata=metadata,
        )
    service._repository.datasets["docs"] = state
    with service._repository.lock:
        service._repository._persist_locked()
    monkeypatch.setattr(services, "_dataset_rag_app_service", service)
    host = FastAPI()
    host.include_router(router)
    return service, host, (a, b, c, denied)


@pytest.mark.parametrize("size", [50, 100])
def test_native_http_pages_all_authorized_sources_once(directory, size):
    service, host, actors = directory
    with TestClient(host, headers=actors[0].headers) as client:
        ids = []
        for offset in range(0, 5000, size):
            response = client.get(
                "/api/knowledge/v1/datasets/docs/documents",
                params={"offset": offset, "limit": size},
            )
            assert response.status_code == 200, response.text
            page = response.json()
            assert page["success"] and page["total"] == 5000
            assert len(page["documents"]) == size
            assert page["has_more"] is (offset + size < 5000)
            ids.extend(row["document_id"] for row in page["documents"])
            assert "storage_path" not in page
        assert ids == [f"doc-{i:05d}" for i in range(5000)]
        assert (
            client.get("/api/knowledge/v1/datasets/docs/documents?offset=5000").json()["documents"]
            == []
        )
        counts = client.get("/api/knowledge/v1/datasets?include_documents=false").json()
        assert counts["datasets"]["docs"]["document_count"] == 5000
        assert counts["datasets"]["docs"]["documents"] == []
        overview = client.get("/api/knowledge/v1/omniscient?include_documents=false").json()
        assert overview["datasets"]["docs"]["documents"] == []
        legacy = client.get("/api/knowledge/v1/datasets/docs/status").json()
        assert len(legacy["documents"]) == 5000
        assert len(json.dumps(page)) < len(json.dumps(legacy)) / 20
    reopened = DatasetRagApplicationService(
        storage_path=service._repository.storage_path, rebuild_workers_enabled=False
    )
    assert len(reopened._repository.datasets["docs"].documents) == 5002


@pytest.mark.parametrize(
    "query,tag,expected",
    [
        ("DOC-04999", "", 1),
        ("合同-04999", "", 1),
        ("", "末页", 1),
        ("合同", "末页", 1),
        ("目标机密", "", 0),
        ("", "机密", 0),
        ("不存在", "", 0),
    ],
)
def test_filtering_precedes_pagination_and_never_counts_hidden_documents(
    directory, query, tag, expected
):
    _, host, actors = directory
    with TestClient(host, headers=actors[0].headers) as client:
        page = client.get(
            "/api/knowledge/v1/datasets/docs/documents", params={"query": query, "tag": tag}
        ).json()
        assert page["success"] and page["total"] == expected
        assert len(page["documents"]) == expected and not page["has_more"]
        if expected:
            assert page["documents"][0]["document_id"] == "doc-04999"


def test_tenant_scope_role_revocation_and_empty_data_sets(directory):
    _, host, (a, b, c, denied) = directory
    for actor, count in ((a, 5000), (b, 5001), (c, 1)):
        with TestClient(host, headers=actor.headers) as client:
            assert (
                client.get("/api/knowledge/v1/datasets/docs/documents?limit=1").json()["total"]
                == count
            )
            page = client.get("/api/knowledge/v1/datasets/absent/documents").json()
            assert page["success"] and page["total"] == 0 and not page["has_more"]
    for headers in ({}, denied.headers):
        with TestClient(host, headers=headers) as client:
            response = client.get("/api/knowledge/v1/datasets/docs/documents")
            assert response.status_code in (200, 401, 403)
            assert response.json().get("success") is not True
            assert not response.json().get("documents") and not response.json().get("total")
    with TestClient(host, headers=a.headers) as client:
        assert client.get("/api/knowledge/v1/datasets/docs/documents").json()["total"] == 5000
        with a.factory.begin() as db:
            role = db.query(Role).filter_by(name="directory-read").one()
            role.permissions.clear()
        assert (
            client.get("/api/knowledge/v1/datasets/docs/documents?offset=50").json()["success"]
            is False
        )


def test_withdrawn_original_source_disappears_before_filter_and_count(directory):
    service, host, (a, _, _, _) = directory
    with owned_tenant_scope(7), a.factory.begin() as db:
        grant = LocalFileGrant(
            tenant_id=7, owner_user_id=a.user_id, root_path="/synthetic-original", is_active=True
        )
        db.add(grant)
        db.flush()
        grant_id = grant.id
        db.add(
            LocalFileDocument(
                tenant_id=7,
                owner_user_id=a.user_id,
                grant_id=grant_id,
                path="/synthetic-original/a.txt",
                document_id="local-original",
            )
        )
    service._repository.datasets["local-files"] = _DatasetState(
        dataset_id="local-files",
        documents={
            "local-original": DatasetDocument(
                document_id="local-original",
                source="原授权.txt",
                parser="text",
                text_length=1,
                chunk_count=0,
                tenant_id="7",
                metadata={
                    "local_file": True,
                    "grant_id": grant_id,
                    "tenant_id": "7",
                    "document_id": "local-original",
                    "tags": ["已授权"],
                },
            )
        },
    )
    with TestClient(host, headers=a.headers) as client:
        assert client.get("/api/knowledge/v1/datasets/local-files/documents").json()["total"] == 1
        with owned_tenant_scope(7), a.factory.begin() as db:
            db.get(LocalFileGrant, grant_id).is_active = False
        page = client.get("/api/knowledge/v1/datasets/local-files/documents?tag=已授权").json()
        assert page["total"] == 0 and page["documents"] == []
    assert "local-original" in service._repository.datasets["local-files"].documents


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"query": "x" * 257}, {"tag": "x" * 33}],
)
def test_http_directory_rejects_out_of_bound_parameters(directory, params):
    _, host, actors = directory
    with TestClient(host, headers=actors[0].headers) as client:
        assert (
            client.get("/api/knowledge/v1/datasets/docs/documents", params=params).status_code
            == 422
        )


def test_equal_source_names_use_stable_original_document_ids(directory):
    service, host, actors = directory
    with service._repository.lock:
        state = service._repository.datasets["docs"]
        for key in ("doc-00000", "doc-00001"):
            state.documents[key].source = "同名合同.PDF"
        service._repository._persist_locked()
    with TestClient(host, headers=actors[0].headers) as client:
        pages = [
            client.get(
                "/api/knowledge/v1/datasets/docs/documents",
                params={"query": "同名合同.pdf", "offset": offset, "limit": 1},
            ).json()
            for offset in (0, 1)
        ]
        assert [page["documents"][0]["document_id"] for page in pages] == ["doc-00000", "doc-00001"]
        assert [page["total"] for page in pages] == [2, 2]
        assert [page["has_more"] for page in pages] == [True, False]
