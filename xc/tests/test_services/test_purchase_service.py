"""Tests for app.domain.shared_services.purchase_service — purchase service coverage ramp."""

from __future__ import annotations

import contextlib
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from sqlalchemy.dialects import sqlite as sqlite_dialect

from app.db.models.purchase import PurchaseOrder
from app.domain.shared_services.purchase_service import PurchaseService
from app.domain.shared_services.purchase_service_supplier_mixin import as_date


def _mock_get_db(mock_db):
    """Create a contextmanager mock for get_db generator."""
    if mock_db.query.side_effect is None:
        filtered = mock_db.query.return_value.filter.return_value
        filtered.with_for_update.return_value = filtered

    @contextlib.contextmanager
    def _get_db():
        yield mock_db

    return _get_db


def _make_mock_model(**fields):
    """Create a mock model object with __table__ for _model_to_dict."""
    model = MagicMock()
    cols = []
    for name, value in fields.items():
        col = MagicMock()
        col.name = name
        cols.append(col)
        setattr(model, name, value)
    model.__table__ = MagicMock()
    model.__table__.columns = cols
    return model


@pytest.fixture
def svc():
    return PurchaseService()


# ---------------------------------------------------------------------------
# _decimal_to_float / _model_to_dict
# ---------------------------------------------------------------------------


class TestDecimalToFloat:
    def test_converts_decimal(self):
        assert PurchaseService._decimal_to_float(Decimal("3.14")) == 3.14

    def test_passes_through_non_decimal(self):
        assert PurchaseService._decimal_to_float(42) == 42
        assert PurchaseService._decimal_to_float("hello") == "hello"
        assert PurchaseService._decimal_to_float(None) is None


class TestModelToDict:
    def test_returns_empty_for_none(self):
        assert PurchaseService._model_to_dict(None) == {}

    def test_converts_model_columns(self):
        model = _make_mock_model(id=1, amount=Decimal("9.99"))
        result = PurchaseService._model_to_dict(model)
        assert result["id"] == 1
        assert result["amount"] == 9.99


# ---------------------------------------------------------------------------
# Supplier CRUD
# ---------------------------------------------------------------------------


