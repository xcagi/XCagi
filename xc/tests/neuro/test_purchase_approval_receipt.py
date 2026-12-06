"""Two deliveries of a posted purchase produce one tenant-owned workbench request."""

import asyncio
import json
from contextlib import contextmanager
from datetime import date
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.application import approval_workspace_app_service as workspace
from app.application.workflow.approval_service import ApprovalService
from app.db.db_base import Base
from app.db.models.approval import ApprovalRequest
from app.db.models.inventory import Warehouse
from app.db.models.purchase import PurchaseInbound, PurchaseInboundEvent, Supplier
from app.db.models.tenant import Tenant
from app.db.models.user import User
from app.domain.context.current_request import owned_tenant_scope, tenant_scope
from app.domain.shared_services.purchase_event_delivery import stage_purchase_events
from app.neuro_bus.domains import finance_domain_handlers as finance
from app.neuro_bus.events.events_base import NeuroEvent


@pytest.fixture
def approval_case(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "purchase.db"))
    Base.metadata.create_all(engine)
    from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table

    ensure_ai_action_audit_table(engine)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    monkeypatch.setattr("app.db.session.get_db", database)
    monkeypatch.setattr(workspace, "get_db", database)
    monkeypatch.setattr(finance, "get_approval_service", ApprovalService)
    monkeypatch.setattr(
        "app.neuro_bus.application_neuro_bridge.neuro_notify_approval_changed", lambda *a, **k: None
    )
    with owned_tenant_scope(7), database() as db:
        db.add_all(
            [
                Tenant(id=7, code="tenant7", name="Buyer enterprise"),
                User(id=11, tenant_id=7, username="buyer", password="test"),
                Supplier(id=1, tenant_id=7, code="S", name="Supplier"),
                Warehouse(id=1, tenant_id=7, code="W", name="Warehouse"),
            ]
        )
        db.flush()
        inbound = PurchaseInbound(
            id=5,
            tenant_id=7,
            inbound_no="N",
            supplier_id=1,
            warehouse_id=1,
            inbound_date=date.today(),
            total_amount=12,
            status="completed",
        )
        db.add(inbound)
        db.flush()
        parent = NeuroEvent("inventory.auto_inbound_requested", {"applicant_id": 11})
        _, event_id = stage_purchase_events(db, inbound, {"total_amount": 12}, parent, 11)
        row = db.get(PurchaseInboundEvent, event_id)
        row.state = "dispatching"
        event = NeuroEvent.from_dict(json.loads(row.envelope), preserve_queue_identity=True)
    with tenant_scope(None):
        yield event, database
    engine.dispose()


@pytest.mark.asyncio
async def test_same_original_approval_survives_redelivery_and_reads_back_in_workspace(
    approval_case,
):
    event, database = approval_case
    bus = Mock()
    first = await finance.handle_approval_requested(event, bus=bus)
    second = await finance.handle_approval_requested(event, bus=bus)
    assert first["success"], first
    assert second["success"] and second["replayed"], second
    assert first["approval_id"] == second["approval_id"]
    assert first["plan_id"] == second["plan_id"]
    assert first["audit_id"] == second["audit_id"]
    assert first["audit_status"] == second["audit_status"] == "persisted"
    from app.domain.shared_services.ai_action_audit_service import read_ai_action

    with database() as db:
        audit = read_ai_action(db, first["audit_id"])
        assert audit["payload"]["source_event_id"] == event.metadata.event_id
        assert audit["payload"]["request_no"] == first["approval_id"]
    assert bus.publish.call_count == 1
    with owned_tenant_scope(7):
        detail = workspace.get_request_detail(first["workspace_request_id"])
        assert detail["success"] and detail["data"]["applicant_id"] == 11
        assert detail["data"]["request_no"] == first["approval_id"]
    with owned_tenant_scope(8):
        assert workspace.get_request_detail(first["workspace_request_id"]).status_code == 404
    with owned_tenant_scope(7), database() as db:
        row = db.query(ApprovalRequest).one()
        assert (row.tenant_id, row.applicant_id) == (7, 11)
        row.status = "rejected"
    terminal = await finance.handle_approval_requested(event, bus=bus)
    assert terminal["replayed"] and terminal["status"] == "rejected"
    assert bus.publish.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition",
    [
        "actor",
        "receipt",
        "unverified",
        "parent",
        "inactive",
        "tenant_inactive",
        "tenant",
        "invalid_envelope",
    ],
)
async def test_purchase_receipt_conflicts_do_not_create_an_approval(approval_case, condition):
    event, database = approval_case
    if condition == "actor":
        event.payload["applicant_id"] = 19
    elif condition == "receipt":
        with owned_tenant_scope(7), database() as db:
            db.get(PurchaseInbound, 5).total_amount = 15
    elif condition == "unverified":
        with owned_tenant_scope(7), database() as db:
            row = db.get(PurchaseInboundEvent, event.metadata.event_id)
            envelope = json.loads(row.envelope)
            envelope["payload"]["verified_applicant_id"] = None
            row.envelope = json.dumps(envelope)
        event.payload["verified_applicant_id"] = None
    elif condition == "parent":
        event.metadata.causation_id = "other-parent"
    elif condition == "tenant":
        event.payload["tenant_id"] = 8
    elif condition == "invalid_envelope":
        with owned_tenant_scope(7), database() as db:
            db.get(PurchaseInboundEvent, event.metadata.event_id).envelope = "[]"
    elif condition == "tenant_inactive":
        with owned_tenant_scope(7), database() as db:
            db.get(Tenant, 7).is_active = False
    else:
        with owned_tenant_scope(7), database() as db:
            db.get(User, 11).is_active = False
    result = await finance.handle_approval_requested(event, bus=Mock())
    assert result["reconciliation_required"] and not result["success"]
    with owned_tenant_scope(7), database() as db:
        assert db.query(ApprovalRequest).count() == 0


