"""Load-bearing guard: the NeuroBus write spine must stay wired.

The bus is only "insurance" while its handlers are actually subscribed. These
assertions fail CI if the shipment command handlers or the durable
application-event consumers are silently un-registered — the failure mode that
let production loops stall unnoticed. Pairs with the event-primary fail-safe in
``shipment_event_primary.py`` (reject unqueued writes when the bus is down).
"""

from __future__ import annotations

import pytest

from app.neuro_bus.bus import NeuroBus


def _fresh_bus_with_core_wiring() -> NeuroBus:
    from app.neuro_bus.domains.application_event_consumers import (
        register_application_event_consumers,
    )
    from app.neuro_bus.domains.shipment_domain_handlers import (
        register_shipment_domain_handlers,
    )

    bus = NeuroBus()
    register_shipment_domain_handlers(bus)
    register_application_event_consumers(bus)
    return bus


def test_shipment_command_handlers_subscribed() -> None:
    """The four event-primary command paths must each have a live subscriber."""
    bus = _fresh_bus_with_core_wiring()
    for event_type in (
        "shipment.created",
        "shipment.cancelled",
        "shipment.deleted",
        "shipment.printed",
    ):
        assert bus._handlers.get(event_type), f"no handler subscribed for {event_type}"


def test_application_event_consumers_subscribed() -> None:
    """The three real landing consumers (NeuroBus adoption gate) must stay registered."""
    bus = _fresh_bus_with_core_wiring()
    for event_type in (
        "application.products.imported",
        "application.conversation.message_saved",
        "application.customer.changed",
    ):
        assert bus._handlers.get(event_type), f"no consumer subscribed for {event_type}"


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [False, True])
@pytest.mark.parametrize("bridge", [False, True])
async def test_business_shipment_has_one_writer_and_never_creates_a_customer(
    tmp_path, monkeypatch, accept, bridge
):
    import asyncio
    from contextlib import contextmanager
    from unittest.mock import Mock

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.application.facades.shipment_event_primary import (
        ShipmentApplicationServiceEventPrimary,
    )
    from app.application.shipment_app_service import ShipmentApplicationService
    from app.db.db_base import Base
    from app.db.models.purchase_unit import PurchaseUnit
    from app.db.models.shipment import ShipmentRecord
    from app.db.models.tenant import Tenant
    from app.domain.shared_services.tools_workflow_shipments_docs import (
        _registered_router_business_event,
    )
    from app.infrastructure.repositories.shipment_repository_impl import (
        SQLAlchemyShipmentRepository,
    )
    from app.neuro_bus.domains.shipment_domain_handlers import register_shipment_domain_handlers

    engine = create_engine(f"sqlite:///{tmp_path / 'shipments.db'}")
    Base.metadata.create_all(engine)

    @contextmanager
    def database():
        with Session(engine) as db:
            yield db
            db.commit()

    monkeypatch.setattr("app.db.session.get_db", database)
    with database() as db:
        db.add(Tenant(id=1, code="shipment-owner"))
        db.add(PurchaseUnit(unit_name="原有客户", tenant_id=1))
        db.commit()
    monkeypatch.setattr("app.infrastructure.repositories.shipment_repository_impl.get_db", database)
    customer_write = Mock()
    monkeypatch.setattr(
        "app.infrastructure.persistence.compat_db.writes._customer_pg_insert", customer_write
    )
    service = ShipmentApplicationService(SQLAlchemyShipmentRepository())
    monkeypatch.setattr(
        "app.neuro_bus.domains.shipment_domain_handlers.get_shipment_application_service_core",
        lambda: service,
    )
    monkeypatch.setattr("app.infrastructure.mods.hooks.trigger", lambda *args, **kwargs: None)
    bus = NeuroBus(enable_metrics=False)
    register_shipment_domain_handlers(bus)
    monkeypatch.setenv("XCAGI_DISABLE_NEURO_BUS_MOD", "0" if bridge else "1")
    from app.mod_sdk import neuro_bus_runtime

    monkeypatch.setattr(neuro_bus_runtime, "is_neuro_bus_runtime_via_mod_enabled", lambda: bridge)
    from app.infrastructure.persistence.shipment_creation_receipt import (
        read_shipment_creation_receipt,
    )

    event_ids = []
    monkeypatch.setenv("XCAGI_NEURO_INTENT", "1")
    monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: bus)
    if accept:
        await bus.start()
    try:
        for name in ("原有客户", "单据上的新单位"):
            result = _registered_router_business_event(
                "shipment_create",
                {"unit_name": name, "items": [{"product_name": "商品", "quantity_kg": 2}]},
                {"task_id": "ship-task"},
                "",
                "",
            )
            event_ids.append(result["event_id"])
            issued = read_shipment_creation_receipt(result["event_id"])
            assert issued is not None and issued["status"] in {"issued","recorded"}
            assert result["published"] is result["success"] is accept
            assert result["delivery_status"] == ("queued" if accept else "rejected")
            assert result["record_id"] is None
        # A submitter on this loop cannot run its subscriber before yielding.
        with database() as db:
            assert db.query(ShipmentRecord).count() == 0
        if accept:
            async with asyncio.timeout(6):
                while True:
                    with database() as db:
                        if db.query(ShipmentRecord).count() >= 2:
                            break
                    await asyncio.sleep(0.01)
        with database() as db:
            assert all(
                read_shipment_creation_receipt(e)["status"] == ("recorded" if accept else "issued")
                for e in event_ids
            )
            names = sorted(row.purchase_unit for row in db.query(ShipmentRecord))
            assert names == (sorted(["原有客户", "单据上的新单位"]) if accept else [])
            assert [unit.unit_name for unit in db.query(PurchaseUnit)] == ["原有客户"]
        # The synchronous facade waits for the same registered writer and carries
        # the original import identifiers into the persisted record.
        monkeypatch.setenv("XCAGI_EVENT_PRIMARY_SHIPMENT", "1")
        monkeypatch.setattr("app.neuro_async_bridge._neuro_main_loop", asyncio.get_running_loop())
        monkeypatch.setattr(
            "app.application.facades.shipment_event_primary.get_neuro_bus", lambda: bus
        )
        caller_core = Mock()
        result = await asyncio.to_thread(
            ShipmentApplicationServiceEventPrimary(caller_core).create_shipment,
            "导入单位",
            [{"product_name": "商品", "quantity_kg": 3}],
            external_order_number="SO-8",
            order_date="2026-12-05",
            source_fingerprint="source-8",
            source_kind="excel",
        )
        assert result["success"] is accept
        caller_core.create_shipment.assert_not_called()
        with database() as db:
            if accept:
                row = db.get(ShipmentRecord, result["shipment"]["id"])
                assert row.purchase_unit == "导入单位"
                for marker in (
                    "external_order_number=SO-8",
                    "order_date=2026-12-05",
                    "fingerprint=source-8",
                    "source_kind=excel",
                ):
                    assert marker in row.raw_text
            assert db.query(ShipmentRecord).count() == (3 if accept else 0)
        customer_write.assert_not_called()
    finally:
        if accept:
            await bus.stop()
        engine.dispose()
