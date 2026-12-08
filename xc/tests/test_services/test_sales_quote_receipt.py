"""Quote transaction/receipt regression (#1383)."""

from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.application.sales_app_service import SalesAppService
from app.db.db_base import Base
from app.db.models import Customer, Product, SalesOrder, SalesOrderItem
from app.infrastructure.tenant_scope import tenant_scope


class FaultSession(Session):
    def commit(self):
        self.info["commits"] = self.info.get("commits", 0) + 1
        if self.info.get("fault") == "commit":
            raise OSError("injected precommit failure")
        super().commit()

    def refresh(self, instance, *args, **kwargs):
        if isinstance(instance, SalesOrder):
            fault = self.info.get("fault")
            if fault == "refresh" or (fault == "post_commit_refresh" and self.info.get("commits")):
                raise OSError("injected refresh failure")
        return super().refresh(instance, *args, **kwargs)


@pytest.fixture
def quote_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'quote.db'}")
    Base.metadata.create_all(engine)
    reader = sessionmaker(bind=engine, autoflush=False)
    with tenant_scope(1), reader() as db:
        customer = Customer(customer_name="quote customer")
        product = Product(name="quote product", unit="个")
        db.add_all([customer, product])
        db.flush()
        payload = {
            "customer_id": customer.id,
            "items": [{"product_id": product.id, "quantity": 2, "unit_price": "6.17"}],
        }
        db.commit()

    sessions = []
    faults = {}
    writer = sessionmaker(bind=engine, class_=FaultSession, autoflush=False, expire_on_commit=True)

    def factory():
        db = writer()
        db.info.update(faults)
        sessions.append(db)
        return db

    monkeypatch.setattr("app.db.session.SessionLocal", factory)

    def readback():
        with tenant_scope(1), reader() as db:
            return (
                [(o.id, o.total_amount) for o in db.query(SalesOrder).all()],
                [(i.order_id, i.amount) for i in db.query(SalesOrderItem).all()],
            )

    yield payload, factory, sessions, faults, readback
    engine.dispose()


def test_owned_quote_frozen_before_commit(quote_db):
    payload, _, sessions, faults, readback = quote_db
    faults["fault"] = "post_commit_refresh"
    with tenant_scope(1):
        receipt = SalesAppService().quote(payload)
    assert receipt["success"] is True
    order_id = receipt["data"]["id"]
    assert receipt["data"]["total_amount"] == 12.34
    assert readback() == ([(order_id, Decimal("12.34"))], [(order_id, Decimal("12.34"))])
    assert sessions[0].info["commits"] == 1


@pytest.mark.parametrize("fault", ["refresh", "commit"])
def test_quote_precommit_failure_rolls_back(quote_db, fault):
    payload, _, _, faults, readback = quote_db
    faults["fault"] = fault
    with tenant_scope(1), pytest.raises(OSError):
        SalesAppService().quote(payload)
    assert readback() == ([], [])


def test_quote_serialization_failure_rolls_back(quote_db, monkeypatch):
    payload, _, _, _, readback = quote_db

    def fail(_order):
        raise OSError("injected serialization failure")

    monkeypatch.setattr(SalesOrder, "to_dict", fail)
    with tenant_scope(1), pytest.raises(OSError):
        SalesAppService().quote(payload)
    assert readback() == ([], [])


def test_quote_caller_can_rollback(quote_db):
    payload, factory, _, _, readback = quote_db
    with tenant_scope(1), factory() as db:
        assert SalesAppService().quote(payload, db=db)["success"]
        assert not db.info.get("commits")
        db.rollback()
    assert readback() == ([], [])


def test_quote_same_key_replays_original(quote_db):
    payload, _, _, _, readback = quote_db
    payload["idempotency_key"] = "quote-receipt-1383"
    with tenant_scope(1):
        first = SalesAppService().quote(payload)
        second = SalesAppService().quote(payload)
    assert second["success"] is True and second["idempotent"] is True
    assert second["data"]["id"] == first["data"]["id"]
    order_id = first["data"]["id"]
    assert readback() == ([(order_id, Decimal("12.34"))], [(order_id, Decimal("12.34"))])
