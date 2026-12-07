"""Migration, writer compatibility and read-only lookup against the shipment table."""

import json
from contextlib import contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from app.db.models import ShipmentRecord
from app.db.shipment_order_lookup import INDEX_NAME, order_number_digest, shipment_order_number
from app.infrastructure.persistence.shipment_record_command_impl import (
    SQLAlchemyShipmentRecordCommand,
)
from app.infrastructure.persistence.shipment_record_query_impl import SQLAlchemyShipmentRecordQuery
from app.infrastructure.tenant_scope import tenant_scope


def run_upgrade(connection):
    path = (
        Path(__file__).resolve().parents[2] / "alembic/versions/2026_12_07_shipment_order_lookup.py"
    )
    spec = spec_from_file_location("shipment_order_lookup_migration", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(connection)):
        module.upgrade()


def document(number, **fields):
    return json.dumps({"document": {"order_number": number, **fields}})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("bad", ""),
        (None, ""),
        ("[]", ""),
        ('{"external_order_no":"x"}', ""),
        ('{"document":"wrong type"}', ""),
        (document(False), ""),
        (document(0), ""),
        (document(True), "True"),
        (document(12), "12"),
        (document([1, 2]), "[1, 2]"),
        (document({"x": 1}), "{'x': 1}"),
        (document("\u00a0ORDER\u3000"), "ORDER"),
        (document("N\0" + "x" * 9000 + "\ud800"), "N\0" + "x" * 9000 + "\ud800"),
    ],
)
def test_document_number_preserves_old_python_text_semantics(raw, expected):
    assert shipment_order_number(raw) == expected
    assert len(order_number_digest(expected)) == 64


def test_migration_rollback_retry_and_history(tmp_path, monkeypatch):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'history.db'}")
    with engine.begin() as db:
        db.exec_driver_sql(
            "CREATE TABLE shipment_records (id INTEGER PRIMARY KEY, tenant_id INTEGER, parsed_data TEXT)"
        )
        db.execute(
            sa.text("INSERT INTO shipment_records VALUES (:id,:tenant,:raw)"),
            [
                {"id": i, "tenant": i % 2, "raw": document(f"order-{i}") if i else "bad"}
                for i in range(300)
            ],
        )
    executed = 0

    def fail_second_batch(db, cursor, statement, parameters, context, executemany):
        nonlocal executed
        if statement.startswith("UPDATE shipment_records SET order_number_digest"):
            executed += 1
            if executed == 2:
                raise RuntimeError("injected migration failure")

    sa.event.listen(engine, "before_cursor_execute", fail_second_batch)
    with pytest.raises(RuntimeError, match="injected migration failure"), engine.begin() as db:
        run_upgrade(db)
    sa.event.remove(engine, "before_cursor_execute", fail_second_batch)
    assert {col["name"] for col in sa.inspect(engine).get_columns("shipment_records")} == {
        "id",
        "tenant_id",
        "parsed_data",
    }

    with engine.begin() as db:
        run_upgrade(db)
        run_upgrade(db)
        assert sa.inspect(db).get_indexes("shipment_records") == [
            {
                "name": INDEX_NAME,
                "column_names": ["tenant_id", "order_number_digest", "id"],
                "unique": 0,
                "dialect_options": {},
            }
        ]
        for raw, digest in db.exec_driver_sql(
            "SELECT parsed_data,order_number_digest FROM shipment_records"
        ):
            assert digest == order_number_digest(shipment_order_number(raw))
    engine.dispose()


