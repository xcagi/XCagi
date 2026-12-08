"""The original question's answer and expiry contend on real, independent SQL sessions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy.orm import sessionmaker

from app.application.agent_orchestrator import clarification_deadlines, run_sql_repository
from app.application.agent_orchestrator.clarification import (
    ClarificationAnswerError,
    pause_for_clarification,
)
from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.workflow.clarification_node import build_clarify_node
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.domain.task_lifecycle.control import SessionBook
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize(
    "case",
    ["race", "committed_answer", "outstanding_effect", "already_unknown", "history", "revoked"],
)
def test_original_read_question_settles_once(
    isolated_business_engine, monkeypatch, trusted_actor, case
):
    from app.db.models.user import Session as UserSession

    actor = trusted_actor(user_id=7, tenant_id=7, role="admin")
    factory = sessionmaker(bind=isolated_business_engine)
    repo = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    host = AgentOrchestrator(repository=repo)
    monkeypatch.setenv(
        "XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES", "0" if case == "history" else "1"
    )
    clarify = build_clarify_node(
        "请提供原文",
        ambient={
            "target_node_id": "read",
            "clarification": {"reason": "missing_required", "missing_fields": ["text"]},
        },
    )
    run = host.start_run_from_plan(
        user_id="7",
        message="提取原文",
        runtime_context=actor.context,
        auto_execute=False,
        execution_queue=queue,
        plan=PlanGraph(
            plan_id="read",
            intent="read",
            nodes=[
                clarify,
                WorkflowNode("read", "ocr", "extract", {}),
            ],
        ),
    )
    run.status = "running"
    repo.save(run)
    assert pause_for_clarification(run, run.steps[0])
    repo.save(run)
    assert queue.transition(run.run_id, "waiting_input", expected_run=run).state == "waiting_input"
    durable = SQLAlchemyAgentRunRepository(session_factory=factory)
    waiting = durable.get(run.run_id)
    question = waiting.final_output["clarification"]

    def scan():
        return clarification_deadlines.reconcile_input_deadlines(
            repository=durable, stopped=lambda: False, cursor={}
        )

    def answer():
        try:
            return (
                host.stage_clarification_answer(
                    run.run_id,
                    step_id=question["step_id"],
                    parameters={"text": "交付原文"},
                    requested_by="7",
                    queue=queue,
                )
                is not None
            )
        except ClarificationAnswerError:
            return False

    if case == "history":
        monkeypatch.setenv("XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES", "1")
        durable.save(waiting)
        assert "input_deadline" not in durable.get(run.run_id).final_output["clarification"]
        assert not scan()
        return
    deadline = datetime.fromisoformat(question["input_deadline"]["at"])
    early = (deadline - timedelta(microseconds=1)).isoformat()
    monkeypatch.setattr(run_sql_repository, "utc_now_iso", lambda: early)
    monkeypatch.setattr(clarification_deadlines, "utc_now_iso", lambda: deadline.isoformat())
    if case == "revoked":
        with actor.factory.begin() as db:
            state = db.query(UserSession).filter_by(session_id=actor.session_id).one()
            db.delete(state)
        assert not answer()
        assert queue.get(run.run_id).state == "waiting_input"
        assert scan() == 1
    elif case == "committed_answer":
        assert answer()
        assert scan() == 0
    elif case in {"outstanding_effect", "already_unknown"}:
        with factory.begin() as db:
            book = SessionBook(db)
            history = book.get("agent", "7", run.run_id)
            history["effects"] = ["previous-unsettled-action"]
            book.put("agent", "7", run.run_id, history)
        if case == "already_unknown":
            from app.db.models.agent import AgentTaskExecutionRecord

            with factory.begin() as db:
                pending = db.get(AgentTaskExecutionRecord, run.run_id)
                pending.state = "unknown"
                pending.last_error_code = "needs_verification"
        assert not answer()
        assert scan() == 1
        assert queue.get(run.run_id).state == "unknown"
        with factory.begin() as db:
            assert SessionBook(db).get("agent", "7", run.run_id)["effects"] == [
                "previous-unsettled-action"
            ]
    else:
        start = Barrier(2)

        def together(action):
            start.wait(timeout=10)
            return action()

        with ThreadPoolExecutor(max_workers=2) as workers:
            reply = workers.submit(together, answer)
            expiry = workers.submit(together, scan)
            assert int(reply.result(timeout=25)) + expiry.result(timeout=25) == 1

    settled = durable.get(run.run_id)
    decisions = [
        e.event_type
        for e in settled.events
        if e.event_type
        in {
            "step.clarification_answered",
            "step.clarification_expired",
        }
    ]
    assert len(decisions) == 1
    assert not scan()
    assert not answer()
    assert settled.tool_calls == []
    if decisions == ["step.clarification_answered"]:
        assert settled.status == queue.get(run.run_id).state == "queued"
        assert settled.steps[1].params == {"text": "交付原文"}
    else:
        assert settled.status == "blocked"
        assert settled.final_output["error_code"] == "input_expired"
        assert settled.steps[1].status == "pending"
        assert queue.get(run.run_id).state in {"unknown", "blocked"}
