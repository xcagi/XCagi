"""MRP 生产制造服务模块

提供 BOM 管理、生产工单下达、领料、完工入库等业务逻辑。
"""

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import false
from sqlalchemy.exc import IntegrityError

from app.db.models import InventoryLedger, InventoryTransaction, Warehouse
from app.db.models.mrp import Bom, BomLine, ManufacturingOrder, ManufacturingOrderLine
from app.db.session import get_db
from app.domain.context.current_request import current_tenant_id
from app.domain.shared_services.inventory_service import InventoryService
from app.domain.shared_services.manufacturing_work_reports import completion_report_error
from app.domain.task_lifecycle.write_authority import write_transaction_guard
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _production_quantity(value: Any) -> int:
    """Manufacturing orders store a positive integer quantity."""
    if isinstance(value, bool):
        raise ValueError("生产数量必须为正整数")
    try:
        number = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError) as exc:
        raise ValueError("生产数量必须为正整数") from exc
    if not number.is_finite() or not 1 <= number <= 2147483647:
        raise ValueError("生产数量必须为正整数")
    if number != number.to_integral_value():
        raise ValueError("生产数量必须为正整数")
    return int(number)


def _material_requirements(bom: Bom, quantity: int) -> list[dict[str, Any]]:
    """Preserve the existing per-unit BOM semantics and aggregate like materials."""
    if bom.status != "active" or not bom.lines:
        raise ValueError("BOM 未启用或没有原料明细")
    requirements: dict[int, dict[str, Any]] = {}
    for line in bom.lines:
        amount = Decimal(str(line.quantity or 0))
        if not amount.is_finite() or amount <= 0:
            raise ValueError("BOM 原料数量必须为正数")
        if line.product_id == bom.product_id or not line.unit:
            raise ValueError("BOM 原料身份或计量单位无效")
        row = requirements.setdefault(
            line.product_id,
            {
                "product_id": line.product_id,
                "product_name": line.product_name,
                "unit": line.unit,
                "required_quantity": Decimal(0),
            },
        )
        if row["unit"] != line.unit:
            raise ValueError("同一原料存在不同计量单位，须先统一单位")
        row["required_quantity"] += amount * quantity
        if row["required_quantity"] >= Decimal("100000000000000"):
            raise ValueError("原料需求超过库存数量字段范围")
    return list(requirements.values())


def _orders(db):
    tenant = current_tenant_id()
    return db.query(ManufacturingOrder).filter(
        ManufacturingOrder.tenant_id == tenant if tenant is not None else false()
    )


def _movements(db, order_id: int):
    return (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.tenant_id == current_tenant_id(),
            InventoryTransaction.reference_type == "manufacturing",
            InventoryTransaction.reference_id == order_id,
        )
        .order_by(InventoryTransaction.id)
    )


def _transition(db, order_id: int, before: str, after: str):
    # The conditional write serializes competing workers on SQLite and PostgreSQL.
    query = _orders(db).filter(ManufacturingOrder.id == order_id)
    changed = query.filter(ManufacturingOrder.status == before).update(
        {ManufacturingOrder.status: after, ManufacturingOrder.updated_at: datetime.now()},
        synchronize_session=False,
    )
    return query.first(), changed == 1


def _order_replay(order, bom_id, quantity, warehouse_id):
    if order is not None and (order.bom_id, order.quantity, order.warehouse_id) == (
        bom_id,
        quantity,
        warehouse_id,
    ):
        return {"success": True, "data": order.to_dict(), "already_posted": True}
    return {"success": False, "message": "工单号已使用，请核对原始订单参数"}


def _matches_movement(row, product_id, warehouse_id, quantity):
    return (row.product_id, row.warehouse_id, row.quantity) == (product_id, warehouse_id, quantity)


