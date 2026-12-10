"""Unreadable verification deadlines must not cause another task to starve."""

from __future__ import annotations

import pytest

from app.application.agent_orchestrator.verification_recovery_candidates import (
    VERIFICATION_RECOVERY_KEY,
    _eligible,
)
from app.db.models.agent import AgentRunRecord
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.test_application.test_approval_persistence import (
    locking_engine as locking_engine,
)
from tests.test_application.test_verification_observer import _recover
from tests.test_application.verification_observer_fixtures import (
    _another,
    _persist,
)
from tests.test_application.verification_observer_fixtures import (
    pending_receipt as pending_receipt,
)


@pytest.fixture
def trusted_actor(locking_engine, monkeypatch):  # noqa: F811
    yield from trusted_actors_on_engine(locking_engine, monkeypatch)


@pytest.mark.parametrize("clock", ["next_attempt_at", "lease_until"])
def test_invalid_clocks_preserved_before_candidate_limit(pending_receipt, clock):  # noqa: F811
    runtime = pending_receipt
    bad_ids = []
    for value in (False, True, None, -1, [], {}, "bad", "0", 10**400):
        run = _another(runtime)
        _persist(runtime, run)
        run = runtime.repo.get(run.run_id)
        run.metadata[VERIFICATION_RECOVERY_KEY] = {"status": "pending", clock: value}
        runtime.repo.save(run)
        bad_ids.append(run.run_id)
    with runtime.actor.factory.begin() as db:
        before = {}
        for run_id in bad_ids:
            row = db.get(AgentRunRecord, run_id)
            row.updated_at = "2000-01-01T00:00:00+00:00"
            before[run_id] = row.payload_json

    assert _recover(runtime, limit=1) == 1
    assert runtime.repo.get(runtime.run.run_id).status == "queued"
    assert len(runtime.observed) == 1
    with runtime.actor.factory.begin() as db:
        for run_id, raw in before.items():
            assert db.get(AgentRunRecord, run_id).payload_json == raw
            assert not _eligible(runtime.repo.get(run_id), 1000)
