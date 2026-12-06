"""Original inventory movement receipts use the same SQL commit as the movement."""

import json
import sqlite3

from tests.fixtures.backend_ci_isolation import set_enterprise_autonomy_level
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

import pytest
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.orm import Session

from app.db import get_host_engine
from app.db.db_base import Base
from app.db.models import (
    AgentRunRecord,
    AgentTaskRecord,
    InventoryLedger,
    InventoryTransaction,
    NeuroEventLog,
    Product,
    PurchaseOrder,
    Tenant,
    Warehouse,
)
from app.domain.context.current_request import tenant_scope
from app.domain.shared_services.inventory_service import InventoryService
from app.infrastructure import enterprise_cognition_events as events
from app.request_active_mod_ctx import reset_request_active_mod_id, set_request_active_mod_id


@pytest.fixture
def observer(monkeypatch):
    # Fault injection only: a stopped bus neither accepts an event nor starts tasks.
    refused = []

    def offline(event_type, payload, domain):
        refused.append((event_type, payload, domain))
        return False

    monkeypatch.setattr("app.neuro_bus.application_neuro_bridge.publish_neuro_event", offline)
    events.install_source_observer()
    yield refused
    for name, handler in (
        ("before_commit", events._record_inventory_sources),
        ("after_flush", events._capture),
        ("after_flush_postexec", events._finalize_file_observations),
        ("after_commit", events._committed),
        ("after_soft_rollback", events._rolled_back),
    ):
        if event.contains(Session, name, handler):
            event.remove(Session, name, handler)


@pytest.fixture
def store(monkeypatch):
    def open_store(path, *, with_log=True):
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
        engine = get_host_engine()
        tables = [
            t for t in Base.metadata.tables.values() if with_log or t is not NeuroEventLog.__table__
        ]
        Base.metadata.create_all(engine, tables=tables)
        for tenant in (21, 22):
            with tenant_scope(tenant), Session(engine) as db, db.begin():
                db.add(Tenant(id=tenant, code=f"T-{tenant}", name="receipt exercise"))
                db.add(Product(id=tenant, tenant_id=tenant, name="item", min_stock=7, max_stock=20))
                db.add(Warehouse(id=tenant, tenant_id=tenant, code=f"W-{tenant}", name="warehouse"))
        return engine

    return open_store


def receive(db, tenant, quantity):
    result = InventoryService().inventory_in(
        tenant, tenant, quantity, session=db, remark="private-business-note"
    )
    assert result["success"], result
    db.flush()
    return db.scalar(select(InventoryTransaction.id).order_by(InventoryTransaction.id.desc()))


def receipts(db):
    return db.scalars(
        select(NeuroEventLog)
        .where(
            NeuroEventLog.event_type == "enterprise.entity_changed",
            NeuroEventLog.source == "inventory_transactions",
        )
        .order_by(NeuroEventLog.id)
    ).all()


def test_committed_movements_keep_original_scoped_sources_after_restart(tmp_path, observer, store):
    path = tmp_path / "stock.sqlite"
    engine = store(path)
    for tenant in (21, 22):
        mod = set_request_active_mod_id("stock-review" if tenant == 22 else "")
        try:
            with tenant_scope(tenant), Session(engine) as db, db.begin():
                transaction_id = receive(db, tenant, 10)
                db.flush()
                assert all(r.correlation_id != str(transaction_id) for r in receipts(db))
        finally:
            reset_request_active_mod_id(mod)
        assert observer[-1][0] == "enterprise.entity_changed"
        assert observer[-1][1]["entity_id"] == str(transaction_id)
    engine.dispose()
    reopened = create_engine(f"sqlite:///{path}")
    with Session(reopened) as db:
        rows = receipts(db)
        assert len(rows) == 2
        for row, sent, tenant in zip(rows, observer, (21, 22), strict=True):
            payload = json.loads(row.payload)
            assert row.side_effect == "source_transaction_recorded"
            assert row.id == sent[1]["event_log_id"]
            assert (payload["tenant_id"], payload["mod_id"]) == (
                tenant,
                "stock-review" if tenant == 22 else "",
            )
            assert payload["entity_id"] == row.correlation_id
            assert payload["source_table"] == "inventory_transactions"
            with tenant_scope(tenant):
                original = db.get(InventoryTransaction, int(row.correlation_id))
                assert original.tenant_id == tenant and original.after_quantity == 10
            assert len(payload["changes"]) == 1 and payload["changes"][0]["operation"] == "created"
            assert "private-business-note" not in row.payload
        assert all(
            db.scalar(select(func.count()).select_from(m)) == 0
            for m in (AgentTaskRecord, AgentRunRecord, PurchaseOrder)
        )
    reopened.dispose()