def _verified_issues(order, movements, *, warehouse_id=None):
    """Each issued material must reconcile to its plan and physical lot receipts."""
    lines = {line.product_id: line for line in order.lines}
    if not lines or len(lines) != len(order.lines):
        raise ValueError("工单用料行缺失或重复，须核对库存流水")
    issued: dict[int, Decimal] = {}
    seen = set()
    for row in movements:
        key = (row.product_id, row.ledger_id)
        if (
            row.product_id not in lines
            or row.ledger_id is None
            or key in seen
            or row.quantity >= 0
            or (warehouse_id is not None and row.warehouse_id != warehouse_id)
        ):
            raise ValueError("领料记录与工单不符，须核对库存流水")
        seen.add(key)
        issued[row.product_id] = issued.get(row.product_id, Decimal(0)) - row.quantity
    for pid, line in lines.items():
        if (
            line.quantity <= 0
            or (pid in issued and issued[pid] != line.quantity)
            or (line.consumed_quantity or 0) not in (0, issued.get(pid, 0))
        ):
            raise ValueError("领料数量与工单不符，须核对库存流水")
    return issued


def _available_material_stock(row, unit):
    if row.unit != unit:
        raise ValueError("库存与 BOM 原料单位不一致")
    physical = Decimal(str(row.quantity or 0))
    free = Decimal(str(row.available_quantity or 0))
    reserved = Decimal(str(row.reserved_quantity or 0))
    if min(physical, free, reserved) < 0 or physical != free + reserved:
        raise ValueError("库存账实基线异常，须先核对")
    return free


