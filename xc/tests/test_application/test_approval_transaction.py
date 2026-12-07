"""Transaction boundaries for durable approval, run and dispatch storage."""

import multiprocessing
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.agent_orchestrator.run_models import AgentRun, utc_now_iso
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.db.models.agent import AgentTaskRecord
from app.db.models.agent_approval import AgentApprovalConsumption

# spawn 子进程要按模块名重导入本文件。必须把 FHD 根（tests/ 与 app/ 的父目录）
# 放入 PYTHONPATH；parents[1] 只到 tests/，无法 import tests.test_application。
_FHD_ROOT = str(Path(__file__).resolve().parents[2])
# spawn 子进程是新解释器：同时通过 PYTHONPATH 保证它能导入 tests.* 与被测模块。
os.environ["PYTHONPATH"] = os.pathsep.join([_FHD_ROOT, os.environ.get("PYTHONPATH", "")]).strip(
    os.pathsep
)

if _FHD_ROOT not in sys.path:
    sys.path.insert(0, _FHD_ROOT)


def test_approval_context_is_stripped_from_admission_and_queued_continuation():
    from app.application.agent_orchestrator.runtime_context import (
        merge_runtime_context,
        without_human_approval,
        without_runtime_identity,
    )
    from app.domain.autonomy.approval_policy import human_approval_evidence

    supplied = {"human_approved": True, "approved_by": "owner", "approver": "owner"}
    raw = {"source": "employee_trigger", **supplied}
    run = AgentRun(user_id="7", message="review", metadata={"runtime_context": raw})
    for context in (
        without_runtime_identity(raw),
        merge_runtime_context(run, supplied),
        without_human_approval(run.metadata["runtime_context"]),
    ):
        assert context == {"source": "employee_trigger"}
        assert human_approval_evidence(context) == (False, "")


def _approve_and_exit(url, run_id, token, before_commit):
    from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue

    engine = create_engine(url)
    factory = sessionmaker(bind=engine)
    runs = SQLAlchemyAgentRunRepository(session_factory=factory, auto_create=False)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory, auto_create=False)
    if before_commit:
        enqueue = queue.enqueue_in_session

        def crash_after_flush(db, run, **kwargs):
            enqueue(db, run, **kwargs)
            db.flush()
            os._exit(71)  # No context-manager rollback or Python cleanup.

        queue.enqueue_in_session = crash_after_flush
    approve_and_enqueue(
        runs, queue, run_id=run_id, token=token, principal_id="owner", runtime_context={}
    )
    os._exit(72)  # Committed, but no response or dispatcher notification.


@pytest.mark.parametrize("before_commit", [True, False])
def test_process_death_preserves_atomic_approval_and_pollable_dispatch(
    tmp_path, monkeypatch, before_commit
):
    from app.application.agent_orchestrator.approval_grant import (
        ApprovalGrantError,
        issue_approval_grant,
    )
    from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue
    from app.application.agent_orchestrator.run_models import AgentStep

    monkeypatch.setenv("SECRET_KEY", "crash-approval-test-" * 4)
    url = f"sqlite:///{tmp_path / 'crash.db'}"
    engine = create_engine(url)
    factory = sessionmaker(bind=engine)
    runs = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    run = AgentRun(
        user_id="owner",
        message="approve",
        status="waiting_user",
        steps=[
            AgentStep(node_id="node", tool_id="sales", action="create_order", status="waiting_user")
        ],
    )
    runs.save(run)
    queue.get(run.run_id)
    AgentApprovalConsumption.__table__.create(engine)
    token = issue_approval_grant(run, principal_id="owner")["grant"]
    engine.dispose()
    # POSIX 用 fork 免去子进程重新导入测试模块；Windows 走 spawn 保持真实语义。
    _context = "fork" if sys.platform != "win32" else "spawn"
    process = multiprocessing.get_context(_context).Process(
        target=_approve_and_exit, args=(url, run.run_id, token, before_commit)
    )
    try:
        process.start()
        process.join(timeout=20)
        assert process.exitcode == (71 if before_commit else 72)
        with factory() as db:
            assert db.query(AgentApprovalConsumption).count() == (0 if before_commit else 1)
        if before_commit:
            assert runs.get(run.run_id).status == "waiting_user"
            assert queue.get(run.run_id) is None
            approve_and_enqueue(
                runs,
                queue,
                run_id=run.run_id,
                token=token,
                principal_id="owner",
                runtime_context={},
            )
        else:
            with pytest.raises(ApprovalGrantError):
                approve_and_enqueue(
                    runs,
                    queue,
                    run_id=run.run_id,
                    token=token,
                    principal_id="owner",
                    runtime_context={},
                )
        assert runs.get(run.run_id).status == "queued"
        with factory() as db:
            assert db.query(AgentApprovalConsumption).count() == 1
        # A replacement worker polls durable storage without a notification.
        claimed = queue.claim("replacement-worker", lease_seconds=30)
        assert claimed is not None and claimed.run_id == run.run_id
        assert claimed.execution_count == 1
        assert queue.claim("second-worker", lease_seconds=30) is None
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        engine.dispose()


