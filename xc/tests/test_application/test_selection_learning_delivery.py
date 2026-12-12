"""Original SQL and reflection ledger; only the unavailable bus transport is doubled."""

import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from app.application.agent_orchestrator.plan_selection_feedback import (
    SelectionFeedbackBlocked,
    propose_selection_learning,
    receive_selection_learning,
    reconcile_selection_learning,
    selection_learning_candidate,
    stage_selection_learning,
)
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.db.models.agent import AgentRunRecord
from app.db.models.user import Session, User
from app.domain.neuro.evolution.evolution_handler import EvolutionHandler
from app.domain.neuro.evolution.self_reflection import SelfReflectionEngine
from app.utils.time import utc_now_naive
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.fixtures.task_admission import admission_sessions as admission_sessions
from tests.test_application.test_plan_selection_feedback import selected_run


@pytest.fixture
def delivery_actor(admission_sessions, monkeypatch):
    yield from trusted_actors_on_engine(admission_sessions.kw["bind"], monkeypatch)


@pytest.fixture
def delivery(monkeypatch, tmp_path, delivery_actor, request):
    mod_id = "selection-review-fixture" if getattr(request, "param", "") == "bound_mod" else ""
    actor = delivery_actor(user_id=9, tenant_id=7, mod_id=mod_id)
    if mod_id:
        from app.application.agent_orchestrator.result_verification import (
            bind_execution_receipt,
            freeze_verification_contract,
        )
        from app.application.agent_orchestrator.tool_spec import ToolActionSpecV2
        from tests.test_application import test_plan_selection_feedback as original

        original_receipt = original._receipt

        def bound_receipt(**kwargs):
            source, step, call, context = original_receipt(**kwargs)
            context.update(actor.context)
            source.metadata["runtime_context"] = copy.deepcopy(context)
            spec = ToolActionSpecV2(
                tool_id=step.tool_id,
                action=step.action,
                policy={"result_semantics": "factual"},
                output_schema={
                    "type": "object",
                    "required": ["success"],
                    "properties": {"success": {"type": "boolean"}},
                },
            )
            freeze_verification_contract(source, step, call, spec, context)
            bind_execution_receipt(call)
            return source, step, call, context

        monkeypatch.setattr(original, "_receipt", bound_receipt)
    run = selected_run(monkeypatch)
    if mod_id:
        from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

        state = run.metadata["plan_selection"]
        state["mod_id"] = mod_id
        state["record_digest"] = canonical_digest(
            {k: v for k, v in state.items() if k != "record_digest"}
        )
    run.metadata["runtime_context"].update(actor.context)
    assert selection_learning_candidate(run)["source"]["success"] is True
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    interrupted = getattr(request, "param", "") == "first_commit"
    if interrupted:
        stage_selection_learning(run)
    repository.save(run)
    ledger = tmp_path / "reflection.jsonl"
    monkeypatch.setenv("XCAGI_REFLECTION_LEDGER", str(ledger))
    handler = object.__new__(EvolutionHandler)
    handler._selection_receiver = receive_selection_learning
    calls = []

    def publish(event, payload, domain):
        calls.append(copy.deepcopy(payload))
        assert (event, domain) == ("evolution.reflect", "ai_service")
        return False

    monkeypatch.setattr("app.mod_sdk.neuro_bus_runtime.publish_neuro_event_runtime", publish)
    if interrupted:
        return actor, repository, run, ledger, handler, calls
    propose_selection_learning(repository, run)
    repository.save(run)
    assert run.metadata["selection_learning"]["delivery_status"] == "neurobus_unavailable"
    return actor, repository, run, ledger, handler, calls


def scan(repository, cursor=None, **kwargs):
    return reconcile_selection_learning(
        repository=repository,
        cursor={} if cursor is None else cursor,
        stopped=lambda: False,
        **kwargs,
    )


def restore_bus(monkeypatch, handler, calls):
    def publish(event, payload, domain):
        calls.append(copy.deepcopy(payload))
        assert (event, domain) == ("evolution.reflect", "ai_service")
        result = handler._handle_reflect(payload)
        assert result["advanced"] is False
        return True

    monkeypatch.setattr("app.mod_sdk.neuro_bus_runtime.publish_neuro_event_runtime", publish)


