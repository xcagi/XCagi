from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import session as sessions
from app.db.db_base import Base
from app.db.models import Product, PurchaseOrder, PurchaseOrderItem, Supplier
from app.domain.context.current_request import owned_tenant_scope
from app.domain.shared_services.purchase_service import PurchaseService
from app.neuro_bus.domains import order_domain


@pytest.mark.parametrize(
    "fault,stored,success,delivery",
    [
        ("none", 1, True, "queued"),
        ("refresh", 0, False, None),
        ("commit", 0, False, None),
        ("commit_reply", 1, True, "queued"),
        ("unreadable_commit_reply", 1, False, None),
        ("event_error", 1, True, "unconfirmed"),
        ("event_declined", 1, True, "unconfirmed"),
    ],
)
def test_original_order_after_commit_boundary(
    tmp_path, monkeypatch, fault, stored, success, delivery
):
    engine = create_engine(f"sqlite:///{tmp_path / 'orders.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            Supplier.__table__.insert(), {"id": 1, "tenant_id": 7, "code": "S", "name": "S"}
        )
        conn.execute(Product.__table__.insert(), {"id": 1, "tenant_id": 7, "name": "P"})

    class FaultSession(Session):
        def refresh(self, *args, **kwargs):
            if fault == "refresh":
                raise OSError("pre-commit refresh failed")
            return super().refresh(*args, **kwargs)

        def commit(self):
            if fault == "commit":
                raise OSError("commit reply unavailable")
            super().commit()
            if fault in {"commit_reply", "unreadable_commit_reply"}:
                raise OSError("lost reply after durable commit")

    calls = 0

    def factory():
        nonlocal calls
        calls += 1
        if calls == 1:
            return FaultSession(engine)
        if fault == "unreadable_commit_reply":
            raise OSError("independent read unavailable")
        return Session(engine)

    monkeypatch.setattr(sessions, "SessionLocal", factory)
    publisher = Mock()
    publisher.emit_order_created.return_value = fault != "event_declined"
    if fault == "event_error":
        publisher.emit_order_created.side_effect = OSError("queue unavailable")
    monkeypatch.setattr(order_domain, "get_order_domain", lambda: publisher)
    data = {
        "order_no": "original",
        "supplier_id": 1,
        "items": [{"product_id": 1, "quantity": 2, "unit_price": 4}],
    }
    try:
        with owned_tenant_scope(7):
            response = PurchaseService().create_purchase_order(data)
            assert response["success"] is success
            if delivery:
                assert response["event_delivery"]["status"] == delivery
                publisher.emit_order_created.assert_called_once()
            else:
                publisher.emit_order_created.assert_not_called()
            if fault in {"commit", "unreadable_commit_reply"}:
                assert response["reconciliation_required"] and response["order_no"] == "original"
            if fault == "refresh":
                assert not response.get("reconciliation_required")
            with Session(engine) as reader:
                assert (
                    reader.query(PurchaseOrder).count()
                    == reader.query(PurchaseOrderItem).count()
                    == stored
                )
                if success:
                    order = reader.query(PurchaseOrder).one()
                    assert response["data"] == PurchaseService._model_to_dict(order)
                    assert order.items[0].amount == 8
            if success:
                duplicate = PurchaseService().create_purchase_order(data)
                assert not duplicate["success"]
                with Session(engine) as reader:
                    assert reader.query(PurchaseOrder).count() == 1
        with owned_tenant_scope(8), Session(engine) as other:
            assert other.query(PurchaseOrder).count() == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "invalid_lines",
    [
        [("100000000000000", "0")],
        [("1", "100000000000000")],
        [("10000000000000.0001", "1")],
        [("1", "10000000000000.0001")],
        [("100000000", "100000000")],
        [("99999999999999", "99999999999999")],
        [("100000000", "50000000"), ("100000000", "50000000")],
    ],
)
def test_purchase_numeric_rejection_preserves_original_order(tmp_path, monkeypatch, invalid_lines):
    engine = create_engine(f"sqlite:///{tmp_path / 'numeric-orders.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            Supplier.__table__.insert(), {"id": 1, "tenant_id": 7, "code": "S", "name": "S"}
        )
        conn.execute(Product.__table__.insert(), {"id": 1, "tenant_id": 7, "name": "P"})
    monkeypatch.setattr(sessions, "SessionLocal", lambda: Session(engine))
    publisher = Mock()
    publisher.emit_order_created.return_value = True
    monkeypatch.setattr(order_domain, "get_order_domain", lambda: publisher)
    invalid_items = [
        {"product_id": 1, "quantity": q, "unit_price": p} for q, p in invalid_lines
    ]
    try:
        with owned_tenant_scope(7):
            service = PurchaseService()
            invalid = service.create_purchase_order(
                {"order_no": "invalid", "supplier_id": 1, "items": invalid_items}
            )
            assert invalid["success"] is False
            assert "可存储精度" in invalid["message"]
            publisher.emit_order_created.assert_not_called()
            with Session(engine) as reader:
                assert reader.query(PurchaseOrder).count() == 0
                assert reader.query(PurchaseOrderItem).count() == 0
            original = service.create_purchase_order(
                {
                    "order_no": "original",
                    "supplier_id": 1,
                    "items": [{"product_id": 1, "quantity": 2, "unit_price": 4}],
                }
            )
            assert original["success"] is True
            updated = service.update_purchase_order(
                original["data"]["id"], {"remark": "must roll back", "items": invalid_items}
            )
            assert updated["success"] is False
            assert "可存储精度" in updated["message"]
            publisher.emit_order_created.assert_called_once()
            with Session(engine) as reader:
                order = reader.query(PurchaseOrder).one()
                assert order.order_no == "original"
                assert order.remark is None
                assert order.total_amount == 8
                assert len(order.items) == 1
                assert order.items[0].quantity == 2
                assert order.items[0].amount == 8
    finally:
        engine.dispose()