@pytest.mark.parametrize("failure_after", ["approval", "run", "queue", None])
def test_approval_run_and_queue_share_commit_boundary(tmp_path, failure_after):
    engine = create_engine(f"sqlite:///{tmp_path / 'transaction.db'}")
    factory = sessionmaker(bind=engine)
    runs = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    run = AgentRun(user_id="owner", message="approve", status="waiting_user")
    runs.save(run)
    queue.get(run.run_id)  # Initialize schema before the transaction.
    AgentApprovalConsumption.__table__.create(engine)

    def fail_at(stage):
        if failure_after == stage:
            raise RuntimeError("simulated interruption")

    def write_transaction():
        with factory.begin() as db:
            db.add(
                AgentApprovalConsumption(
                    jti="approval", run_id=run.run_id, step_id="step", consumed_at=utc_now_iso()
                )
            )
            db.flush()
            fail_at("approval")
            run.status = "queued"
            runs.save_in_session(db, run)
            db.flush()
            fail_at("run")
            queue.enqueue_in_session(db, run, requested_by="owner")
            db.flush()
            # A separate connection cannot observe a partially staged dispatch.
            assert queue.get(run.run_id) is None
            assert runs.get(run.run_id).status == "waiting_user"
            fail_at("queue")

    try:
        if failure_after:
            with pytest.raises(RuntimeError, match="simulated interruption"):
                write_transaction()
        else:
            write_transaction()
        # All readback uses fresh sessions after commit/rollback.
        assert runs.get(run.run_id).status == ("waiting_user" if failure_after else "queued")
        with factory() as db:
            assert db.query(AgentApprovalConsumption).count() == (0 if failure_after else 1)
            task = db.query(AgentTaskRecord).one()
            assert task.status == ("waiting_user" if failure_after else "queued")
        if failure_after:
            assert queue.claim("worker", lease_seconds=30) is None
        else:
            claimed = queue.claim("worker", lease_seconds=30)
            assert claimed is not None and claimed.run_id == run.run_id
    finally:
        engine.dispose()


def test_rejected_queue_cannot_be_approved_into_execution(tmp_path, monkeypatch):
    from app.application.agent_orchestrator.approval_grant import (
        ApprovalGrantError,
        issue_approval_grant,
    )
    from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue
    from app.application.agent_orchestrator.run_models import AgentStep

    monkeypatch.setenv("SECRET_KEY", "reject-approval-test-" * 4)
    engine = create_engine(f"sqlite:///{tmp_path / 'rejected.db'}")
    factory = sessionmaker(bind=engine)
    runs = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    run = AgentRun(
        user_id="owner",
        message="approve",
        status="waiting_user",
        steps=[
            AgentStep(node_id="node", tool_id="sales", action="create_order", status="waiting_user")
        ],
    )
    runs.save(run)
    queued = queue.enqueue_waiting_approval(run)
    assert queued.state == "waiting_approval"
    assert queue.claim("worker", lease_seconds=30) is None
    assert queue.transition(run.run_id, "rejected") is not None
    AgentApprovalConsumption.__table__.create(engine, checkfirst=True)
    token = issue_approval_grant(run, principal_id="owner")["grant"]
    try:
        with pytest.raises(ApprovalGrantError, match="已结束"):
            approve_and_enqueue(
                runs,
                queue,
                run_id=run.run_id,
                token=token,
                principal_id="owner",
                runtime_context={},
            )
        assert queue.get(run.run_id).state == "rejected"
        assert runs.get(run.run_id).status == "waiting_user"
        assert queue.claim("worker-after-rejection", lease_seconds=30) is None
    finally:
        engine.dispose()


def test_signed_approval_waits_for_existing_worker_to_release_execution(tmp_path):
    from app.application.agent_orchestrator.approval_grant import (
        ApprovalGrantError,
        issue_approval_grant,
    )
    from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue
    from app.application.agent_orchestrator.run_models import AgentStep

    engine = create_engine(f"sqlite:///{tmp_path / 'signed-worker.db'}")
    try:
        factory = sessionmaker(bind=engine)
        runs = SQLAlchemyAgentRunRepository(session_factory=factory)
        queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
        run = AgentRun(
            user_id="owner",
            message="approve",
            status="waiting_user",
            steps=[
                AgentStep(
                    node_id="in", tool_id="inventory", action="stock_in", status="waiting_user"
                )
            ],
        )
        runs.save(run)
        queue.enqueue(run)
        claimed = queue.claim("original-worker", lease_seconds=60, run_id=run.run_id)
        AgentApprovalConsumption.__table__.create(engine)
        token = issue_approval_grant(run, principal_id="owner")["grant"]
        before = runs.get(run.run_id).to_dict(), queue.lifecycle(run.run_id)

        def approve():
            return approve_and_enqueue(
                runs,
                queue,
                run_id=run.run_id,
                principal_id="owner",
                token=token,
                runtime_context={},
            )

        with pytest.raises(ApprovalGrantError):
            approve()
        assert runs.get(run.run_id).to_dict() == before[0]
        assert queue.lifecycle(run.run_id) == before[1]
        assert queue.get(run.run_id).to_dict() == claimed.to_dict()
        with factory() as db:
            assert db.query(AgentApprovalConsumption).count() == 0
        parked = queue.finish(
            run.run_id,
            "original-worker",
            "waiting_approval",
            execution_count=claimed.execution_count,
        )
        assert parked.state == "waiting_approval"
        assert approve().status == "queued"
        assert queue.get(run.run_id).state == "queued"
        with factory() as db:
            assert db.query(AgentApprovalConsumption).count() == 1
    finally:
        engine.dispose()