@pytest.mark.asyncio
async def test_unscoped_historical_request_is_not_rebooked(approval_case):
    from sqlalchemy import update

    event, database = approval_case
    original = await finance.handle_approval_requested(event, bus=Mock())
    assert original["success"]
    with database() as db:
        table = ApprovalRequest.__table__
        db.execute(
            update(table)
            .where(table.c.request_no == original["approval_id"])
            .values(
                request_no="legacy",
                tenant_id=None,
                business_data='{"plan_id":"finance-purchase_inbound-5-legacy"}',
            )
        )
    result = await finance.handle_approval_requested(event, bus=Mock())
    assert result["reconciliation_required"] and not result["success"]
    with database() as db:
        assert db.execute(ApprovalRequest.__table__.select()).one().request_no == "legacy"


@pytest.mark.asyncio
async def test_concurrent_receivers_share_one_persistent_workbench_request(approval_case):
    event, database = approval_case
    barrier = Barrier(2)
    bus = Mock()

    def receive():
        copy = NeuroEvent.from_dict(event.to_dict(), preserve_queue_identity=True)
        barrier.wait(timeout=10)
        return asyncio.run(finance.handle_approval_requested(copy, bus=bus))

    results = await asyncio.gather(asyncio.to_thread(receive), asyncio.to_thread(receive))
    assert any(result["success"] for result in results), results
    assert all(result["success"] or result["reconciliation_required"] for result in results)
    confirmed = await finance.handle_approval_requested(event, bus=bus)
    assert confirmed["success"] and confirmed["replayed"], confirmed
    with owned_tenant_scope(7), database() as db:
        row = db.query(ApprovalRequest).one()
        assert row.request_no == confirmed["approval_id"]
        assert workspace.get_request_detail(row.id)["data"]["request_no"] == row.request_no
    assert bus.publish.call_count == 1


@pytest.mark.asyncio
async def test_foreign_worker_scope_cannot_accept_the_original_request(approval_case):
    event, database = approval_case
    with owned_tenant_scope(8):
        result = await finance.handle_approval_requested(event, bus=Mock())
    assert result["reconciliation_required"] and not result["success"]
    with owned_tenant_scope(7), database() as db:
        assert db.query(ApprovalRequest).count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing_table", "insert_failure"])
async def test_failed_mandatory_audit_rolls_back_workbench_and_notification(approval_case, case):
    from sqlalchemy import text

    event, database = approval_case
    bus = Mock()
    with database() as db:
        if case == "missing_table":
            db.execute(text("DROP TABLE ai_action_audit"))
        else:
            db.execute(
                text(
                    "CREATE TRIGGER audit_fail BEFORE INSERT ON ai_action_audit BEGIN SELECT RAISE(ABORT, 'fixture'); END"
                )
            )
    result = await finance.handle_approval_requested(event, bus=bus)
    assert not result["success"] and result["reconciliation_required"]
    assert not bus.publish.called
    with owned_tenant_scope(7), database() as db:
        assert db.query(ApprovalRequest).count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["missing_id", "wrong_row", "wrong_source", "missing_row", "lost_source"]
)
async def test_historical_approval_cannot_substitute_another_audit_row(approval_case, case):
    from sqlalchemy import text

    from app.domain.shared_services.ai_action_audit_service import write_ai_action

    event, database = approval_case
    bus = Mock()
    receipt = await finance.handle_approval_requested(event, bus=bus)
    assert receipt["success"]
    with owned_tenant_scope(7), database() as db:
        row = db.query(ApprovalRequest).one()
        data = json.loads(row.business_data)
        if case == "missing_id":
            del data["submission_audit_id"]
        elif case == "wrong_row":
            data["submission_audit_id"] = write_ai_action(
                db, "11", "approval.submit_ai_workflow", {}, return_id=True
            )
        elif case == "wrong_source":
            data["submission_audit_id"] = "jsonl:1"
        elif case == "lost_source":
            db.execute(text("DROP TABLE ai_action_audit"))
        else:
            db.execute(text("DELETE FROM ai_action_audit"))
        row.business_data = json.dumps(data)
    result = await finance.handle_approval_requested(event, bus=bus)
    assert not result["success"] and result["audit_status"] == "unknown"
    assert result["audit_id"] is None and result["approval_id"] == receipt["approval_id"]
    assert result["reconciliation_required"] and bus.publish.call_count == 1
