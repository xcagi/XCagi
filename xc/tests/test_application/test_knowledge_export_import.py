"""知识库导出/导入（备份迁移）测试。

覆盖：
- 导出快照包含文档、分块、术语表，且不泄露内部字段（`_embedding`）
- 导入到新数据集后可正常检索，术语表随快照恢复
- 租户隔离：导出只包含本租户文档
- 非空数据集需显式 overwrite；导入强制使用操作者租户
- 缺少写权限被拒
"""

from __future__ import annotations

import pytest

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService

_REFUND = "退货政策：签收后七天内可以申请无理由退货，审核通过后原路退回。" * 6


def _service(tmp_path) -> DatasetRagApplicationService:
    return DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )


def _ctx(tenant: str = "t1", *, permissions: frozenset[str] | None = None) -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id="alice",
        tenant_id=tenant,
        permissions=(
            frozenset({"dataset.read", "dataset.write"}) if permissions is None else permissions
        ),
        is_admin=False,
    )


def _seed(service: DatasetRagApplicationService, *, tenant: str = "t1") -> None:
    service.ingest_document(
        dataset_id="kb-src",
        source="退货.md",
        text=_REFUND,
        tenant_id=tenant,
        chunk_strategy="fixed",
        access_context=_ctx(tenant),
    )
    service.set_synonyms("kb-src", {"返金": ["退货"]}, access_context=_ctx(tenant))


def test_export_import_roundtrip_restores_search(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)

    exported = service.export_dataset("kb-src", access_context=_ctx())
    restored = service.import_dataset("kb-dst", exported, access_context=_ctx())
    result = service.query(
        dataset_id="kb-dst",
        query="返金",
        top_k=3,
        retrieval_mode="keyword",
        access_context=_ctx(),
    )

    assert exported["success"] is True
    assert exported["document_count"] == 1 and exported["chunk_count"] >= 1
    assert all("_embedding" not in chunk["metadata"] for chunk in exported["chunks"])
    assert restored["success"] is True
    assert restored["document_count"] == 1 and restored["synonym_count"] == 1
    assert result["success"] is True and result["chunks"]
    assert service.synonyms("kb-dst", access_context=_ctx())["synonyms"] == {"返金": ["退货"]}


def test_export_is_tenant_scoped(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service, tenant="t1")
    _seed(service, tenant="t2")

    exported = service.export_dataset("kb-src", access_context=_ctx("t1"))

    assert exported["document_count"] == 1
    assert {row["tenant_id"] for row in exported["documents"]} == {"t1"}