def test_committed_approval_event_reads_original_sql_run_and_life(tmp_path, monkeypatch):
    import json

    from app.application.agent_orchestrator.run_models import AgentStep
    from app.application.workflow.approval_persistence import SNAPSHOT_KEY
    from app.db.db_base import Base
    from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRequest
    from app.db.models.user import User
    from app.neuro_bus import application_neuro_bridge as bridge

    engine = create_engine(f"sqlite:///{tmp_path / 'approval-observation.db'}")
    factory = sessionmaker(bind=engine)
    repo = SQLAlchemyAgentRunRepository(session_factory=factory)
    life = "37bda0b4-23d0-4a72-90f1-e53b194c71c3"
    run = AgentRun(
        user_id="7",
        message="employee task",
        run_id="run-original",
        steps=[AgentStep(node_id="node", tool_id="sales", action="create_order", params={})],
        metadata={
            "approval_request_id": "approval-original",
            "approval_request_db_id": 23,
            "task_context": {"task_id": "task-original"},
            "runtime_context": {
                "tenant_id": "1",
                "source": "employee_trigger",
                "life_id": "untrusted-outer",
                "_employee_event_binding": {"life_id": life},
            },
        },
    )
    try:
        repo.save(run)
        Base.metadata.create_all(
            engine,
            tables=[m.__table__ for m in (User, ApprovalFlow, ApprovalFlowNode, ApprovalRequest)],
        )
        snapshot = {
            "tenant_id": 1,
            "agent_run_id": run.run_id,
            "runtime_context": {},
            "node": {"node_id": "node", "tool_id": "sales", "action": "create_order", "params": {}},
        }
        with factory.begin() as db:
            db.add(User(id=7, username="fixture-owner", password="test"))
            db.add(ApprovalFlow(id=2, flow_key="fixture", flow_name="Fixture"))
            for row_id, number, status in (
                (23, "approval-original", "approved"), (24, "other-approval", "rejected")
            ):
                db.add(
                    ApprovalRequest(
                        id=row_id,
                        tenant_id=1,
                        flow_id=2,
                        applicant_id=7,
                        request_no=number,
                        title="Fixture",
                        business_type="workflow_tool",
                        status=status,
                        business_data=json.dumps({SNAPSHOT_KEY: snapshot}),
                    )
                )
        monkeypatch.setattr(
            "app.application.agent_orchestrator.run_repository.get_agent_run_repository",
            lambda: repo,
        )
        monkeypatch.setattr(bridge, "_stack_on", lambda: True)
        events = []
        monkeypatch.setattr(
            bridge, "_publish", lambda event, payload, domain: events.append((event, payload, domain))
        )
        with factory() as db:
            row = db.get(ApprovalRequest, 23)
            bridge.notify_committed_approval(row, actor_id=7)
            assert events[-1][0] == "application.approval.changed"
            assert events[-1][2] == "safety"
            payload = events[-1][1]
            assert payload["action"] == "approved"
            assert payload["approval_request_no"] == "approval-original"
            assert payload["approval_row_id"] == "23"
            assert payload["tenant_id"] == "1"
            assert payload["task_id"] == "task-original"
            assert payload["run_id"] == "run-original"
            assert payload["life_id"] == life
            assert payload["request_id"] == bridge.approval_event_identity(row)["request_id"]
        with factory() as db:
            bridge.notify_committed_approval(db.get(ApprovalRequest, 24), actor_id=7)
            negative = events[-1][1]
            assert negative["approval_request_no"] == "other-approval"
            assert not {"run_id", "task_id", "life_id"}.intersection(negative)
            assert negative["request_id"] != payload["request_id"]

        from datetime import UTC, datetime, timedelta

        from app.application.workflow.approval_service import process_approval_timeouts

        with factory.begin() as db:
            for row in db.query(ApprovalRequest):
                row.status = "pending"
                row.expired_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
        monkeypatch.setattr("app.db.session.get_db", factory)
        events.clear()
        result = process_approval_timeouts()
        assert result["success"] and result["processed"] == 2
        timeouts = {event[1]["approval_request_no"]: event[1] for event in events}
        matching = timeouts["approval-original"]
        assert matching["action"] == "rejected"
        assert matching["run_id"] == run.run_id
        assert matching["task_id"] == "task-original"
        assert matching["life_id"] == life
        assert "actor_id" not in matching
        assert not {"run_id", "task_id", "life_id"}.intersection(timeouts["other-approval"])
        with factory() as db:
            assert {r.status for r in db.query(ApprovalRequest)} == {"rejected"}
    finally:
        engine.dispose()