@pytest.mark.parametrize("delivery", ["first_commit"], indirect=True)
@pytest.mark.parametrize("published", [False, True])
def test_interrupted_first_delivery_recovers_without_reexecution(delivery, monkeypatch, published):
    actor, repository, run, ledger, handler, calls = delivery
    restore_bus(monkeypatch, handler, calls)
    if published:
        propose_selection_learning(repository, run)
        # Simulate a crash after receiver ACK but before the sender saves its receipt.
    restarted = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    before = restarted.get(run.run_id)
    intent = before.metadata["selection_learning"]
    assert intent["delivery_status"] == "pending" and intent["queued"] is False
    assert intent["candidate_id"] == selection_learning_candidate(before)["candidate_id"]
    assert scan(restarted) == 1
    if not published:
        assert scan(restarted) == 1
    assert scan(restarted) == 0
    after = restarted.get(run.run_id)
    assert after.metadata["selection_learning"]["delivery_status"] == "received"
    assert after.status == before.status and after.steps == before.steps
    assert [c.to_dict() for c in after.tool_calls] == [c.to_dict() for c in before.tool_calls]
    assert len(calls) == 1 and len(ledger.read_text().splitlines()) == 1


def test_original_failed_observation_recovers_once_across_restart(delivery, monkeypatch):
    actor, repository, run, ledger, handler, calls = delivery
    before = repository.get(run.run_id)
    restore_bus(monkeypatch, handler, calls)
    assert scan(repository) == 1
    queued = repository.get(run.run_id).metadata["selection_learning"]
    assert queued["delivery_status"] == "queued"
    # A fresh repository and engine read the durable receiver ACK, not in-memory
    # transport success. No business plan or original tool call is re-executed.
    restarted = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    assert scan(restarted) == 1
    after = restarted.get(run.run_id)
    receipt = after.metadata["selection_learning"]
    assert receipt["delivery_status"] == "received"
    patch = SelfReflectionEngine().get_patch(receipt["reflection_patch_id"], strict=True)
    assert patch.proposal == selection_learning_candidate(after)
    assert patch.stage == "proposed" and patch.policy_write_state == ""
    assert receipt["automatically_applied"] is False and receipt["acceptance"] == "BLOCKED"
    assert after.status == before.status and after.steps == before.steps
    assert [c.to_dict() for c in after.tool_calls] == [c.to_dict() for c in before.tool_calls]
    assert scan(restarted) == 0
    assert len(calls) == 2 and len(ledger.read_text().splitlines()) == 1


def test_receiver_ack_survives_failed_sql_cas(delivery, monkeypatch):
    actor, repository, run, ledger, handler, calls = delivery
    restore_bus(monkeypatch, handler, calls)
    with monkeypatch.context() as patch:
        patch.setattr(repository, "save_if_unchanged", lambda *args: False)
        assert scan(repository) == 0
    assert len(ledger.read_text().splitlines()) == 1
    assert repository.get(run.run_id).metadata["selection_learning"]["queued"] is False
    assert scan(SQLAlchemyAgentRunRepository(session_factory=actor.factory)) == 1
    assert len(calls) == 2
    assert (
        repository.get(run.run_id).metadata["selection_learning"]["delivery_status"] == "received"
    )


def test_transport_success_without_receiver_ack_remains_retryable(delivery, monkeypatch):
    actor, repository, run, ledger, handler, calls = delivery

    def accepted_only(event, payload, domain):
        calls.append(copy.deepcopy(payload))
        return True

    monkeypatch.setattr("app.mod_sdk.neuro_bus_runtime.publish_neuro_event_runtime", accepted_only)
    assert scan(repository) == 1
    assert repository.get(run.run_id).metadata["selection_learning"]["delivery_status"] == "queued"
    assert not ledger.exists()
    restore_bus(monkeypatch, handler, calls)
    restarted = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    # Transport status was already queued, so receipt CAS has no change yet;
    # the receiver still persists the original observation exactly once.
    assert scan(restarted) == 0
    assert len(ledger.read_text().splitlines()) == 1
    assert scan(restarted) == 1
    assert restarted.get(run.run_id).metadata["selection_learning"]["delivery_status"] == "received"
    assert len(calls) == 3


