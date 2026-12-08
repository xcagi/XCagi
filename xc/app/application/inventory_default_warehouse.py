"""租户默认仓库初始化（新装 / 旧版升级后没有仓库时的显式初始化）。

背景：销售闭环发货按 ``current_tenant_default`` 解析仓库，要求当前租户至少有
一个 active 仓库；而新装库与从旧版升级的库都不会自带仓库，桌面「库存管理」
页也没有建仓入口，用户只会看到「当前租户下无可用仓库」。

本模块只做一件事：在 **当前租户** 下幂等地确保存在一个 active 仓库。

- 已有任一 active 仓库 → 原样返回，不新建；
- 本租户的默认仓库曾被软删除 → 重新启用；
- 否则新建 ``默认仓库``，编码带租户号（``warehouses.code`` 全局唯一）。

租户隔离：调用方必须给出明确的 ``tenant_id``；所有读写都在 ``tenant_scope``
内进行，新仓库显式打标该租户，绝不复用或改写其他租户的仓库。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db.models import Warehouse
from app.infrastructure.tenant_scope import tenant_id_for_write, tenant_scope

DEFAULT_WAREHOUSE_NAME = "默认仓库"


def default_warehouse_code(tenant_id: int) -> str:
    return f"WH-T{int(tenant_id)}-DEFAULT"


def _first_active(db: Any, tid: int) -> Any:
    return (
        db.query(Warehouse)
        .filter(Warehouse.status == "active", Warehouse.tenant_id == tid)
        .order_by(Warehouse.id.asc())
        .first()
    )


def ensure_default_warehouse(db: Any, tenant_id: int) -> tuple[Any, bool]:
    """确保 ``tenant_id`` 至少有一个 active 仓库；返回 ``(仓库, 是否本次新建或重新启用)``。

    不 ``commit``，由调用方决定事务边界。
    """
    if tenant_id is None:
        raise ValueError("初始化仓库必须指定租户")
    tid = tenant_id_for_write(int(tenant_id))
    with tenant_scope(tid):
        existing = _first_active(db, tid)
        if existing is not None:
            return existing, False
        base_code = default_warehouse_code(tid)
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            insert = sqlite_insert
        elif dialect == "postgresql":
            insert = pg_insert
        else:
            raise ValueError("默认仓库初始化仅支持 SQLite/PostgreSQL")
        # The globally unique code arbitrates concurrent initializers; never read
        # another tenant's row to decide whether a candidate code can be used.
        for attempt in range(16):
            code = base_code if attempt == 0 else f"{base_code}-{attempt:06X}"
            previous = (
                db.query(Warehouse).filter(Warehouse.code == code, Warehouse.tenant_id == tid).first()
            )
            if previous is not None:
                if previous.status == "active":
                    return previous, False
                previous.status = "active"
                previous.updated_at = datetime.now()
                db.flush()
                return previous, True
            # The explicit tenant_id_for_write check above protects this DML,
            # which does not run the ORM before_flush ownership hook.
            statement = (
                insert(Warehouse)
                .values(
                    code=code,
                    name=DEFAULT_WAREHOUSE_NAME,
                    type="normal",
                    status="active",
                    tenant_id=tid,
                    created_at=datetime.now(),
                )
                .on_conflict_do_nothing(index_elements=[Warehouse.code])
                .returning(Warehouse)
            )
            warehouse = db.execute(statement).scalar_one_or_none()
            if warehouse is not None:
                return warehouse, True
            # A competing initializer for this tenant may have won the insert.
            existing = _first_active(db, tid)
            if existing is not None:
                return existing, False
        raise ValueError("默认仓库编码冲突，无法在有限次数内分配")


def warehouse_setup_status(db: Any, tenant_id: int) -> dict[str, Any]:
    """当前租户的仓库初始化状态（只读）。"""
    tid = int(tenant_id)
    with tenant_scope(tid):
        active = (
            db.query(Warehouse)
            .filter(Warehouse.status == "active", Warehouse.tenant_id == tid)
            .count()
        )
    return {"initialized": active > 0, "active_warehouses": int(active)}


def verify_warehouse_setup(step: Any, output: dict, context: dict) -> dict:
    """Verify the original approved receipt and tenant warehouse from independent storage."""
    from app.application.agent_orchestrator.tool_permission import (
        _fingerprint,
        _reread_claim,
        idempotency_scope_key,
    )
    from app.application.agent_orchestrator.verification_readback import _report
    from app.application.agent_orchestrator.verification_transactions import _transaction_read_scope

    source = "inventory_warehouse_sql"
    value = output.get("data")
    if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] <= 0:
        return _report("inconclusive", "result_inventory_identity_missing", source)
    key = idempotency_scope_key(context, step.tool_id, step.action, step.params)
    receipt = _reread_claim(key, durable_read_only=True)
    if not receipt or receipt.get("inflight") or not isinstance(receipt.get("output"), dict):
        return _report("inconclusive", "result_receipt_unavailable", source)
    if (
        receipt.get("fingerprint") != _fingerprint(step.params, context)
        or receipt["output"] != output
    ):
        return _report("failed", "result_receipt_mismatch", source)
    with _transaction_read_scope(context, {"shipment.edit"}, source) as (db, tenant):
        warehouse = db.query(Warehouse).filter_by(id=value["id"], tenant_id=tenant).one_or_none()
        if (
            warehouse is None
            or warehouse.status != "active"
            or (warehouse.code, warehouse.name, warehouse.status)
            != (value.get("code"), value.get("name"), value.get("status"))
        ):
            return _report("failed", "result_inventory_warehouse_mismatch", source)
        return _report(
            "verified",
            "result_inventory_warehouse_verified",
            source,
            warehouse_id=warehouse.id,
            tenant_id=tenant,
            warehouse_status=warehouse.status,
        )


__all__ = [
    "DEFAULT_WAREHOUSE_NAME",
    "default_warehouse_code",
    "ensure_default_warehouse",
    "warehouse_setup_status",
]
