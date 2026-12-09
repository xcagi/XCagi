"""Original ORM and background report consumers share the original currency contract."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.application import monthly_report_scheduler as reports
from app.db import Base
from app.db import session as sessions
from app.db.models import PurchaseInbound
from app.db.models.approval import ApprovalFlow, ApprovalRequest
from app.db.models.finance import FinancialTransaction
from app.db.models.inventory import Warehouse
from app.db.models.purchase import Supplier
from app.db.models.user import User
from app.infrastructure.tenant_scope import current_tenant_id, owned_tenant_scope, tenant_scope
from app.neuro_bus import bus as bus_module
from app.neuro_bus.domains import report_domain_handlers
from app.neuro_bus.event_store import EventStore, EventStoreMode
from app.neuro_bus.events.events_base import NeuroEvent
from tests.fixtures.task_admission import admission_sessions as admission_sessions


@pytest.fixture
def report_database(admission_sessions, monkeypatch):
    engine = admission_sessions.kw["bind"]
    tables = {model.__table__ for model in (PurchaseInbound, ApprovalRequest, FinancialTransaction)}
    while (
        dependencies := {key.column.table for table in tables for key in table.foreign_keys}
        - tables
    ):
        tables.update(dependencies)
    Base.metadata.create_all(engine, tables=list(tables))
    with engine.begin() as db:
        db.execute(
            User.__table__.insert(), {"id": 1, "username": "synthetic", "password": "unused"}
        )
        db.execute(
            Supplier.__table__.insert(), {"id": 1, "code": "test", "name": "test", "tenant_id": 7}
        )
        db.execute(
            Warehouse.__table__.insert(), {"id": 1, "code": "test", "name": "test", "tenant_id": 7}
        )
        db.execute(
            ApprovalFlow.__table__.insert(), {"id": 1, "flow_key": "test", "flow_name": "test"}
        )
        transactions = [
            (7, "receipt", "CNY", "10.10", datetime(2026, 12, 1)),
            (7, "receipt", "CNY", "0.20", datetime(2026, 12, 31, 23, 59, 59, 999999)),
            (7, "receipt", "USD", "10.10", datetime(2026, 12, 15)),
            (7, "payment", "USD", "0.30", datetime(2026, 12, 15)),
            (8, "receipt", "EUR", "999.00", datetime(2026, 12, 15)),
            (7, "receipt", "EUR", "888.00", datetime(2026, 11, 30, 23, 59, 59, 999999)),
            (7, "receipt", "EUR", "777.00", datetime(2027, 1, 1)),
            (9, "receipt", " ", "1.00", datetime(2026, 12, 15)),
        ]
        db.execute(
            FinancialTransaction.__table__.insert(),
            [
                {
                    "tenant_id": tenant,
                    "transaction_type": kind,
                    "currency": currency,
                    "amount": Decimal(amount),
                    "transaction_date": when,
                }
                for tenant, kind, currency, amount, when in transactions
            ],
        )
        db.execute(
            PurchaseInbound.__table__.insert(),
            [
                {
                    "inbound_no": str(index),
                    "supplier_id": 1,
                    "warehouse_id": 1,
                    "tenant_id": tenant,
                    "inbound_date": when,
                    "status": status,
                    "total_amount": Decimal(amount),
                }
                for index, (tenant, when, status, amount) in enumerate(
                    [
                        (7, date(2026, 12, 1), "approved", "3.50"),
                        (7, date(2026, 12, 31), "draft", "2.50"),
                        (8, date(2026, 12, 15), "approved", "900.00"),
                        (7, date(2027, 1, 1), "draft", "800.00"),
                    ]
                )
            ],
        )
        db.execute(
            ApprovalRequest.__table__.insert(),
            [
                {
                    "request_no": str(index),
                    "flow_id": 1,
                    "applicant_id": 1,
                    "business_type": "test",
                    "title": "synthetic",
                    "tenant_id": tenant,
                    "created_at": when,
                    "submitted_at": when,
                    "status": status,
                }
                for index, (tenant, when, status) in enumerate(
                    [
                        (7, datetime(2026, 12, 1), "approved"),
                        (7, datetime(2026, 12, 31, 23, 59, 59, 999999), "rejected"),
                        (7, datetime(2026, 12, 15), "pending"),
                        (8, datetime(2026, 12, 15), "approved"),
                        (7, datetime(2027, 1, 1), "approved"),
                    ]
                )
            ],
        )
    monkeypatch.setattr(sessions, "SessionLocal", admission_sessions)

    def original_rows():
        with engine.connect() as db:
            return {
                model.__tablename__: db.execute(select(model.__table__).order_by(model.id)).all()
                for model in (FinancialTransaction, PurchaseInbound, ApprovalRequest)
            }

    before = original_rows()
    with tenant_scope(None):
        yield admission_sessions
    assert original_rows() == before


def test_monthly_orm_uses_existing_owned_tenant(report_database):
    assert current_tenant_id() is None
    with owned_tenant_scope(7):
        result = reports.generate_monthly_finance_summary(7, 2026, 12)
    assert result["success"] is True
    summary = result["summary"]
    assert summary["total_transaction_count"] == 4
    assert summary["total_transaction_amount"] is None
    assert summary["transaction_currency"] is None
    assert {
        key: (value["count"], value["amount"])
        for key, value in summary["by_transaction_currency"].items()
    } == {
        "CNY": (2, 10.3),
        "USD": (2, 10.4),
    }
    assert summary["by_transaction_type"]["receipt"] == {
        "count": 3,
        "amount": None,
        "currency": None,
    }
    assert summary["by_transaction_type"]["payment"] == {
        "count": 1,
        "amount": 0.3,
        "currency": "USD",
    }
    assert summary["total_inbound_count"] == 2
    assert summary["total_inbound_amount"] == 6.0
    assert summary["total_approval_count"] == 3
    assert summary["total_approved_count"] == summary["total_rejected_count"] == 1
    assert current_tenant_id() is None


def test_monthly_background_does_not_override_owned_tenant(report_database):
    with owned_tenant_scope(7):
        result = reports.generate_monthly_finance_summary(8, 2026, 12)
        assert result["success"] is False
        assert result["error_code"] == "monthly_report_scope_mismatch"
        assert result["summary"]["total_transaction_count"] == 0
        assert (
            reports.generate_monthly_finance_summary(None, 2026, 12)["summary"][
                "total_transaction_count"
            ]
            == 4
        )
        assert current_tenant_id() == 7


def test_monthly_scope_is_restored_after_success_and_failure(report_database):
    result = reports.generate_monthly_finance_summary(None, 2026, 12)
    assert result["success"] is False
    assert result["error_code"] == "monthly_report_scope_required"
    assert result["summary"]["total_transaction_count"] == 0
    with tenant_scope(8):
        foreign = reports.generate_monthly_finance_summary(7, 2026, 12)
        assert foreign["success"] is False
        assert foreign["error_code"] == "monthly_report_scope_mismatch"
        assert current_tenant_id() == 8
        with owned_tenant_scope(9):
            invalid = reports.generate_monthly_finance_summary(9, 2026, 12)
            assert invalid["success"] is False
            assert "缺少币种" in invalid["error"]
        assert current_tenant_id() == 8
        current = reports.generate_monthly_finance_summary(None, 2026, 12)
        assert current["summary"]["transaction_currency"] == "EUR"
        assert current["summary"]["total_transaction_amount"] == 999.0
    assert current_tenant_id() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["handler", "celery_inline"])
async def test_monthly_consumers_inside_existing_owned_scope(
    report_database, monkeypatch, tmp_path, entry
):
    """Validate original consumer output in a supplied host scope, not worker authorization."""
    for flag in ("REDIS_PUBSUB", "TRACE", "SLA_LOG", "RETRY", "CIRCUIT", "DLQ_AUTO"):
        monkeypatch.setenv(f"XCAGI_NEURO_BUS_{flag}", "0")
    monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_TRANSPORT", "")
    bus = bus_module.NeuroBus()
    monkeypatch.setattr(bus_module, "_neuro_bus", bus)
    assert report_domain_handlers.generate_monthly_finance_summary is None
    report_domain_handlers.register_report_domain_handlers(bus)
    report_domain_handlers.register_report_domain_handlers(bus)
    assert len(bus._handlers["report.monthly_summary_requested"]) == 1
    delivered = asyncio.Queue()
    storage_path = str(tmp_path / "report-events.db")
    store = EventStore(mode=EventStoreMode.SQLITE, storage_path=storage_path)

    async def receive(event):
        # The harness observes the original published event, using the public
        # durable codec. There is no dedicated production monthly-result subscriber.
        store_id = store.append(event)
        await delivered.put((event, store_id))

    for kind in ("generated", "failed"):
        bus.subscribe(f"report.monthly_summary_{kind}", receive)
    await bus.start()
    seen = []
    try:
        for tenant, year, month, count, amount, currency in (
            (7, 2026, 12, 4, None, None),
            (8, 2026, 12, 1, 999.0, "EUR"),
            (7, 2026, 10, 0, 0.0, None),
            (7, 2027, 1, 1, 777.0, "EUR"),
            (9, 2026, 12, None, None, None),
        ):
            args = {"tenant_id": tenant, "year": year, "month": month}
            source = None
            returned = None
            with owned_tenant_scope(tenant):
                if entry == "handler":
                    source = NeuroEvent(event_type="report.monthly_summary_requested", payload=args)
                    await report_domain_handlers.handle_monthly_summary_requested(source, bus=bus)
                else:
                    task = reports._monthly_finance_summary_task.apply(kwargs=args, throw=True)
                    returned = task.get(disable_sync_subtasks=False)
                    assert task.successful()
            event, store_id = await asyncio.wait_for(delivered.get(), 5)
            payload = event.payload
            assert {key: payload[key] for key in args} == args
            assert payload["source"] == (
                "MonthlyReportScheduler" if entry == "celery_inline" else "ReportServiceDomain"
            )
            result = payload["result"] if entry == "celery_inline" else payload
            if source is not None:
                assert event.metadata.causation_id == source.metadata.event_id
                assert event.metadata.correlation_id == source.metadata.correlation_id
            else:
                assert returned == result
                assert result["success"] is (count is not None)
            if count is None:
                assert event.event_type == "report.monthly_summary_failed"
                assert "缺少币种" in result["error"]
            else:
                assert event.event_type == "report.monthly_summary_generated"
                summary = result["summary"]
                assert summary["total_transaction_count"] == count
                assert summary["total_transaction_amount"] == amount
                assert summary["transaction_currency"] == currency
                if count == 4:
                    assert {
                        key: value["amount"]
                        for key, value in summary["by_transaction_currency"].items()
                    } == {"CNY": 10.3, "USD": 10.4}
                    assert summary["by_transaction_type"]["receipt"]["amount"] is None
                if count == 0:
                    assert summary["by_transaction_currency"] == {}
                assert result["period"]["tenant_id"] == tenant
                assert result["period"]["month"] == month
            restored = store.get(store_id).event
            assert json.loads(restored.to_json()) == json.loads(event.to_json())
            seen.append((store_id, json.loads(event.to_json())))
            assert current_tenant_id() is None
        assert delivered.empty()
        assert bus.get_stats()["errors"] == 0
    finally:
        await bus.stop()
        store.close()
    reopened = EventStore(mode=EventStoreMode.SQLITE, storage_path=storage_path)
    try:
        assert len(list(reopened.get_all())) == len(seen) == 5
        for store_id, original in seen:
            assert json.loads(reopened.get(store_id).event.to_json()) == original
    finally:
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["direct", "neurobus", "celery"])
async def test_untrusted_background_tenant_cannot_create_scope(report_database, monkeypatch, entry):
    """A real queue/worker has no granted tenant; payload/source/headers are not authority."""
    from celery.contrib.testing.worker import start_worker
    from sqlalchemy import event as sql_events

    queries = []

    def record_query(_conn, _cursor, statement, _params, _context, _many):
        queries.append(statement)

    engine = report_database.kw["bind"]
    sql_events.listen(engine, "before_cursor_execute", record_query)
    try:
        if entry == "direct":
            result = reports.generate_monthly_finance_summary(7, 2026, 12)
        else:
            monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_TRANSPORT", "")
            monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_PUBSUB", "0")
            bus = bus_module.NeuroBus()
            monkeypatch.setattr(bus_module, "_neuro_bus", bus)
            report_domain_handlers.register_report_domain_handlers(bus)
            received = asyncio.Queue()

            async def receive(event):
                await received.put(event)

            for kind in ("generated", "failed"):
                bus.subscribe(f"report.monthly_summary_{kind}", receive)
            await bus.start()
            try:
                args = {"tenant_id": 7, "year": 2026, "month": 12}
                if entry == "neurobus":
                    source = NeuroEvent(
                        event_type="report.monthly_summary_requested",
                        payload={**args, "approved": True, "session_id": "forged"},
                    ).with_source("MonthlyReportScheduler")
                    assert bus.publish(source)
                    event = await asyncio.wait_for(received.get(), 5)
                    assert event.payload["stage"] == "business"
                    result = event.payload
                else:
                    queue = "rejected-monthly-" + uuid4().hex
                    app = reports.celery_app
                    assert app.conf.broker_url == "memory://"
                    assert app.conf.result_backend == "cache+memory://"
                    monkeypatch.setattr(app.conf, "task_always_eager", False)
                    with start_worker(
                        app,
                        pool="solo",
                        queues=[queue],
                        perform_ping_check=False,
                        shutdown_timeout=10,
                    ):
                        submitted = reports._monthly_finance_summary_task.apply_async(
                            kwargs=args,
                            queue=queue,
                            headers={"tenant_id": 7, "approved": True},
                        )
                        result = await asyncio.to_thread(
                            submitted.get,
                            timeout=5,
                            disable_sync_subtasks=False,
                        )
                        assert submitted.successful()
                        event = await asyncio.wait_for(received.get(), 5)
                        assert event.payload["result"] == result
                assert event.event_type == "report.monthly_summary_failed"
                assert received.empty()
            finally:
                await bus.stop()
        assert "缺少已授权企业范围" in result["error"]
        if entry != "neurobus":
            assert result["success"] is False
            assert result["error_code"] == "monthly_report_scope_required"
        assert result.get("summary", {}).get("total_transaction_count", 0) == 0
        assert result.get("summary", {}).get("by_transaction_currency", {}) == {}
        assert not queries
        assert current_tenant_id() is None
    finally:
        sql_events.remove(engine, "before_cursor_execute", record_query)
