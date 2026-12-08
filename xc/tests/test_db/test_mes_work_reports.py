"""Persist and serialize operation reports across SQLite and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import sessionmaker

from app.db.db_base import Base
from app.db.init_db import ensure_erp_bootstrap
from app.db.models import Bom, ManufacturingOrder, ManufacturingWorkReport, Product
from app.db.models.permission import MES_PERMISSIONS, Permission, Role, role_permissions
from app.domain.shared_services import manufacturing_work_reports as reports
from app.infrastructure.tenant_scope import owned_tenant_scope


@pytest.fixture
def factory(isolated_business_engine, monkeypatch):
    names = (
        "uom_categories",
        "uom_units",
        "products",
        "warehouses",
        "boms",
        "bom_lines",
        "manufacturing_orders",
        "manufacturing_order_lines",
        "manufacturing_work_reports",
    )
    Base.metadata.create_all(
        isolated_business_engine, tables=[Base.metadata.tables[n] for n in names]
    )
    sessions = sessionmaker(bind=isolated_business_engine)
    monkeypatch.setattr(reports, "get_db", sessions.begin)
    with owned_tenant_scope(13), sessions.begin() as db:
        product = Product(name="外壳", model_number="PART")
        db.add(product)
        db.flush()
        bom = Bom(product_id=product.id, product_name=product.name, code="BOM")
        db.add(bom)
        db.flush()
        order = ManufacturingOrder(
            order_no="MO-11",
            bom_id=bom.id,
            product_id=product.id,
            product_name=product.name,
            status="in_progress",
            quantity=5,
        )
        db.add(order)
        db.flush()
        return sessions, order.id


def report(order_id, key, quantity, shift="早班", work_center="加工一组", operation="加工"):
    return reports.record_work_report(
        order_id,
        request_id=key,
        operation=operation,
        work_center=work_center,
        shift=shift,
        good_quantity=quantity,
        operator="张工",
    )


def test_shift_work_is_immutable_and_only_complete_operations_release_order(factory):
    sessions, oid = factory
    with owned_tenant_scope(13):
        with sessions() as db:
            assert reports.completion_report_error(db, db.get(ManufacturingOrder, oid)) is None
        first = report(oid, "a-1", 2)["data"]
        assert first["operator"] == "张工" and first["reported_at"].endswith("Z")
        assert report(oid, "a-1", 2)["data"] == first
        assert not report(oid, "a-1", 3)["success"]
        assert not report(oid, "b-2", 4, "中班", "加工二组")["success"]
        assert report(oid, "b-2", 3, "中班", "加工二组")["success"]
        assert report(oid, "c-1", 1, operation="检验")["success"]
        with sessions() as db:
            message = reports.completion_report_error(db, db.get(ManufacturingOrder, oid))
            assert "检验" in message and "1" in message and "5" in message
        assert report(oid, "c-2", 4, operation="检验")["success"]
        assert not report(oid, "invalid", True)["success"]
        with sessions.begin() as db:
            order = db.get(ManufacturingOrder, oid)
            assert reports.completion_report_error(db, order) is None
            order.status = "done"
        assert not report(oid, "new-after-finish", 1, operation="复验")["success"]
        assert report(oid, "a-1", 2)["data"] == first
        page = reports.list_work_reports(oid, page=2, per_page=2)
        assert page["total"] == 4 and [row["request_id"] for row in page["data"]] == ["b-2", "a-1"]
    with owned_tenant_scope(14):
        assert not reports.list_work_reports(oid)["success"]
        assert not report(oid, "a-1", 2)["success"]


def test_concurrent_reports_never_exceed_order_quantity(factory):
    _, oid = factory
    barrier = Barrier(2)

    def submit(key):
        with owned_tenant_scope(13):
            barrier.wait(timeout=10)
            return report(oid, key, 3)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, ("a", "b")))
    assert sum(result["success"] for result in results) == 1
    with owned_tenant_scope(13):
        assert reports.list_work_reports(oid)["total"] == 1


def test_upgrade_and_bootstrap_preserve_existing_mrp(factory, isolated_business_engine):
    sessions, oid = factory
    revision = (
        ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))
        .get_revision("2026_12_09_mes_work_reports")
        .module
    )
    engine = isolated_business_engine
    Base.metadata.create_all(engine)
    with sessions.begin() as db:
        existing = Permission(code="mes.view", name="自定义查看", module="existing")
        db.add(Role(name="retained-mes-read", permissions=[existing]))
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        ManufacturingWorkReport.__table__.drop(conn)
        revision.upgrade()
        revision.upgrade()
        assert inspect(conn).has_table("manufacturing_work_reports")
        assert set(conn.scalars(select(Permission.code))) == set(MES_PERMISSIONS)
        assert (
            conn.scalar(select(Permission.name).where(Permission.code == "mes.view"))
            == "自定义查看"
        )
        assert conn.scalar(select(func.count()).select_from(role_permissions)) == 1
        revision.downgrade()
    ensure_erp_bootstrap(engine, swallow_errors=False)
    ensure_erp_bootstrap(engine, swallow_errors=False)
    with owned_tenant_scope(13):
        assert report(oid, "after-upgrade", 5)["success"]
        with sessions() as db:
            assert db.get(ManufacturingOrder, oid).order_no == "MO-11"
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        revision.upgrade()
        with pytest.raises(RuntimeError, match="Refusing to erase"):
            revision.downgrade()
