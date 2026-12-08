"""
MRP 生产制造服务单元测试（Task 3：upgrade-erp-modules-odoo18）

覆盖 "建 BOM → 下达 → 领料原料-N → 完工成品+M" 全链路，
使用 SQLite 文件库验证事务、独立连接并发与库存流水。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.domain.shared_services.inventory_service as inv_svc_mod
import app.domain.shared_services.manufacturing_service as mrp_svc_mod
from app.db.db_base import Base
from app.db.models.inventory import InventoryLedger, InventoryTransaction, Warehouse
from app.db.models.mrp import Bom, BomLine, ManufacturingOrder, ManufacturingOrderLine
from app.db.models.product import Product
from app.domain.shared_services.manufacturing_service import ManufacturingService
from app.utils.operational_errors import BOUNDARY_ERRORS


@pytest.fixture(scope="function")
def mrp_env(tmp_path):
    """使用独立连接访问同一 SQLite 文件，允许测试并发事务。"""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'manufacturing.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    @contextmanager
    def test_db():
        db = session_factory()
        try:
            yield db
            db.commit()
        except BOUNDARY_ERRORS:
            db.rollback()
            raise
        finally:
            db.close()

    with (
        patch.object(mrp_svc_mod, "get_db", test_db),
        patch.object(inv_svc_mod, "get_db", test_db),
    ):
        with test_db() as db:
            finish_product = Product(model_number="FG-001", name="成品A", unit="个")
            raw1 = Product(model_number="RM-001", name="原料X", unit="个")
            raw2 = Product(model_number="RM-002", name="原料Y", unit="个")
            db.add_all([finish_product, raw1, raw2])
            db.flush()

            wh = Warehouse(code="WH01", name="主仓库", status="active")
            db.add(wh)
            db.flush()

            now = datetime.now()
            db.add_all(
                [
                    InventoryLedger(
                        product_id=raw1.id,
                        warehouse_id=wh.id,
                        quantity=100,
                        available_quantity=100,
                        reserved_quantity=0,
                        unit="个",
                        in_date=now.date(),
                        created_at=now,
                        updated_at=now,
                    ),
                    InventoryLedger(
                        product_id=raw2.id,
                        warehouse_id=wh.id,
                        quantity=50,
                        available_quantity=50,
                        reserved_quantity=0,
                        unit="个",
                        in_date=now.date(),
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            db.commit()

            env = {
                "finish_product_id": finish_product.id,
                "raw1_id": raw1.id,
                "raw2_id": raw2.id,
                "warehouse_id": wh.id,
            }
        try:
            yield env
        finally:
            engine.dispose()


class TestManufacturingFullChain:
    def test_full_chain(self, mrp_env):
        """建 BOM → 下达 → 领料原料-N → 完工成品+M 全链路。"""
        svc = ManufacturingService()
        env = mrp_env

        # 1. 建 BOM：成品A 由 2个原料X + 1个原料Y 构成
        bom_result = svc.create_bom(
            {
                "code": "BOM-FG-001",
                "product_id": env["finish_product_id"],
                "product_name": "成品A",
                "quantity": 1,
                "status": "active",
                "lines": [
                    {
                        "product_id": env["raw1_id"],
                        "product_name": "原料X",
                        "quantity": 2,
                        "unit": "个",
                    },
                    {
                        "product_id": env["raw2_id"],
                        "product_name": "原料Y",
                        "quantity": 1,
                        "unit": "个",
                    },
                ],
            }
        )
        assert bom_result["success"] is True
        bom_id = bom_result["data"]["id"]
        assert len(bom_result["data"]["lines"]) == 2

        # 2. 下达生产 10 个成品
        order_result = svc.create_order(
            {
                "bom_id": bom_id,
                "quantity": 10,
                "warehouse_id": env["warehouse_id"],
                "order_no": "MO-2026-0001",
            }
        )
        assert order_result["success"] is True
        order_id = order_result["data"]["id"]
        plan_lines = {
            line["product_id"]: line["quantity"] for line in order_result["data"]["lines"]
        }
        # 计划领料量 = BOM 单耗 * 工单数量
        assert plan_lines[env["raw1_id"]] == 20  # 2 * 10
        assert plan_lines[env["raw2_id"]] == 10  # 1 * 10

        # 未下达前不可领料
        consume_fail = svc.consume(order_id, env["warehouse_id"], operator="测试员")
        assert consume_fail["success"] is False

        # 3. 下达
        confirm = svc.confirm_order(order_id)
        assert confirm["success"] is True
        assert confirm["data"]["status"] == "confirmed"

        # 4. 领料：扣减原料
        consume = svc.consume(order_id, env["warehouse_id"], operator="测试员")
        assert consume["success"] is True
        assert consume["data"]["status"] == "in_progress"
        for line in consume["data"]["lines"]:
            assert line["consumed_quantity"] == line["quantity"]

        # 5. 完工：成品入库
        finish = svc.finish(order_id, env["warehouse_id"], operator="测试员")
        assert finish["success"] is True
        assert finish["data"]["status"] == "done"
        assert finish["inbound"]["quantity"] == 10

        # 6. 校验库存：成品 +10，原料已扣减
        # 直接查询测试库（get_db 已被 fixture patch 到同一库）校验库存
        with inv_svc_mod.get_db() as db:
            fg_ledger = (
                db.query(InventoryLedger)
                .filter(
                    InventoryLedger.product_id == env["finish_product_id"],
                    InventoryLedger.warehouse_id == env["warehouse_id"],
                )
                .first()
            )
            assert fg_ledger is not None
            assert float(fg_ledger.available_quantity) == 10

            raw1_ledger = (
                db.query(InventoryLedger)
                .filter(
                    InventoryLedger.product_id == env["raw1_id"],
                    InventoryLedger.warehouse_id == env["warehouse_id"],
                )
                .first()
            )
            assert float(raw1_ledger.available_quantity) == 80  # 100 - 20

            raw2_ledger = (
                db.query(InventoryLedger)
                .filter(
                    InventoryLedger.product_id == env["raw2_id"],
                    InventoryLedger.warehouse_id == env["warehouse_id"],
                )
                .first()
            )
            assert float(raw2_ledger.available_quantity) == 40  # 50 - 10

    def test_consume_insufficient_stock(self, mrp_env):
        """领料时原料库存不足应失败。"""
        svc = ManufacturingService()
        env = mrp_env
        bom_result = svc.create_bom(
            {
                "code": "BOM-FG-002",
                "product_id": env["finish_product_id"],
                "product_name": "成品A",
                "quantity": 1,
                "status": "active",
                "lines": [
                    {
                        "product_id": env["raw1_id"],
                        "product_name": "原料X",
                        "quantity": 2,
                        "unit": "个",
                    }
                ],
            }
        )
        bom_id = bom_result["data"]["id"]
        order_result = svc.create_order(
            {"bom_id": bom_id, "quantity": 100, "warehouse_id": env["warehouse_id"]}
        )
        order_id = order_result["data"]["id"]
        svc.confirm_order(order_id)  # 需 200 原料X，但仅有 100

        result = svc.consume(order_id, env["warehouse_id"], operator="测试员")
        assert result["success"] is False
        assert "库存不足" in result["message"]

    def test_query_boms_and_orders(self, mrp_env):
        """查询 BOM 与工单列表。"""
        svc = ManufacturingService()
        env = mrp_env
        svc.create_bom(
            {
                "code": "BOM-Q1",
                "product_id": env["finish_product_id"],
                "product_name": "成品A",
                "quantity": 1,
                "status": "active",
                "lines": [
                    {
                        "product_id": env["raw1_id"],
                        "product_name": "原料X",
                        "quantity": 1,
                        "unit": "个",
                    }
                ],
            }
        )
        boms = svc.query_boms()
        assert boms["success"] is True
        assert boms["total"] == 1

        get_bom = svc.get_bom(boms["data"][0]["id"])
        assert get_bom["success"] is True
        assert svc.get_bom(999999)["success"] is False

        orders = svc.query_orders()
        assert orders["success"] is True
        assert orders["total"] == 0



class TestMaterialRequirements:
    def test_preview_and_order_share_aggregated_bom(self, mrp_env):
        svc = ManufacturingService()
        env = mrp_env
        bom = svc.create_bom(
            {
                "code": "BOM-PLAN",
                "product_id": env["finish_product_id"],
                "product_name": "成品A",
                "lines": [
                    {"product_id": env["raw1_id"], "product_name": "原料X", "quantity": 2},
                    {"product_id": env["raw1_id"], "product_name": "原料X", "quantity": 1},
                    {"product_id": env["raw2_id"], "product_name": "原料Y", "quantity": 1},
                ],
            }
        )
        bom_id = bom["data"]["id"]
        with inv_svc_mod.get_db() as db:
            stock = db.query(InventoryLedger).filter_by(product_id=env["raw1_id"]).one()
            stock.available_quantity = 70
            stock.reserved_quantity = 30

        preview = svc.preview_material_requirements(bom_id, 30, env["warehouse_id"])
        assert preview["success"] is True, preview
        data = preview["data"]
        assert data["reservation_created"] is False
        assert data["all_materials_sufficient"] is False
        rows = {row["product_id"]: row for row in data["materials"]}
        assert rows[env["raw1_id"]]["required_quantity"] == 90
        assert rows[env["raw1_id"]]["available_quantity"] == 70
        assert rows[env["raw1_id"]]["shortage_quantity"] == 20
        assert rows[env["raw2_id"]]["shortage_quantity"] == 0
        with inv_svc_mod.get_db() as db:
            stock = db.query(InventoryLedger).filter_by(product_id=env["raw1_id"]).one()
            assert stock.available_quantity == 70
            assert stock.reserved_quantity == 30
            assert db.query(ManufacturingOrder).count() == 0

        order = svc.create_order({"bom_id": bom_id, "quantity": 30})
        assert order["success"] is True, order
        assert len(order["data"]["lines"]) == 2
        assert {
            line["product_id"]: line["quantity"] for line in order["data"]["lines"]
        } == {pid: row["required_quantity"] for pid, row in rows.items()}

        for quantity in (0, -1, 1.5, True, "NaN"):
            assert svc.preview_material_requirements(bom_id, quantity, env["warehouse_id"])[
                "success"
            ] is False
            assert svc.create_order({"bom_id": bom_id, "quantity": quantity})["success"] is False

        from app.infrastructure.tenant_scope import tenant_scope

        with tenant_scope(2):
            assert svc.preview_material_requirements(bom_id, 30, env["warehouse_id"])[
                "success"
            ] is False

    def test_mixed_units_rejected(self, mrp_env):
        svc = ManufacturingService()
        env = mrp_env
        bom = svc.create_bom(
            {
                "code": "BOM-UNITS",
                "product_id": env["finish_product_id"],
                "product_name": "成品A",
                "lines": [
                    {"product_id": env["raw1_id"], "product_name": "原料X", "quantity": 1},
                    {
                        "product_id": env["raw1_id"],
                        "product_name": "原料X",
                        "quantity": 2,
                        "unit": "箱",
                    },
                ],
            }
        )
        bom_id = bom["data"]["id"]
        assert not svc.preview_material_requirements(bom_id, 1, env["warehouse_id"])["success"]
        assert not svc.create_order({"bom_id": bom_id, "quantity": 1})["success"]


def test_preview_material_requirements_through_registered_workflow():
    from unittest.mock import MagicMock, patch

    from app.domain.shared_services.tools_workflow_registered import _registered_router_mrp

    mock_svc = MagicMock()
    mock_svc.preview_material_requirements.return_value = {"success": True, "data": {}}
    with patch(
        "app.domain.shared_services.manufacturing_service.ManufacturingService",
        return_value=mock_svc,
    ):
        result = _registered_router_mrp(
            "preview_material_requirements",
            {"bom_id": 9, "warehouse_id": 3, "quantity": 7},
            {},
            "shared",
            "",
        )
    assert result["success"] is True
    mock_svc.preview_material_requirements.assert_called_once_with(
        bom_id=9, warehouse_id=3, quantity=7
    )


def _mes_order(env, quantity=10):
    svc = ManufacturingService()
    bom = svc.create_bom({
        "code": "BOM-MES", "product_id": env["finish_product_id"], "product_name": "成品",
        "lines": [
            {"product_id": env["raw1_id"], "product_name": "原料X", "quantity": 2},
            {"product_id": env["raw2_id"], "product_name": "原料Y", "quantity": 1},
        ],
    })["data"]
    request = {"bom_id": bom["id"], "order_no": "MES-001", "quantity": quantity,
               "warehouse_id": env["warehouse_id"]}
    order = svc.create_order(request)["data"]
    return svc, order, request


def test_mes_replay_and_tenant_scope(mrp_env):
    from app.infrastructure.tenant_scope import owned_tenant_scope

    svc, order, request = _mes_order(mrp_env)
    replay = svc.create_order(request)
    assert replay["already_posted"] and replay["data"]["id"] == order["id"]
    assert not svc.create_order({**request, "quantity": 1})["success"]
    assert not svc.create_order({**request, "order_no": "OTHER", "warehouse_id": 999})["success"]
    with owned_tenant_scope(2):
        assert not svc.get_order_execution(order["id"])["success"]
        assert not svc.confirm_order(order["id"])["success"]
        assert not svc.create_order(request)["success"]
    assert svc.get_order_execution(order["id"])["data"]["status"] == "draft"


def test_mes_failed_second_material_rolls_back_entire_order(mrp_env):
    env = mrp_env
    svc, order, _ = _mes_order(env)
    oid, warehouse = order["id"], env["warehouse_id"]
    with mrp_svc_mod.get_db() as db:
        last = db.query(InventoryLedger).filter_by(product_id=env["raw2_id"]).one()
        last.available_quantity = last.quantity = 1
    assert svc.confirm_order(oid)["success"]
    assert not svc.consume(oid, warehouse)["success"]
    detail = svc.get_order_execution(oid)["data"]
    assert detail["movements"] == [] and detail["status"] == "confirmed"
    assert all(line["consumed_quantity"] == 0 for line in detail["lines"])
    with mrp_svc_mod.get_db() as db:
        first = db.query(InventoryLedger).filter_by(product_id=env["raw1_id"]).one()
        assert first.available_quantity == 100


def test_mes_lot_issue_replay_and_evidence(mrp_env):
    env = mrp_env
    svc, order, _ = _mes_order(env)
    oid, warehouse = order["id"], env["warehouse_id"]
    with mrp_svc_mod.get_db() as db:
        original = db.query(InventoryLedger).filter_by(product_id=env["raw1_id"]).one()
        original.batch_no = "UNDATED"
        for batch, days, stock, reserved in (("EXPIRED", -1, 40, 0), ("EARLY", 1, 10, 4)):
            db.add(
                InventoryLedger(
                    product_id=original.product_id,
                    warehouse_id=warehouse,
                    unit="个",
                    batch_no=batch,
                    expire_date=date.today() + timedelta(days=days),
                    quantity=stock,
                    reserved_quantity=reserved,
                    available_quantity=stock - reserved,
                )
            )
    assert svc.confirm_order(oid)["success"]
    assert svc.consume(oid, warehouse, operator="MES工人")["success"]
    assert svc.consume(oid, warehouse)["success"]
    assert not svc.consume(oid, 99)["success"]
    assert svc.finish(oid, warehouse)["success"]
    assert svc.finish(oid, warehouse)["inbound"]["already_posted"]
    assert not svc.finish(oid, 99)["success"]
    movements = svc.get_order_execution(oid)["data"]["movements"]
    raw1 = [
        (row["batch_no"], row["quantity"], row["operator"])
        for row in movements
        if row["product_id"] == env["raw1_id"]
    ]
    assert raw1 == [("EARLY", -6, "MES工人"), ("UNDATED", -14, "MES工人")]
    assert len(movements) == 4
    with mrp_svc_mod.get_db() as db:
        balances = {
            row.batch_no: (row.available_quantity, row.reserved_quantity)
            for row in db.query(InventoryLedger).filter_by(product_id=env["raw1_id"])
        }
        assert balances == {"UNDATED": (86, 0), "EARLY": (0, 4), "EXPIRED": (40, 0)}


def test_mes_historical_missing_issue_evidence_blocks_finish(mrp_env):
    svc, order, _ = _mes_order(mrp_env)
    with mrp_svc_mod.get_db() as db:
        row = db.query(ManufacturingOrder).filter_by(id=order["id"]).one()
        row.status = "in_progress"
        for line in row.lines:
            line.consumed_quantity = line.quantity
    assert not svc.finish(order["id"], mrp_env["warehouse_id"])["success"]
    detail = svc.get_order_execution(order["id"])["data"]
    assert detail["status"] == "in_progress" and detail["movements"] == []


def test_mes_recovers_legacy_partially_posted_documents(mrp_env):
    svc, order, _ = _mes_order(mrp_env)
    oid, warehouse = order["id"], mrp_env["warehouse_id"]
    assert svc.confirm_order(oid)["success"]
    assert svc.inventory_service.inventory_out(
        mrp_env["raw1_id"], warehouse, 20, reference_type="manufacturing", reference_id=oid
    )["success"]
    assert svc.consume(oid, warehouse)["success"]
    assert svc.inventory_service.inventory_in(
        mrp_env["finish_product_id"],
        warehouse,
        10,
        reference_type="manufacturing",
        reference_id=oid,
    )["success"]
    assert svc.finish(oid, warehouse)["inbound"]["already_posted"]
    assert len(svc.get_order_execution(oid)["data"]["movements"]) == 3


def test_mes_concurrent_transitions_post_once(mrp_env):
    from app.infrastructure.tenant_scope import owned_tenant_scope

    svc, order, _ = _mes_order(mrp_env)
    oid, warehouse = order["id"], mrp_env["warehouse_id"]
    assert svc.confirm_order(oid)["success"]

    def compete(operation):
        barrier = Barrier(2)

        def worker():
            with owned_tenant_scope(1):
                barrier.wait(timeout=10)
                return operation(oid, warehouse)

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(worker) for _ in range(2)]
            outcomes = [attempt.result(timeout=15) for attempt in attempts]
        assert all(result["success"] for result in outcomes), outcomes

    compete(svc.consume)
    compete(svc.finish)
    with mrp_svc_mod.get_db() as db:
        assert db.query(InventoryTransaction).count() == 3
        assert (
            db.query(InventoryLedger)
            .filter_by(product_id=mrp_env["finish_product_id"])
            .one()
            .quantity
            == 10
        )