class TestGetSuppliers:
    def test_returns_all_suppliers(self, svc):
        mock_supplier = _make_mock_model(id=1, name="测试供应商")
        mock_db = MagicMock()
        mock_db.query.return_value.order_by.return_value.all.return_value = [mock_supplier]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_suppliers()
        assert result["success"] is True
        assert result["count"] == 1

    def test_filters_by_status(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_suppliers(status="active")
        assert result["success"] is True

    def test_filters_by_keyword(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_suppliers(keyword="测试")
        assert result["success"] is True


class TestGetSupplier:
    def test_returns_supplier_when_found(self, svc):
        mock_supplier = _make_mock_model(id=1, name="测试供应商")
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_supplier
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_supplier(1)
        assert result["success"] is True

    def test_returns_failure_when_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_supplier(999)
        assert result["success"] is False
        assert "不存在" in result["message"]


class TestCreateSupplier:
    @pytest.fixture
    def mock_db(self):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        return mock_db

    def test_creates_supplier_successfully(self, svc, mock_db):
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_supplier({"code": "S001", "name": "测试供应商"})
        assert result["success"] is True

    def test_returns_failure_on_db_error(self, svc, mock_db):
        mock_db.add.side_effect = OSError("db error")
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_supplier({"code": "S001", "name": "测试供应商"})
        assert result["success"] is False
        mock_db.rollback.assert_called_once()

    def test_uses_default_values(self, svc, mock_db):
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            svc.create_supplier({"name": "默认值供应商"})
        call_args = mock_db.add.call_args[0][0]
        assert call_args.code.startswith("SUP")
        assert call_args.payment_terms == "月结"
        assert call_args.status == "active"
        assert call_args.rating == 3

    def test_rejects_missing_name_without_touching_db(self, svc):
        mock_db = MagicMock()
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_supplier({"code": "S002"})
        assert result == {"success": False, "message": "供应商名称不能为空"}
        mock_db.add.assert_not_called()

    def test_duplicate_code_is_business_error(self, svc, mock_db):
        from sqlalchemy.exc import IntegrityError

        mock_db.commit.side_effect = IntegrityError("INSERT", {}, Exception("UNIQUE"))
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_supplier({"code": "S001", "name": "重复"})
        assert result["success"] is False and "S001" in result["message"]
        mock_db.rollback.assert_called_once()


class TestUpdateSupplier:
    def test_updates_existing_supplier(self, svc):
        mock_supplier = _make_mock_model(id=1, name="旧名称")
        mock_db = MagicMock()
        filtered = mock_db.query.return_value.filter.return_value
        filtered.first.return_value = mock_supplier
        filtered.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_supplier(1, {"name": "新名称"})
        assert result["success"] is True

    def test_returns_failure_when_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_supplier(999, {"name": "新名称"})
        assert result["success"] is False

    def test_returns_failure_on_db_error(self, svc):
        mock_supplier = MagicMock()
        mock_db = MagicMock()
        filtered = mock_db.query.return_value.filter.return_value
        filtered.first.return_value = mock_supplier
        filtered.filter.return_value.first.return_value = None
        mock_db.commit.side_effect = OSError("db error")
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_supplier(1, {"name": "新名称"})
        assert result["success"] is False
        mock_db.rollback.assert_called_once()


class TestDeleteSupplier:
    def test_soft_deletes_supplier(self, svc):
        mock_supplier = MagicMock()
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.side_effect = [mock_supplier, None]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.delete_supplier(1)
        assert result["success"] is True
        assert mock_supplier.status == "deleted"

    def test_returns_failure_when_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.delete_supplier(999)
        assert result["success"] is False

    def test_returns_failure_on_db_error(self, svc):
        mock_supplier = MagicMock()
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.side_effect = [mock_supplier, None]
        mock_db.commit.side_effect = OSError("db error")
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.delete_supplier(1)
        assert result["success"] is False
        mock_db.rollback.assert_called_once()


# ---------------------------------------------------------------------------
# Purchase Orders
# ---------------------------------------------------------------------------


class TestGetPurchaseOrders:
    def test_returns_orders_with_pagination(self, svc):
        mock_order = _make_mock_model(id=1, status="draft")
        mock_order.supplier = MagicMock()
        mock_order.supplier.name = "供应商A"
        mock_order.items = []
        mock_db = MagicMock()
        mock_db.query.return_value.join.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_order
        ]
        mock_db.query.return_value.join.return_value.count.return_value = 1
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_orders(page=1, per_page=10)
        assert result["success"] is True
        assert result["total"] == 1
        assert result["page"] == 1

    def test_filters_by_supplier_id(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.join.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value.join.return_value.filter.return_value.count.return_value = 0
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_orders(supplier_id=1)
        assert result["success"] is True

    def test_filters_by_status(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.join.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value.join.return_value.filter.return_value.count.return_value = 0
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_orders(status="draft")
        assert result["success"] is True

    def test_filters_by_date_range(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.join.return_value.filter.return_value.filter.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value.join.return_value.filter.return_value.filter.return_value.filter.return_value.count.return_value = 0
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_orders(
                start_date=datetime(2026, 1, 1),
                end_date=datetime(2026, 12, 31),
            )
        assert result["success"] is True


class TestGetPurchaseOrder:
    def test_returns_order_with_details(self, svc):
        mock_item = _make_mock_model(id=1, product_name="产品A")
        mock_item.product = MagicMock()
        mock_item.product.name = "产品A"
        mock_order = _make_mock_model(id=1, status="draft")
        mock_order.supplier = MagicMock()
        mock_order.supplier.name = "供应商A"
        mock_order.warehouse = MagicMock()
        mock_order.warehouse.name = "仓库1"
        mock_order.items = [mock_item]
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_order(1)
        assert result["success"] is True
        assert "items" in result["data"]

    def test_returns_failure_when_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_order(999)
        assert result["success"] is False


class TestCreatePurchaseOrder:
    def test_creates_order_with_items(self, svc):
        mock_product = MagicMock()
        mock_product.name = "产品A"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_product
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_purchase_order(
                {
                    "supplier_id": 1,
                    "warehouse_id": 1,
                    "items": [
                        {"product_id": 1, "quantity": 10, "unit_price": 100},
                        {"product_id": 2, "quantity": 5, "unit_price": 200},
                    ],
                }
            )
        assert result["success"] is True
        assert "创建成功" in result["message"]

    def test_creates_order_without_items(self, svc):
        mock_db = MagicMock()
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_purchase_order({"supplier_id": 1})
        assert result["success"] is True

    def test_generates_order_no_when_not_provided(self, svc):
        mock_db = MagicMock()
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_purchase_order({})
        assert result["success"] is True

    def test_returns_failure_on_db_error(self, svc):
        mock_db = MagicMock()
        mock_db.add.side_effect = OSError("db error")
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_purchase_order({"supplier_id": 1})
        assert result["success"] is False

    def test_rejects_item_without_product_before_db(self, svc):
        mock_db = MagicMock()
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            items = [{"product_id": 1, "quantity": 1}, {"product_id": "", "quantity": 2}]
            result = svc.create_purchase_order({"supplier_id": 1, "items": items})
        assert result == {"success": False, "message": "第 2 行明细未选择产品"}
        mock_db.add.assert_not_called()

    def test_inbound_rejects_item_without_product(self, svc):
        mock_db = MagicMock()
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            items = [{"product_name": "散料", "quantity": 1}]
            result = svc.create_purchase_inbound({"items": items})
        assert result["success"] is False and "第 1 行" in result["message"]
        mock_db.add.assert_not_called()


class TestAsDate:
    """SQLite 日期列只接受 date 对象（桌面运行时），字符串必须在服务层收敛。"""

    def test_parses_iso_string(self):
        assert as_date("2026-09-27") == date(2026, 9, 27)

    def test_blank_and_none_fall_back(self):
        assert as_date("") is None
        assert as_date("   ") is None
        assert as_date(None) is None
        assert as_date("", date(2026, 1, 1)) == date(2026, 1, 1)

    def test_keeps_date_and_datetime(self):
        assert as_date(date(2026, 9, 27)) == date(2026, 9, 27)
        assert as_date(datetime(2026, 9, 27, 10, 30)) == date(2026, 9, 27)

    def test_string_dates_are_rejected_by_the_sqlite_binder(self):
        dialect = sqlite_dialect.dialect()
        order_date = PurchaseOrder.__table__.c.order_date
        binder = dialect.type_descriptor(order_date.type).bind_processor(dialect)
        with pytest.raises(TypeError):
            binder("2026-09-27")
        assert binder(as_date("2026-09-27")) is not None
        assert binder(as_date("")) is None


class TestCreatePurchaseOrderDateCoercion:
    def test_frontend_iso_dates_become_date_objects(self, svc):
        """前端提交 order_date="2026-09-27" / delivery_date="" 时必须落为 date/None。"""
        captured: dict = {}
        mock_db = MagicMock()

        def _capture(model):
            for column in model.__table__.columns:
                captured[column.name] = getattr(model, column.name, None)
            model.id = 1

        mock_db.add.side_effect = _capture
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.create_purchase_order(
                {
                    "supplier_id": 1,
                    "order_date": "2026-09-27",
                    "delivery_date": "",
                    "items": [{"product_id": 1, "quantity": 1, "unit_price": 10}],
                }
            )
        assert result["success"] is True
        assert captured["order_date"] == date(2026, 9, 27)
        assert captured["delivery_date"] is None


class TestUpdatePurchaseOrder:
    def test_updates_draft_order(self, svc):
        mock_order = _make_mock_model(id=1, status="draft")
        mock_order.items = []
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_purchase_order(1, {"remark": "updated"})
        assert result["success"] is True

    def test_rejects_update_for_non_draft_order(self, svc):
        mock_order = MagicMock()
        mock_order.status = "approved"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_purchase_order(1, {"remark": "updated"})
        assert result["success"] is False
        assert "草稿" in result["message"]

    def test_allows_update_for_rejected_order(self, svc):
        mock_order = _make_mock_model(id=1, status="rejected")
        mock_order.items = []
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_purchase_order(1, {"remark": "updated"})
        assert result["success"] is True

    def test_returns_failure_when_order_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_purchase_order(999, {"remark": "updated"})
        assert result["success"] is False

    def test_replaces_items_when_provided(self, svc):
        mock_order = _make_mock_model(id=1, status="draft")
        mock_order.items = []
        mock_product = MagicMock()
        mock_product.name = "产品A"
        mock_db = MagicMock()
        order_query = MagicMock()
        order_query.filter.return_value.with_for_update.return_value.first.return_value = mock_order
        # First query returns order, second returns product
        mock_db.query.side_effect = [
            order_query,
            MagicMock(filter=MagicMock(return_value=MagicMock(delete=MagicMock(return_value=0)))),
            MagicMock(
                filter=MagicMock(return_value=MagicMock(first=MagicMock(return_value=mock_product)))
            ),
        ]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.update_purchase_order(
                1,
                {
                    "items": [{"product_id": 1, "quantity": 5, "unit_price": 50}],
                },
            )
        assert result["success"] is True


class TestApprovePurchaseOrder:
    def test_approves_draft_order(self, svc):
        mock_item = MagicMock(quantity=10, unit_price=10, amount=100)
        mock_order = _make_mock_model(
            id=1, status="draft", total_amount=100, supplier_id=1, tenant_id=7
        )
        mock_order.items = [mock_item]
        mock_db = MagicMock()
        order_query, supplier_query = MagicMock(), MagicMock()
        order_query.filter.return_value.with_for_update.return_value.first.return_value = mock_order
        supplier_query.filter.return_value.with_for_update.return_value.first.return_value = (
            MagicMock(status="active", credit_limit=0)
        )
        mock_db.query.side_effect = [order_query, supplier_query]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.approve_purchase_order(1, "admin")
        assert result["success"] is True
        assert mock_order.status == "approved"
        assert mock_item.status == "approved"

    def test_rejects_non_draft_order(self, svc):
        mock_order = MagicMock()
        mock_order.status = "approved"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.approve_purchase_order(1, "admin")
        assert result["success"] is False
        assert "草稿" in result["message"]

    def test_returns_failure_when_order_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.approve_purchase_order(999, "admin")
        assert result["success"] is False


class TestCancelPurchaseOrder:
    def test_cancels_draft_order(self, svc):
        mock_item = MagicMock(received_quantity=0, invoiced_quantity=0)
        mock_order = _make_mock_model(id=1, status="draft", tenant_id=7, paid_amount=0)
        mock_order.items = [mock_item]
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.side_effect = [mock_order, None]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.cancel_purchase_order(1)
        assert result["success"] is True
        assert mock_order.status == "cancelled"
        assert mock_item.status == "cancelled"

    def test_rejects_cancelling_completed_order(self, svc):
        mock_order = MagicMock()
        mock_order.status = "completed"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.cancel_purchase_order(1)
        assert result["success"] is False
        assert "不可取消" in result["message"]

    def test_rejects_cancelling_already_cancelled_order(self, svc):
        mock_order = MagicMock()
        mock_order.status = "cancelled"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_order
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.cancel_purchase_order(1)
        assert result["success"] is False

    def test_returns_failure_when_order_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.cancel_purchase_order(999)
        assert result["success"] is False


class TestCreatePurchaseInbound:
    @pytest.mark.parametrize(
        "warehouse_id, fault, expected",
        [
            (1, "none", True),
            (2, "none", False),
            (1, "receipt_refresh", False),
            (1, "event_error", True),
            (1, "queue_rejected", True),
        ],
    )
    def test_file_sqlite_receipt_and_stock_are_atomic(
        self, svc, tmp_path, request, warehouse_id, fault, expected
    ):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from app.db.db_base import Base
        from app.db.models import (
            InventoryLedger,
            InventoryTransaction,
            Product,
            Supplier,
            Warehouse,
        )
        from app.db.models.purchase import PurchaseInbound, PurchaseInboundItem, PurchaseOrderItem

        engine = create_engine(
            f"sqlite:///{tmp_path / 'receipt.db'}", connect_args={"timeout": 0.1}
        )
        request.addfinalizer(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add_all(
                [
                    Product(id=1, name="验收产品", unit="个"),
                    Warehouse(id=1, code="W1", name="收货仓库", status="active"),
                    Supplier(id=1, code="S1", name="供应商"),
                    Warehouse(id=2, code="W2", name="停用仓库", status="disabled"),
                ]
            )
            db.add(
                PurchaseOrder(
                    id=1,
                    order_no="PO1",
                    supplier_id=1,
                    warehouse_id=1,
                    status="approved",
                    order_date=date.today(),
                )
            )
            db.add(
                PurchaseOrderItem(
                    id=1,
                    order_id=1,
                    product_id=1,
                    quantity=10,
                    unit_price=12.5,
                    received_quantity=0,
                )
            )
            db.commit()

        @contextlib.contextmanager
        def database():
            with Session(engine) as db:
                refresh = db.refresh

                def refresh_with_fault(instance, *args, **kwargs):
                    if fault == "receipt_refresh" and isinstance(instance, PurchaseInbound):
                        raise OSError("receipt refresh unavailable")
                    return refresh(instance, *args, **kwargs)

                db.refresh = refresh_with_fault
                yield db

        def publish(event, *, _preserve_queue_identity):
            assert _preserve_queue_identity is True
            event_type, payload = event.event_type, event.payload
            # The existing event consumer must see committed business data from
            # another session, never a row that may still be rolled back.
            assert event_type == "inventory.inbound_created"
            with Session(engine) as reader:
                inbound = reader.get(PurchaseInbound, payload["inbound_id"])
                assert inbound.status == "completed"
                assert float(inbound.total_amount) == payload["total_amount"]
                assert reader.query(InventoryTransaction).count() == 1
            if fault == "event_error":
                raise OSError("event transport unavailable")
            return fault != "queue_rejected"

        bus = MagicMock()
        bus.publish.side_effect = publish
        with (
            patch("app.domain.shared_services.purchase_service.get_db", database),
            patch("app.domain.shared_services.inventory_service.get_db", database),
            patch(
                "app.domain.shared_services.accounting_services.create_journal_entry",
                return_value={"success": True, "data": {"id": 1}},
            ),
        ):
            result = svc.create_purchase_inbound(
                {
                    "order_id": 1,
                    "supplier_id": 1,
                    "warehouse_id": warehouse_id,
                    "items": [
                        {"order_item_id": 1, "product_id": 1, "quantity": 10, "unit_price": 12.5}
                    ],
                },
                event_bus=bus,
            )
        assert result["success"] is expected
        assert bus.publish.call_count == int(expected)
        if expected:
            assert result["data"]["status"] == "completed"
            assert result["data"]["journal_entry_id"] == 1
            if fault in {"event_error", "queue_rejected"}:
                assert result["event_delivery"]["status"] == "unconfirmed"
            else:
                assert result["event_delivery"] == {
                    "status": "queued",
                    "event_id": bus.publish.call_args.args[0].metadata.event_id,
                }
        else:
            assert "event_delivery" not in result
        with Session(engine) as db:
            assert db.query(PurchaseInbound).count() == int(expected)
            assert db.query(PurchaseInboundItem).count() == int(expected)
            assert db.query(InventoryTransaction).count() == int(expected)
            ledger = db.query(InventoryLedger).first()
            assert (float(ledger.quantity) if ledger else 0) == (10 if expected else 0)
            order = db.get(PurchaseOrder, 1)
            assert order.status == ("completed" if expected else "approved")
            assert float(order.items[0].received_quantity) == (10 if expected else 0)

    @pytest.mark.parametrize("journal_success", [True, False])
    def test_creates_ap_posting_with_balanced_lines(self, svc, journal_success):
        """采购入库后生成『借：库存 / 贷：应付账款』复式分录，借贷平衡。"""
        mock_supplier = MagicMock()
        mock_supplier.name = "供应商A"
        mock_inbound = _make_mock_model(
            id=1,
            inbound_no="PTEST",
            supplier_id=1,
            warehouse_id=1,
            total_amount=2000.0,
            status="completed",
        )
        mock_inbound.supplier = mock_supplier

        mock_product = MagicMock()
        mock_product.name = "产品A"
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_product
        mock_db.refresh.side_effect = lambda obj: obj

        with (
            patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)),
            patch("app.domain.shared_services.purchase_service.InventoryService") as MockInvSvc,
            patch(
                "app.domain.shared_services.purchase_service.PurchaseInbound",
                return_value=mock_inbound,
            ),
            patch(
                "app.domain.shared_services.accounting_services.create_journal_entry",
                return_value={"success": journal_success, "data": {"id": 1, "entry_no": "JE-001"}},
            ) as MockCreateEntry,
        ):
            MockInvSvc.return_value.inventory_in.return_value = {"success": True}
            result = svc.create_purchase_inbound(
                {
                    "inbound_no": "PTEST",
                    "supplier_id": 1,
                    "warehouse_id": 1,
                    "items": [
                        {"product_id": 1, "quantity": 10, "unit_price": 100},
                        {"product_id": 2, "quantity": 5, "unit_price": 200},
                    ],
                }
            )
        assert result["success"] is journal_success
        MockCreateEntry.assert_called_once()
        assert MockCreateEntry.call_args.kwargs["db"] is mock_db
        if journal_success:
            mock_db.commit.assert_called_once()
        else:
            mock_db.commit.assert_not_called()
            mock_db.rollback.assert_called_once()
        data = MockCreateEntry.call_args.args[0]
        assert data["description"] == "采购入库: PTEST"
        assert data["reference_type"] == "purchase_inbound"
        assert data["reference_id"] == 1
        assert len(data["lines"]) >= 2
        debit_total = sum(line.get("debit", 0) for line in data["lines"])
        credit_total = sum(line.get("credit", 0) for line in data["lines"])
        assert debit_total == credit_total == 2000.0
        assert data["lines"][0] == {"account_code": "1401", "debit": 2000.0, "credit": 0}
        assert data["lines"][1] == {
            "account_code": "2201",
            "debit": 0,
            "credit": 2000.0,
            "partner_id": 1,
            "partner_name": "供应商A",
        }

    def test_skips_ap_posting_when_total_is_zero(self, svc):
        """total_amount 为 0 时不触发应付记账。"""
        mock_db = MagicMock()
        with (
            patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)),
            patch("app.domain.shared_services.purchase_service.InventoryService"),
            patch(
                "app.domain.shared_services.accounting_services.create_journal_entry",
            ) as MockCreateEntry,
        ):
            result = svc.create_purchase_inbound({"supplier_id": 1})
        assert result["success"] is True
        MockCreateEntry.assert_not_called()


class TestUpdateOrderReceivedQuantity:
    @pytest.mark.parametrize("quantity,state", [(10, "completed"), (5, "partial")])
    def test_marks_item_status_from_completed_receipts(self, svc, quantity, state):
        mock_db = MagicMock()
        mock_item = MagicMock(id=1, quantity=10, received_quantity=0)
        mock_order = MagicMock(id=1, tenant_id=3, items=[mock_item], status="approved")
        query = mock_db.query.return_value
        query.filter.return_value.first.return_value = mock_order
        joined = query.join.return_value
        joined.filter.return_value.all.return_value = [MagicMock(quantity=quantity)]
        joined.join.return_value.filter.return_value.all.return_value = []
        svc._update_order_received_quantity(mock_db, 1)
        assert mock_item.received_quantity == Decimal(quantity)
        assert mock_item.status == mock_order.status == state

    def test_skips_when_order_not_found(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        svc._update_order_received_quantity(mock_db, 999)


class TestGetPurchaseInbounds:
    def test_returns_inbounds_with_pagination(self, svc):
        mock_inbound = _make_mock_model(id=1, status="completed")
        mock_inbound.supplier = MagicMock()
        mock_inbound.supplier.name = "供应商A"
        mock_inbound.warehouse = MagicMock()
        mock_inbound.warehouse.name = "仓库1"
        mock_inbound.items = []
        mock_db = MagicMock()
        mock_db.query.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_inbound
        ]
        mock_db.query.return_value.count.return_value = 1
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_inbounds(page=1, per_page=10)
        assert result["success"] is True
        assert result["total"] == 1

    def test_filters_by_supplier_and_order(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value.filter.return_value.filter.return_value.count.return_value = 0
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_inbounds(supplier_id=1, order_id=2)
        assert result["success"] is True

    def test_filters_by_date_range(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.filter.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value.filter.return_value.filter.return_value.filter.return_value.count.return_value = 0
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_inbounds(
                start_date=datetime(2026, 1, 1),
                end_date=datetime(2026, 12, 31),
            )
        assert result["success"] is True


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


class TestGetSupplierSummary:
    def test_returns_summary(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.group_by.return_value.all.return_value = [
            ("active", 5),
            ("deleted", 1),
        ]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_supplier_summary()
        assert result["success"] is True
        assert result["data"]["active"] == 5

    def test_handles_null_status(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.group_by.return_value.all.return_value = [
            (None, 2),
        ]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_supplier_summary()
        assert result["success"] is True
        assert result["data"]["unknown"] == 2


class TestGetPurchaseSummary:
    def test_returns_summary(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.group_by.return_value.all.return_value = [
            ("draft", 3, Decimal("1000.00")),
            ("approved", 2, Decimal("5000.00")),
        ]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_summary()
        assert result["success"] is True
        assert result["data"]["draft"]["count"] == 3
        assert result["data"]["draft"]["amount"] == 1000.0

    def test_filters_by_date_range(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.filter.return_value.group_by.return_value.all.return_value = []
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_summary(
                start_date=datetime(2026, 1, 1),
                end_date=datetime(2026, 12, 31),
            )
        assert result["success"] is True

    def test_handles_none_amount(self, svc):
        mock_db = MagicMock()
        mock_db.query.return_value.group_by.return_value.all.return_value = [
            ("draft", 1, None),
        ]
        with patch("app.domain.shared_services.purchase_service.get_db", _mock_get_db(mock_db)):
            result = svc.get_purchase_summary()
        assert result["success"] is True


# ---------------------------------------------------------------------------
# Order/Inbound number generation
# ---------------------------------------------------------------------------


class TestGenerateOrderNo:
    def test_generates_po_prefix(self, svc):
        result = svc._generate_order_no()
        assert result.startswith("PO")
        assert len(result) > 2


class TestGenerateInboundNo:
    def test_generates_pi_prefix(self, svc):
        result = svc._generate_inbound_no()
        assert result.startswith("PI")


def _crash_before_inbound_publication(url, envelope, point, *, signed=False):
    import asyncio
    import os
    import time

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.domain.aiopen.principal import ScreenPrincipal
    from app.domain.context.current_request import tenant_scope
    from app.infrastructure.aiopen.principal_context import screen_principal_scope
    from app.neuro_bus.domains.inventory_domain_handlers import handle_auto_inbound_requested
    from app.neuro_bus.events.events_base import NeuroEvent

    engine = create_engine(url)

    @contextlib.contextmanager
    def database():
        with Session(engine) as session:
            yield session

    class BeforeEnqueue:
        is_running = True

        def publish(self, event, *, _preserve_queue_identity):
            if point == "during_approval":
                if event.event_type == "inventory.inbound_created":
                    return True
                assert event.event_type == "finance.approval_requested"
                os._exit(48)
            assert event.event_type == "inventory.inbound_created"
            os._exit(47)

    # Recreate recovery after a long outage without sleeping or editing the stored original.
    issuing_clock = MagicMock(wraps=time)
    issuing_clock.time.return_value = time.time() - 86400
    with (
        patch("app.neuro_bus.events.events_base.time", issuing_clock),
        tenant_scope(1),
        screen_principal_scope(ScreenPrincipal.from_ids(11, 1) if signed else None),
        patch("app.domain.shared_services.purchase_service.get_db", database),
        patch("app.domain.shared_services.inventory_service.get_db", database),
    ):
        event = NeuroEvent.from_dict(envelope, preserve_queue_identity=True)
        if point == "before_claim":
            with patch(
                "app.domain.shared_services.purchase_service.submit_purchase_event",
                side_effect=lambda *args, **kwargs: os._exit(46),
            ):
                asyncio.run(handle_auto_inbound_requested(event, bus=BeforeEnqueue()))
        else:
            asyncio.run(handle_auto_inbound_requested(event, bus=BeforeEnqueue()))


@pytest.mark.asyncio
@pytest.mark.parametrize("crash_before_publish", [None, "before_claim", "during_send"])
async def test_neurobus_auto_inbound_replay_posts_stock_and_creation_once(
    tmp_path, monkeypatch, crash_before_publish
):
    import multiprocessing
    from copy import deepcopy

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.db.db_base import Base
    from app.db.models import InventoryLedger, InventoryTransaction, Product, Supplier, Warehouse
    from app.db.models.purchase import PurchaseInbound
    from app.domain.context.current_request import tenant_scope
    from app.neuro_bus.domains.inventory_domain_handlers import handle_auto_inbound_requested
    from app.neuro_bus.events.events_base import NeuroEvent

    engine = create_engine(f"sqlite:///{tmp_path / 'auto-receipt.db'}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add_all(
                [
                    Product(id=1, name="test", unit="个"),
                    Warehouse(id=1, code="W", name="warehouse", status="active"),
                    Supplier(id=1, code="S", name="supplier"),
                ]
            )
            db.commit()

        @contextlib.contextmanager
        def database():
            with Session(engine) as session:
                yield session

        monkeypatch.setattr("app.domain.shared_services.purchase_service.get_db", database)
        monkeypatch.setattr("app.domain.shared_services.inventory_service.get_db", database)
        bus = MagicMock()
        root = NeuroEvent(
            "inventory.auto_inbound_requested",
            {
                "supplier_id": 1,
                "warehouse_id": 1,
                "task_id": "task-stock-9",
                "items": [{"product_id": 1, "quantity": 3, "unit_price": 0}],
            },
        )
        root.metadata.source = "OCRServiceDomain"
        root.metadata.causation_id = "original-ocr-completion"
        if crash_before_publish:
            writer = multiprocessing.get_context("spawn").Process(
                target=_crash_before_inbound_publication,
                args=(str(engine.url), root.to_dict(), crash_before_publish),
            )
            writer.start()
            try:
                writer.join(90)
                assert writer.exitcode == (46 if crash_before_publish == "before_claim" else 47)
            finally:
                if writer.is_alive():
                    writer.kill()
                    writer.join(5)
        else:
            assert (await handle_auto_inbound_requested(root, bus=bus))["success"] is True
        # The same OCR completion can emit a fresh downstream child on redelivery.
        reopened = NeuroEvent.from_dict(deepcopy(root.to_dict()))
        result = await handle_auto_inbound_requested(reopened, bus=bus)
        assert result["reconciliation_required"] is True
        assert result["reason"] == "followup_unconfirmed"
        reopened.payload["items"][0]["quantity"] = 4
        conflict = await handle_auto_inbound_requested(reopened, bus=bus)
        assert conflict["reason"] == "event_receipt_conflict"
        events = [call.args[0] for call in bus.publish.call_args_list]
        expected = [] if crash_before_publish else ["inventory.inbound_created"]
        assert [item.event_type for item in events] == expected
        assert all(item.metadata.causation_id == root.metadata.event_id for item in events)
        assert all(item.payload["task_id"] == "task-stock-9" for item in events)
        with Session(engine) as reader:
            assert reader.query(PurchaseInbound).count() == 1
            assert reader.query(InventoryTransaction).count() == 1
            assert reader.query(InventoryLedger).one().quantity == 3
            first_number = reader.query(PurchaseInbound).one().inbound_no

        import asyncio
        import json

        from app.application.agent_orchestrator.purchase_recovery import (
            reconcile_purchase_notifications,
        )
        from app.application.agent_orchestrator.run_sql_repository import (
            SQLAlchemyAgentRunRepository,
        )
        from app.db.models.purchase import PurchaseInboundEvent
        from app.neuro_bus.bus import NeuroBus

        with database() as reader:
            by_type = {row.event_type: row for row in reader.query(PurchaseInboundEvent)}
            assert set(by_type) == {"inventory.inbound_created", "finance.approval_requested"}
            notice = by_type["inventory.inbound_created"]
            assert (
                notice.state
                == {None: "queued", "before_claim": "pending", "during_send": "dispatching"}[
                    crash_before_publish
                ]
            )
            original = json.loads(notice.envelope)
            assert original["metadata"]["event_id"] == notice.event_id
            assert original["metadata"]["causation_id"] == root.metadata.event_id
            approval = by_type["finance.approval_requested"]
            assert approval.state == ("pending" if crash_before_publish else "review_required")
            assert json.loads(approval.envelope)["payload"]["business_id"] == notice.inbound_id

        if crash_before_publish == "before_claim":
            with database() as db:
                db.add(
                    PurchaseInboundEvent(
                        event_id="!damaged",
                        inbound_id=notice.inbound_id,
                        tenant_id=1,
                        event_type="inventory.inbound_created",
                        envelope="{",
                        state="pending",
                    )
                )
                db.commit()
        recovery_bus = NeuroBus(enable_metrics=False)
        seen = []

        async def observe(event):
            seen.append(event.metadata.event_id)

        recovery_bus.subscribe("inventory.inbound_created", observe)
        monkeypatch.setattr("app.db.session.get_db", database)
        monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: recovery_bus)
        await recovery_bus.start()
        try:
            repo = SQLAlchemyAgentRunRepository()
            assert reconcile_purchase_notifications(
                repository=repo, stopped=lambda: False, cursor={}
            ) == int(crash_before_publish == "before_claim")
            assert (
                reconcile_purchase_notifications(repository=repo, stopped=lambda: False, cursor={})
                == 0
            )
            if crash_before_publish == "before_claim":
                async with asyncio.timeout(3):
                    while not seen:
                        await asyncio.sleep(0.01)
            assert seen == (
                [original["metadata"]["event_id"]] if crash_before_publish == "before_claim" else []
            )
        finally:
            await recovery_bus.stop()
        with database() as db:
            assert db.get(PurchaseInboundEvent, approval.event_id).state == "review_required"
            if crash_before_publish == "before_claim":
                assert db.get(PurchaseInboundEvent, "!damaged").state == "invalid"
        with tenant_scope(2):
            with Session(engine) as db:
                db.add_all(
                    [
                        Product(id=2, name="second", unit="个"),
                        Warehouse(id=2, code="W2", name="warehouse", status="active"),
                        Supplier(id=2, code="S2", name="supplier"),
                    ]
                )
                db.commit()
            root.payload.update(supplier_id=2, warehouse_id=2)
            root.payload["items"][0]["product_id"] = 2
            assert (await handle_auto_inbound_requested(root, bus=bus))["success"] is True
            with Session(engine) as reader:
                second = reader.query(PurchaseInbound).one()
                assert second.tenant_id == 2
                assert second.inbound_no != first_number

    finally:
        engine.dispose()


def test_legacy_unscoped_manual_receipt_keeps_event_for_review(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.db.db_base import Base
    from app.db.models import (
        InventoryTransaction,
        Product,
        PurchaseInbound,
        PurchaseInboundEvent,
        Supplier,
        Warehouse,
    )
    from app.infrastructure.tenant_scope import tenant_scope

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-unscoped.sqlite'}")
    monkeypatch.setenv("XCAGI_TENANT_ALLOW_UNSCOPED_WRITE", "1")
    monkeypatch.setenv("XCAGI_TENANT_ALLOW_LEGACY_NULL_VISIBLE", "1")

    @contextlib.contextmanager
    def database():
        with Session(engine) as db:
            yield db

    try:
        Base.metadata.create_all(engine)
        with tenant_scope(None):
            with database() as db:
                db.add_all(
                    [
                        Product(id=1, name="legacy", unit="ea"),
                        Supplier(id=1, code="1", name="supplier"),
                        Warehouse(id=1, code="w", name="W", status="active"),
                    ]
                )
                db.commit()
            monkeypatch.setattr("app.domain.shared_services.purchase_service.get_db", database)
            monkeypatch.setattr("app.domain.shared_services.inventory_service.get_db", database)
            bus = MagicMock()
            result = PurchaseService().create_purchase_inbound(
                {"supplier_id": 1, "warehouse_id": 1, "items": []}, event_bus=bus
            )
            assert result["success"] is True
            assert result["event_delivery"]["status"] == "unscoped_review"
            bus.publish.assert_not_called()
            with database() as db:
                # Static original IDs only: ORM intentionally hides all rows with no active tenant.
                assert db.execute(PurchaseInbound.__table__.select()).all()[0].tenant_id is None
                assert db.execute(InventoryTransaction.__table__.select()).all() == []
                row = db.execute(PurchaseInboundEvent.__table__.select()).one()
                assert row.tenant_id is None and row.state == "unscoped_review"
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("host_user", "host_tenant", "claimed", "expected"),
    [(7, 1, 7, 7), (7, 1, "7", 7), (None, None, 7, None), (7, 2, 7, None),
     (9, 1, 7, None), (1, 1, True, None)],
)
def test_purchase_approval_envelope_only_binds_verified_host_applicant(host_user, host_tenant, claimed, expected):
    import json
    from types import SimpleNamespace

    from app.domain.aiopen.principal import ScreenPrincipal
    from app.domain.shared_services.purchase_event_delivery import (
        stage_purchase_events,
        verified_purchase_applicant,
    )
    from app.infrastructure.aiopen.principal_context import screen_principal_scope
    from app.neuro_bus.domains.inventory_domain_handlers import _purchase_issuing_principal
    from app.neuro_bus.events.events_base import NeuroEvent

    parent = NeuroEvent(
        "inventory.auto_inbound_requested",
        {"applicant_id": claimed, "verified_applicant_id": 77, "tenant_id": host_tenant},
    )
    receipt = SimpleNamespace(id=3, inbound_no="NBPI-3", supplier_id=1)
    db = MagicMock()
    with screen_principal_scope(ScreenPrincipal.from_ids(host_user, host_tenant)):
        verified = verified_purchase_applicant(parent, _purchase_issuing_principal())
        stage_purchase_events(db, receipt, {"total_amount": 0}, parent, verified)
    approval = db.add.call_args_list[-1].args[0]
    payload = json.loads(approval.envelope)["payload"]
    assert payload["verified_applicant_id"] == expected
    assert payload["tenant_id"] == 1
    assert payload["business_id"] == receipt.id


@pytest.fixture(params=["sqlite", "postgresql"])
def purchase_restart_engine(request, tmp_path):
    import os
    from uuid import uuid4

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    with contextlib.ExitStack() as resources:
        if request.param == "sqlite":
            url = f"sqlite:///{tmp_path / 'signed-restart.db'}"
        else:
            raw = os.environ.get("XCAGI_TEST_POSTGRES_URL")
            if not raw:
                pytest.skip("XCAGI_TEST_POSTGRES_URL is required for the PostgreSQL crash test")
            url = make_url(raw)
            if url.get_backend_name() != "postgresql" or not (url.database or "").endswith("_test"):
                pytest.fail("Purchase recovery requires a dedicated PostgreSQL database ending in _test")
            admin = create_engine(url)
            resources.callback(admin.dispose)
            schema = "purchase_restart_" + uuid4().hex
            with admin.begin() as connection:
                connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

            def drop_schema():
                with admin.begin() as connection:
                    connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')

            resources.callback(drop_schema)
            # Embed the schema in the URL so the crash subprocess opens the same receipt database.
            options = str(url.query.get("options", ""))
            url = url.update_query_dict({"options": f"{options} -csearch_path={schema}".strip()})
        engine = create_engine(url)
        resources.callback(engine.dispose)
        yield engine


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition, expected_approval_state",
    [
        ("active", "queued"),
        ("disabled_user", "review_required"),
        ("disabled_tenant", "review_required"),
        ("during_approval", "dispatching"),
    ],
)
async def test_restart_recovers_only_unattempted_authorized_purchase_approval(
    purchase_restart_engine, monkeypatch, condition, expected_approval_state
):
    import asyncio
    import json
    import multiprocessing

    from sqlalchemy.orm import Session

    from app.application import approval_workspace_app_service as workspace
    from app.application.agent_orchestrator.purchase_recovery import (
        reconcile_purchase_notifications,
    )
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.workflow.approval_service import ApprovalService
    from app.db.db_base import Base
    from app.db.models import InventoryLedger, InventoryTransaction, Product, Supplier, Warehouse
    from app.db.models.approval import ApprovalRequest
    from app.db.models.purchase import PurchaseInbound, PurchaseInboundEvent
    from app.db.models.tenant import Tenant
    from app.db.models.user import User
    from app.neuro_bus.bus import NeuroBus
    from app.neuro_bus.domains import finance_domain_handlers as finance
    from app.neuro_bus.events.events_base import NeuroEvent

    engine = purchase_restart_engine

    @contextlib.contextmanager
    def database():
        with Session(engine) as db:
            yield db
            db.commit()

    from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table

    Base.metadata.create_all(engine)
    ensure_ai_action_audit_table(engine)
    with database() as db:
        db.add_all(
            [
                Tenant(id=1, code="T1"),
                User(id=11, tenant_id=1, username="buyer", password="test"),
                Product(id=1, name="product", unit="ea"),
                Warehouse(id=1, code="W", name="warehouse", status="active"),
                Supplier(id=1, code="S", name="supplier"),
            ]
        )
    command = NeuroEvent(
        "inventory.auto_inbound_requested",
        {
            "applicant_id": 11,
            "supplier_id": 1,
            "warehouse_id": 1,
            "task_id": "task-restart",
            "items": [{"product_id": 1, "quantity": 3, "unit_price": 2}],
        },
    )
    command.metadata.source = "OCRServiceDomain"
    command.metadata.causation_id = "completed-ocr"
    point = "during_approval" if condition == "during_approval" else "before_claim"
    writer = multiprocessing.get_context("spawn").Process(
        target=_crash_before_inbound_publication,
        args=(engine.url, command.to_dict(), point),
        kwargs={"signed": True},
    )
    writer.start()
    try:
        writer.join(90)
        assert writer.exitcode == (48 if point == "during_approval" else 46)
    finally:
        if writer.is_alive():
            writer.kill()
            writer.join(5)

    with database() as db:
        docs = {r.event_type: r for r in db.query(PurchaseInboundEvent)}
        assert len(docs) == 2
        stock_id = docs["inventory.inbound_created"].event_id
        approval = docs["finance.approval_requested"]
        approval_id = approval.event_id
        original = json.loads(approval.envelope)
        assert NeuroEvent.from_dict(original, preserve_queue_identity=True).is_expired()
        assert original["payload"]["verified_applicant_id"] == 11
        assert original["metadata"]["causation_id"] == command.metadata.event_id
        assert approval.state == ("dispatching" if point == "during_approval" else "pending")
        if condition == "disabled_user":
            db.get(User, 11).is_active = False
        elif condition == "disabled_tenant":
            db.get(Tenant, 1).is_active = False

    monkeypatch.setattr("app.db.session.get_db", database)
    monkeypatch.setattr(workspace, "get_db", database)
    monkeypatch.setattr(finance, "get_approval_service", ApprovalService)
    monkeypatch.setattr(
        "app.neuro_bus.application_neuro_bridge.neuro_notify_approval_changed", lambda *a, **k: None
    )
    recovery_bus = NeuroBus(enable_metrics=False)
    monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: recovery_bus)
    stocks, approvals = [], []

    async def inventory(event):
        stocks.append(event.metadata.event_id)

    async def approve(event):
        receipt = await finance.handle_approval_requested(event, bus=recovery_bus)
        approvals.append((event.metadata.event_id, receipt))

    recovery_bus.subscribe("inventory.inbound_created", inventory)
    recovery_bus.subscribe("finance.approval_requested", approve)
    repo = SQLAlchemyAgentRunRepository()
    await recovery_bus.start()
    try:
        queued = reconcile_purchase_notifications(repository=repo, stopped=lambda: False, cursor={})
        assert queued == int(point == "before_claim") + int(condition == "active")
        assert (
            reconcile_purchase_notifications(repository=repo, stopped=lambda: False, cursor={}) == 0
        )
        async with asyncio.timeout(10):
            while len(stocks) + len(approvals) < queued:
                await asyncio.sleep(0.01)
        assert stocks == ([stock_id] if point == "before_claim" else [])
        if condition == "active":
            event_id, receipt = approvals[0]
            assert event_id == approval_id
            assert receipt["success"], receipt
            # A duplicate delivery, including one after the workbench commit, reads the same request.
            event = NeuroEvent.from_dict(original, preserve_queue_identity=True)
            duplicate = await finance.handle_approval_requested(event, bus=recovery_bus)
            assert duplicate["replayed"] and duplicate["approval_id"] == receipt["approval_id"]
            assert receipt["audit_id"] == duplicate["audit_id"]
            from app.domain.shared_services.ai_action_audit_service import read_ai_action
            with database() as db:
                record = read_ai_action(db, receipt["audit_id"])
                assert record["payload"]["source_event_id"] == approval_id
                assert record["payload"]["request_no"] == receipt["approval_id"]
        else:
            assert approvals == []
        with database() as db:
            assert db.query(PurchaseInbound).count() == 1
            assert db.query(InventoryTransaction).count() == 1
            assert db.query(InventoryLedger).one().quantity == 3
            assert db.get(PurchaseInboundEvent, approval_id).state == expected_approval_state
            assert db.query(ApprovalRequest).count() == int(condition == "active")
    finally:
        await recovery_bus.stop()
        engine.dispose()
