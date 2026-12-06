import json
from typing import cast

from sqlalchemy import select, update

from app.db.models import ShipmentRecord
from app.db.session import get_db
from app.domain.shipment.aggregates import Shipment
from app.domain.shipment.ports import ShipmentRepository
from app.infrastructure.mappers.shipment_mapper import shipment_to_db, shipment_to_domain


class SQLAlchemyShipmentRepository(ShipmentRepository):
    """发货单仓储 SQLAlchemy 实现"""

    def _to_domain(self, db_record: ShipmentRecord) -> Shipment:
        """将数据库记录转换为领域对象"""
        return shipment_to_domain(db_record)

    def _to_db_model(self, shipment: Shipment) -> dict:
        """将领域对象转换为数据库模型"""
        return shipment_to_db(shipment)

    def save(self, shipment: Shipment) -> Shipment:
        """保存发货单"""
        with get_db() as db:
            if shipment.id:
                existing = db.query(ShipmentRecord).filter(ShipmentRecord.id == shipment.id).first()
                if existing:
                    for key, value in self._to_db_model(shipment).items():
                        setattr(existing, key, value)
                    db.commit()
                    db.refresh(existing)
                    return self._to_domain(existing)

            db_record = ShipmentRecord(**self._to_db_model(shipment))
            db.add(db_record)
            db.commit()
            db.refresh(db_record)
            shipment.id = db_record.id
            return shipment

    def save_creation_event(self, shipment, event, result_fields):
        from app.db.models.shipment import ShipmentCreationReceipt
        from app.db.models.tenant import Tenant
        from app.domain.context.current_request import current_tenant_id, owned_tenant_scope
        from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
        from app.infrastructure.persistence.shipment_creation_receipt import shipment_inputs

        if event.event_type != "shipment.created":
            raise ValueError("事件不是原发货创建申请")
        event_id = event.metadata.event_id
        digest = canonical_digest(shipment_inputs(event.payload))
        table = ShipmentCreationReceipt
        with get_db() as db:
            # The conditional UPDATE obtains a write lock before reading on both SQLite and
            # PostgreSQL. Only the admitted producer can have created this original receipt.
            match = [table.event_id == event_id, table.input_digest == digest]
            current = current_tenant_id()
            if current is not None:
                match.append(table.tenant_id == current)
            if db.execute(update(table).where(*match).values(input_digest=digest)).rowcount != 1:
                raise ValueError("发货原事件缺失，或企业与原始内容不一致")
            receipt = db.get(table, event_id)
            if canonical_digest(json.loads(receipt.inputs)) != digest:
                raise ValueError("发货原件内容无法核验")
            tenant = receipt.tenant_id
            with owned_tenant_scope(tenant):
                if (
                    db.execute(
                        select(Tenant.id)
                        .where(Tenant.id == tenant, Tenant.is_active.is_(True))
                        .with_for_update()
                    ).scalar_one_or_none()
                    is None
                ):
                    raise ValueError("发货原企业已停用或无法核实")
                if receipt.shipment_id is not None:
                    record = (
                        db.query(ShipmentRecord)
                        .filter_by(id=receipt.shipment_id, tenant_id=tenant)
                        .one_or_none()
                    )
                    if record is None or record.creation_event_id != event_id:
                        raise ValueError("原发货单已删除或身份无法核实")
                    result = json.loads(receipt.result or "null")
                    if not isinstance(result, dict) or result.get("id") != receipt.shipment_id:
                        raise ValueError("原发货回执无法核实")
                    return result, True
                record = ShipmentRecord(
                    tenant_id=tenant, creation_event_id=event_id, **self._to_db_model(shipment)
                )
                db.add(record)
                db.flush()
                shipment.id = record.id
                result = {**shipment.to_dict(), **result_fields}
                receipt.shipment_id = record.id
                receipt.result = json.dumps(result, ensure_ascii=False, allow_nan=False)
                db.flush()
                return result, False

    def find_by_id(self, shipment_id: int) -> Shipment | None:
        """根据 ID 查询发货单"""
        with get_db() as db:
            record = db.query(ShipmentRecord).filter(ShipmentRecord.id == shipment_id).first()
            return self._to_domain(record) if record else None

    def find_by_order_number(self, order_number: str) -> Shipment | None:
        """根据订单号查询发货单"""
        try:
            shipment_id = int(order_number)
            return self.find_by_id(shipment_id)
        except ValueError:
            return None

    def find_all(self, page: int = 1, per_page: int = 20) -> list[Shipment]:
        """查询所有发货单（分页）"""
        with get_db() as db:
            offset = (page - 1) * per_page
            records = (
                db.query(ShipmentRecord)
                .order_by(ShipmentRecord.created_at.desc())
                .limit(per_page)
                .offset(offset)
                .all()
            )
            return [self._to_domain(r) for r in records]

    def find_by_unit(self, unit_name: str) -> list[Shipment]:
        """根据购买单位查询发货单"""
        with get_db() as db:
            records = (
                db.query(ShipmentRecord)
                .filter(ShipmentRecord.purchase_unit == unit_name)
                .order_by(ShipmentRecord.created_at.desc())
                .all()
            )
            return [self._to_domain(r) for r in records]

    def delete(self, shipment_id: int) -> bool:
        """删除发货单"""
        with get_db() as db:
            record = db.query(ShipmentRecord).filter(ShipmentRecord.id == shipment_id).first()
            if record:
                db.delete(record)
                db.commit()
                return True
            return False

    def count(self) -> int:
        """统计发货单总数"""
        with get_db() as db:
            return cast("int", db.query(ShipmentRecord).count())