def test_rollback_savepoints_and_uncommitted_removal_have_no_source_receipts(
    tmp_path, observer, store
):
    engine = store(tmp_path / "rollbacks.sqlite")
    with tenant_scope(21), Session(engine) as db:
        receive(db, 21, 10)
        db.rollback()
        with db.begin():
            keep = receive(db, 21, 5)
            inner = db.begin_nested()
            receive(db, 21, 4)
            inner.rollback()
            with db.begin_nested():
                remove = receive(db, 21, 2)
                db.delete(db.get(InventoryTransaction, remove))
                db.flush()
        db.expire_all()
        assert [r.correlation_id for r in receipts(db)] == [str(keep)]
        receive(db, 21, 3)
        with db.begin_nested():
            receive(db, 21, 1)
        db.rollback()
        assert [r.correlation_id for r in receipts(db)] == [str(keep)]
        assert db.scalar(select(func.count()).select_from(InventoryTransaction)) == 1
    engine.dispose()


def test_source_without_observation_table_keeps_inventory_compatible(tmp_path, observer, store):
    engine = store(tmp_path / "business-only.sqlite", with_log=False)
    with tenant_scope(21), Session(engine) as db, db.begin():
        receive(db, 21, 10)
    with tenant_scope(21), Session(engine) as db:
        assert db.scalar(select(InventoryLedger.quantity)) == 10
        assert not inspect(db.connection()).has_table("neuro_event_log")
    assert "event_log_id" not in observer[-1][1]
    engine.dispose()


def test_source_archive_insert_denied_preserves_business_commit(tmp_path, observer, store, caplog):
    engine = store(tmp_path / "restricted.sqlite")
    with tenant_scope(21), engine.connect() as connection, Session(connection) as db:
        raw = connection.connection.driver_connection

        def permissions(operation, table, column, database, trigger):
            if operation == sqlite3.SQLITE_INSERT and table == "neuro_event_log":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        raw.set_authorizer(permissions)
        try:
            receive(db, 21, 5)
            db.commit()
        finally:
            raw.set_authorizer(None)
    with tenant_scope(21), Session(engine) as db:
        assert db.scalar(select(InventoryLedger.quantity)) == 5
        assert receipts(db) == []
    assert "source receipt write denied" in caplog.text
    assert "event_log_id" not in observer[-1][1]
    engine.dispose()


def test_first_savepoint_release_and_outer_rollback_persist_no_inventory_or_receipt(
    tmp_path, observer, store
):
    engine = store(tmp_path / "first-savepoint.sqlite")
    with tenant_scope(21), Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(InventoryTransaction)) == 0
        with db.begin_nested():
            receive(db, 21, 10)
        db.rollback()
    with tenant_scope(21), Session(engine) as db:
        assert receipts(db) == []
        assert db.scalar(select(func.count()).select_from(InventoryTransaction)) == 0
        assert db.scalar(select(func.count()).select_from(InventoryLedger)) == 0
    engine.dispose()


@pytest.mark.parametrize("remove", [False, True])
def test_retry_after_late_commit_veto_cannot_duplicate_or_orphan_a_receipt(
    tmp_path, observer, store, remove
):
    engine = store(tmp_path / "retry.sqlite")
    with tenant_scope(21), Session(engine) as db:
        movement_id = receive(db, 21, 10)

        def veto(session):
            raise RuntimeError("controlled late commit veto")

        event.listen(db, "before_commit", veto)
        try:
            with pytest.raises(RuntimeError, match="late commit veto"):
                db.commit()
        finally:
            event.remove(db, "before_commit", veto)
        if remove:
            db.delete(db.get(InventoryTransaction, movement_id))
        db.commit()
    with Session(engine) as db:
        rows = receipts(db)
        assert [r.correlation_id for r in rows] == ([] if remove else [str(movement_id)])
        assert len(observer) == 1
        assert observer[0][1].get("event_log_id") == (None if remove else rows[0].id)
    engine.dispose()


