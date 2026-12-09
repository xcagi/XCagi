"""A signed ordinary write and its original workspace approval commit together."""

import json

import pytest
from sqlalchemy import select

from app.application.agent_orchestrator.approval_grant import (
    ApprovalGrantError,
    issue_approval_grant,
)
from app.application.agent_orchestrator.approval_transaction import (
    ApprovalGrantStorageError,
    approve_and_enqueue,
)
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.tools.registered_capabilities import execute_registered_capability
from app.db.models import Tenant
from app.db.models.agent_approval import AgentApprovalConsumption
from app.db.models.approval import ApprovalRecord, ApprovalRequest
from app.db.models.purchase_unit import PurchaseUnit
from app.db.models.user import User
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def registered_write(trusted_actor, local_tools, monkeypatch, tmp_path):
    actor = trusted_actor(user_id=71, role="admin")
    with actor.factory.begin() as db:
        db.add(Tenant(id=7, code="ordinary-owner", owner_user_id=actor.user_id, is_active=True))
    runs = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setattr("app.db.SessionLocal", actor.factory)
    monkeypatch.setattr("app.db.session.SessionLocal", actor.factory)
    monkeypatch.setattr("app.application.customer_app_service.get_customers_session", actor.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: runs
    )
    context = {**actor.context, "chat_approval_mode": "full", "idempotency_key": "customer-1804"}
    args = {"tool_id": "customers", "action": "create", "params": {"unit_name": "Synthetic-1804"}}

    def submit():
        return json.loads(execute_registered_capability(args, runtime_context=context))

    with tenant_scope(actor.tenant_id):
        receipt = submit()
        run = runs.get(receipt["run_id"])
        assert run.status == "waiting_user" and submit()["run_id"] == run.run_id
        grant = issue_approval_grant(run, principal_id=str(actor.user_id))
        assert grant

        def approve():
            return approve_and_enqueue(
                runs,
                queue,
                run_id=run.run_id,
                token=grant["grant"],
                principal_id=str(actor.user_id),
                runtime_context=actor.context,
                authenticated_actor_binding=actor.principal.actor_authorization,
            )

        yield actor, runs, queue, run, submit, approve


def test_signed_customer_write_settles_one_approval_and_one_business_write(registered_write):
    actor, runs, queue, run, submit, approve = registered_write
    assert approve().status == "queued"
    with actor.factory() as db:
        request = db.scalars(select(ApprovalRequest)).one()
        record = db.scalars(select(ApprovalRecord).where(ApprovalRecord.action == "approve")).one()
        assert (request.status, request.approved_by, record.request_id) == (
            "approved",
            actor.user_id,
            request.id,
        )
        assert (
            json.loads(request.business_data)["agent_execution_claim"]["agent_run_id"] == run.run_id
        )
        assert db.scalars(select(PurchaseUnit)).first() is None
    worker = AgentTaskDispatcher(run_repository=runs, execution_repository=queue)
    claim = queue.claim(worker.instance_id, run_id=run.run_id, lease_seconds=120)
    assert claim
    worker._execute_claim(claim, worker.instance_id)
    final = runs.get(run.run_id)
    assert final.status == "completed" and len(final.tool_calls) == 1
    assert submit()["run_id"] == run.run_id
    with pytest.raises(ApprovalGrantError):
        approve()
    with actor.factory() as db:
        customer = db.scalars(select(PurchaseUnit)).one()
        assert (customer.tenant_id, customer.unit_name) == (actor.tenant_id, "Synthetic-1804")
        assert db.scalars(select(AgentApprovalConsumption)).one().run_id == run.run_id


@pytest.mark.parametrize("fault", ["rejected", "changed", "cross_tenant", "revoked", "queue"])
def test_invalid_or_failed_decision_preserves_original_workspace_state(
    registered_write, monkeypatch, fault
):
    from sqlalchemy.exc import OperationalError

    actor, runs, queue, run, _, approve = registered_write
    with actor.factory.begin() as db:
        row = db.scalars(select(ApprovalRequest)).one()
        if fault == "cross_tenant":
            row.tenant_id = actor.tenant_id + 1
        if fault == "revoked":
            db.get(User, actor.user_id).is_active = False
        if fault == "rejected":
            row.status = "rejected"
        if fault == "changed":
            data = json.loads(row.business_data)
            data["params"] = {"unit_name": "changed"}
            row.business_data = json.dumps(data)
    if fault == "queue":

        def fail(*args, **kwargs):
            raise OperationalError("synthetic queue failure", {}, RuntimeError("unavailable"))

        monkeypatch.setattr(queue, "enqueue_in_session", fail)
    with pytest.raises((ApprovalGrantError, ApprovalGrantStorageError)):
        approve()
    observed_tenant = actor.tenant_id + 1 if fault == "cross_tenant" else actor.tenant_id
    with tenant_scope(observed_tenant), actor.factory() as db:
        row = db.scalars(select(ApprovalRequest)).one()
        assert row.status == ("rejected" if fault == "rejected" else "pending")
        assert "agent_execution_claim" not in json.loads(row.business_data)
        assert (
            db.scalars(select(ApprovalRecord).where(ApprovalRecord.action == "approve")).first()
            is None
        )
        assert db.scalars(select(AgentApprovalConsumption)).first() is None
        assert db.scalars(select(PurchaseUnit)).first() is None
    assert runs.get(run.run_id).status == "waiting_user"