class ManufacturingService:
    """MRP 生产制造服务类"""

    def __init__(self) -> None:
        self.inventory_service = InventoryService()

    @staticmethod
    def _decimal_to_float(value: Any) -> Any:
        if isinstance(value, Decimal):
            return float(value)
        return value

    # ------------------------------------------------------------------
    # BOM 管理
    # ------------------------------------------------------------------
    def create_bom(self, data: dict[str, Any]) -> dict[str, Any]:
        """创建 BOM 及多条 BomLine。"""
        with get_db() as db:
            try:
                bom = Bom(
                    code=data.get("code"),
                    product_id=data.get("product_id"),
                    product_name=data.get("product_name"),
                    quantity=data.get("quantity", 1),
                    status=data.get("status", "active"),
                    created_at=datetime.now(),
                    updated_at=datetime.now(),
                )
                for line in data.get("lines", []):
                    bom.lines.append(
                        BomLine(
                            product_id=line.get("product_id"),
                            product_name=line.get("product_name"),
                            quantity=self._decimal_to_float(line.get("quantity", 0)),
                            unit=line.get("unit", "个"),
                        )
                    )
                db.add(bom)
                db.commit()
                db.refresh(bom)
                return {"success": True, "data": bom.to_dict()}
            except RECOVERABLE_ERRORS as e:
                db.rollback()
                logger.error("创建 BOM 失败: %s", e)
                return {"success": False, "message": str(e)}

    def query_boms(
        self,
        status: str | None = None,
        product_id: int | None = None,
        page: int = 1,
        per_page: int = 50,
    ) -> dict[str, Any]:
        with get_db() as db:
            query = db.query(Bom)
            if status:
                query = query.filter(Bom.status == status)
            if product_id:
                query = query.filter(Bom.product_id == product_id)
            total = query.count()
            items = (
                query.order_by(Bom.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
            )
            return {
                "success": True,
                "data": [bom.to_dict() for bom in items],
                "total": total,
                "page": page,
                "per_page": per_page,
            }

    def get_bom(self, bom_id: int) -> dict[str, Any]:
        with get_db() as db:
            bom = db.query(Bom).filter(Bom.id == bom_id).first()
            if not bom:
                return {"success": False, "message": "BOM 不存在"}
            return {"success": True, "data": bom.to_dict()}

    def preview_material_requirements(
        self, bom_id: int, quantity: Any, warehouse_id: int
    ) -> dict[str, Any]:
        """Read-only single-level material demand and warehouse free-stock snapshot."""
        tenant_id = current_tenant_id()
        if tenant_id is None:
            return {"success": False, "message": "缺少企业租户上下文"}
        try:
            quantity = _production_quantity(quantity)
        except ValueError as exc:
            return {"success": False, "message": str(exc)}
        with get_db() as db:
            bom = db.query(Bom).filter(Bom.id == bom_id, Bom.tenant_id == tenant_id).first()
            if bom is None:
                return {"success": False, "message": "BOM 不存在"}
            warehouse = (
                db.query(Warehouse)
                .filter(
                    Warehouse.id == warehouse_id,
                    Warehouse.tenant_id == tenant_id,
                    Warehouse.status == "active",
                )
                .first()
            )
            if warehouse is None:
                return {"success": False, "message": "仓库不存在或未启用"}
            try:
                requirements = _material_requirements(bom, quantity)
            except ValueError as exc:
                return {"success": False, "message": str(exc)}
            product_ids = [row["product_id"] for row in requirements]
            ledgers = (
                db.query(InventoryLedger)
                .filter(
                    InventoryLedger.tenant_id == tenant_id,
                    InventoryLedger.warehouse_id == warehouse_id,
                    InventoryLedger.product_id.in_(product_ids),
                )
                .all()
            )
            by_product: dict[int, list[InventoryLedger]] = {
                row["product_id"]: [] for row in requirements
            }
            for ledger in ledgers:
                by_product[ledger.product_id].append(ledger)
            rows = []
            for row in requirements:
                available = Decimal(0)
                for ledger in by_product[row["product_id"]]:
                    if ledger.expire_date and ledger.expire_date < datetime.now().date():
                        continue
                    try:
                        available += _available_material_stock(ledger, row["unit"])
                    except ValueError as exc:
                        return {"success": False, "message": str(exc)}
                required = row["required_quantity"]
                shortage = max(Decimal(0), required - available)
                rows.append(
                    {
                        **row,
                        "required_quantity": float(required),
                        "available_quantity": float(available),
                        "shortage_quantity": float(shortage),
                    }
                )
            return {
                "success": True,
                "data": {
                    "bom_id": bom.id,
                    "quantity": quantity,
                    "warehouse_id": warehouse.id,
                    "scope": "single_level_bom",
                    "reservation_created": False,
                    "all_materials_sufficient": all(row["shortage_quantity"] == 0 for row in rows),
                    "materials": rows,
                },
                "message": "单级物料需求预估；不锁定库存，不代表实际领料已完成",
            }

    # ------------------------------------------------------------------
    # 生产工单
    # ------------------------------------------------------------------
    def create_order(self, data: dict[str, Any]) -> dict[str, Any]:
        """按 bom_id/quantity 生成生产工单，并根据 BOM 展开生成工单用料行。"""
        try:
            quantity = _production_quantity(data.get("quantity", 1))
        except ValueError as exc:
            return {"success": False, "message": str(exc)}
        order_no = data.get("order_no") or f"MO-{uuid4().hex}"
        if not isinstance(order_no, str) or not order_no.strip() or len(order_no) > 50:
            return {"success": False, "message": "工单号无效"}
        order_no = order_no.strip()
        bom_id, warehouse_id = data.get("bom_id"), data.get("warehouse_id")
        with get_db() as db, write_transaction_guard.get()(db):
            try:
                existing = _orders(db).filter_by(order_no=order_no).first()
                if existing is not None:
                    return _order_replay(existing, bom_id, quantity, warehouse_id)
                if (
                    warehouse_id is not None
                    and db.query(Warehouse.id)
                    .filter_by(id=warehouse_id, status="active", tenant_id=current_tenant_id())
                    .first()
                    is None
                ):
                    return {"success": False, "message": "仓库不存在或未启用"}
                bom = db.query(Bom).filter_by(id=bom_id, tenant_id=current_tenant_id()).first()
                if not bom:
                    return {"success": False, "message": "BOM 不存在"}

                try:
                    requirements = _material_requirements(bom, quantity)
                except ValueError as exc:
                    return {"success": False, "message": str(exc)}

                order = ManufacturingOrder(
                    order_no=order_no,
                    bom_id=bom.id,
                    product_id=bom.product_id,
                    product_name=bom.product_name,
                    quantity=quantity,
                    warehouse_id=data.get("warehouse_id"),
                    status="draft",
                    created_at=datetime.now(),
                    updated_at=datetime.now(),
                )
                db.add(order)
                db.flush()

                for requirement in requirements:
                    db.add(
                        ManufacturingOrderLine(
                            order_id=order.id,
                            product_id=requirement["product_id"],
                            product_name=requirement["product_name"],
                            quantity=requirement["required_quantity"],
                            consumed_quantity=0,
                            unit=requirement["unit"],
                        )
                    )
                db.commit()
                db.refresh(order)
                return {"success": True, "data": order.to_dict()}
            except IntegrityError:
                db.rollback()
                existing = _orders(db).filter_by(order_no=order_no).first()
                if existing is not None:
                    return _order_replay(existing, bom_id, quantity, warehouse_id)
                return {"success": False, "message": "工单未创建，请核对单号与关联数据"}
            except RECOVERABLE_ERRORS as e:
                db.rollback()
                logger.error("创建生产工单失败: %s", e)
                return {
                    "success": False,
                    "error_code": "storage_error",
                    "message": "生产工单写入失败",
                }

    def confirm_order(self, order_id: int) -> dict[str, Any]:
        """工单下达：draft → confirmed。"""
        with get_db() as db, write_transaction_guard.get()(db):
            order, changed = _transition(db, order_id, "draft", "confirmed")
            if order is None:
                return {"success": False, "message": "工单不存在"}
            if not changed and order.status != "confirmed":
                return {"success": False, "message": f"工单状态 {order.status} 不可下达"}
            return {"success": True, "message": "工单已下达", "data": order.to_dict()}

    def consume(
        self, order_id: int, warehouse_id: int, operator: str | None = None
    ) -> dict[str, Any]:
        """All material postings and the order transition share one transaction."""
        with get_db() as db, write_transaction_guard.get()(db):
            order, changed = _transition(db, order_id, "confirmed", "in_progress")
            if order is None:
                return {"success": False, "message": "工单不存在"}
            if not changed and order.status not in {"in_progress", "done"}:
                return {"success": False, "message": f"工单状态 {order.status} 不可领料"}

            posted = _movements(db, order_id).filter_by(transaction_type="out").all()
            try:
                issued = _verified_issues(order, posted, warehouse_id=warehouse_id)
            except ValueError as exc:
                db.rollback()
                return {"success": False, "message": str(exc)}
            if not changed and len(issued) != len(order.lines):
                db.rollback()
                return {"success": False, "message": "领料流水不完整，须先核对"}
            if changed and len(issued) != len(order.lines):
                # Lock warehouse before ledgers, matching inventory_out lock ordering.
                warehouse = (
                    db.query(Warehouse.id)
                    .filter_by(id=warehouse_id, tenant_id=order.tenant_id, status="active")
                    .with_for_update()
                    .first()
                )
                if warehouse is None:
                    db.rollback()
                    return {"success": False, "message": "仓库不存在或未启用"}
            if changed:
                for line in order.lines:
                    if line.product_id not in issued:
                        result = self._issue_line(db, order, line, warehouse_id, operator)
                        if not result.get("success"):
                            db.rollback()
                            return result
                    line.consumed_quantity = line.quantity
            return {
                "success": True,
                "message": "领料成功",
                "data": order.to_dict(),
                "consumed": [float(line.quantity) for line in order.lines],
            }

    def _issue_line(self, db, order, line, warehouse_id, operator):
        # FEFO for dated lots, FIFO for undated lots, stable ID as final tie-break.
        ledgers = (
            db.query(InventoryLedger)
            .filter(
                InventoryLedger.tenant_id == order.tenant_id,
                InventoryLedger.product_id == line.product_id,
                InventoryLedger.warehouse_id == warehouse_id,
                (InventoryLedger.expire_date.is_(None))
                | (InventoryLedger.expire_date >= datetime.now().date()),
            )
            .order_by(
                InventoryLedger.expire_date.asc().nulls_last(),
                InventoryLedger.in_date.asc().nulls_last(),
                InventoryLedger.id,
            )
            .with_for_update()
            .all()
        )
        remaining = line.quantity
        for ledger in ledgers:
            try:
                amount = min(remaining, _available_material_stock(ledger, line.unit))
            except ValueError as exc:
                return {"success": False, "message": str(exc)}
            if not amount:
                continue
            if Decimal(str(float(amount))) != amount:
                return {"success": False, "message": "单批领料数量超过库存服务精度"}
            result = self.inventory_service.inventory_out(
                product_id=line.product_id,
                warehouse_id=warehouse_id,
                quantity=float(amount),
                batch_no=ledger.batch_no,
                location_id=ledger.location_id,
                reference_type="manufacturing",
                reference_id=order.id,
                operator=operator,
                remark=f"生产领料-工单{order.id}",
                session=db,
                manufacturing_ledger_id=ledger.id,
            )
            if not result.get("success"):
                return result
            remaining -= amount
        if remaining:
            return {"success": False, "message": f"原料 {line.product_name} 可用库存不足"}
        return {"success": True}

    def finish(
        self, order_id: int, warehouse_id: int, operator: str | None = None
    ) -> dict[str, Any]:
        """Commit the finished-stock receipt and order state together."""
        with get_db() as db, write_transaction_guard.get()(db):
            order, changed = _transition(db, order_id, "in_progress", "done")
            if order is None:
                return {"success": False, "message": "工单不存在"}
            if not changed and order.status != "done":
                return {"success": False, "message": f"工单状态 {order.status} 不可完工"}
            if changed:
                report_error = completion_report_error(db, order)
                if report_error:
                    db.rollback()
                    return {"success": False, "message": report_error}
            issued = _movements(db, order_id).filter_by(transaction_type="out").all()
            try:
                totals = _verified_issues(order, issued)
            except ValueError as exc:
                db.rollback()
                return {"success": False, "message": str(exc)}
            if any(
                totals.get(line.product_id) != line.quantity
                or line.consumed_quantity != line.quantity
                for line in order.lines
            ):
                db.rollback()
                return {"success": False, "message": "工单缺少完整的实际领料凭证，须先核对"}
            receipts = _movements(db, order_id).filter_by(transaction_type="in").limit(2).all()
            if receipts or not changed:
                if len(receipts) != 1 or not _matches_movement(
                    receipts[0], order.product_id, warehouse_id, order.quantity
                ):
                    db.rollback()
                    return {"success": False, "message": "完工入库记录与工单不符，须核对库存流水"}
                inbound = {
                    "ledger_id": receipts[0].ledger_id,
                    "quantity": order.quantity,
                    "already_posted": True,
                }
            else:
                result = self.inventory_service.inventory_in(
                    product_id=order.product_id,
                    warehouse_id=warehouse_id,
                    quantity=float(order.quantity),
                    reference_type="manufacturing",
                    reference_id=order_id,
                    operator=operator,
                    remark=f"生产完工入库-工单{order_id}",
                    session=db,
                )
                if not result.get("success"):
                    db.rollback()
                    return result
                inbound = result["data"]
            return {
                "success": True,
                "message": "完工入库成功",
                "data": order.to_dict(),
                "inbound": inbound,
            }

    def get_order_execution(self, order_id: int) -> dict[str, Any]:
        """Return the authoritative order plus its persisted stock movements."""
        with get_db() as db:
            order = _orders(db).filter_by(id=order_id).first()
            if order is None:
                return {"success": False, "message": "工单不存在"}
            movements = [
                {
                    "transaction_id": row.id,
                    "ledger_id": row.ledger_id,
                    "transaction_type": row.transaction_type,
                    "product_id": row.product_id,
                    "warehouse_id": row.warehouse_id,
                    "location_id": row.location_id,
                    "batch_no": row.batch_no,
                    "quantity": float(row.quantity),
                    "operator": row.operator,
                    "transaction_date": row.transaction_date.isoformat(),
                }
                for row in _movements(db, order_id).all()
            ]
            return {"success": True, "data": {**order.to_dict(), "movements": movements}}

    def query_orders(
        self,
        status: str | None = None,
        product_id: int | None = None,
        page: int = 1,
        per_page: int = 50,
    ) -> dict[str, Any]:
        with get_db() as db:
            query = db.query(ManufacturingOrder)
            if status:
                query = query.filter(ManufacturingOrder.status == status)
            if product_id:
                query = query.filter(ManufacturingOrder.product_id == product_id)
            total = query.count()
            items = (
                query.order_by(ManufacturingOrder.id.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
                .all()
            )
            return {
                "success": True,
                "data": [order.to_dict() for order in items],
                "total": total,
                "page": page,
                "per_page": per_page,
            }


# NEURO-DDD: 为 Services 层类添加 instrumentation
from app.neuro_bus.neuro_service_instrumentation import instrument_service_layer_class

instrument_service_layer_class(
    ManufacturingService, "app.domain.shared_services.manufacturing_service"
)