def test_current_old_and_rolled_back_writes_preserve_first_row_and_tenant(tmp_path, monkeypatch):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'shipments.db'}")
    table = ShipmentRecord.__table__
    table.create(engine)
    with engine.begin() as db:
        db.execute(
            table.insert(),
            [
                {
                    "tenant_id": tid,
                    "purchase_unit": "test",
                    "product_name": "item",
                    "quantity_kg": 1,
                    "quantity_tins": 1,
                    "parsed_data": document(number),
                }
                for tid, number in [(1, "previous"), (1, "duplicate"), (2, "different-user")]
            ],
        )

    @contextmanager
    def session():
        with Session(engine) as unit:
            yield unit

    monkeypatch.setattr("app.infrastructure.persistence.shipment_record_query_impl.get_db", session)
    monkeypatch.setattr(
        "app.infrastructure.persistence.shipment_record_command_impl.get_db", session
    )
    query = SQLAlchemyShipmentRecordQuery().find_document_by_order_number
    command = SQLAlchemyShipmentRecordCommand()
    with tenant_scope(1):
        # The original document, including ID order, remains authoritative on a hash collision.
        with engine.begin() as db:
            db.execute(
                sa.text("UPDATE shipment_records SET order_number_digest=:digest WHERE id=1"),
                {"digest": order_number_digest("duplicate")},
            )
        assert query("duplicate")["id"] == 2
        with engine.begin() as db:
            db.execute(
                sa.text("UPDATE shipment_records SET order_number_digest=:digest WHERE id=1"),
                {"digest": order_number_digest("previous")},
            )
            db.exec_driver_sql(
                "CREATE TRIGGER refuse_change BEFORE UPDATE OF parsed_data ON shipment_records "
                "BEGIN SELECT RAISE(ABORT, 'synthetic failed write'); END"
            )
        with pytest.raises(sa.exc.IntegrityError, match="synthetic failed write"):
            command.update_record(1, fields={"parsed_data": document("failed")})
        assert query("failed") is None and query("previous")["id"] == 1
        with engine.begin() as db:
            db.exec_driver_sql("DROP TRIGGER refuse_change")
        assert command.update_record(1, fields={"parsed_data": document("duplicate")})["success"]
        assert command.update_record(
            1, fields={"parsed_data": document("duplicate", date="2026-01-01")}
        )["success"]
        with engine.connect() as db:
            assert db.scalar(
                sa.select(table.c.order_number_digest).where(table.c.id == 1)
            ) == order_number_digest("duplicate")
        first = query("duplicate")
        assert first["id"] == 1 and "order_number_digest" not in first
        assert query("different-user") is None and query("previous") is None
        assert query(" duplicate ") is None

        # A previous binary only updates the Text payload. Verify mixed keys under a read-only connection.
        with engine.begin() as db:
            db.execute(
                sa.text("UPDATE shipment_records SET parsed_data=:raw WHERE id=1"),
                {"raw": document("incoming")},
            )
            db.execute(
                sa.text(
                    "INSERT INTO shipment_records(tenant_id,purchase_unit,product_name,quantity_kg,quantity_tins,status,parsed_data) "
                    "VALUES(1,'test','item',1,1,'pending',:raw)"
                ),
                {"raw": document("inserted")},
            )
            assert db.scalar(sa.select(table.c.order_number_digest).where(table.c.id == 1)) is None

        # Another transaction changes the source and then rolls back.
        with engine.connect() as db:
            with pytest.raises(ValueError), db.begin():
                db.execute(
                    sa.text("UPDATE shipment_records SET parsed_data=:raw WHERE id=1"),
                    {"raw": document("aborted")},
                )
                raise ValueError
        with engine.begin() as db:
            db.exec_driver_sql("PRAGMA query_only=ON")
        try:
            assert query("incoming")["id"] == 1 and query("duplicate")["id"] == 2
            assert query("inserted")["id"] == 4 and query("aborted") is None
        finally:
            with engine.begin() as db:
                db.exec_driver_sql("PRAGMA query_only=OFF")
        assert command.update_record(1, fields={"parsed_data": None})["success"]
        assert query("incoming") is None and query("")["id"] == 1
    with tenant_scope(None), pytest.raises(ValueError, match="tenant scope"):
        query("duplicate")
    engine.dispose()
