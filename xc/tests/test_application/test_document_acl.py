"""文档级 ACL：入库、检索、状态与 ACL 更新的可见性约束。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.dataset_rag.document_acl import (
    document_visible_to,
    normalize_document_acl,
)
from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService

_TEXT = "权限说明：本资料仅对指定成员开放。" * 20


def _service(tmp_path) -> DatasetRagApplicationService:
    return DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=lambda text: [float(len(text)), 1.0],
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )


def _ctx(actor: str, *, admin: bool = False) -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id=actor,
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=admin,
    )


def test_normalize_rejects_unknown_keys_and_bad_shapes() -> None:
    assert normalize_document_acl({"allow_actors": [" alice ", "alice"], "deny_actors": []}) == {
        "allow_actors": ["alice"]
    }
    with pytest.raises(ValueError, match="unsupported acl keys"):
        normalize_document_acl({"everyone": True})
    with pytest.raises(ValueError, match="must be a list"):
        normalize_document_acl({"allow_actors": "alice"})
    with pytest.raises(ValueError, match="too long"):
        normalize_document_acl({"allow_actors": ["x" * 200]})


def test_document_visible_to_semantics() -> None:
    metadata = {"acl": {"allow_actors": ["alice"], "deny_actors": ["mallory"]}}
    assert document_visible_to({}, _ctx("bob")) is True
    assert document_visible_to(metadata, _ctx("alice")) is True
    assert document_visible_to(metadata, _ctx("mallory")) is False
    assert document_visible_to(metadata, _ctx("bob")) is False
    assert document_visible_to(metadata, _ctx("bob", admin=True)) is True
    assert document_visible_to(metadata, None) is True


def test_restricted_document_is_hidden_from_other_actors(tmp_path) -> None:
    service = _service(tmp_path)
    result = service.ingest_document(
        dataset_id="kb",
        source="secret.md",
        text=_TEXT,
        tenant_id="t1",
        chunk_strategy="fixed",
        metadata={"acl": {"allow_actors": ["alice"]}},
        access_context=_ctx("alice"),
    )
    assert result["success"] is True

    alice = service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("alice")
    )
    bob = service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("bob")
    )
    admin = service.query(
        dataset_id="kb",
        query="权限说明",
        tenant_id="t1",
        access_context=_ctx("root", admin=True),
    )
    assert alice["chunks"] and not bob["chunks"] and admin["chunks"]

    bob_status = service.status("kb", access_context=_ctx("bob"))
    admin_status = service.status("kb", access_context=_ctx("root", admin=True))
    assert bob_status["document_count"] == 0
    assert admin_status["document_count"] == 1


def test_update_acl_changes_visibility_without_new_version(tmp_path) -> None:
    service = _service(tmp_path)
    ingested = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        chunk_strategy="fixed",
        access_context=_ctx("alice"),
    )
    document_id = ingested["document"]["document_id"]
    version = ingested["document"]["version"]

    # 默认租户内可见
    assert service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("bob")
    )["chunks"]

    updated = service.update_document_acl(
        "kb", document_id, acl={"deny_actors": ["bob"]}, access_context=_ctx("alice")
    )
    assert updated["success"] is True
    assert updated["document"]["version"] == version
    assert updated["acl"] == {"deny_actors": ["bob"]}
    assert not service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("bob")
    )["chunks"]
    assert service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("alice")
    )["chunks"]

    cleared = service.update_document_acl("kb", document_id, acl={}, access_context=_ctx("alice"))
    assert cleared["acl"] == {}
    assert service.query(
        dataset_id="kb", query="权限说明", tenant_id="t1", access_context=_ctx("bob")
    )["chunks"]


def test_update_acl_rejects_invalid_payload_and_missing_document(tmp_path) -> None:
    service = _service(tmp_path)
    ingested = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    invalid = service.update_document_acl(
        "kb",
        ingested["document"]["document_id"],
        acl={"roles": ["admin"]},
        access_context=_ctx("alice"),
    )
    missing = service.update_document_acl(
        "kb", "doc_missing", acl={"deny_actors": ["bob"]}, access_context=_ctx("alice")
    )
    bad_ingest = service.ingest_document(
        dataset_id="kb",
        source="bad.md",
        text=_TEXT,
        tenant_id="t1",
        metadata={"acl": {"nope": []}},
        access_context=_ctx("alice"),
    )
    assert invalid["error_code"] == "dataset_acl_invalid"
    assert missing["error_code"] == "dataset_document_not_found"
    assert bad_ingest["error_code"] == "dataset_ingest_failed"


def test_acl_route_dispatches_governed_action() -> None:
    from app.fastapi_routes.knowledge.document_routes import DocumentRoutes

    calls: list[dict] = []

    def _dispatch(**kwargs):
        from fastapi.responses import JSONResponse

        calls.append(kwargs)
        return JSONResponse({"success": True})

    routes = DocumentRoutes(dispatch=lambda: _dispatch, uploads=lambda: None)
    app = FastAPI()
    app.include_router(routes.deletion)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/datasets/kb/documents/doc_1/acl", json={"acl": {"allow_actors": ["alice"]}}
    )
    rejected = client.post("/datasets/kb/documents/doc_1/acl", json={"acl": {"roles": []}})

    assert response.status_code == 200
    assert calls[0]["action"] == "update_document_acl"
    assert calls[0]["params"] == {
        "dataset_id": "kb",
        "document_id": "doc_1",
        "acl": {"allow_actors": ["alice"]},
    }
    assert rejected.status_code == 422


@pytest.mark.parametrize("private_version", [1, 2])
def test_diff_requires_visibility_of_both_versions(tmp_path, private_version) -> None:
    service = _service(tmp_path)
    for version in (1, 2):
        result = service.ingest_document(
            dataset_id="kb",
            source="policy.md",
            text=f"Policy revision {version}",
            tenant_id="t1",
            version=version,
            metadata={"acl": {"allow_actors": ["alice"]}} if version == private_version else {},
            access_context=_ctx("alice"),
        )
        assert result["success"] is True
    params = {
        "dataset_id": "kb",
        "source": "policy.md",
        "tenant_id": "t1",
        "from_version": 1,
        "to_version": 2,
    }
    denied = service.diff_versions(**params, access_context=_ctx("bob"))
    assert denied["success"] is False
    assert not any(
        key in denied
        for key in ("diff", "added_lines", "removed_lines", "from_document", "to_document")
    )
    allowed = service.diff_versions(**params, access_context=_ctx("alice"))
    assert allowed["success"] and allowed["changed"]
    assert service.diff_versions(**params, access_context=_ctx("root", admin=True))["success"]


@pytest.mark.parametrize("mutation", ["revoke", "delete"])
@pytest.mark.parametrize("mode", ["vector", "hybrid", "keyword"])
def test_current_document_state_wins_when_index_sync_fails(tmp_path, monkeypatch, mutation, mode):
    from app.infrastructure.rag.dataset_vector_index import DatasetVectorSQLiteIndex

    index = DatasetVectorSQLiteIndex(tmp_path / "vectors.sqlite")
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=lambda text: [1.0, 0.0],
        vector_index_backend=index,
        rebuild_workers_enabled=False,
    )
    result = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text="sample policy revision blue",
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    document_id = result["document"]["document_id"]
    params = {
        "dataset_id": "kb",
        "query": "policy revision",
        "retrieval_mode": mode,
        "min_relevance": 0,
    }
    assert service.query(**params, access_context=_ctx("bob"))["chunks"]

    def unavailable(*args, **kwargs):
        raise OSError("synthetic index unavailable")

    monkeypatch.setattr(index, "replace_dataset", unavailable)
    if mutation == "revoke":
        result = service.update_document_acl(
            "kb", document_id, acl={"allow_actors": ["alice"]}, access_context=_ctx("alice")
        )
    else:
        result = service.delete_document("kb", document_id, access_context=_ctx("alice"))
    assert result["success"] is True
    denied = service.query(**params, access_context=_ctx("bob"))
    assert denied["chunks"] == []
    assert denied.get("citations", []) == []
    assert denied["answer_grounded"] is False
    if mutation == "revoke":
        assert service.query(**params, access_context=_ctx("alice"))["chunks"]


@pytest.mark.parametrize("mutation", ["revoke", "delete"])
def test_recheck_document_after_ranking_before_expanding_context(tmp_path, mutation):
    from app.infrastructure.rag.hybrid_retriever import HybridRetriever

    def factory(**kwargs):
        retriever = HybridRetriever(**kwargs)
        retrieve = retriever.retrieve

        def change_during_ranking(query):
            hits = retrieve(query)
            assert hits
            if mutation == "delete":
                service.delete_document("kb", document_id, access_context=_ctx("alice"))
            else:
                service.update_document_acl(
                    "kb", document_id, acl={"allow_actors": ["alice"]}, access_context=_ctx("alice")
                )
            return hits

        retriever.retrieve = change_during_ranking
        return retriever

    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        vector_index_backend_name="none",
        rebuild_workers_enabled=False,
    )
    service._retrieval._retriever_factory = factory
    result = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    document_id = result["document"]["document_id"]
    result = service.query(
        dataset_id="kb",
        query="权限说明",
        access_context=_ctx("bob"),
        retrieval_mode="keyword",
        expand_section=True,
        min_relevance=0,
        include_sheet_context=True,
    )
    assert result["chunks"] == []
    assert not result.get("sheet_contexts")
    assert result["answer_grounded"] is False


def test_index_cannot_replace_authoritative_citation_source(tmp_path, monkeypatch):
    from dataclasses import replace

    from app.infrastructure.rag.dataset_vector_index import DatasetVectorSQLiteIndex

    index = DatasetVectorSQLiteIndex(tmp_path / "vectors.sqlite")
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=lambda text: [1.0, 0.0],
        vector_index_backend=index,
        rebuild_workers_enabled=False,
    )
    service.ingest_document(
        dataset_id="kb",
        source="current-policy.md",
        text=_TEXT,
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    original_query = index.query

    def stale_source(*args, **kwargs):
        return [
            replace(hit, source="retired-policy.md", source_url="retired-url")
            for hit in original_query(*args, **kwargs)
        ]

    monkeypatch.setattr(index, "query", stale_source)
    result = service.query(
        dataset_id="kb", query="权限说明", retrieval_mode="vector", access_context=_ctx("alice")
    )
    assert result["chunks"]
    assert "retired-policy.md" not in str(result)
    assert "retired-url" not in str(result)
    assert result["chunks"][0]["source"] == "current-policy.md"


@pytest.mark.parametrize("operation", ["acl", "replace"])
def test_failed_snapshot_write_cannot_publish_uncommitted_visibility(
    tmp_path, monkeypatch, operation
):
    service = _service(tmp_path)
    original = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        metadata={"acl": {"allow_actors": ["alice"]}},
        access_context=_ctx("alice"),
    )
    document_id = original["document"]["document_id"]

    def unavailable():
        raise OSError("snapshot disk unavailable")

    monkeypatch.setattr(service._repository, "_persist_locked", unavailable)
    if operation == "acl":
        with pytest.raises(OSError, match="snapshot disk unavailable"):
            service.update_document_acl("kb", document_id, acl={}, access_context=_ctx("alice"))
    else:
        failed = service.ingest_document(
            dataset_id="kb",
            document_id=document_id,
            source="policy.md",
            text="权限说明 now public but uncommitted",
            tenant_id="t1",
            access_context=_ctx("alice"),
        )
        assert failed["success"] is False
    result = service.query(dataset_id="kb", query="权限说明", access_context=_ctx("bob"))
    assert result["chunks"] == []
    owned = service.query(dataset_id="kb", query="权限说明", access_context=_ctx("alice"))
    assert owned["chunks"] and "uncommitted" not in str(owned)


def test_failed_first_snapshot_cannot_become_an_in_memory_authority(tmp_path, monkeypatch):
    service = _service(tmp_path)

    def unavailable():
        raise OSError("first snapshot unavailable")

    monkeypatch.setattr(service._repository, "_persist_locked", unavailable)
    result = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    assert result["success"] is False
    assert (
        service.query(dataset_id="kb", query="权限说明", access_context=_ctx("alice"))["chunks"]
        == []
    )

@pytest.mark.parametrize(
    ("acl", "actor", "error_code"),
    [
        ({"allow_actors": ["alice"]}, _ctx("bob"), "dataset_document_not_found"),
        ({"deny_actors": ["bob"]}, _ctx("bob"), "dataset_document_not_found"),
        (
            {"allow_actors": ["bob"], "deny_actors": ["bob"]},
            _ctx("bob"),
            "dataset_document_not_found",
        ),
        (
            {"allow_actors": ["alice"]},
            DatasetAccessContext(
                actor_id="alice", tenant_id="t1", permissions=frozenset({"dataset.read"})
            ),
            "dataset_permission_denied",
        ),
        (
            {"allow_actors": ["alice"]},
            DatasetAccessContext(
                actor_id="alice", tenant_id="t2", permissions=frozenset({"dataset.write"})
            ),
            "dataset_permission_denied",
        ),
        ({"deny_actors": ["bob"]}, None, "dataset_permission_denied"),
        ({"deny_actors": ["bob"]}, _ctx(" "), "dataset_permission_denied"),
    ],
)
def test_acl_update_rejected_without_snapshot_changes(tmp_path, acl, actor, error_code):
    service = _service(tmp_path)
    ingested = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        metadata={"acl": acl},
        access_context=_ctx("root", admin=True),
    )
    assert ingested["success"]
    document_id = ingested["document"]["document_id"]
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    result = service.update_document_acl("kb", document_id, acl={}, access_context=actor)
    assert result["success"] is False
    assert result["error_code"] == error_code
    assert "document" not in result
    assert snapshot.read_bytes() == before

    reopened = _service(tmp_path)
    owner = _ctx("root", admin=True)
    result = reopened.query(dataset_id="kb", query="权限说明", access_context=owner)
    assert result["chunks"]
    assert all(chunk["metadata"]["acl"] == acl for chunk in result["chunks"])


@pytest.mark.parametrize(
    "actor",
    [
        _ctx("root", admin=True),
        DatasetAccessContext(
            actor_id="maintainer", tenant_id="t1", permissions=frozenset({"dataset.admin"})
        ),
    ],
)
def test_acl_update_retains_admin_exception(tmp_path, actor):
    service = _service(tmp_path)
    ingested = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        metadata={"acl": {"allow_actors": ["alice"]}},
        access_context=_ctx("alice"),
    )
    result = service.update_document_acl(
        "kb", ingested["document"]["document_id"], acl={}, access_context=actor
    )
    assert result["success"] and result["acl"] == {}
    reopened = _service(tmp_path)
    assert reopened.query(dataset_id="kb", query="权限说明", access_context=_ctx("bob"))[
        "chunks"
    ]


def test_revoked_actor_cannot_restore_acl_from_older_service_snapshot(tmp_path):
    service = _service(tmp_path)
    ingested = service.ingest_document(
        dataset_id="kb",
        source="policy.md",
        text=_TEXT,
        tenant_id="t1",
        access_context=_ctx("alice"),
    )
    document_id = ingested["document"]["document_id"]
    stale = _service(tmp_path)
    assert stale.query(dataset_id="kb", query="权限说明", access_context=_ctx("alice"))[
        "chunks"
    ]
    assert service.update_document_acl(
        "kb", document_id, acl={"allow_actors": ["carol"]}, access_context=_ctx("alice")
    )["success"]
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    denied = stale.update_document_acl("kb", document_id, acl={}, access_context=_ctx("alice"))
    assert denied["error_code"] == "dataset_document_not_found"
    assert snapshot.read_bytes() == before
    assert stale.update_document_acl("kb", document_id, acl={}, access_context=_ctx("carol"))[
        "success"
    ]
    assert _service(tmp_path).query(
        dataset_id="kb", query="权限说明", access_context=_ctx("alice")
    )["chunks"]


@pytest.mark.parametrize("replay", [False, True])
def test_ingest_existing_id_rechecks_original_document_acl(tmp_path, replay):
    service = _service(tmp_path)
    params = {
        "dataset_id": "kb", "source": "restricted.md", "document_id": "restricted",
        "text": _TEXT, "tenant_id": "t1", "metadata": {"acl": {"allow_actors": ["alice"]}},
        "idempotency_key": "initial-receipt" if replay else "",
    }
    original = service.ingest_document(**params, access_context=_ctx("alice"))
    assert original["success"]
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    attempted = params if replay else {**params, "text": "replacement", "metadata": {}}
    denied = service.ingest_document(**attempted, access_context=_ctx("bob"))
    assert denied == {"success": False, "error_code": "dataset_document_not_found"}
    assert snapshot.read_bytes() == before
    reopened = _service(tmp_path)
    assert not reopened.query(dataset_id="kb", query="权限说明", access_context=_ctx("bob"))["chunks"]
    assert reopened.query(dataset_id="kb", query="权限说明", access_context=_ctx("alice"))["chunks"]
    assert reopened.ingest_document(**attempted, access_context=_ctx("alice"))["success"]


def test_ingest_existing_id_respects_chunk_only_acl(tmp_path):
    service = _service(tmp_path)
    params = {
        "dataset_id": "kb", "source": "chunk.md", "document_id": "chunk-only",
        "text": _TEXT, "tenant_id": "t1",
    }
    assert service.ingest_document(**params, access_context=_ctx("alice"))["success"]
    # Construct a historical document with a narrower individual chunk ACL.
    with service._repository.lock:
        state = service._repository.datasets["kb"]
        assert state.chunks
        state.chunks[0].metadata["acl"] = {"allow_actors": ["alice"]}
        service._repository._persist_locked()
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    denied = service.ingest_document(**params, access_context=_ctx("bob"))
    assert denied == {"success": False, "error_code": "dataset_document_not_found"}
    assert snapshot.read_bytes() == before
    assert _service(tmp_path).ingest_document(**params, access_context=_ctx("root", admin=True))[
        "success"
    ]


def test_ingest_existing_id_uses_current_acl_after_other_writer_revokes(tmp_path):
    service = _service(tmp_path)
    params = {
        "dataset_id": "kb", "source": "policy.md", "document_id": "policy",
        "text": _TEXT, "tenant_id": "t1",
    }
    assert service.ingest_document(**params, access_context=_ctx("alice"))["success"]
    stale = _service(tmp_path)
    assert stale.query(dataset_id="kb", query="权限说明", access_context=_ctx("alice"))["chunks"]
    assert service.update_document_acl(
        "kb", "policy", acl={"allow_actors": ["carol"]}, access_context=_ctx("alice")
    )["success"]
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    denied = stale.ingest_document(**params, access_context=_ctx("alice"))
    assert denied == {"success": False, "error_code": "dataset_document_not_found"}
    assert snapshot.read_bytes() == before
    assert _service(tmp_path).query(
        dataset_id="kb", query="权限说明", access_context=_ctx("carol")
    )["chunks"]

@pytest.mark.parametrize("file_input", [False, True])
@pytest.mark.parametrize("restricted", ["document", "chunk"])
def test_ingest_dedup_rechecks_original_object_acl(tmp_path, file_input, restricted):
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        allowed_roots=[tmp_path],
        embedder=lambda text: [float(len(text)), 1.0],
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )
    path = tmp_path / "policy.txt"
    path.write_text(_TEXT, encoding="utf-8")
    params = {
        "dataset_id": "kb",
        "tenant_id": "t1",
        **({"file_path": str(path)} if file_input else {"text": _TEXT, "source": "original"}),
    }
    acl = {"allow_actors": ["alice"]}
    first = service.ingest_document(
        **params,
        metadata={"acl": acl} if restricted == "document" else {},
        access_context=_ctx("alice"),
    )
    assert first["success"]
    if restricted == "chunk":
        with service._repository.lock:
            state = service._repository.datasets["kb"]
            state.chunks[0].metadata["acl"] = acl
            service._repository._persist_locked()
    snapshot = tmp_path / "datasets.json"
    before = snapshot.read_bytes()
    retry = params if file_input else {**params, "source": "mirror"}
    authorized = service.ingest_document(**retry, access_context=_ctx("alice"))
    assert authorized["success"] and authorized["duplicate"]
    assert authorized["document"]["document_id"] == first["document"]["document_id"]
    assert snapshot.read_bytes() == before

    result = service.ingest_document(**retry, access_context=_ctx("bob"))
    if file_input:
        assert result == {"success": False, "error_code": "dataset_document_not_found"}
        assert snapshot.read_bytes() == before
    else:
        # Cross-source text may be independently ingested, but not reuse a
        # restricted original receipt or disclose its identity.
        assert result["success"] and not result.get("duplicate")
        assert "duplicate_of" not in result
        assert result["document"]["document_id"] != first["document"]["document_id"]
        with service._repository.lock:
            original = service._repository.datasets["kb"].documents[
                first["document"]["document_id"]
            ]
            assert original.to_dict() == first["document"]


@pytest.mark.parametrize("hidden_count", [399, 400, 500])
@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_saturated_dense_window_recovers_authorized_chunks(tmp_path, hidden_count, mode):
    from dataclasses import replace

    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        vector_index_path=tmp_path / "vectors.sqlite",
        vector_index_backend_name="sqlite",
        embedder=lambda text: [0.8, 0.6] if text == "visible passage" else [1.0, 0.0],
        rebuild_workers_enabled=False,
    )
    for source, text, metadata in (
        ("visible", "visible passage", {}),
        ("hidden", "restricted passage", {"acl": {"allow_actors": ["alice"]}}),
    ):
        assert service.ingest_document(
            dataset_id="kb",
            source=source,
            text=text,
            tenant_id="t1",
            chunk_strategy="fixed",
            metadata=metadata,
            access_context=_ctx("alice"),
        )["success"]
    # Expand the synthetic restricted document in a single isolated projection,
    # avoiding hundreds of redundant full dataset writes during setup.
    with service._repository.lock:
        state = service._repository.datasets["kb"]
        hidden = next(chunk for chunk in state.chunks if chunk.text == "restricted passage")
        visible = next(chunk for chunk in state.chunks if chunk.text == "visible passage")
        state.chunks = [visible] + [
            replace(
                hidden,
                text=f"restricted passage {number}",
                char_start=number * 100,
                char_end=number * 100 + 50,
                metadata=dict(hidden.metadata or {}),
            )
            for number in range(hidden_count)
        ]
        state.group_chunks(renumber=True)
        service._vector._sync_vector_index_locked(state)
        assert state.index["vector_backend_sync_status"] == "synced"

    result = service.query(
        dataset_id="kb",
        query="needle",
        tenant_id="t1",
        access_context=_ctx("bob"),
        retrieval_mode=mode,
        top_k=5,
        rerank=False,
    )
    assert result["success"] is True
    assert [chunk["text"] for chunk in result["chunks"]] == ["visible passage"]
    assert result["vector_backend_used"] is (hidden_count == 399)


def test_saturated_dense_window_rejects_oversized_authorized_fallback(tmp_path, monkeypatch):
    from dataclasses import replace

    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        vector_index_path=tmp_path / "vectors.sqlite",
        vector_index_backend_name="sqlite",
        embedder=lambda text: [0.8, 0.6] if text == "visible passage" else [1.0, 0.0],
        rebuild_workers_enabled=False,
    )
    for source, text, metadata in (
        ("visible", "visible passage", {}),
        ("hidden", "restricted passage", {"acl": {"allow_actors": ["alice"]}}),
    ):
        assert service.ingest_document(
            dataset_id="kb",
            source=source,
            text=text,
            tenant_id="t1",
            chunk_strategy="fixed",
            metadata=metadata,
            access_context=_ctx("alice"),
        )["success"]

    gap_options = {"dataset_id": "kb", "tenant_id": "t1", "access_context": _ctx("bob")}
    before_gaps = service.query_gaps(**gap_options)
    assert before_gaps == {"success": True, "dataset_id": "kb", "gaps": [], "total": 0}
    gap_path = tmp_path / "dataset_query_gaps.json"
    before_gap_bytes = gap_path.read_bytes() if gap_path.exists() else None
    with service._repository.lock:
        state = service._repository.datasets["kb"]
        visible = next(chunk for chunk in state.chunks if chunk.text == "visible passage")
        hidden = next(chunk for chunk in state.chunks if chunk.text == "restricted passage")
        state.chunks = [
            replace(
                chunk,
                char_start=number * 100,
                char_end=number * 100 + len(chunk.text),
                metadata=dict(chunk.metadata or {}),
            )
            for chunk, count in ((visible, 10001), (hidden, 400))
            for number in range(count)
        ]
        state.group_chunks(renumber=True)
        service._vector._sync_vector_index_locked(state)
        assert state.index["vector_backend_sync_status"] == "synced"

    def unexpected_ranker(**_kwargs):
        pytest.fail("over-budget authorized fallback must not construct a local retriever")

    monkeypatch.setattr(service._retrieval, "_retriever_factory", unexpected_ranker)
    result = service.query(
        dataset_id="kb",
        query="needle",
        tenant_id="t1",
        access_context=_ctx("bob"),
        retrieval_mode="vector",
        top_k=5,
        rerank=False,
    )
    assert result == {
        "success": False,
        "dataset_id": "kb",
        "chunks": [],
        "message": "authorized vector fallback exceeds 10000 chunks",
    }
    assert service.query_gaps(**gap_options) == before_gaps
    assert (gap_path.read_bytes() if gap_path.exists() else None) == before_gap_bytes