def test_postgresql_source_receipt_and_stock_share_the_outer_commit(observer):
    import os
    from uuid import uuid4

    from sqlalchemy import text

    url = os.environ.get("XCAGI_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires the dedicated PostgreSQL test service")

    schema = "stock_source_" + uuid4().hex
    admin = create_engine(url)
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema}"})
    try:
        with admin.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{schema}"'))
        Base.metadata.create_all(engine)
        with tenant_scope(21), Session(engine) as db:
            db.add(Tenant(id=21, code="T-21", name="bounded"))
            db.commit()
            db.add_all(
                [
                    Product(id=21, tenant_id=21, name="item"),
                    Warehouse(id=21, tenant_id=21, name="warehouse", code="W-21"),
                ]
            )
            db.commit()
            original = receive(db, 21, 10)
            db.commit()
            with db.begin_nested():
                receive(db, 21, 3)
            db.rollback()
        with tenant_scope(21), Session(engine) as db:
            (row,) = receipts(db)
            assert row.correlation_id == str(original)
            assert row.id == observer[0][1]["event_log_id"]
            assert db.scalar(select(InventoryLedger.quantity)) == 10
            assert db.scalar(select(func.count()).select_from(InventoryTransaction)) == 1
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_registered_review_reads_committed_movement_and_current_cross_warehouse_stock(
    trusted_actor, observer
):
    from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool

    actor = trusted_actor(role="admin")
    other = trusted_actor(role="admin", tenant_id=8)
    tenant = actor.tenant_id
    with tenant_scope(tenant), actor.factory.begin() as db:
        db.add(Product(id=21, name="review", min_stock=7, max_stock=20, is_active=1))
        db.add(Product(id=22, name="other shortage", min_stock=7, max_stock=20, is_active=1))
        db.add_all([Warehouse(id=i, code=f"W-{i}", name="warehouse") for i in (21, 22)])
    service = InventoryService()

    def movement(method, warehouse, quantity):
        with tenant_scope(tenant):
            result = method(21, warehouse, quantity)
            assert result["success"], result
        with tenant_scope(tenant), actor.factory() as db:
            row = receipts(db)[-1]
            return row.id, int(row.correlation_id)

    def review(receipt_id, context=actor.context, **extra):
        with tenant_scope(int(context["tenant_id"]) if context else tenant):
            return execute_registered_workflow_tool(
                "inventory",
                "replenishment_suggest",
                {"source_event_log_id": receipt_id, "_runtime_context": context, **extra},
            )

    movement(service.inventory_in, 21, 10)
    movement(service.inventory_in, 22, 4)
    above, _ = movement(service.inventory_out, 21, 5)
    positive = review(above)
    assert positive["success"], positive
    assert positive["data"] == []
    low, transaction_id = movement(service.inventory_out, 22, 4)
    first = review(low)
    assert first["success"], first
    assert first["source"] == {"event_log_id": low, "transaction_id": transaction_id}
    assert [
        (r["product_id"], r["current_quantity"], r["suggest_quantity"]) for r in first["data"]
    ] == [(21, 5, 15)]
    assert review(low) == first
    assert not review(low, other.context)["success"]
    assert not review(low, {})["success"]
    assert not review(low, threshold=500)["success"]
    assert not review(low + 10000)["success"]
    with tenant_scope(tenant), actor.factory() as db:
        assert service.inventory_in(21, 21, 10, session=db)["success"]
        db.rollback()
        assert len(receipts(db)) == 4
        assert all(
            db.scalar(select(func.count()).select_from(model)) == 0
            for model in (AgentTaskRecord, AgentRunRecord, PurchaseOrder)
        )
    movement(service.inventory_in, 21, 2)
    assert review(low)["data"] == []
    with tenant_scope(tenant), actor.factory.begin() as db:
        db.get(InventoryTransaction, transaction_id).product_id = 22
    assert review(low) == {"success": False, "error_code": "inventory_source_unavailable"}


