from unittest.mock import patch

import pytest

from app.application.dataset_rag import document_lifecycle
from app.application.dataset_rag.models import DatasetAccessContext
from tests.test_application.test_document_acl import _ctx, _service


@pytest.fixture
def restricted(tmp_path):
    svc = _service(tmp_path)
    args = dict(dataset_id="kb", source="policy.md", tenant_id="t1")
    doc = svc.ingest_document(
        **args, text="Original restricted policy.", metadata={"acl": {"allow_actors": ["alice"]}}
    )["document"]
    return svc, args, doc


@pytest.mark.parametrize(
    "actor",
    [
        _ctx("bob"),
        DatasetAccessContext(
            actor_id="alice", tenant_id="t1", permissions=frozenset({"dataset.read"})
        ),
        DatasetAccessContext(
            actor_id="alice", tenant_id="t2", permissions=frozenset({"dataset.write"})
        ),
    ],
)
def test_rollback_denies_before_loading_original_text(restricted, actor):
    svc, args, doc = restricted
    snapshot = svc._repository.storage_path.read_bytes()
    with patch.object(document_lifecycle, "_document_text_locked", side_effect=AssertionError):
        result = svc.rollback_document_version(**args, target_version=1, access_context=actor)
    assert result["success"] is False and "rolled_back_from" not in result
    assert doc["document_id"] not in str(result)
    assert svc._repository.storage_path.read_bytes() == snapshot


@pytest.mark.parametrize("actor", [_ctx("alice"), _ctx("admin", admin=True)])
def test_rollback_preserves_acl_after_reopen(tmp_path, restricted, actor):
    svc, args, doc = restricted
    result = svc.rollback_document_version(**args, target_version="latest", access_context=actor)
    assert result["success"] and result["document"]["version"] == 2
    assert result["document"]["metadata"]["acl"] == doc["metadata"]["acl"]
    fresh = _service(tmp_path)
    assert fresh.status("kb", access_context=_ctx("alice"))["document_count"] == 2
    assert fresh.status("kb", access_context=_ctx("bob"))["document_count"] == 0


def test_rollback_refuses_acl_override_and_divergent_chunk_policy(restricted):
    svc, args, doc = restricted
    result = svc.rollback_document_version(
        **args, target_version=1, access_context=_ctx("alice"), metadata={"acl": {}}
    )
    assert not result["success"] and "rolled_back_from" not in result
    with svc._repository.lock:
        state = svc._repository.datasets["kb"]
        state.chunks[0].metadata["acl"] = {"allow_actors": ["other"]}
        svc._repository._persist_locked()
    snapshot = svc._repository.storage_path.read_bytes()
    with patch.object(document_lifecycle, "_document_text_locked", side_effect=AssertionError):
        result = svc.rollback_document_version(
            **args, target_version=1, access_context=_ctx("alice")
        )
    assert not result["success"] and "rolled_back_from" not in result
    assert svc._repository.storage_path.read_bytes() == snapshot


def test_rollback_rechecks_acl_in_original_write_transaction(restricted, tmp_path, monkeypatch):
    svc, args, doc = restricted
    original = svc._documents.ingest_document

    def revoke_then_ingest(**kwargs):
        other = _service(tmp_path)
        assert other.update_document_acl(
            "kb",
            doc["document_id"],
            acl={"allow_actors": ["bob"]},
            access_context=_ctx("admin", admin=True),
        )["success"]
        return original(**kwargs)

    monkeypatch.setattr(svc._documents, "ingest_document", revoke_then_ingest)
    result = svc.rollback_document_version(**args, target_version=1, access_context=_ctx("alice"))
    assert not result["success"] and "rolled_back_from" not in result
    fresh = _service(tmp_path)
    assert fresh.status("kb", access_context=_ctx("alice"))["document_count"] == 0
    assert fresh.status("kb", access_context=_ctx("bob"))["document_count"] == 1