def test_duplicate_receiver_calls_share_one_persistent_receipt(delivery):
    _, _, _, ledger, handler, calls = delivery
    payload = calls[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(handler._handle_reflect, [payload] * 16))
    assert len({r["reflection"]["patch_id"] for r in results}) == 1
    assert len(ledger.read_text().splitlines()) == 1
    assert all(r["reflection"]["stage"] == "proposed" for r in results)


@pytest.mark.parametrize("change", ["expired", "inactive", "tenant", "source", "receipt_scope"])
def test_changed_source_or_authority_blocks_retry_and_receiver(delivery, monkeypatch, change):
    actor, repository, run, ledger, handler, calls = delivery
    payload = calls[0]
    if change in {"expired", "inactive", "tenant"}:
        with actor.factory.begin() as db:
            if change == "expired":
                db.get(Session, actor.session_row_id).expires_at = utc_now_naive() - timedelta(
                    seconds=1
                )
            elif change == "inactive":
                db.get(User, actor.user_id).is_active = False
            else:
                db.get(User, actor.user_id).tenant_id = 99
    else:
        if change == "source":
            # The normal writer preserves frozen selection evidence. Inject a
            # corrupt stored source directly in this isolated fixture only.
            with actor.factory.begin() as db:
                row = db.get(AgentRunRecord, run.run_id)
                data = json.loads(row.payload_json)
                data["metadata"]["plan_selection"]["record_digest"] = "changed"
                row.payload_json = json.dumps(data)
            assert (
                repository.get(run.run_id).metadata["plan_selection"]["record_digest"] == "changed"
            )
        else:
            current = repository.get(run.run_id)
            current.metadata["selection_learning"]["source"]["owner_id"] = "other-owner"
            repository.save(current)
    restore_bus(monkeypatch, handler, calls)
    assert scan(repository) == 1
    receipt = repository.get(run.run_id).metadata["selection_learning"]
    assert receipt["delivery_status"] == "blocked" and receipt["queued"] is False
    assert len(calls) == 1 and not ledger.exists()
    if change != "receipt_scope":
        with pytest.raises(SelectionFeedbackBlocked):
            handler._handle_reflect(payload)
    assert scan(repository) == 0


@pytest.mark.parametrize("delivery", ["first_commit"], indirect=True)
def test_damaged_feedback_after_commit_blocks_only_learning_on_restart(delivery, monkeypatch):
    actor, _, run, ledger, handler, calls = delivery
    with actor.factory.begin() as db:
        row = db.get(AgentRunRecord, run.run_id)
        data = json.loads(row.payload_json)
        data["metadata"]["plan_revision"]["history"][0]["local_failure"] = ["broken"]
        row.payload_json = json.dumps(data)
    restore_bus(monkeypatch, handler, calls)
    restarted = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    before = restarted.get(run.run_id)
    assert scan(restarted) == 1
    after = restarted.get(run.run_id)
    receipt = after.metadata["selection_learning"]
    assert receipt["delivery_status"] == "blocked"
    assert receipt["blocked_reason"] == "selection_evidence_invalid"
    assert before.status == after.status == "completed"
    assert before.steps == after.steps and before.tool_calls == after.tool_calls
    assert scan(restarted) == 0
    assert not calls and not ledger.exists()


def test_historical_tasks_without_explicit_delivery_are_not_backfilled(delivery, monkeypatch):
    _, repository, run, ledger, handler, calls = delivery
    current = repository.get(run.run_id)
    del current.metadata["selection_learning"]
    repository.save(current)
    restore_bus(monkeypatch, handler, calls)
    assert scan(repository) == 0
    assert len(calls) == 1 and not ledger.exists()


@pytest.mark.parametrize("delivery", ["bound_mod"], indirect=True)
def test_actual_mod_grant_withdrawal_blocks_retry_and_receiver(delivery, monkeypatch):
    actor, repository, run, ledger, handler, calls = delivery
    assert (
        run.metadata["runtime_context"]["_mod_authorization"]["mod_id"]
        == "selection-review-fixture"
    )
    with actor.factory.begin() as db:
        db.get(Session, actor.session_row_id).entitled_mod_ids_json = "[]"
    restore_bus(monkeypatch, handler, calls)
    assert scan(repository) == 1
    assert repository.get(run.run_id).metadata["selection_learning"]["delivery_status"] == "blocked"
    with pytest.raises(SelectionFeedbackBlocked):
        handler._handle_reflect(calls[0])
    assert len(calls) == 1 and not ledger.exists()


