from contextlib import contextmanager
from datetime import date

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.db_base import Base
from app.db.models import PurchaseOrder, Supplier
from app.db.tenant_filter import install_tenant_filter
from app.domain.shared_services import report_service
from app.infrastructure.tenant_scope import tenant_scope


def test_supplier_report_reads_visible_names_in_one_select(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'orders.db'}")
    install_tenant_filter()
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(Supplier.__table__.insert(), [
            {"id": i, "name": f"name{i}", "code": str(i), "tenant_id": tenant}
            for i, tenant in ((1, 7), (2, 7), (3, 8))])
        conn.execute(PurchaseOrder.__table__.insert(), [
            {"order_no": str(i), "supplier_id": supplier, "tenant_id": tenant,
             "order_date": date(2026, 1, day), "total_amount": 12.5, "paid_amount": 2.5}
            for i, (supplier, tenant, day) in enumerate(
                [(1, 7, 1), (1, 7, 1), (2, 7, 1), (3, 7, 1), (3, 8, 1), (2, 7, 3)])])

    @contextmanager
    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(report_service, "get_db", sessions)
    selects = []

    @event.listens_for(engine, "before_cursor_execute")
    def query_counter(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    with tenant_scope(7):
        data = report_service.ReportService().get_purchase_report(end_date=date(2026, 1, 2))
    assert len(selects) == 1
    assert data["summary"] == {"total_suppliers": 3, "total_amount": 50.}
    assert {r["supplier_name"]: (r["order_count"], r["paid_amount"]) for r in data["data"]} == {
        "name1": (2, 5.), "name2": (1, 2.5), "供应商3": (1, 2.5)}
    engine.dispose()
