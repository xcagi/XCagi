"""A new dispatcher may redeliver an existing failed memory receipt only."""

import pytest

from app.application.agent_orchestrator.run_knowledge import (
    RunKnowledge,
    reconcile_unavailable_terminal_memory,
)
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_task_context import scoped_personal_memory_id
from app.db.models import AIConversation
from app.db.models.user import Session
from app.domain.shared_services.conversation_service import ConversationService
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_terminal_memory_recall import _context, _open_memory_stores


@pytest.mark.parametrize(
    ("unavailable", "after_restart"),
    [
        ("memory", "retry"),
        ("conversation", "retry"),
        ("memory", "revoked"),
        ("memory", "capture_disabled"),
        ("memory", "hooks_disabled"),
    ],
)
def test_restart_redelivers_only_recorded_terminal_failures(
    monkeypatch, tmp_path, trusted_actor, unavailable, after_restart
):
    actor = trusted_actor()
    monkeypatch.setenv("XCAGI_AGENT_RUNTIME_HOOKS", "1")
    monkeypatch.setenv("XCAGI_MEMORY_CAPTURE", "1")
    monkeypatch.setenv("XCAGI_USER_MEMORY_JSON_PATH", str(tmp_path / "authority.json"))
    monkeypatch.setenv("XCAGI_LONG_TERM_MEMORY_BACKEND", "legacy")
    service = _open_memory_stores(monkeypatch, tmp_path)
    context = _context(actor, "failed-operation")
    repo = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    run = AgentRun(user_id=str(actor.user_id), message="检查未完成的任务", status="failed")
    run.metadata.update(
        runtime_context=context, task_context={"task_id": run.run_id, "root_run_id": run.run_id}
    )
    historical = AgentRun(user_id=run.user_id, message="未经授权的历史任务", status="failed")
    historical.metadata.update(
        runtime_context=context,
        task_context={"task_id": historical.run_id, "root_run_id": historical.run_id},
    )
    repo.save(historical)
    original = repo.save(run)

    def outage(*args, **kwargs):
        raise TimeoutError("temporary test store outage")

    with monkeypatch.context() as unavailable_store:
        if unavailable == "memory":
            unavailable_store.setattr(service, "propose_memory_candidate", outage)
        else:
            unavailable_store.setattr(ConversationService, "save_turn", outage)
        RunKnowledge(repo).remember_run_outcome_for(original)
    repo.save(original)
    receipt = repo.get(run.run_id).metadata["memory_feedback"]
    assert receipt[f"{unavailable}_status"] == "unavailable"
    if after_restart == "revoked":
        with actor.factory.begin() as db:
            db.delete(db.get(Session, actor.session_row_id))
    elif after_restart == "capture_disabled":
        monkeypatch.setenv("XCAGI_MEMORY_CAPTURE", "0")
    elif after_restart == "hooks_disabled":
        monkeypatch.setenv("XCAGI_AGENT_RUNTIME_HOOKS", "0")

    restarted = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    service = _open_memory_stores(monkeypatch, tmp_path)

    def must_not_rerun(*args, **kwargs):
        pytest.fail("delivery recovery ran business or learning")

    monkeypatch.setattr(RunKnowledge, "remember_run_outcome_for", must_not_rerun)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.plan_selection_feedback.propose_selection_learning",
        must_not_rerun,
    )
    dispatcher = AgentTaskDispatcher(
        run_repository=restarted,
        execution_repository=SQLAlchemyTaskExecutionRepository(session_factory=actor.factory),
    )
    recover_outcome = dispatcher._recover_outcome

    def memory_observer(kind, *args):
        # Use the production observer and cursor; independent workers own other domains.
        if kind == "terminal_memory":
            recover_outcome(kind, *args)

    monkeypatch.setattr(dispatcher, "_recover_outcome", memory_observer)
    dispatcher._recover_outcomes()
    observer = dispatcher._outcome_workers["terminal_memory"]
    observer.thread.join(timeout=5)
    assert observer.outcome == "ok"
    # Even re-enabling capture later must not resurrect a delivery stopped by opt-out.
    monkeypatch.setenv("XCAGI_AGENT_RUNTIME_HOOKS", "1")
    monkeypatch.setenv("XCAGI_MEMORY_CAPTURE", "1")
    assert (
        reconcile_unavailable_terminal_memory(
            repository=restarted, cursor={}, stopped=lambda: False
        )
        == 0
    )
    final = restarted.get(run.run_id).metadata["memory_feedback"]
    assert final["feedback_id"] == receipt["feedback_id"]
    memories = service.list_memories(scoped_personal_memory_id(context))
    if after_restart == "retry":
        assert len(memories) == 1 and memories[0]["memory_id"] == final["memory_id"]
        assert (final["memory_status"], final["conversation_status"]) == ("pending", "written")
    else:
        assert not memories and final["memory_status"] == "skipped"
    with actor.factory() as db:
        assert db.query(AIConversation).filter_by(session_id="failed-operation").count() == 2
    assert "memory_feedback" not in restarted.get(historical.run_id).metadata
