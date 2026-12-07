"""Governance of a single real, persisted document chunk and its projections."""

import json
import logging
from copy import deepcopy
from dataclasses import replace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import dataset_rag_app_service as services
from app.application.dataset_rag.automatic_recall import goal_dataset_evidence
from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.fastapi_routes.knowledge.read_views import DatasetViews
from app.fastapi_routes.knowledge.view_routes import DatasetViewRoutes

ACTOR = DatasetAccessContext(
    actor_id="owner", tenant_id="t1", permissions=frozenset({"dataset.read", "dataset.write"})
)
MIDDLE = "restrictedformula"


def service_at(path):
    return DatasetRagApplicationService(
        storage_path=path / "docs.json",
        vector_index_path=path / "vectors.sqlite",
        embedder=lambda _: [1.0, 0.0],
        vector_index_backend_name="sqlite",
        rebuild_workers_enabled=False,
    )


def seed(service):
    segments = [("shared " + item + " ").ljust(50, "z") for item in ("first", MIDDLE, "last")]
    result = service.ingest_document(
        dataset_id="ds",
        document_id="manual",
        tenant_id="t1",
        source="manual.md",
        version=1,
        chunk_size=50,
        chunk_overlap=0,
        chunk_strategy="fixed",
        text="".join(segments),
        metadata={"disabled_chunk_keys": ["caller metadata is not governance"], "enabled": False},
        access_context=ACTOR,
    )
    assert result["success"], result
    rows = service.document_chunks("ds", "manual", access_context=ACTOR)["chunks"]
    assert len(rows) == 3 and all(c["enabled"] for c in rows)
    return rows[1]["chunk_key"]


def toggle(service, key, enabled=False, actor=ACTOR, version=1):
    return service.set_chunk_enabled(
        "ds", "manual", key, version=version, enabled=enabled, access_context=actor
    )


def test_real_http_recall_restart_rebuild_and_backup(tmp_path, monkeypatch):
    service = service_at(tmp_path)
    key = seed(service)
    views = DatasetViews(
        service=lambda: service,
        access=lambda _: ACTOR,
        tenant_scope=lambda a: a.tenant_id,
        memories=lambda: None,
        dataset_id="ds",
        logger=logging.getLogger(__name__),
    )
    app = FastAPI()
    app.include_router(DatasetViewRoutes(views=lambda: views).router)
    client = TestClient(app)
    url = "/datasets/ds/documents/manual/chunks"
    assert client.get(url).json()["can_manage_chunks"]
    assert client.patch(f"{url}/{key}", json={"version": 1, "enabled": "false"}).status_code == 422
    result = client.patch(f"{url}/{key}", json={"version": 1, "enabled": False}).json()
    assert result["success"] and result["persisted"] and result["changed"], result
    assert result["vector_backend_sync_status"] == "synced"
    assert not toggle(service, key)["changed"]
    assert service._vector.backend.status("ds")["chunk_count"] == 2
    for mode in ("keyword", "vector", "hybrid"):
        found = service.query(
            dataset_id="ds",
            query="shared",
            retrieval_mode=mode,
            top_k=10,
            context_window=200,
            expand_section=True,
            access_context=ACTOR,
        )
        assert found["success"] and {c["char_start"] for c in found["chunks"]} == {0, 100}, found
        assert MIDDLE not in json.dumps(found)
    from app.infrastructure.auth import agent_mod_scope

    monkeypatch.setattr(services, "get_dataset_rag_app_service", lambda: service)
    monkeypatch.setattr(agent_mod_scope, "agent_dataset_access_context", lambda _: ACTOR)
    evidence = goal_dataset_evidence({}, query="shared", selected="ds")
    assert evidence[0]["status"] == "completed" and evidence[0]["chunks"], evidence
    assert MIDDLE not in json.dumps(evidence)
    service = service_at(tmp_path)
    assert not service.document_chunks("ds", "manual", access_context=ACTOR)["chunks"][1]["enabled"]
    assert service._vector.backend.status("ds")["chunk_count"] == 2
    job = service.start_rebuild_index(dataset_id="ds", background=False, access_context=ACTOR)
    assert job["success"], job
    assert job["job"]["status"] == "completed", job
    assert service._vector.backend.status("ds")["chunk_count"] == 2
    backup = service.export_dataset("ds", access_context=ACTOR)
    restored = service_at(tmp_path / "restored")
    assert restored.import_dataset("ds", backup, access_context=ACTOR)["success"]
    assert not restored.document_chunks("ds", "manual", access_context=ACTOR)["chunks"][1][
        "enabled"
    ]
    assert toggle(restored, key, True)["success"] and not toggle(restored, key, True)["changed"]
    assert restored._vector.backend.status("ds")["chunk_count"] == 3
    assert MIDDLE in json.dumps(
        restored.query(
            dataset_id="ds", query=MIDDLE, retrieval_mode="keyword", access_context=ACTOR
        )["chunks"]
    )


