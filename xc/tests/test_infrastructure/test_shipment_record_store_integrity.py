"""Regression tests for shipment record customer reference integrity (#2099)."""

from __future__ import annotations

from app.db.models import PurchaseUnit, ShipmentRecord
from app.db.session import get_db
from app.infrastructure.persistence.shipment_record_store_impl import (
    SQLAlchemyShipmentRecordStore,
)


def test_record_document_generation_rejects_deleted_customer_unit_id():
    store = SQLAlchemyShipmentRecordStore()
    with get_db() as db:
        unit = PurchaseUnit(unit_name="并发删除测试客户-2099", is_active=True)
        db.add(unit)
        db.commit()
        db.refresh(unit)
        unit_id = int(unit.id)
        db.delete(unit)
        db.commit()

    result = store.record_document_generation(
        unit_name="并发删除测试客户-2099",
        unit_id=unit_id,
        products=[{"name": "测试产品", "quantity_tins": 1, "quantity_kg": 10.0, "amount": 10.0}],
        document_result={"doc_name": "test.xlsx", "order_number": "ORD-2099-DEL"},
        raw_text="raw",
    )
    assert result["success"] is False
    assert result["error_code"] == "customer_deleted"

    with get_db() as db:
        orphans = db.query(ShipmentRecord).filter(ShipmentRecord.unit_id == unit_id).all()
        assert orphans == []


def test_record_document_generation_allows_null_unit_id():
    store = SQLAlchemyShipmentRecordStore()
    result = store.record_document_generation(
        unit_name="无客户ID历史兼容-2099",
        unit_id=None,
        products=[{"name": "测试产品", "quantity_tins": 1, "quantity_kg": 10.0, "amount": 10.0}],
        document_result={"doc_name": "test.xlsx", "order_number": "ORD-2099-NULL"},
        raw_text="raw",
    )
    assert result["success"] is True
    assert isinstance(result["record_id"], int)
