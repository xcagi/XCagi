"""Customer deletion and document persistence share a real database transaction."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event, local
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.application.customer_deletion import delete_customers
from app.application.shipment_app_service import ShipmentApplicationService
from app.db.models import Product, PurchaseUnit, ShipmentRecord
from app.infrastructure.persistence.shipment_record_store_impl import SQLAlchemyShipmentRecordStore
from app.infrastructure.tenant_scope import tenant_scope

PRODUCTS = [{"name": "Document product", "quantity_tins": 1, "quantity_kg": 10, "amount": 10}]


@pytest.fixture
def shipment_database(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'shipment-integrity.sqlite'}", connect_args={"timeout": 10}
    )
    for model in (PurchaseUnit, Product, ShipmentRecord):
        model.__table__.create(engine)
    # Explicit core inserts preserve the legacy NULL owner for isolation tests.
    with engine.begin() as connection:
        connection.execute(
            PurchaseUnit.__table__.insert(),
            [
                {"id": 11, "unit_name": "Shared customer", "tenant_id": 7},
                {"id": 22, "unit_name": "Shared customer", "tenant_id": 8},
                {"id": 33, "unit_name": "Shared customer", "tenant_id": None},
            ],
        )
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    monkeypatch.setattr(
        "app.neuro_bus.application_neuro_bridge.neuro_notify_customer_changed",
        lambda *_args, **_kwargs: None,
    )
    try:
        yield engine, factory
    finally:
        engine.dispose()


def _write(unit_id=11):
    return SQLAlchemyShipmentRecordStore().record_document_generation(
        unit_name="Shared customer",
        unit_id=unit_id,
        products=PRODUCTS,
        document_result={"doc_name": "shipment.xlsx", "order_number": "SHIP-INTEGRITY"},
    )


def _snapshot(engine):
    with engine.connect() as connection:
        customers = connection.execute(select(PurchaseUnit.__table__.c.id)).scalars().all()
        shipments = connection.execute(
            select(ShipmentRecord.__table__.c.unit_id, ShipmentRecord.__table__.c.tenant_id)
        ).all()
        orphans = connection.exec_driver_sql(
            "SELECT s.id FROM shipment_records s LEFT JOIN purchase_units u "
            "ON s.unit_id = u.id AND s.tenant_id = u.tenant_id "
            "WHERE s.unit_id IS NOT NULL AND u.id IS NULL"
        ).all()
    return customers, shipments, orphans


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
@pytest.mark.parametrize("first", ["writer", "delete"])
def test_customer_and_shipment_serialize_both_orders(shipment_database, journal_mode, first):
    engine, factory = shipment_database
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            f"PRAGMA journal_mode={journal_mode}"
        ).scalar().upper() == (journal_mode)
    state = local()
    first_read = Event()
    release_first = Event()
    second_attempted = Event()
    second_entered = Event()
    connections = {}

    def before_sql(connection, _cursor, statement, _parameters, _context, _many):
        role = getattr(state, "role", None)
        if role is None:
            return
        connections.setdefault(role, id(connection.connection.driver_connection))
        if role != first and (
            statement.upper().startswith("BEGIN") or "FROM purchase_units" in statement
        ):
            second_attempted.set()

    def after_sql(_connection, _cursor, statement, _parameters, _context, _many):
        role = getattr(state, "role", None)
        if role is None:
            return
        if role == first and "FROM purchase_units" in statement and not first_read.is_set():
            first_read.set()
            assert release_first.wait(5), "first transaction was never released"
        elif role != first and not release_first.is_set():
            second_entered.set()

    def operation(role):
        state.role = role
        with tenant_scope(7):
            if role == "writer":
                return _write()
            with factory() as session:
                return delete_customers(session, [11])

    event.listen(engine, "before_cursor_execute", before_sql)
    event.listen(engine, "after_cursor_execute", after_sql)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(operation, first)
            try:
                assert first_read.wait(5), "first transaction never read the customer"
                second = "delete" if first == "writer" else "writer"
                second_future = executor.submit(operation, second)
                assert second_attempted.wait(5), "second connection did not reach the database"
                # The second database call is known to have started. It must wait
                # before reading customer/association state, not after deciding.
                assert not second_entered.wait(0.15)
            finally:
                release_first.set()
            outcomes = {first: first_future.result(timeout=10), second: second_future.result(10)}
    finally:
        event.remove(engine, "before_cursor_execute", before_sql)
        event.remove(engine, "after_cursor_execute", after_sql)

    assert connections["writer"] != connections["delete"]
    customers, shipments, orphans = _snapshot(engine)
    assert orphans == []
    assert 22 in customers and 33 in customers
    if first == "writer":
        assert outcomes["writer"]["success"] is True
        assert outcomes["delete"]["success"] is False
        assert outcomes["delete"]["association_details"]["shipment_count"] == 1
        assert 11 in customers
        assert shipments == [(11, 7)]
    else:
        assert outcomes["delete"]["success"] is True
        assert outcomes["writer"]["error_code"] == "customer_deleted"
        assert 11 not in customers
        assert shipments == []


@pytest.mark.parametrize("unit_id", [22, 33])
def test_writer_rejects_foreign_and_legacy_null_customer(shipment_database, monkeypatch, unit_id):
    engine, _factory = shipment_database
    # Migration visibility must not adopt a NULL-owned customer into tenant 7.
    monkeypatch.setenv("XCAGI_TENANT_ALLOW_LEGACY_NULL_VISIBLE", "1")
    with tenant_scope(7):
        assert _write(unit_id)["error_code"] == "customer_deleted"
    assert _snapshot(engine)[1:] == ([], [])


@pytest.mark.parametrize("unit_id", [11, 33])
def test_writer_without_tenant_remains_fail_closed(shipment_database, unit_id):
    engine, _factory = shipment_database
    with tenant_scope(None):
        assert _write(unit_id)["error_code"] == "customer_deleted"
    assert _snapshot(engine)[1:] == ([], [])


def test_nullable_customer_reference_keeps_tenant_ownership(shipment_database):
    engine, _factory = shipment_database
    with tenant_scope(7):
        assert _write(None)["success"] is True
    assert _snapshot(engine)[1:] == ([(None, 7)], [])


@pytest.mark.parametrize("outcome", ["completed", "customer_deleted", "receipt_lost"])
def test_document_receipt_reports_real_database_outcome(
    shipment_database, tmp_path, monkeypatch, outcome
):
    from openpyxl import Workbook, load_workbook

    engine, factory = shipment_database
    document_path = tmp_path / "generated-shipment.xlsx"
    store = SQLAlchemyShipmentRecordStore()

    def generate(**_kwargs):
        workbook = Workbook()
        workbook.active.append(["Shared customer", 10])
        workbook.save(document_path)
        workbook.close()
        if outcome == "customer_deleted":
            with factory() as session:
                assert delete_customers(session, [11])["success"] is True
        return {
            "success": True,
            "doc_name": document_path.name,
            "file_path": str(document_path),
            "purchase_unit": "Shared customer",
            "unit_id": 11,
            "parsed_products": PRODUCTS,
        }

    if outcome == "receipt_lost":
        persist = store.record_document_generation

        def lose_receipt(**kwargs):
            assert persist(**kwargs)["success"] is True
            raise OSError("receipt unavailable after commit")

        monkeypatch.setattr(store, "record_document_generation", lose_receipt)
    monkeypatch.setattr(
        "app.application.shipment_template_resolve.resolve_shipment_template", lambda **_kwargs: {}
    )
    service = ShipmentApplicationService(
        repository=SimpleNamespace(),
        document_generator=SimpleNamespace(generate=generate),
        record_store=store,
    )
    with tenant_scope(7):
        result = service.generate_shipment_document(
            unit_name="Shared customer", products=PRODUCTS, strict_template=False
        )
    assert result["success"] is True
    assert result["file_path"] == str(document_path)
    workbook = load_workbook(document_path, read_only=True)
    try:
        assert next(workbook.active.values) == ("Shared customer", 10)
    finally:
        workbook.close()
    _customers, shipments, orphans = _snapshot(engine)
    assert orphans == []
    if outcome == "completed":
        assert result["record_persistence"] == {
            "status": "completed",
            "record_id": result["record_id"],
        }
        assert shipments == [(11, 7)]
    else:
        assert "record_id" not in result and "order_id" not in result
        if outcome == "customer_deleted":
            assert result["record_persistence"] == {
                "status": "failed",
                "error_code": "customer_deleted",
            }
            assert shipments == []
        else:
            assert result["record_persistence"] == {
                "status": "unknown",
                "error_code": "record_persistence_unavailable",
            }
            assert shipments == [(11, 7)]