def test_denied_writes_version_drift_and_corrupt_backup(tmp_path):
    service = service_at(tmp_path)
    key = seed(service)
    for actor in (
        None,
        replace(ACTOR, tenant_id="t2"),
        replace(ACTOR, mod_id="employee"),
        replace(ACTOR, permissions=frozenset({"dataset.read"})),
    ):
        assert not toggle(service, key, actor=actor)["success"]
    assert not toggle(service, key, version=2)["success"]
    assert not toggle(service, "0" * 64)["success"]
    assert toggle(service, key)["success"]
    backup = service.export_dataset("ds", access_context=ACTOR)
    for field in ("text", "char_start"):
        bad = deepcopy(backup)
        bad["chunks"][1][field] = "different" if field == "text" else 51
        assert not service.import_dataset("ds", bad, overwrite=True, access_context=ACTOR)[
            "success"
        ]
    bad = deepcopy(backup)
    del bad["documents"][0]["disabled_chunk_keys"]
    assert not service.import_dataset("ds", bad, overwrite=True, access_context=ACTOR)["success"]
    for explicit in ("manual", ""):
        drift = service.ingest_document(
            dataset_id="ds",
            document_id=explicit,
            tenant_id="t1",
            source="manual.md",
            chunk_size=50,
            chunk_overlap=0,
            chunk_strategy="fixed",
            text="changed material",
            access_context=ACTOR,
        )
        assert drift["error_code"] == "dataset_chunk_review_required"
    assert service.update_document_acl(
        "ds", "manual", acl={"allow_actors": ["another"]}, access_context=ACTOR
    )["success"]
    assert not toggle(service, key, True)["success"]


def test_rechecks_authoritative_disable_and_reports_failed_writes(tmp_path, monkeypatch):
    service = service_at(tmp_path)
    key = seed(service)
    live = service_at(tmp_path)
    original = services.HybridRetriever.retrieve

    def disable_during_rank(retriever, search):
        result = original(retriever, search)
        assert toggle(live, key)["success"]
        return result

    with monkeypatch.context() as patch:
        patch.setattr(services.HybridRetriever, "retrieve", disable_during_rank)
        result = service.query(
            dataset_id="ds",
            query="shared",
            context_window=200,
            expand_section=True,
            access_context=ACTOR,
        )
        assert result["chunks"] and MIDDLE not in json.dumps(result)
    with monkeypatch.context() as patch:

        def disk_error():
            raise OSError("synthetic disk full")

        patch.setattr(service._repository, "_persist_locked", disk_error)
        assert toggle(service, key, True)["error_code"] == "dataset_storage_unavailable"
    assert not service_at(tmp_path).document_chunks("ds", "manual", access_context=ACTOR)["chunks"][
        1
    ]["enabled"]
    with monkeypatch.context() as patch:

        def vector_error(*_args):
            raise OSError("synthetic vector failure")

        patch.setattr(service._vector.backend, "replace_dataset", vector_error)
        result = toggle(service, key, True)
        assert (
            result["persisted"]
            and not result["success"]
            and result["error_code"] == "dataset_vector_sync_failed"
        )
    assert toggle(service, key, True)["success"]
