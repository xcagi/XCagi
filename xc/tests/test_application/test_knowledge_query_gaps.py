"""知识库知识缺口（未命中问题）记录测试。

覆盖：
- 空结果记录并按问题合并计数
- 命中问题不记录
- 租户隔离与清理
- 权限：读取需 dataset.read，清理需 dataset.write
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag.query_gaps import DatasetQueryGapStore
from app.application.dataset_rag_app_service import DatasetRagApplicationService

_POLICY = "退货政策：签收后七天内可以申请无理由退货，审核通过后原路退回。" * 6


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


def _seed(service: DatasetRagApplicationService) -> None:
    service.ingest_document(
        dataset_id="kb-policy",
        source="退货.md",
        text=_POLICY,
        tenant_id="t1",
        chunk_strategy="fixed",
        access_context=_ctx(),
    )


def _query(service: DatasetRagApplicationService, text: str, tenant: str = "t1") -> dict:
    return service.query(
        dataset_id="kb-policy",
        query=text,
        top_k=3,
        retrieval_mode="keyword",
        access_context=_ctx(tenant),
    )


def test_empty_result_records_and_merges_gap(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    _query(service, "报价单模板")
    _query(service, "  报价单模板  ")

    gaps = service.query_gaps("kb-policy", access_context=_ctx())

    assert gaps["success"] is True
    assert gaps["total"] == 1
    assert gaps["gaps"][0]["query"] == "报价单模板"
    assert gaps["gaps"][0]["count"] == 2


def test_hit_does_not_record_gap(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    _query(service, "退货")

    assert service.query_gaps("kb-policy", access_context=_ctx())["total"] == 0


def test_gaps_are_tenant_scoped_and_clearable(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    _query(service, "报价单模板", tenant="t1")
    _query(service, "  报价单模板  ", tenant="t2")
    _query(service, "报价单模板", tenant="t2")
    service = _service(tmp_path)

    t1 = service.query_gaps("kb-policy", access_context=_ctx("t1"))
    t2 = service.query_gaps("kb-policy", access_context=_ctx("t2"))
    cleared = service.clear_query_gaps("kb-policy", access_context=_ctx("t1"))

    assert [(row["tenant_id"], row["count"]) for row in t1["gaps"]] == [("t1", 1)]
    assert [(row["tenant_id"], row["count"]) for row in t2["gaps"]] == [("t2", 2)]
    assert cleared["removed"] == 1
    assert service.query_gaps("kb-policy", access_context=_ctx("t1"))["total"] == 0
    assert service.query_gaps("kb-policy", access_context=_ctx("t2"))["total"] == 1


def test_gap_permissions(tmp_path) -> None:
    service = _service(tmp_path)
    denied_read = service.query_gaps("kb-policy", access_context=_ctx(permissions=frozenset()))
    denied_clear = service.clear_query_gaps(
        "kb-policy", access_context=_ctx(permissions=frozenset({"dataset.read"}))
    )

    assert denied_read["success"] is False
    assert denied_read["error_code"] == "dataset_permission_denied"
    assert denied_clear["success"] is False
    assert denied_clear["error_code"] == "dataset_permission_denied"


def test_historical_gap_rows_survive_an_interrupted_update_and_retry(tmp_path, monkeypatch):
    path = tmp_path / "dataset_query_gaps.json"
    legacy = {"key": "faq", "query": "FAQ", "count": 4, "custom_field": "历史记录"}
    original = {"datasets": {"kb": [legacy]}}
    path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    before = path.read_bytes()
    store = DatasetQueryGapStore(path)
    assert store.list(dataset_id="kb", tenant_id="t1") == []
    assert store.list(dataset_id="kb") == [legacy]

    def interrupted(*args):
        raise OSError("simulated interrupted publication")

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "replace", interrupted)
        with pytest.raises(OSError):
            store.record(dataset_id="kb", tenant_id="t1", query="FAQ")
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".dataset_query_gaps.json-*"))
    store.record(dataset_id="kb", tenant_id="t1", query="FAQ")

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["version"] == 1 and list(stored["datasets"]) == ["kb"]
    assert stored["datasets"]["kb"][0] == legacy
    tenant_rows = DatasetQueryGapStore(path).list(dataset_id="kb", tenant_id="t1")
    assert [row["count"] for row in tenant_rows] == [1]


def test_full_gap_store_rolls_only_the_writing_tenants_oldest_row(tmp_path, monkeypatch):
    from app.application.dataset_rag import query_gaps

    monkeypatch.setattr(query_gaps, "_MAX_ROWS_PER_DATASET", 3)
    store = DatasetQueryGapStore(tmp_path / "gaps.json")
    legacy = {"key": "legacy", "query": "legacy", "count": 7}
    store.path.write_text(
        json.dumps({"datasets": {"kb": [legacy], "unowned": [{**legacy, "tenant_id": ""}] * 3}})
    )
    for tenant, query in (("a", "first"), ("b", "first"), ("b", "next"), ("b", "NEXT")):
        store.record(dataset_id="kb", tenant_id=tenant, query=query)
    before = store.path.read_bytes()
    store.record(dataset_id="kb", tenant_id="c", query="new")
    store.record(dataset_id="kb", tenant_id="", query="legacy")
    store.record(dataset_id="unowned", tenant_id="", query="new")
    assert store.path.read_bytes() == before
    assert store.list(dataset_id="kb", tenant_id="a")[0]["query"] == "first"
    assert [(r["query"], r["count"]) for r in store.list(dataset_id="kb", tenant_id="b")] == [
        ("next", 2)
    ]
    assert store.clear(dataset_id="kb", tenant_id="b") == 1
    assert store.list(dataset_id="kb")[0] == legacy


@pytest.mark.parametrize(
    "body", ["{broken", '{"datasets":{"kb":[null]}}', '{"datasets":{"kb":42}}']
)
def test_damaged_sidecar_survives_attempted_write(tmp_path, body):
    path = tmp_path / "dataset_query_gaps.json"
    path.write_text(body, encoding="utf-8")
    store = DatasetQueryGapStore(path)
    with pytest.raises(OSError):
        store.record(dataset_id="kb", tenant_id="t1", query="FAQ")
    assert path.read_text(encoding="utf-8") == body