def test_import_requires_empty_target_or_overwrite(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    exported = service.export_dataset("kb-src", access_context=_ctx())

    rejected = service.import_dataset("kb-src", exported, access_context=_ctx())
    replaced = service.import_dataset("kb-src", exported, overwrite=True, access_context=_ctx())

    assert rejected["success"] is False
    assert rejected["error_code"] == "dataset_not_empty"
    assert replaced["success"] is True


def test_import_forces_actor_tenant_and_requires_write(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    exported = service.export_dataset("kb-src", access_context=_ctx())
    exported["documents"][0]["tenant_id"] = "evil"
    exported["documents"][0]["metadata"]["tenant_id"] = "evil"
    for chunk in exported["chunks"]:
        chunk["metadata"]["tenant_id"] = "evil"

    imported = service.import_dataset("kb-copy", exported, access_context=_ctx("t9"))
    denied = service.import_dataset(
        "kb-deny", exported, access_context=_ctx(permissions=frozenset({"dataset.read"}))
    )

    assert imported["success"] is True
    assert imported["document_count"] == 1
    assert service.status("kb-copy", access_context=_ctx("t9"))["document_count"] == 1
    assert denied["success"] is False
    assert denied["error_code"] == "dataset_permission_denied"


def test_overwrite_preserves_other_tenants_hidden_documents_faqs_and_jobs(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service, tenant="t1")
    _seed(service, tenant="t2")
    hidden = service.ingest_document(
        dataset_id="kb-src",
        tenant_id="t1",
        source="private",
        text="Private meeting",
        metadata={"acl": {"allow_actors": ["bob"]}},
        access_context=_ctx(),
    )["document"]["document_id"]
    service.set_qa_pairs(
        "kb-src", [{"q": "other?", "a": "private answer"}], access_context=_ctx("t2")
    )
    job = service.start_rebuild_index(dataset_id="kb-src", access_context=_ctx("t2"))["job"]
    archive = service.export_dataset("kb-src", access_context=_ctx())
    assert hidden not in {row["document_id"] for row in archive["documents"]}
    assert service.import_dataset("kb-src", archive, overwrite=True, access_context=_ctx())[
        "success"
    ]
    reader = _service(tmp_path)
    assert reader.status("kb-src", access_context=_ctx("t2"))["document_count"] == 1
    assert hidden in {row["document_id"] for row in reader.status("kb-src")["documents"]}
    assert reader.qa_pairs("kb-src", access_context=_ctx("t2"))["total"] == 1
    assert (
        reader.get_rebuild_job("kb-src", job["job_id"], access_context=_ctx("t2"))["job"]["status"]
        == job["status"]
    )


def test_invalid_restore_keeps_previous_snapshot_and_inherits_historical_doc_acl(tmp_path) -> None:
    from copy import deepcopy

    service = _service(tmp_path)
    _seed(service)
    snapshot = service.export_dataset("kb-src", access_context=_ctx())
    original = (tmp_path / "datasets.json").read_bytes()
    for error in ("duplicate", "orphan", "acl", "count", "bad_row"):
        broken = deepcopy(snapshot)
        if error == "duplicate":
            broken["documents"].append(broken["documents"][0])
            broken["document_count"] += 1
        elif error == "orphan":
            broken["chunks"][0]["metadata"]["document_id"] = "missing"
        elif error == "acl":
            broken["documents"][0]["metadata"]["acl"] = {"allow_actors": ["alice"]}
            broken["chunks"][0]["metadata"]["acl"] = {}
        elif error == "count":
            broken["documents"][0]["chunk_count"] += 1
        else:
            broken["documents"][0] = {}
        result = service.import_dataset("kb-src", broken, overwrite=True, access_context=_ctx())
        assert result["error_code"] == "dataset_import_invalid"
        assert (tmp_path / "datasets.json").read_bytes() == original
    snapshot.pop("version")
    snapshot["documents"][0]["metadata"]["acl"] = {"allow_actors": ["alice"]}
    assert service.import_dataset("copy", snapshot, access_context=_ctx())["success"]
    restored = _service(tmp_path).export_dataset("copy", access_context=_ctx())
    assert all(row["metadata"]["acl"] == {"allow_actors": ["alice"]} for row in restored["chunks"])


def test_mixed_standalone_and_current_documents_round_trip_with_tenant_and_sheet_provenance(
    tmp_path,
) -> None:
    from copy import deepcopy

    from app.application.dataset_rag.models import _DatasetState
    from app.infrastructure.rag import RetrievedChunk

    service = _service(tmp_path)

    def worksheet(tenant, label):
        return RetrievedChunk(
            text=f"archived {label}",
            score=0,
            char_start=12,
            metadata={
                "tenant_id": tenant,
                "document_id": label,
                "source": "sheet.xlsx",
                "sheet_name": label,
                "acl": {"allow_actors": ["alice"]},
            },
        )

    with service._repository.lock:
        service._repository.datasets["kb"] = _DatasetState(
            "kb", chunks=[worksheet("t1", "workbook"), worksheet("t2", "private-sheet")]
        )
        service._repository._persist_locked()
    assert service.ingest_document(
        dataset_id="kb", source="recent.txt", text="new document", access_context=_ctx()
    )["success"]
    exported = service.export_dataset("kb", access_context=_ctx())
    assert exported["document_count"] == 1 and exported["chunk_count"] == 2
    legacy = next(chunk for chunk in exported["chunks"] if chunk.get("standalone"))
    assert legacy["metadata"]["sheet_name"] == "workbook"
    restored = service.import_dataset("kb", exported, overwrite=True, access_context=_ctx())
    assert restored["success"] and restored["document_count"] == 1
    fresh = _service(tmp_path)
    reopened = fresh.export_dataset("kb", access_context=_ctx())
    persisted = next(chunk for chunk in reopened["chunks"] if chunk.get("standalone"))
    assert (persisted["text"], persisted["metadata"]["acl"], persisted["char_start"]) == (
        "archived workbook",
        {"allow_actors": ["alice"]},
        12,
    )
    foreign = fresh.export_dataset("kb", access_context=_ctx("t2"))
    assert [chunk["text"] for chunk in foreign["chunks"]] == ["archived private-sheet"]
    tampered = deepcopy(exported)
    next(chunk for chunk in tampered["chunks"] if chunk.get("standalone"))["metadata"][
        "document_id"
    ] = "private-sheet"
    before = (tmp_path / "datasets.json").read_bytes()
    assert (
        fresh.import_dataset("kb", tampered, overwrite=True, access_context=_ctx())["error_code"]
        == "dataset_document_conflict"
    )
    assert (tmp_path / "datasets.json").read_bytes() == before
    mixed = fresh.export_dataset("kb")
    assert not fresh.import_dataset("copy", mixed, access_context=_ctx())["success"]


def test_historical_unlinked_chunk_requires_tenant_and_preserves_its_acl(tmp_path) -> None:
    service = _service(tmp_path)
    row = {
        "text": "legacy manual",
        "metadata": {"tenant_id": "t1", "source": "manual.txt", "acl": {"allow_actors": ["alice"]}},
    }
    archive = {"documents": [], "chunks": [row]}
    assert service.import_dataset("copy", archive, access_context=_ctx())["success"]
    saved = _service(tmp_path).export_dataset("copy", access_context=_ctx())
    assert saved["document_count"] == 0 and saved["chunk_count"] == 1
    assert (
        saved["chunks"][0]["standalone"]
        and saved["chunks"][0]["metadata"]["source"] == "manual.txt"
    )
    assert "document_id" not in saved["chunks"][0]["metadata"]
    # Discovery must include authorized restored standalone chunks even with no document rows.
    from app.application.dataset_rag.automatic_recall import visible_dataset_ids

    fresh = _service(tmp_path)
    catalog = fresh.status(access_context=_ctx(), include_documents=False)["datasets"]
    assert catalog["copy"]["document_count"] == 0
    assert catalog["copy"]["chunk_count"] == 1
    assert visible_dataset_ids(catalog) == ["copy"]
    assert fresh.query(
        dataset_id="copy", query="legacy manual", retrieval_mode="keyword", access_context=_ctx()
    )["chunks"]
    foreign = fresh.status(access_context=_ctx("t2"), include_documents=False)["datasets"]
    assert foreign["copy"]["chunk_count"] == 0
    assert visible_dataset_ids(foreign) == []
    denied = DatasetAccessContext(
        actor_id="bob", tenant_id="t1", permissions=frozenset({"dataset.read"})
    )
    restricted = fresh.status(access_context=denied, include_documents=False)["datasets"]
    assert restricted["copy"]["chunk_count"] == 0
    assert visible_dataset_ids(restricted) == []
    del row["metadata"]["tenant_id"]
    original = (tmp_path / "datasets.json").read_bytes()
    assert not service.import_dataset("copy", archive, overwrite=True, access_context=_ctx())[
        "success"
    ]
    assert (tmp_path / "datasets.json").read_bytes() == original


def test_clear_dataset_removes_authorized_standalone_chunks(tmp_path) -> None:
    service = _service(tmp_path)
    archive = {
        "documents": [],
        "chunks": [
            {
                "text": "legacy manual",
                "metadata": {
                    "tenant_id": "t1",
                    "source": "manual.txt",
                    "acl": {"allow_actors": ["alice"]},
                },
            }
        ],
    }
    assert service.import_dataset("copy", archive, access_context=_ctx())["success"]
    normal = service.ingest_document(
        dataset_id="copy",
        tenant_id="t1",
        source="normal.md",
        text="ordinary document",
        chunk_strategy="fixed",
        access_context=_ctx(),
    )
    assert normal["success"]
    other = service.ingest_document(
        dataset_id="copy", source="other", text="other tenant survives", tenant_id="t2",
        access_context=_ctx("t2"),
    )
    assert other["success"]
    with service._repository.lock:
        from copy import deepcopy

        state = service._repository.datasets["copy"]
        hidden = deepcopy(state.chunks[0])
        hidden.metadata["acl"] = {"allow_actors": ["bob"]}
        state.chunks.append(hidden)
        service._persist_locked()
    cleared = service.clear_dataset("copy", access_context=_ctx())
    assert cleared["success"] and cleared["deleted_documents"] == 1
    assert cleared["deleted_chunks"] == 1 + normal["chunk_count"]
    fresh = _service(tmp_path)
    assert fresh.export_dataset("copy", access_context=_ctx())["chunk_count"] == 0
    assert fresh.query(dataset_id="copy", query="legacy manual", access_context=_ctx())["chunks"] == []
    assert fresh.export_dataset("copy", access_context=_ctx("t2"))["chunk_count"] == other["chunk_count"]
    bob = DatasetAccessContext(actor_id="bob", tenant_id="t1", permissions=frozenset({"dataset.read"}))
    assert fresh.export_dataset("copy", access_context=bob)["chunk_count"] == 1
    again = fresh.clear_dataset("copy", access_context=_ctx())
    assert again["success"] and again["deleted_documents"] == again["deleted_chunks"] == 0


def test_clear_empty_dataset_still_requires_write_permission(tmp_path) -> None:
    service = _service(tmp_path)
    result = service.clear_dataset(
        "empty", access_context=_ctx(permissions=frozenset({"dataset.read"}))
    )
    assert result["success"] is False
    assert result["error_code"] == "dataset_permission_denied"


def test_portable_capacity_is_shared_by_scoped_export_and_import(tmp_path, monkeypatch) -> None:
    from app.application.dataset_rag import portable_backup

    service = _service(tmp_path)
    _seed(service)
    _seed(service, tenant="t2")
    archive = service.export_dataset("kb-src", access_context=_ctx())
    assert archive["success"] and archive["document_count"] == 1
    chunks = archive["chunk_count"]
    monkeypatch.setattr(portable_backup, "MAX_PORTABLE_DOCUMENTS", 1)
    monkeypatch.setattr(portable_backup, "MAX_PORTABLE_CHUNKS", chunks)
    assert service.export_dataset("kb-src", access_context=_ctx())["success"]
    assert service.import_dataset("kb-copy", archive, access_context=_ctx())["success"]
    before = (tmp_path / "datasets.json").read_bytes()
    for document_limit, chunk_limit in ((0, chunks), (1, chunks - 1)):
        monkeypatch.setattr(portable_backup, "MAX_PORTABLE_DOCUMENTS", document_limit)
        monkeypatch.setattr(portable_backup, "MAX_PORTABLE_CHUNKS", chunk_limit)
        rejected = service.export_dataset("kb-src", access_context=_ctx())
        assert rejected["success"] is False
        assert rejected["error_code"] == "dataset_export_too_large"
        assert "documents" not in rejected and "chunks" not in rejected
        restored = service.import_dataset("kb-copy", archive, overwrite=True, access_context=_ctx())
        assert restored["error_code"] == "dataset_import_invalid"
        assert restored["message"] == rejected["message"]
        assert (tmp_path / "datasets.json").read_bytes() == before


def test_restore_rejects_overlong_faq_without_mutating_snapshot(tmp_path) -> None:
    service = _service(tmp_path)
    for tenant in ("t1", "t2"):
        assert service.set_qa_pairs(
            "kb", [{"question": tenant, "answer": "original"}], access_context=_ctx(tenant)
        )["success"]
    before = (tmp_path / "datasets.json").read_bytes()
    for field, limit in (("question", 500), ("answer", 5000)):
        for manifest in (False, True):
            row = {"question": "Q", "answer": "A", "tenant_id": "t1"}
            row[field] = "规" * limit + "禁止"
            archive = {"documents": [], "chunks": [], "qa_pairs": [row]}
            if manifest:
                archive["qa_pair_count"] = 1
            rejected = service.import_dataset(
                "kb", archive, overwrite=True, access_context=_ctx()
            )
            assert rejected["success"] is False
            assert rejected["error_code"] == "dataset_import_invalid"
            assert "exceeds" in rejected["message"]
            assert (tmp_path / "datasets.json").read_bytes() == before
    reopened = _service(tmp_path)
    for tenant in ("t1", "t2"):
        pairs = reopened.qa_pairs("kb", access_context=_ctx(tenant))["pairs"]
        assert [(row["question"], row["answer"]) for row in pairs] == [(tenant, "original")]


def test_restore_preserves_faq_at_exact_length_limits(tmp_path) -> None:
    service = _service(tmp_path)
    row = {"question": "问" * 500, "answer": "答" * 5000, "tenant_id": "t1"}
    archive = {"documents": [], "chunks": [], "qa_pairs": [row], "qa_pair_count": 1}
    assert service.import_dataset("kb", archive, access_context=_ctx())["success"]
    restored = _service(tmp_path).qa_pairs("kb", access_context=_ctx())["pairs"]
    assert len(restored) == 1
    assert restored[0]["question"] == row["question"]
    assert restored[0]["answer"] == row["answer"]


def test_restore_rejects_conflicting_linked_chunk_tenant_without_mutation(tmp_path) -> None:
    from copy import deepcopy

    service = _service(tmp_path)
    _seed(service, tenant="t1")
    _seed(service, tenant="t2")
    archive = service.export_dataset("kb-src", access_context=_ctx("t1"))
    before = (tmp_path / "datasets.json").read_bytes()
    for target in ("t1", "t2"):
        for invalid in ("other", None, "", 42, {}, []):
            broken = deepcopy(archive)
            broken["chunks"][0]["metadata"]["tenant_id"] = invalid
            result = service.import_dataset(
                "kb-src", broken, overwrite=True, access_context=_ctx(target)
            )
            assert result["success"] is False
            assert result["error_code"] == "dataset_import_invalid"
            assert "chunk tenant differs" in result["message"]
            assert (tmp_path / "datasets.json").read_bytes() == before
    reopened = _service(tmp_path)
    for tenant in ("t1", "t2"):
        saved = reopened.export_dataset("kb-src", access_context=_ctx(tenant))
        assert saved["document_count"] == 1
        assert {row["metadata"]["tenant_id"] for row in saved["chunks"]} == {tenant}


def test_restore_linked_chunk_missing_tenant_inherits_document_before_migration(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    archive = service.export_dataset("kb-src", access_context=_ctx())
    archive["documents"][0]["metadata"]["acl"] = {"allow_actors": ["alice"]}
    for chunk in archive["chunks"]:
        chunk["metadata"].pop("tenant_id", None)
        chunk["metadata"].pop("acl", None)
    assert service.import_dataset("copy", archive, access_context=_ctx("t9"))["success"]
    saved = _service(tmp_path).export_dataset("copy", access_context=_ctx("t9"))
    assert {row["tenant_id"] for row in saved["documents"]} == {"t9"}
    assert {row["metadata"]["tenant_id"] for row in saved["chunks"]} == {"t9"}
    assert all(row["metadata"]["acl"] == {"allow_actors": ["alice"]} for row in saved["chunks"])


def test_restore_rejects_invalid_document_tenant_without_mutation(tmp_path) -> None:
    from copy import deepcopy

    service = _service(tmp_path)
    _seed(service)
    _seed(service, tenant="t2")
    archive = service.export_dataset("kb-src", access_context=_ctx())
    before = (tmp_path / "datasets.json").read_bytes()
    for location in ("document", "metadata"):
        for invalid in (None, "", 42, {}, [], "other", "t/1", " t1 "):
            broken = deepcopy(archive)
            row = broken["documents"][0]
            fields = row if location == "document" else row["metadata"]
            fields["tenant_id"] = invalid
            result = service.import_dataset(
                "kb-src", broken, overwrite=True, access_context=_ctx()
            )
            assert result["success"] is False
            assert result["error_code"] == "dataset_import_invalid"
            assert "document tenant" in result["message"]
            assert (tmp_path / "datasets.json").read_bytes() == before

    broken = deepcopy(archive)
    row = broken["documents"][0]
    row["tenant_id"] = row["metadata"]["tenant_id"] = "t/a"
    second = deepcopy(row)
    second["document_id"] += "-second"
    second["tenant_id"] = second["metadata"]["tenant_id"] = "t?a"
    broken["documents"].append(second)
    broken["document_count"] += 1
    for chunk in broken["chunks"]:
        chunk["metadata"].pop("tenant_id", None)
    extra = deepcopy(broken["chunks"])
    for chunk in extra:
        chunk["metadata"]["document_id"] = second["document_id"]
    broken["chunks"].extend(extra)
    broken["chunk_count"] = len(broken["chunks"])
    result = service.import_dataset("kb-src", broken, overwrite=True, access_context=_ctx())
    assert result["error_code"] == "dataset_import_invalid"
    assert "document tenant" in result["message"]
    assert (tmp_path / "datasets.json").read_bytes() == before


def test_restore_legacy_document_tenant_metadata_only(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    archive = service.export_dataset("kb-src", access_context=_ctx())
    archive["documents"][0].pop("tenant_id")
    assert service.import_dataset("copy", archive, access_context=_ctx("t9"))["success"]
    saved = _service(tmp_path).export_dataset("copy", access_context=_ctx("t9"))
    assert {row["tenant_id"] for row in saved["documents"]} == {"t9"}
    assert {row["metadata"]["tenant_id"] for row in saved["chunks"]} == {"t9"}


@pytest.mark.parametrize(
    ("rows", "admin", "allowed"),
    [
        ([{"document_id": "same", "tenant_id": "t2"}], False, False),
        ([{"document_id": "same", "tenant_id": "t1", "acl": {"allow_actors": ["bob"]}}], False, False),
        ([{"document_id": "same"}], False, False),
        ([{"document_id": "same", "tenant_id": "t2"}], True, False),
        (
            [
                {"document_id": "same", "tenant_id": "t1"},
                {"document_id": "same", "tenant_id": "t1", "acl": {"deny_actors": ["alice"]}},
            ],
            False,
            False,
        ),
        ([{"document_id": "same", "tenant_id": "t1", "acl": {"allow_actors": ["alice"]}}], False, True),
        ([{"document_id": "other", "tenant_id": "t2"}], False, True),
        ([], False, True),
    ],
)
def test_ingest_protects_standalone_original_ownership(tmp_path, rows, admin, allowed) -> None:
    from app.application.dataset_rag.models import _DatasetState
    from app.infrastructure.rag import RetrievedChunk

    service = _service(tmp_path)
    with service._repository.lock:
        service._repository.datasets["kb"] = _DatasetState(
            "kb",
            chunks=[
                RetrievedChunk(text=f"archived {index}", score=0, metadata=dict(metadata))
                for index, metadata in enumerate(rows)
            ],
        )
        service._repository._persist_locked()

    service = _service(tmp_path)
    before = (tmp_path / "datasets.json").read_bytes()
    context = DatasetAccessContext(
        actor_id="alice",
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=admin,
    )
    result = service.ingest_document(
        dataset_id="kb",
        document_id="same",
        source="replacement.txt",
        text="new authorized document",
        tenant_id="t1",
        access_context=context,
    )
    assert result["success"] is allowed
    if not allowed:
        assert result["error_code"] == "dataset_document_conflict"
        assert (tmp_path / "datasets.json").read_bytes() == before
    reopened = _service(tmp_path)
    with reopened._repository.lock:
        state = reopened._repository.datasets["kb"]
        if not allowed:
            assert not state.documents
            assert [chunk.text for chunk in state.chunks] == [
                f"archived {index}" for index in range(len(rows))
            ]
        else:
            assert state.documents["same"].tenant_id == "t1"
            assert any(chunk.text == "new authorized document" for chunk in state.chunks)
            assert all(
                any(chunk.metadata.get("document_id") == row["document_id"] for chunk in state.chunks)
                for row in rows if row["document_id"] != "same"
            )
