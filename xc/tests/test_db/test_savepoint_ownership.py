"""A released savepoint must remain owned by its outer business transaction."""

import os
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import create_engine, select, text

from app.db import SessionLocal, get_host_engine
from app.db.db_base import Base
from app.db.models import InventoryTransaction, Product, Tenant, Warehouse
from app.domain.shared_services.inventory_service import InventoryService
from app.infrastructure.tenant_scope import tenant_scope


@pytest.mark.parametrize(
    ("release", "outer_commit", "begin_immediate"),
    [(True, False, False), (True, True, False), (False, True, False), (True, True, True)],
)
def test_stock_savepoint_stays_private_until_outer_commit(
    tmp_path, monkeypatch, release, outer_commit, begin_immediate
):
    database = tmp_path / "stock.sqlite"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    engine = get_host_engine()
    assert engine.url.database == str(database)
    Base.metadata.create_all(engine)
    with tenant_scope(31), SessionLocal() as setup:
        setup.add(Tenant(id=31, code="warehouse", name="Warehouse"))
        setup.add(Product(id=301, tenant_id=31, name="Stock"))
        setup.add(Warehouse(id=302, tenant_id=31, code="A", name="A", status="active"))
        setup.commit()

    with (
        tenant_scope(31),
        SessionLocal() as session,
        closing(sqlite3.connect(database, timeout=0)) as other,
    ):
        if begin_immediate:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        assert session.scalar(select(InventoryTransaction.id)) is None
        savepoint = session.begin_nested()
        receipt = InventoryService().inventory_in(301, 302, 10, session=session)
        assert receipt["success"], receipt
        if release:
            savepoint.commit()
        else:
            savepoint.rollback()
        assert other.execute("SELECT count(*) FROM inventory_transactions").fetchone() == (0,)
        assert other.execute("SELECT count(*) FROM inventory_ledger").fetchone() == (0,)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")
        if outer_commit:
            session.commit()
        else:
            session.rollback()
        other.execute("BEGIN IMMEDIATE")
        other.rollback()

    with closing(sqlite3.connect(database)) as reopened:
        expected = [(10,)] if release and outer_commit else []
        assert (
            reopened.execute("SELECT quantity FROM inventory_transactions").fetchall() == expected
        )
        assert reopened.execute("SELECT quantity FROM inventory_ledger").fetchall() == expected
    engine.dispose()


def test_sqlite_explicit_autocommit_mode_is_preserved(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/autocommit.db", isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("CREATE TABLE audit (quantity INTEGER)")
            with connection.begin_nested():
                connection.exec_driver_sql("INSERT INTO audit VALUES (10)")
            connection.rollback()
        with engine.connect() as reopened:
            assert reopened.exec_driver_sql("SELECT quantity FROM audit").all() == [(10,)]
    finally:
        engine.dispose()


def test_postgres_released_savepoint_follows_native_outer_rollback():
    url = os.environ.get("XCAGI_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires the PostgreSQL test database")
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            connection.execute(text("CREATE TEMP TABLE savepoint_inventory (quantity integer)"))
            connection.commit()
            query = text("SELECT quantity FROM savepoint_inventory")
            assert connection.execute(query).all() == []
            with connection.begin_nested():
                connection.execute(text("INSERT INTO savepoint_inventory VALUES (10)"))
            assert connection.execute(query).all() == [(10,)]
            connection.rollback()
            assert connection.execute(query).all() == []
    finally:
        engine.dispose()
