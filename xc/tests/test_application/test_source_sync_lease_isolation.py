"""A bad source lease blocks only its own document, including after a restart."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.application.dataset_rag import source_authority as sync
from app.application.dataset_rag.models import DatasetAccessContext, DatasetDocument
from app.db.models.task_lifecycle import TaskLifecycleRecord
from app.infrastructure.document_parsing.request_budget import assert_source_write_allowed


@pytest.fixture
def sources(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'sources.db'}")
    TaskLifecycleRecord.__table__.create(engine)
    sessions = sessionmaker(engine)
    monkeypatch.setattr(sync, "get_host_db", sessions.begin)
    calls = []
    datasets = {}
    for tenant in ("a", "b"):
        document = DatasetDocument(
            "doc",
            "source",
            "text",
            1,
            1,
            tenant_id=tenant,
            metadata={
                "source_kind": "url",
                "source_ref": f"https://example.org/{tenant}",
                sync.AUTHORITY_KEY: 1,
            },
        )
        datasets[tenant] = SimpleNamespace(documents={"doc": document})

    def access(snapshot, *, storage_path, dataset_id):
        assert snapshot["tenant_id"] == dataset_id
        return DatasetAccessContext(actor_id="worker", tenant_id=dataset_id)

    monkeypatch.setattr(sync, "source_access", access)

    def refresh(dataset_id, document_id, *, tenant_id, access_context, automatic):
        assert tenant_id == dataset_id == access_context.tenant_id
        assert automatic and document_id == "doc"
        assert_source_write_allowed()
        calls.append(tenant_id)
        return {"success": True, "changed": False}

    def run(**options):
        repo = SimpleNamespace(datasets=datasets, storage_path=tmp_path, lock=threading.RLock())
        service = SimpleNamespace(_repository=repo, refresh_document=refresh)
        return sync.refresh_authorized_sources(
            service, max_age_hours=24, limit_per_dataset=1, total_limit=1, **options
        )

    def seed(raw):
        with sessions.begin() as db:
            db.add(
                TaskLifecycleRecord(
                    module=sync.MODULE, tenant_id="a", task_id="1:doc", body_json=raw
                )
            )

    def read(tenant):
        with sessions() as db:
            row = db.get(TaskLifecycleRecord, (sync.MODULE, tenant, "1:doc"))
            return row.body_json if row else None

    yield seed, read, run, calls
    engine.dispose()


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "null",
        "{",
        '{"lease_until":"bad"}',
        '{"lease_until":false}',
        '{"lease_until":null}',
        '{"next_attempt_at":-1}',
        '{"next_attempt_at":NaN}',
        '{"next_attempt_at":1e400}',
        '{"last_attempt_at":[]}',
        '{"last_success_at":"yesterday"}',
        '{"failed_attempts":true}',
        '{"failed_attempts":-1}',
        '{"failed_attempts":0.5}',
        '{"failed_attempts":"bad"}',
        '{"lease_until":1e12,"lease_until":0}',
        '{"lease_until":' + "9" * 400 + "}",
        "[" * 3000 + "]" * 3000,
    ],
)
def test_malformed_lease_keeps_original_and_healthier_tenant_can_run(sources, raw):
    seed, read, run, calls = sources
    seed(raw)
    first = run()
    assert first["status"] == "blocked" and first["blocked"] == first["processed"] == 1
    assert first["unchanged"] == 1 and first["failed"] == 0
    assert read("a") == raw and json.loads(read("b"))["last_status"] == "observed"
    second = run()
    assert second["blocked"] == second["deferred"] == 1 and second["processed"] == 0
    assert calls == ["b"] and read("a") == raw


@pytest.mark.parametrize("field", ["lease_until", "next_attempt_at"])
def test_live_lease_or_backoff_is_deferred(sources, field):
    seed, read, run, calls = sources
    raw = json.dumps({field: 1e12})
    seed(raw)
    result = run()
    assert result["deferred"] == 1 and result["blocked"] == 0
    assert calls == ["b"] and read("a") == raw


def test_stop_and_expired_lease(sources):
    seed, read, run, calls = sources
    raw = '{"lease_until":1,"failed_attempts":3}'
    seed(raw)
    assert run(stopped=lambda: True)["processed"] == 0
    assert read("a") == raw and read("b") is None
    assert run()["processed"] == 1 and calls == ["a"]
    assert json.loads(read("a"))["failed_attempts"] == 0


def test_database_failure_is_not_a_malformed_lease(sources, monkeypatch):
    _, _, run, calls = sources

    def unavailable():
        raise OperationalError(None, None, OSError("db unavailable"))

    monkeypatch.setattr(sync, "get_host_db", unavailable)
    with pytest.raises(OperationalError):
        run()
    assert not calls
