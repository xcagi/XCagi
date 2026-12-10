"""Original run, queue, and receipt setup for verification observer regressions."""

from __future__ import annotations

import copy
import uuid
from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator.result_verification import (
    bind_execution_receipt,
    freeze_verification_contract,
    project_verification,
)
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.tool_spec import ToolActionSpecV2
from tests.test_application.test_verification_recovery import _add_failed_read, _run, _verified

MALFORMED_STATES = [
    "bad",
    ["bad"],
    7,
    True,
    {"status": []},
    {"status": {}},
    "",
    [],
    0,
    False,
    {"lease_until": -1},
    {"lease_until": False},
    {"lease_until": "bad"},
    {"next_attempt_at": True},
    {"next_attempt_at": []},
    {"next_attempt_at": -1},
    {"attempt": "one"},
    {"attempt": {}},
    {"attempt": 1.5},
    {"attempt": None},
    {"attempt": False},
    {"attempt": -1},
    {"attempt": []},
    {"attempt": 10**400},
    {"attempt": 2**63 - 1},
    {"attempt": 2**63},
    {"lease_until": 10**400},
    {"next_attempt_at": 10**400},
    {"next_attempt_at": "invalid"},
    {"lease_until": []},
]


@pytest.fixture
def pending_receipt(trusted_actor, monkeypatch):
    actor = trusted_actor(user_id=17, tenant_id=7)
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    run = _run()
    run.metadata["runtime_context"] = copy.deepcopy(actor.context)
    project_verification(run)
    repository.save(run)
    queue.enqueue(run)
    claim = queue.claim("original-worker", lease_seconds=60)
    queue.finish(run.run_id, "original-worker", "blocked", execution_count=claim.execution_count)
    observed = []
    source = {"ready": True}

    def read(**kwargs):
        observed.append(copy.deepcopy(kwargs["context"]))
        return (
            _verified(**kwargs)
            if source["ready"]
            else {"status": "inconclusive", "code": "source_pending", "checks": []}
        )

    monkeypatch.setattr(
        "app.application.agent_orchestrator.verification_readback.verify_independent_result",
        read,
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.tool_executor.AgentToolExecutor.execute",
        lambda *args, **kwargs: pytest.fail("observation/finalization must not dispatch a tool"),
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.resume_transaction.renew_approval_session",
        lambda *args, **kwargs: pytest.fail("automatic verification cannot renew authorization"),
    )
    return SimpleNamespace(
        actor=actor, repo=repository, queue=queue, run=run, observed=observed, source=source
    )


def _persist(runtime, run, *, state="blocked", effects=()):
    project_verification(run)
    runtime.repo.save(run)
    runtime.queue.enqueue(run)
    owner = uuid.uuid4().hex
    claim = runtime.queue.claim(owner, lease_seconds=60, run_id=run.run_id)
    for effect in effects:
        assert runtime.queue.mark_open_effect(
            run.run_id, effect, owner_id=owner, execution_count=claim.execution_count
        )
    runtime.queue.finish(
        run.run_id,
        owner,
        state,
        error_code="needs_verification" if effects else "",
        execution_count=claim.execution_count,
    )


def _another(runtime, *, unknown=False, failed_read=False):
    run = _run()
    run.run_id = "run_" + uuid.uuid4().hex
    run.metadata["runtime_context"] = copy.deepcopy(runtime.actor.context)
    step, call = run.steps[0], run.tool_calls[0]
    if unknown:
        step.status = call.status = "failed"
        step.output = {
            "success": False,
            "outcome": "unknown",
            "retryable": False,
            "reconciliation_required": True,
        }
        call.output = copy.deepcopy(step.output)
        run.metadata.update(
            non_retryable=True, recovery={"state": "manual_reconciliation_required"}
        )
    freeze_verification_contract(
        run,
        step,
        call,
        ToolActionSpecV2(
            tool_id=step.tool_id,
            action=step.action,
            read_only=True,
            output_schema={"type": "object"},
        ),
        run.metadata["runtime_context"],
    )
    bind_execution_receipt(call)
    if failed_read:
        _add_failed_read(run)
    return run