def test_damaged_receiver_ledger_is_not_a_missing_ack(delivery, monkeypatch):
    _, repository, run, ledger, handler, calls = delivery
    ledger.write_text('{"partial":')
    original = repository.get(run.run_id).to_dict()
    with pytest.raises(ValueError):
        handler._handle_reflect(calls[0])
    assert scan(repository) == 0
    assert ledger.read_text() == '{"partial":'
    assert repository.get(run.run_id).to_dict() == original


def test_stopped_scan_does_not_publish_or_advance_cursor(delivery):
    _, repository, _, ledger, _, calls = delivery
    cursor = {}
    assert (
        reconcile_selection_learning(repository=repository, cursor=cursor, stopped=lambda: True)
        == 0
    )
    assert cursor == {} and len(calls) == 1 and not ledger.exists()


def test_unwired_domain_receiver_cannot_accept_selection(delivery):
    _, _, _, ledger, handler, calls = delivery
    handler._selection_receiver = None
    with pytest.raises(ValueError, match="selection receiving authority unavailable"):
        handler._handle_reflect(calls[0])
    assert not ledger.exists()


def test_original_dispatcher_owns_the_selection_recovery_worker(delivery, monkeypatch):
    from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )

    actor, repository, run, ledger, handler, calls = delivery
    restore_bus(monkeypatch, handler, calls)
    dispatcher = AgentTaskDispatcher(
        run_repository=repository,
        execution_repository=SQLAlchemyTaskExecutionRepository(session_factory=actor.factory),
    )
    original_worker = dispatcher._recover_outcome

    def selected_worker(kind, *args):
        # Other domains retain their independent original workers; this test
        # exercises the real dispatcher registration/cursor and selected worker.
        if kind == "selection_learning":
            original_worker(kind, *args)

    monkeypatch.setattr(dispatcher, "_recover_outcome", selected_worker)
    dispatcher._recover_outcomes()
    for observer in dispatcher._outcome_workers.values():
        observer.thread.join(timeout=5)
        assert not observer.thread.is_alive()
    assert dispatcher._outcome_workers["selection_learning"].outcome == "ok"
    assert repository.get(run.run_id).metadata["selection_learning"]["delivery_status"] == "queued"
    assert len(calls) == 2 and len(ledger.read_text().splitlines()) == 1


@pytest.mark.asyncio
async def test_native_host_neurobus_stop_start_and_receiver_ack(delivery, monkeypatch):
    from app.mod_sdk import neuro_bus_runtime
    from app.neuro_bus import bus as bus_module

    _, repository, run, ledger, handler, _ = delivery
    # Exercise the existing host implementation, with its real queue and event
    # dispatch. Redis/Mod bridge deployment is a separate integration boundary.
    monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_TRANSPORT", "")
    monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_PUBSUB", "0")
    bus = bus_module.NeuroBus(worker_threads=2)
    monkeypatch.setattr(bus_module, "_neuro_bus", bus)
    monkeypatch.setattr(
        neuro_bus_runtime, "publish_neuro_event_runtime", neuro_bus_runtime.publish_host_neuro_event
    )
    accepted = asyncio.Event()

    async def receive(event):
        result = handler._handle_reflect(event.payload)
        assert result["advanced"] is False
        accepted.set()

    bus.subscribe("evolution.reflect", receive)
    assert scan(repository) == 0  # The real stopped bus rejects publication.
    assert not ledger.exists()
    await bus.start()
    try:
        assert scan(repository) == 1
        await asyncio.wait_for(accepted.wait(), timeout=5)
        assert scan(repository) == 1
        assert (
            repository.get(run.run_id).metadata["selection_learning"]["delivery_status"]
            == "received"
        )
        assert len(ledger.read_text().splitlines()) == 1
        assert scan(repository) == 0
    finally:
        await bus.stop()