def test_appointed_employee_receives_one_waiting_task_and_revocation_blocks_read(
    trusted_actor, observer, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.application.enterprise_cognition.projection import consume_entity_event
    from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool
    from app.db.models import User
    from app.db.models.ai_employee import AiEmployeeProfile
    from app.fastapi_routes.inventory import router
    from app.neuro_bus.events.events_base import NeuroEvent

    owner = trusted_actor(
        user_id=17,
        tenant_id=7,
        permissions=["tool.inventory.query_transactions", "tool.inventory.replenishment_suggest"],
    )
    outsider = trusted_actor(user_id=19, tenant_id=7)
    with owner.factory.begin() as db:
        db.add(Tenant(id=7, code="inv-duty", owner_user_id=17, plan_id="saas-permanent-standard"))
        db.add(
            User(
                id=185,
                username="ai-employee:stock-reviewer",
                password="!",
                role="ai_employee",
                is_active=True,
            )
        )
        db.add(AiEmployeeProfile(employee_id="stock-reviewer", user_id=185, owner_user_id=17))
    with tenant_scope(7), owner.factory.begin() as db:
        db.add(Product(id=21, name="review", min_stock=7, max_stock=20, is_active=1))
        db.add(Warehouse(id=21, name="warehouse", code="W"))
    repository = SQLAlchemyAgentRunRepository(session_factory=owner.factory, auto_create=False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    set_enterprise_autonomy_level(owner, 3)
    api = FastAPI()
    api.include_router(router)
    client = TestClient(api)
    path = "/api/inventory/replenishment-review-duty"
    grant = {"employee_id": "stock-reviewer", "review_limit": 1}
    assert client.put(path, json=grant, headers=outsider.headers).status_code == 403
    assert (
        client.put(path, json={**grant, "employee_id": "other"}, headers=owner.headers).status_code
        == 403
    )

    def deliver():
        name, payload, domain = observer[-1]
        assert consume_entity_event(NeuroEvent(name, payload).with_domain(domain))

    with tenant_scope(7):
        assert InventoryService().inventory_in(21, 21, 10)["success"]
        deliver()
    granted = client.put(path, json=grant, headers=owner.headers)
    assert granted.status_code == 200, granted.text
    duty = granted.json()["duty"]
    assert duty["model_token_budget"] == duty["purchase_budget"] == 0
    with tenant_scope(7):
        assert InventoryService().inventory_out(21, 21, 5)["success"]
        last = observer[-1]
        deliver()
        with owner.factory() as db:
            assert db.query(AgentTaskRecord).count() == 0
        set_enterprise_autonomy_level(owner, 4)
        # With current authorization the same source may produce one review-only task.
        name, payload, domain = last
        from app.application.employee_runtime.inventory_review import replay_inventory_reviews

        replay_inventory_reviews()
        replay_inventory_reviews()
        consume_entity_event(NeuroEvent(name, payload).with_domain(domain))
    with owner.factory() as db:
        assert db.query(AgentTaskRecord).count() == db.query(AgentRunRecord).count() == 1
        identifier = db.query(AgentRunRecord.run_id).scalar()
        assert db.query(PurchaseOrder).count() == 0
    run = repository.get(identifier)
    assert (
        run.status == "waiting_user"
        and run.steps[0].status == "waiting_user"
        and not run.tool_calls
    )
    context = run.metadata["runtime_context"]
    assert context["employee_id"] == "stock-reviewer"
    assert context["_inventory_review_duty"]["life_id"] == duty["life_id"]
    with tenant_scope(7):
        before_revoke = execute_registered_workflow_tool(
            "inventory",
            "replenishment_suggest",
            {"source_event_log_id": payload["event_log_id"], "_runtime_context": context},
        )
        assert before_revoke["success"] and before_revoke["data"][0]["suggest_quantity"] == 15
    set_enterprise_autonomy_level(owner, 3)
    with tenant_scope(7):
        denied = execute_registered_workflow_tool(
            "inventory",
            "replenishment_suggest",
            {"source_event_log_id": payload["event_log_id"], "_runtime_context": context},
        )
        assert denied == {"success": False, "error_code": "inventory_source_access_denied"}
    set_enterprise_autonomy_level(owner, 4)
    assert (
        client.put(path, json=grant, headers=owner.headers).json()["duty"]["generation"]
        == duty["generation"]
    )
    assert client.get(path, headers=owner.headers).json()["duty"]["reviews_admitted"] == 1
    assert (
        client.put(
            path,
            headers=owner.headers,
            json={**grant, "review_limit": 0, "previous_generation": duty["generation"]},
        ).status_code
        == 200
    )
    with tenant_scope(7):
        after = execute_registered_workflow_tool(
            "inventory",
            "replenishment_suggest",
            {"source_event_log_id": payload["event_log_id"], "_runtime_context": context},
        )
        assert not after["success"], after

    # A fresh appointment also runs directly from the ordinary stock-out writer
    # through the host bus's registered consumer, without an explicit user query.
    import asyncio
    from app.application.enterprise_cognition.projection import register_enterprise_subscriptions
    from app.mod_sdk.neuro_bus_runtime import publish_host_neuro_event
    from app.neuro_bus.bus import NeuroBus

    revoked = client.get(path, headers=owner.headers).json()["duty"]
    fresh = client.put(
        path, headers=owner.headers, json={**grant, "previous_generation": revoked["generation"]}
    )
    assert fresh.status_code == 200, fresh.text

    async def run_live():
        bus = NeuroBus()
        monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: bus)
        monkeypatch.setattr(
            "app.neuro_bus.application_neuro_bridge.publish_neuro_event", publish_host_neuro_event
        )
        register_enterprise_subscriptions(bus)
        await bus.start()
        try:
            with tenant_scope(7):
                assert InventoryService().inventory_out(21, 21, 1)["success"]
            async with asyncio.timeout(8):
                while True:
                    with owner.factory() as db:
                        if db.query(AgentTaskRecord).count() == 2:
                            assert db.query(AgentRunRecord).count() == 2
                            assert db.query(PurchaseOrder).count() == 0
                            break
                    await asyncio.sleep(0.03)
        finally:
            await bus.stop()

    asyncio.run(run_live())
