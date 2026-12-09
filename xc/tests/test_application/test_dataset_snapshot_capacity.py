"""The same durable snapshot capacity applies before publication and on readback."""

import json

import pytest

from app.application.dataset_rag import repository, store_identity
from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService


def _repository(path):
    return repository.DatasetRepository(path, prepare_loaded_state=lambda state: None)


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_utf8_capacity_boundary_preserves_original_on_rejected_publication(
    tmp_path, monkeypatch, extra
):
    limit = 512
    monkeypatch.setattr(store_identity, "MAX_STORE_BYTES", limit)
    path = tmp_path / "knowledge.json"
    old = {"old": {"dataset_id": "old"}}
    repository.write_dataset_snapshot(path, old)
    before = path.read_bytes()
    datasets = {"small": {"dataset_id": "small", "text": "知识"}}
    overhead = len(
        json.dumps({"version": 1, "datasets": datasets}, ensure_ascii=False, indent=2).encode()
    )
    datasets["small"]["text"] += "x" * (limit + extra - overhead)
    if extra > 0:
        with pytest.raises(repository.DatasetSnapshotCapacityError):
            repository.write_dataset_snapshot(path, datasets)
        assert path.read_bytes() == before
        assert repository._load_snapshot(path) == old
        assert _repository(path).read_committed_dataset("old") == old["old"]
    else:
        repository.write_dataset_snapshot(path, datasets)
        assert path.stat().st_size == limit + extra
        assert repository._load_snapshot(path) == datasets
        assert _repository(path).read_committed_dataset("small") == datasets["small"]
    assert list(tmp_path.glob(".knowledge.json-*")) == []


@pytest.mark.parametrize(
    "reader",
    [repository._load_snapshot, lambda path: _repository(path).read_committed_dataset("small")],
)
def test_existing_oversized_snapshot_is_unavailable_and_never_treated_as_empty(
    tmp_path, monkeypatch, reader
):
    path = tmp_path / "knowledge.json"
    path.write_text(
        json.dumps({"version": 1, "datasets": {"small": {"dataset_id": "small"}}}) + " " * 600
    )
    before = path.read_bytes()
    monkeypatch.setattr(store_identity, "MAX_STORE_BYTES", 512)
    with pytest.raises(repository.DatasetSnapshotCapacityError):
        reader(path)
    repo = _repository(path)
    with pytest.raises(repository.DatasetSnapshotCapacityError):
        with repo.lock:
            pytest.fail("an oversized source must not grant a writer an empty store")
    assert path.read_bytes() == before
    assert repo.datasets == {}


@pytest.mark.parametrize("backend", ["none", "sqlite"])
@pytest.mark.parametrize("other_dataset", ["first", "other"])
def test_two_tenant_aggregate_rejection_keeps_committed_generation_and_reloads_cache(
    tmp_path, monkeypatch, backend, other_dataset
):
    path = tmp_path / "knowledge.json"
    service = DatasetRagApplicationService(
        storage_path=path,
        embedder=lambda text: [1.0],
        vector_index_backend_name=backend,
        vector_index_path=tmp_path / "projection.sqlite",
        rebuild_workers_enabled=False,
    )
    first_owner = DatasetAccessContext(
        tenant_id="tenant-one", permissions=frozenset({"dataset.read", "dataset.write"})
    )
    other_owner = DatasetAccessContext(
        tenant_id="tenant-two", permissions=frozenset({"dataset.read", "dataset.write"})
    )
    first = service.ingest_document(
        dataset_id="first",
        text="Original approved policy",
        source="policy.txt",
        access_context=first_owner,
    )
    assert first["success"] is True
    before = path.read_bytes()
    committed = service._repository.read_committed_dataset("first")
    monkeypatch.setattr(store_identity, "MAX_STORE_BYTES", len(before) + 20)
    refused = service.ingest_document(
        dataset_id=other_dataset,
        text="另一企业新增知识" * 100,
        source="other.txt",
        access_context=other_owner,
    )
    assert refused["success"] is False
    assert refused["error_code"] == "dataset_storage_capacity_exceeded"
    assert path.read_bytes() == before
    assert service._repository.read_committed_dataset("first") == committed
    assert service._repository.read_committed_dataset("other") is None
    assert service.query(
        dataset_id=other_dataset, query="另一企业", access_context=other_owner
    )["chunks"] == []
    assert service.query(
        dataset_id="first", query="Original policy", access_context=first_owner
    )["chunks"]
    with service._repository.lock:
        assert set(service._repository.datasets) == {"first"}
        assert first["document"]["document_id"] in service._repository.datasets["first"].documents
    restored = service._repository.read_committed_dataset("first")
    assert restored["documents"] == committed["documents"]
    assert restored["chunks"] == committed["chunks"]
    assert service._repository.read_committed_dataset("other") is None
    assert list(tmp_path.glob(".knowledge.json-*")) == []


def test_oversized_legacy_store_rejects_small_ingest_without_overwriting_source(
    tmp_path, monkeypatch
):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"version": 1, "datasets": {}}) + " " * 600)
    original = path.read_bytes()
    monkeypatch.setattr(store_identity, "MAX_STORE_BYTES", 512)
    with pytest.raises(repository.DatasetSnapshotCapacityError):
        DatasetRagApplicationService(
            storage_path=path,
            embedder=lambda text: [1.0],
            vector_index_backend_name="none",
            rebuild_workers_enabled=False,
        )
    assert path.read_bytes() == original


def test_expired_read_or_publication_budget_preserves_snapshot(tmp_path):
    import time

    from app.application.tool_execution_deadline import invocation_deadline

    path = tmp_path / "knowledge.json"
    original = {"original": {"dataset_id": "original"}}
    repository.write_dataset_snapshot(path, original)
    before = path.read_bytes()
    with invocation_deadline(time.monotonic() - 1):
        with pytest.raises(TimeoutError):
            _repository(path).read_committed_dataset("original")
        with pytest.raises(TimeoutError):
            repository.write_dataset_snapshot(path, {})
    assert path.read_bytes() == before
    assert list(tmp_path.glob(".knowledge.json-*")) == []
