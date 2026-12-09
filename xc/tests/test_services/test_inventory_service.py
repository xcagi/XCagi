"""Tests for app.domain.shared_services.inventory_service — coverage ramp."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.db.db_base import Base
from app.db.models import InventoryLedger, InventoryTransaction, Product, StorageLocation, Warehouse
from app.domain.shared_services.inventory_service import InventoryService


def _mock_get_db(mock_db):
    """Create a contextmanager mock for get_db generator."""

    @contextlib.contextmanager
    def _get_db():
        yield mock_db

    return _get_db


@pytest.fixture(scope="function")
def test_engine():
    return create_engine("sqlite:///:memory:")


@pytest.fixture(scope="function")
def test_session(test_engine):
    Base.metadata.create_all(test_engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# _decimal_to_float
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value,expected",
    [(Decimal("10.5"), 10.5), (42, 42), (3.14, 3.14), ("hello", "hello"), (None, None)],
)
def test_decimal_to_float(value, expected):
    assert InventoryService._decimal_to_float(value) == expected


# ---------------------------------------------------------------------------
# _model_to_dict
# ---------------------------------------------------------------------------
class TestModelToDict:
    def test_none_returns_empty(self):
        assert InventoryService._model_to_dict(None) == {}

    @pytest.mark.parametrize(
        "column,value,expected", [("id", 42, 42), ("price", Decimal("99.99"), 99.99)]
    )
    def test_model_converted(self, column, value, expected):
        mock_model = MagicMock()
        mock_col = MagicMock()
        mock_col.name = column
        mock_model.__table__ = MagicMock(columns=[mock_col])
        setattr(mock_model, column, value)
        assert InventoryService._model_to_dict(mock_model)[column] == expected


# ---------------------------------------------------------------------------
# get_warehouses
# ---------------------------------------------------------------------------
class TestGetWarehouses:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_warehouses(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_warehouse.__table__ = MagicMock()
        mock_warehouse.__table__.columns = []
        mock_db.query.return_value.order_by.return_value.all.return_value = [mock_warehouse]
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_warehouses()
        assert result["success"] is True
        assert result["count"] == 1

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_warehouses_with_status_filter(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_warehouses(status="active")
        assert result["success"] is True


# ---------------------------------------------------------------------------
# get_warehouse
# ---------------------------------------------------------------------------
class TestGetWarehouse:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_warehouse_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_warehouse.__table__ = MagicMock()
        mock_warehouse.__table__.columns = []
        mock_db.query.return_value.filter.return_value.first.return_value = mock_warehouse
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_warehouse(1)
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_warehouse_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_warehouse(999)
        assert result["success"] is False
        assert "不存在" in result["message"]


# ---------------------------------------------------------------------------
# create_warehouse
# ---------------------------------------------------------------------------
class TestCreateWarehouse:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_create_success(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_warehouse.__table__ = MagicMock()
        mock_warehouse.__table__.columns = []
        mock_db.add.return_value = None
        mock_db.commit.return_value = None
        mock_db.refresh.return_value = None
        # Make the Warehouse constructor return our mock
        with patch(
            "app.domain.shared_services.inventory_service.Warehouse", return_value=mock_warehouse
        ):
            svc = InventoryService()
            result = svc.create_warehouse({"code": "WH01", "name": "Main"})
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_create_error(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.add.side_effect = ConnectionError("db error")
        mock_db.rollback.return_value = None
        mock_get_db.return_value = mock_db
        mock_warehouse = MagicMock()
        mock_warehouse.__table__ = MagicMock()
        mock_warehouse.__table__.columns = []
        with patch(
            "app.domain.shared_services.inventory_service.Warehouse", return_value=mock_warehouse
        ):
            svc = InventoryService()
            result = svc.create_warehouse({"code": "WH01"})
        assert result["success"] is False


# ---------------------------------------------------------------------------
# update_warehouse
# ---------------------------------------------------------------------------
class TestUpdateWarehouse:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_update_success(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_warehouse.__table__ = MagicMock()
        mock_warehouse.__table__.columns = []
        mock_db.query.return_value.filter.return_value.first.return_value = mock_warehouse
        mock_db.commit.return_value = None
        mock_db.refresh.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.update_warehouse(1, {"name": "Updated"})
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_update_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.update_warehouse(999, {"name": "Updated"})
        assert result["success"] is False

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_update_error(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_warehouse
        mock_db.commit.side_effect = ConnectionError("db error")
        mock_db.rollback.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.update_warehouse(1, {"name": "Updated"})
        assert result["success"] is False


# ---------------------------------------------------------------------------
# delete_warehouse
# ---------------------------------------------------------------------------
class TestDeleteWarehouse:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_delete_success(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_warehouse = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_warehouse
        mock_db.commit.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.delete_warehouse(1)
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_delete_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.delete_warehouse(999)
        assert result["success"] is False


# ---------------------------------------------------------------------------
# get_storage_locations
# ---------------------------------------------------------------------------
class TestGetStorageLocations:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_locations(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_loc = MagicMock()
        mock_loc.__table__ = MagicMock()
        mock_loc.__table__.columns = []
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            mock_loc
        ]
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_storage_locations(warehouse_id=1)
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_locations_with_status(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.filter.return_value.order_by.return_value.all.return_value = []
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_storage_locations(warehouse_id=1, status="active")
        assert result["success"] is True


# ---------------------------------------------------------------------------
# create_storage_location
# ---------------------------------------------------------------------------
class TestCreateStorageLocation:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_create_success(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_loc = MagicMock()
        mock_loc.__table__ = MagicMock()
        mock_loc.__table__.columns = []
        mock_db.add.return_value = None
        mock_db.commit.return_value = None
        mock_db.refresh.return_value = None
        with patch(
            "app.domain.shared_services.inventory_service.StorageLocation", return_value=mock_loc
        ):
            svc = InventoryService()
            result = svc.create_storage_location(
                {"warehouse_id": 1, "code": "LOC01", "name": "A-1"}
            )
        assert result["success"] is True


# ---------------------------------------------------------------------------
# update_storage_location
# ---------------------------------------------------------------------------
class TestUpdateStorageLocation:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_update_success(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_loc = MagicMock()
        mock_loc.__table__ = MagicMock()
        mock_loc.__table__.columns = []
        mock_db.query.return_value.filter.return_value.first.return_value = mock_loc
        mock_db.commit.return_value = None
        mock_db.refresh.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.update_storage_location(1, {"code": "LOC02"})
        assert result["success"] is True

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_update_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.update_storage_location(999, {"code": "LOC02"})
        assert result["success"] is False


# ---------------------------------------------------------------------------
# get_inventory
# ---------------------------------------------------------------------------
class TestGetInventory:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_inventory(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_item = MagicMock()
        mock_item.__table__ = MagicMock()
        mock_item.__table__.columns = []
        mock_item.product = MagicMock(name="Product A", model_number="ABC-123")
        mock_item.warehouse = MagicMock(name="Main WH")
        mock_item.location = MagicMock(name="A-1")
        query = mock_db.query.return_value.join.return_value
        query.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_item
        ]
        query.count.return_value = 1
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_inventory()
        assert result["success"] is True
        assert result["total"] == 1
        assert [row["product_code"] for row in result["data"]] == ["ABC-123"]


# ---------------------------------------------------------------------------
# get_inventory_summary
# ---------------------------------------------------------------------------
class TestGetInventorySummary:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_summary(self, mock_get_db):
        mock_item = MagicMock()
        mock_item.product_id = 1
        mock_item.product_name = "Product A"
        mock_item.model_number = "ABC-123"
        mock_item.total_quantity = Decimal("100")
        mock_item.total_available = Decimal("80")

        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.join.return_value.group_by.return_value.all.return_value = [
            mock_item
        ]
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_inventory_summary()
        assert result["success"] is True
        assert len(result["data"]) == 1
        assert result["data"][0]["total_quantity"] == 100.0


# ---------------------------------------------------------------------------
# inventory_in
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("operation", ["in", "out", "transfer"])
@pytest.mark.parametrize("quantity", [-50, 0, True, None, "bad", float("nan"), float("inf"), "-3"])
def test_invalid_movement_quantity_preserves_stock(test_session, operation, quantity):
    db = test_session
    product = Product(name="受保护产品", model_number="SAFE")
    source = Warehouse(code="SOURCE", name="源仓库", status="active")
    destination = Warehouse(code="DEST", name="目标仓库", status="active")
    db.add_all([product, source, destination])
    db.flush()
    db.add(
        InventoryLedger(
            product_id=product.id,
            warehouse_id=source.id,
            quantity=100,
            available_quantity=100,
            reserved_quantity=0,
            unit="个",
        )
    )
    db.commit()
    service = InventoryService()
    with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)) as get_db:
        if operation == "in":
            result = service.inventory_in(product.id, source.id, quantity)
        elif operation == "out":
            result = service.inventory_out(product.id, source.id, quantity)
        else:
            result = service.inventory_transfer(product.id, source.id, destination.id, quantity)
    assert result["success"] is False
    db.commit()
    db.expire_all()
    assert db.query(InventoryTransaction).count() == 0
    assert db.query(InventoryLedger).count() == 1
    assert float(db.query(InventoryLedger).one().quantity) == 100
    assert float(db.query(InventoryLedger).one().available_quantity) == 100


class TestInventoryIn:
    @pytest.mark.parametrize(
        "problem",
        [None, "duplicate_product", "duplicate_warehouse", "wrong_model", "wrong_warehouse"],
    )
    def test_named_inbound_uses_exact_references_or_writes_nothing(self, test_session, problem):
        db = test_session
        product = Product(name="型号产品", model_number="A100")
        warehouse = Warehouse(code="MAIN", name="主仓库", status="active")
        db.add_all([product, warehouse])
        db.commit()
        if problem == "duplicate_product":
            db.add(Product(name="重名型号", model_number="A100", unit="箱"))
        if problem == "duplicate_warehouse":
            db.add(Warehouse(code="OTHER", name="主仓库", status="active"))
        db.commit()
        params = {
            "product_id": None,
            "warehouse_id": None,
            "model_number": "A100",
            "warehouse_name": "主仓库",
            "quantity": 50,
        }
        if problem == "wrong_model":
            params.update(product_id=product.id, model_number="wrong")
        if problem == "wrong_warehouse":
            params.update(warehouse_id=warehouse.id, warehouse_name="wrong")
        with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)):
            result = InventoryService().inventory_in(**params)
        db.commit()
        assert result["success"] is (problem is None)
        assert db.query(InventoryLedger).count() == int(problem is None)
        assert db.query(InventoryTransaction).count() == int(problem is None)
        if problem is None:
            ledger = db.query(InventoryLedger).one()
            assert (ledger.product_id, ledger.warehouse_id, float(ledger.quantity)) == (
                product.id,
                warehouse.id,
                50,
            )

    @pytest.mark.parametrize("quantity", [0, -1, float("nan"), float("inf"), True, "bad", None])
    def test_invalid_quantity_never_opens_write_session(self, quantity):
        with patch("app.domain.shared_services.inventory_service.get_db") as get_db:
            assert (
                InventoryService().inventory_in(product_id=1, warehouse_id=1, quantity=quantity)[
                    "success"
                ]
                is False
            )
            get_db.assert_not_called()

    @pytest.mark.parametrize("warehouse_status", [None, "inactive", "active"])
    def test_real_inbound_requires_active_warehouse(self, test_session, warehouse_status):
        db = test_session
        product = Product(name="入库测试产品", model_number="IN-TEST")
        db.add(product)
        warehouse = None
        if warehouse_status is not None:
            warehouse = Warehouse(code="IN-WH", name="入库仓库", status=warehouse_status)
            db.add(warehouse)
        db.commit()
        with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)):
            result = InventoryService().inventory_in(
                product_id=product.id, warehouse_id=warehouse.id if warehouse else 999, quantity=50
            )
        db.commit()
        valid = warehouse_status == "active"
        assert result["success"] is valid
        assert db.query(InventoryLedger).count() == int(valid)
        assert db.query(InventoryTransaction).count() == int(valid)
        if valid:
            assert float(db.query(InventoryLedger).one().quantity) == 50
            assert float(db.query(InventoryTransaction).one().after_quantity) == 50

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_product_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.inventory_in(product_id=999, warehouse_id=1, quantity=10)
        assert result["success"] is False
        assert "产品不存在" in result["message"]


# ---------------------------------------------------------------------------
# inventory_out
# ---------------------------------------------------------------------------
class TestInventoryOut:
    def test_insufficient_stock(self, test_session):
        product = Product(name="无库存产品")
        warehouse = Warehouse(code="OUT", name="出库仓", status="active")
        test_session.add_all([product, warehouse])
        test_session.commit()
        with patch(
            "app.domain.shared_services.inventory_service.get_db", _mock_get_db(test_session)
        ):
            result = InventoryService().inventory_out(
                product_id=product.id, warehouse_id=warehouse.id, quantity=100
            )
        assert result["success"] is False
        assert "库存不足" in result["message"]
        assert test_session.query(InventoryTransaction).count() == 0


    @pytest.mark.parametrize("status", ["active", "inactive", "deleted"])
    @pytest.mark.parametrize("reference", ["id", "name", "default"])
    def test_new_outbound_requires_active_warehouse(self, test_session, status, reference):
        db = test_session
        product = Product(name="状态核验商品")
        warehouse = Warehouse(code="OUT-STATE", name="状态核验仓", status=status)
        db.add_all([product, warehouse])
        db.commit()
        ledger = InventoryLedger(
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("10"),
            available_quantity=Decimal("7"),
            reserved_quantity=Decimal("3"),
        )
        db.add(ledger)
        db.commit()
        warehouse_ref = {"id": warehouse.id, "name": warehouse.name, "default": "default"}[
            reference
        ]
        with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)):
            result = InventoryService().inventory_out(product.id, warehouse_ref, 2)

        assert result["success"] is (status == "active")
        db.expire_all()
        assert ledger.quantity == Decimal("8" if status == "active" else "10")
        assert ledger.available_quantity == Decimal("5" if status == "active" else "7")
        assert ledger.reserved_quantity == Decimal("3")
        assert db.query(InventoryTransaction).count() == int(status == "active")

    @pytest.mark.parametrize("status", ["inactive", "deleted"])
    def test_historical_numeric_outbound_replay_does_not_write(self, test_session, status):
        db = test_session
        product = Product(name="历史出库商品")
        warehouse = Warehouse(code="OUT-REPLAY", name="历史出库仓", status="active")
        db.add_all([product, warehouse])
        db.commit()
        ledger = InventoryLedger(
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("10"),
            available_quantity=Decimal("10"),
            reserved_quantity=Decimal("0"),
        )
        db.add(ledger)
        db.commit()
        service = InventoryService()
        params = {
            "product_id": product.id,
            "warehouse_id": warehouse.id,
            "quantity": 2,
            "reference_type": "document",
            "reference_id": 909,
        }
        with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)):
            assert service.inventory_out(**params)["success"]
            warehouse.status = status
            db.commit()
            replay = service.inventory_out(**params)
            assert replay["success"] and replay["data"]["already_posted"]
            assert not service.inventory_out(**{**params, "reference_id": 910})["success"]
        db.expire_all()
        assert ledger.quantity == Decimal("8")
        assert db.query(InventoryTransaction).count() == 1

    def test_outbound_cas_rechecks_warehouse_status(self, test_session):
        from app.domain.shared_services.inventory_movements import _move_available

        db = test_session
        product = Product(name="并发状态核验商品")
        warehouse = Warehouse(code="OUT-CAS", name="并发状态核验仓", status="active")
        db.add_all([product, warehouse])
        db.commit()
        ledger = InventoryLedger(
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("10"),
            available_quantity=Decimal("7"),
            reserved_quantity=Decimal("3"),
        )
        db.add(ledger)
        db.commit()
        assert warehouse.status == "active"
        warehouse.status = "inactive"
        db.flush()
        assert not _move_available(
            db, ledger, -Decimal("2"), datetime.now(), require_active_warehouse=True
        )
        db.commit()
        db.expire_all()
        assert ledger.quantity == Decimal("10")
        assert ledger.available_quantity == Decimal("7")
        assert ledger.reserved_quantity == Decimal("3")
        assert db.query(InventoryTransaction).count() == 0


# ---------------------------------------------------------------------------
# inventory_transfer
# ---------------------------------------------------------------------------
class TestInventoryTransfer:
    def test_source_insufficient(self, test_session):
        product = Product(name="无可调拨库存的产品")
        source = Warehouse(code="FROM", name="来源仓", status="active")
        target = Warehouse(code="TO", name="目标仓", status="active")
        test_session.add_all([product, source, target])
        test_session.commit()
        with patch(
            "app.domain.shared_services.inventory_service.get_db", _mock_get_db(test_session)
        ):
            result = InventoryService().inventory_transfer(
                product_id=product.id,
                from_warehouse_id=source.id,
                to_warehouse_id=target.id,
                quantity=100,
            )
        assert result["success"] is False
        assert "库存不足" in result["message"]
        assert test_session.query(InventoryTransaction).count() == 0


# ---------------------------------------------------------------------------
# get_inventory_transactions
# ---------------------------------------------------------------------------
class TestGetInventoryTransactions:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_list_transactions(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_item = MagicMock()
        mock_item.__table__ = MagicMock()
        mock_item.__table__.columns = []
        mock_item.product = MagicMock(name="Product A")
        mock_item.warehouse = MagicMock(name="Main WH")
        mock_item.location = MagicMock(name="A-1")
        mock_db.query.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_item
        ]
        mock_db.query.return_value.count.return_value = 1
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_inventory_transactions()
        assert result["success"] is True


    def test_transaction_page_has_bounded_relationship_queries(self, test_session, test_engine):
        db = test_session
        warehouse = Warehouse(code="TX-PAGE", name="流水仓", status="active")
        products = [Product(name=f"流水商品{i}") for i in range(8)]
        db.add_all([warehouse, *products])
        db.flush()
        locations = [
            StorageLocation(warehouse_id=warehouse.id, code=f"L{i}", name=f"库位{i}")
            for i in range(8)
        ]
        db.add_all(locations)
        db.flush()
        timestamp = datetime(2026, 1, 1)
        for i, product in enumerate(products):
            db.add(
                InventoryTransaction(
                    product_id=product.id,
                    warehouse_id=warehouse.id,
                    location_id=locations[i].id if i % 2 else None,
                    transaction_type="in" if i % 2 else "out",
                    quantity=Decimal("1"),
                    transaction_date=timestamp + timedelta(seconds=i),
                )
            )
        db.commit()
        warehouse_id = warehouse.id
        factory = sessionmaker(bind=test_engine)
        selects = []

        def count_selects(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_selects)
        try:
            with patch("app.domain.shared_services.inventory_service.get_db", factory):
                svc = InventoryService()
                first = svc.get_inventory_transactions(warehouse_id=warehouse_id, per_page=4)
                assert len(selects) == 2
                selects.clear()
                second = svc.query_transactions(warehouse_id=warehouse_id, page=2, per_page=4)
                assert len(selects) == 2
                selects.clear()
                filtered = svc.get_inventory_transactions(
                    warehouse_id=warehouse_id, transaction_type="in",
                    start_date=timestamp + timedelta(seconds=3),
                )
                assert len(selects) == 2
                selects.clear()
                empty = svc.get_inventory_transactions(warehouse_id=warehouse_id, page=3, per_page=4)
                assert len(selects) == 2
        finally:
            event.remove(test_engine, "before_cursor_execute", count_selects)

        assert first["total"] == second["total"] == 8
        assert first["page"] == 1 and second["page"] == 2
        assert [row["product_name"] for row in first["data"]] == [
            "流水商品7", "流水商品6", "流水商品5", "流水商品4",
        ]
        assert [row["location_name"] for row in first["data"]] == ["库位7", None, "库位5", None]
        assert all(row["warehouse_name"] == "流水仓" for row in first["data"])
        assert [row["product_name"] for row in second["data"]] == [
            "流水商品3", "流水商品2", "流水商品1", "流水商品0",
        ]
        assert filtered["total"] == 3
        assert [row["product_name"] for row in filtered["data"]] == [
            "流水商品7", "流水商品5", "流水商品3",
        ]
        assert empty["total"] == 8 and empty["data"] == []


# ---------------------------------------------------------------------------
# get_inventory_alert
# ---------------------------------------------------------------------------
class TestGetInventoryAlert:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_alert_list(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_item = MagicMock()
        mock_item.__table__ = MagicMock()
        mock_item.__table__.columns = []
        mock_item.product = MagicMock(name="Product A", model_number="ABC-123")
        mock_db.query.return_value.join.return_value.filter.return_value.all.return_value = [
            mock_item
        ]
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.get_inventory_alert()
        assert result["success"] is True
        assert result["count"] == 1


# ---------------------------------------------------------------------------
# inventory_count — Mock 风格（未确认）
# ---------------------------------------------------------------------------
class TestInventoryCountUnconfirmed:
    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_unconfirmed_returns_diff_without_changing_stock(self, mock_get_db):
        """盘点未确认：库存不变，返回差异供对话层反问确认。"""
        mock_ledger = MagicMock()
        mock_ledger.quantity = Decimal("100")
        mock_ledger.available_quantity = Decimal("90")
        mock_ledger.reserved_quantity = Decimal("10")
        mock_ledger.id = 1
        mock_ledger.tenant_id = 1
        mock_ledger.product_id = 1
        mock_ledger.warehouse_id = 1
        mock_ledger.batch_no = None
        mock_ledger.location_id = None
        mock_ledger.updated_at = None

        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.limit.return_value.all.return_value = [
            mock_ledger
        ]
        mock_db.query.return_value.filter.return_value.scalar.return_value = 0
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.inventory_count(
            product_id=1, warehouse_id=1, actual_quantity=110, confirmed=False
        )

        assert result["success"] is True
        assert result["confirmed"] is False
        assert result["data"]["book_quantity"] == 100.0
        assert result["data"]["actual_quantity"] == 110.0
        assert result["data"]["diff"] == 10.0
        # 未确认不应改动库存
        mock_db.commit.assert_not_called()
        mock_db.add.assert_not_called()

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_ledger_not_found(self, mock_get_db):
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.limit.return_value.all.return_value = []
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.inventory_count(product_id=1, warehouse_id=1, actual_quantity=10)
        assert result["success"] is False
        assert "不存在" in result["message"]


# ---------------------------------------------------------------------------
# inventory_count — 确认（真实 sqlite :memory:）
# ---------------------------------------------------------------------------
class TestInventoryCountConfirmed:
    def _seed(self, db):
        wh = Warehouse(code="WH01", name="主仓", status="active")
        prod = Product(name="商品A", model_number="P-001", unit="个")
        db.add_all([wh, prod])
        db.commit()
        db.refresh(wh)
        db.refresh(prod)
        ledger = InventoryLedger(
            product_id=prod.id,
            warehouse_id=wh.id,
            batch_no=None,
            quantity=Decimal("100"),
            available_quantity=Decimal("90"),
            reserved_quantity=Decimal("10"),
            unit="个",
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        db.add(ledger)
        db.commit()
        db.refresh(ledger)
        return wh, prod, ledger

    def test_confirmed_adjusts_stock_and_writes_count_transaction(self, test_session, test_engine):
        wh, prod, ledger = self._seed(test_session)

        # 用绑定到内存引擎的 get_db 替换 service 内的 get_db
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

        @contextlib.contextmanager
        def _get_db():
            db = SessionLocal()
            try:
                yield db
                db.commit()
            finally:
                db.close()

        svc = InventoryService()
        with patch("app.domain.shared_services.inventory_service.get_db", _get_db):
            preview = svc.inventory_count(
                product_id=prod.id, warehouse_id=wh.id, actual_quantity=120
            )
            assert preview["success"] is True
            result = svc.inventory_count(
                product_id=prod.id,
                warehouse_id=wh.id,
                actual_quantity=120,
                expected_baseline_version=preview["data"]["baseline_version"],
                confirmed=True,
                operator="tester",
                remark="年末盘点",
            )

        assert result["success"] is True
        assert result["confirmed"] is True
        assert result["data"]["book_quantity"] == 100.0
        assert result["data"]["actual_quantity"] == 120.0
        assert result["data"]["diff"] == 20.0

        # 使 test_session 身份映射过期，重新从库中读取最新值
        test_session.expire_all()

        # 验证台账已调整为实盘数量
        updated = (
            test_session.query(InventoryLedger).filter(InventoryLedger.id == ledger.id).first()
        )
        assert float(updated.quantity) == 120.0
        # available_quantity 也按 diff 同步调整（90 + 20）
        assert float(updated.available_quantity) == 110.0

        # 验证写入一条 count 流水
        txns = (
            test_session.query(InventoryTransaction)
            .filter(InventoryTransaction.ledger_id == ledger.id)
            .all()
        )
        assert len(txns) == 1
        txn = txns[0]
        assert txn.transaction_type == "count"
        assert float(txn.quantity) == 20.0
        assert float(txn.before_quantity) == 100.0
        assert float(txn.after_quantity) == 120.0
        assert txn.reference_type == "inventory_count"
        assert txn.operator == "tester"

    def test_confirmed_negative_diff_reduces_stock(self, test_session, test_engine):
        """实盘小于账面（盘亏）时 diff 为负，库存下调并写负值 count 流水。"""
        wh, prod, ledger = self._seed(test_session)

        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

        @contextlib.contextmanager
        def _get_db():
            db = SessionLocal()
            try:
                yield db
                db.commit()
            finally:
                db.close()

        svc = InventoryService()
        with patch("app.domain.shared_services.inventory_service.get_db", _get_db):
            preview = svc.inventory_count(
                product_id=prod.id, warehouse_id=wh.id, actual_quantity=80
            )
            assert preview["success"] is True
            result = svc.inventory_count(
                product_id=prod.id,
                warehouse_id=wh.id,
                actual_quantity=80,
                expected_baseline_version=preview["data"]["baseline_version"],
                confirmed=True,
            )

        assert result["success"] is True
        assert result["data"]["diff"] == -20.0

        test_session.expire_all()

        updated = (
            test_session.query(InventoryLedger).filter(InventoryLedger.id == ledger.id).first()
        )
        assert float(updated.quantity) == 80.0
        assert float(updated.available_quantity) == 70.0

        txns = (
            test_session.query(InventoryTransaction)
            .filter(InventoryTransaction.ledger_id == ledger.id)
            .all()
        )
        assert len(txns) == 1
        assert float(txns[0].quantity) == -20.0

    def test_count_rejects_missing_and_stale_baseline(self, test_session, test_engine):
        wh, prod, ledger = self._seed(test_session)
        product_id, warehouse_id, ledger_id = prod.id, wh.id, ledger.id
        factory = sessionmaker(autoflush=False, bind=test_engine)

        @contextlib.contextmanager
        def _get_db():
            with factory() as db:
                yield db
                db.commit()

        svc = InventoryService()
        params = {"product_id": product_id, "warehouse_id": warehouse_id, "actual_quantity": 110}
        with patch("app.domain.shared_services.inventory_service.get_db", _get_db):
            missing = svc.inventory_count(**params, confirmed=True)
            assert missing["error_code"] == "inventory_count_baseline_required"
            preview = svc.inventory_count(**params)
            version = preview["data"]["baseline_version"]
            different = svc.inventory_count(
                **{**params, "actual_quantity": 111},
                confirmed=True,
                expected_baseline_version=version,
            )
            assert different["error_code"] == "inventory_count_stale"

            # Net-zero stock movement: the original quantities are unchanged,
            # but the original preview must no longer authorize an overwrite.
            with factory() as writer:
                row = writer.get(InventoryLedger, ledger_id)
                writer.add(
                    InventoryTransaction(
                        tenant_id=row.tenant_id,
                        ledger_id=ledger_id,
                        product_id=product_id,
                        warehouse_id=warehouse_id,
                        transaction_type="in",
                        quantity=Decimal("1"),
                        before_quantity=Decimal("100"),
                        after_quantity=Decimal("101"),
                        transaction_date=datetime.now(),
                    )
                )
                writer.add(
                    InventoryTransaction(
                        tenant_id=row.tenant_id,
                        ledger_id=ledger_id,
                        product_id=product_id,
                        warehouse_id=warehouse_id,
                        transaction_type="out",
                        quantity=Decimal("-1"),
                        before_quantity=Decimal("101"),
                        after_quantity=Decimal("100"),
                        transaction_date=datetime.now(),
                    )
                )
                writer.commit()

            stale = svc.inventory_count(**params, confirmed=True, expected_baseline_version=version)
            assert stale["error_code"] == "inventory_count_stale"
            refreshed = svc.inventory_count(**params)
            applied = svc.inventory_count(
                **params,
                confirmed=True,
                expected_baseline_version=refreshed["data"]["baseline_version"],
            )
            assert applied["success"] is True
            duplicate = svc.inventory_count(
                **params,
                confirmed=True,
                expected_baseline_version=refreshed["data"]["baseline_version"],
            )
            assert duplicate["error_code"] == "inventory_count_stale"

        with factory() as verify:
            assert verify.get(InventoryLedger, ledger_id).quantity == Decimal("110")
            assert (
                verify.query(InventoryTransaction).filter_by(transaction_type="count").count() == 1
            )


# ---------------------------------------------------------------------------
# query_transactions
# ---------------------------------------------------------------------------
class TestQueryTransactions:
    def test_wraps_get_inventory_transactions(self):
        """query_transactions 返回与 get_inventory_transactions 相同结构。"""
        svc = InventoryService()
        with patch.object(
            svc,
            "get_inventory_transactions",
            return_value={
                "success": True,
                "data": [],
                "total": 0,
                "page": 1,
                "per_page": 50,
            },
        ) as mock_get:
            result = svc.query_transactions(product_id=1, warehouse_id=2)
        mock_get.assert_called_once_with(product_id=1, warehouse_id=2)
        assert result["total"] == 0

    @patch("app.domain.shared_services.inventory_service.get_db")
    def test_filters_by_warehouse_id(self, mock_get_db):
        """多仓库场景下按 warehouse_id 过滤流水。"""
        mock_item = MagicMock()
        mock_item.__table__ = MagicMock()
        mock_item.__table__.columns = []
        mock_item.product = MagicMock(name="Product A")
        mock_item.warehouse = MagicMock(name="WH02")
        mock_item.location = MagicMock(name="B-1")

        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_db.query.return_value.filter.return_value.options.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_item
        ]
        mock_db.query.return_value.filter.return_value.count.return_value = 1
        mock_get_db.return_value = mock_db

        svc = InventoryService()
        result = svc.query_transactions(warehouse_id=2)
        filter_call = mock_db.query.return_value.filter
        filter_call.assert_called()
        assert result["success"] is True
        assert result["total"] == 1


@pytest.mark.parametrize("operation", ["in", "out", "transfer_source", "transfer_target"])
@pytest.mark.parametrize("large", [False, True])
def test_fractional_movement_preserves_exact_ledger_and_receipt(test_session, operation, large):
    db = test_session
    product = Product(name="精度测试", model_number="PRECISION")
    source = Warehouse(code="PREC-S", name="源仓", status="active")
    target = Warehouse(code="PREC-T", name="目标仓", status="active")
    db.add_all([product, source, target])
    db.flush()
    source_balance = Decimal(
        "10000000000000" if large and operation != "transfer_target" else "100"
    )
    target_balance = Decimal(
        "10000000000000" if large and operation == "transfer_target" else "100"
    )
    for warehouse, balance in ((source, source_balance), (target, target_balance)):
        db.add(
            InventoryLedger(
                product_id=product.id, warehouse_id=warehouse.id, quantity=balance,
                available_quantity=balance, reserved_quantity=0, unit="个",
            )
        )
    db.commit()
    service = InventoryService()
    with patch("app.domain.shared_services.inventory_service.get_db", _mock_get_db(db)):
        if operation == "in":
            result = service.inventory_in(product.id, source.id, 0.0001)
        elif operation == "out":
            result = service.inventory_out(product.id, source.id, 0.0001)
        else:
            result = service.inventory_transfer(product.id, source.id, target.id, 0.0001)
    assert result["success"] is not large
    db.commit()
    db.expire_all()
    movements = db.query(InventoryTransaction).all()
    rows = {row.warehouse_id: row for row in db.query(InventoryLedger).all()}
    delta = Decimal("0.0001")
    expected_source = source_balance if large else source_balance + (delta if operation == "in" else -delta)
    expected_target = target_balance + (delta if not large and operation.startswith("transfer") else Decimal(0))
    for warehouse, expected in ((source, expected_source), (target, expected_target)):
        assert rows[warehouse.id].quantity == expected
        assert rows[warehouse.id].available_quantity == expected
    assert len(movements) == (0 if large else 2 if operation.startswith("transfer") else 1)
    for movement in movements:
        assert movement.after_quantity - movement.before_quantity == movement.quantity
