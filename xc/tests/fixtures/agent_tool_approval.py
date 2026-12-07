"""Shared real customer database and approval setup for effect and state acceptance."""

import pytest

from app.application.agent_orchestrator import InMemoryAgentRunRepository
from app.application.agent_orchestrator.approval_grant import (
    issue_approval_grant,
    validate_approval_grant,
)
from app.application.agent_orchestrator.tool_permission import (
    clear_idempotent_replay_for_tests,
    clear_tenant_tools_for_tests,
)
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode


@pytest.fixture(autouse=True)
def _isolated_claims(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "idempotency.sqlite"))
    clear_idempotent_replay_for_tests()
    clear_tenant_tools_for_tests()
    yield
    clear_idempotent_replay_for_tests()
    clear_tenant_tools_for_tests()


@pytest.fixture
def business(tmp_path, monkeypatch, trusted_actor):
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.delenv("MODEL_USAGE_WALLET_REQUIRED", raising=False)
    actor = trusted_actor(
        user_id=421,
        tenant_id=421,
        role="tenant-a",
        permissions=[
            "business_db.read",
            "customer.view",
            "business_db.write",
            "tool.excel_analysis.read",
            "tool.excel_analysis.export",
        ],
    )
    other = trusted_actor(
        user_id=422,
        tenant_id=422,
        role="tenant-b",
        permissions=["business_db.read", "customer.view", "business_db.write", "tool.ocr.request"],
    )

    monkeypatch.setattr("app.application.customer_app_service.get_customers_session", actor.factory)
    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repo,
    )
    return actor, other, repo, actor.factory


def _ctx(actor, **extra):
    merged = dict(actor.context)
    merged.setdefault("employee_id", f"employee-{actor.user_id}")
    merged.update(extra)
    return merged


def _rows(factory, tenant_id):
    """Read committed rows with SQL so an empty request tenant cannot hide them."""
    session = factory()
    try:
        rows = (
            session.connection()
            .exec_driver_sql(
                "select id, unit_name, ifnull(contact_phone, ''), ifnull(contact_person, ''), tenant_id "
                "from purchase_units where tenant_id = ? order by unit_name",
                (int(tenant_id),),
            )
            .fetchall()
        )
        return [tuple(row) for row in rows]
    finally:
        session.close()


def _plan(nodes, plan_id):
    return PlanGraph(plan_id=plan_id, intent=plan_id, nodes=nodes, risk_level="low")


def _read_node(node_id, keyword="", record_id=None, depends_on=None):
    params = {"entity": "customers"}
    if keyword:
        params["keyword"] = keyword
    if record_id is not None:
        params["id"] = record_id
    return WorkflowNode(
        node_id=node_id,
        tool_id="business_db",
        action="read",
        params=params,
        depends_on=list(depends_on or []),
    )


def _write_node(node_id, operation, payload, idempotency_key=""):
    params = {"entity": "customers", "operation": operation, "payload": payload}
    if idempotency_key:
        params["idempotency_key"] = idempotency_key
    return WorkflowNode(
        node_id=node_id, tool_id="business_db", action="write", params=params, risk="low"
    )


def _approved_write(orchestrator, actor, operation, payload, *, task_id, idempotency_key=""):
    run = orchestrator.start_run_from_plan(
        user_id=str(actor.user_id),
        message="写入客户",
        plan=_plan([_write_node("write", operation, payload, idempotency_key)], task_id),
        runtime_context=_ctx(actor, task_id=task_id, parent_task_id=task_id),
    )
    if run.status != "waiting_user":
        return run
    grant = issue_approval_grant(run, principal_id=str(actor.user_id))
    validate_approval_grant(grant["grant"], run=run, principal_id=str(actor.user_id))
    return orchestrator.continue_run(
        run.run_id,
        approved_by=str(actor.user_id),
        runtime_context=_ctx(actor, task_id=task_id, parent_task_id=task_id),
    )


def _expire_run_approval(repo, run):
    from app.application.agent_orchestrator.task_execution_repository import (
        InMemoryTaskExecutionRepository,
    )

    queue = InMemoryTaskExecutionRepository(run_repository=repo, approval_timeout_seconds=0)
    queue.enqueue_waiting_approval(run, approver=run.user_id)
    assert queue.claim("worker", lease_seconds=30) is None
    assert queue.get(run.run_id).last_error_code == "approval_timeout"
    return repo.get(run.run_id)
