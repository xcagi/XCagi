"""核心 app service 的 NeuroBus 真实落地消费者。

背景（2026-06-22 落地）：Application 层多个核心服务已在 default-ON 路径
（``XCAGI_NEURO_INTENT`` 默认开启）发布领域事件（``application.*``），但此前**没有任何
消费者**订阅这些精确 event_type —— 事件进入总线后命中 ``No handlers for event`` 被直接丢弃，
属于「只发布、无消费」的 SHALLOW 采用。

本模块为核心业务服务补齐**真实消费者 + 持久副作用**，使其达到「真实落地（REAL）」标准
（produce → consume → 持久 side-effect，且在运行期默认路径生效）：

- ``unit_products_import`` → ``application.products.imported``：持久落库 + 失效产品列表缓存。
- ``conversation``         → ``application.conversation.message_saved``：持久落库（会话消息投影）。
- ``customer``             → ``application.customer.changed``：持久落库 + 失效产品/客户读缓存。
- ``chat`` / ``approval``   → 对话轮次与审批变更的脱敏身份、状态审计。

副作用统一写入 :class:`app.db.models.neuro_event_log.NeuroEventLog`（应用主库，dev/test/prod
一致可用、可查询、可对账），不依赖仅在特定部署存在的 Redis；产品/客户缓存失效为**尽力而为**的
额外真实副作用（无 Redis 时安全 no-op）。消费者经 ``bus.subscribe(精确 event_type, handler)``
注册（与 Product 领域处理器同一机制），按 event_type 精确路由，与发布端一一对应。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Table, exists, literal, select

from app.neuro_bus.bus_subscriptions import subscribe_domain_consumer
from app.neuro_bus.events.events_base import NeuroEvent
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

# 已对这些 engine（按 id 去重）确保过建表，避免每次事件都做一次反射检查。
_ensured_binds: set[int] = set()


# Keep audit projections bounded; never cut a serialized JSON document in half.
_AUDIT_LIMIT = 4000
_IDENTITY_FIELDS = (
    "tenant_id",
    "life_id",
    "task_id",
    "run_id",
    "request_id",
    "turn_id",
    "conversation_id",
    "session_id",
    "user_id",
    "actor_id",
    "mod_id",
    "approval_id",
    "approval_request_no",
    "approval_row_id",
    "flow_id",
    "applicant_id",
    "message_id",
    "message_ids",
    "order_id",
    "customer_id",
    "product_id",
)
_OBSERVATION_FIELDS = (*_IDENTITY_FIELDS, "action", "success", "execution_state", "history_status")
_OBSERVATION_TYPES = {
    "application.chat.received",
    "application.chat.completed",
    "application.approval.changed",
}


def _audit_payload(event: NeuroEvent) -> str:
    payload = event.payload
    if event.event_type in _OBSERVATION_TYPES:
        # Do not persist chat previews, response contents, approval opinions or
        # arbitrary extension data in the new audit projection.
        payload = {
            key: value
            for key in _OBSERVATION_FIELDS
            if (value := payload.get(key)) is not None
            and (
                type(value) in (str, int, bool)
                or (
                    key == "message_ids"
                    and isinstance(value, list)
                    and all(type(item) is int and item > 0 for item in value)
                )
            )
        }
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    if len(encoded) <= _AUDIT_LIMIT:
        return encoded

    # Older producers may include large business data. Preserve complete
    # identity/status fields that fit and explicitly mark the omitted content.
    projection: dict[str, Any] = {"_audit_truncated": True}
    for key in _OBSERVATION_FIELDS:
        if key not in payload:
            continue
        candidate = {**projection, key: payload[key]}
        if len(json.dumps(candidate, ensure_ascii=False, default=str)) <= _AUDIT_LIMIT:
            projection = candidate
    return json.dumps(projection, ensure_ascii=False, default=str)


def _write_audit_once(db, model, values: dict[str, Any]) -> int:
    """Use the original event identity, with the host database as the arbiter."""
    event_id = values["event_id"]
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("missing audit event identity")
    values = {**values, "audit_key": hashlib.sha256(event_id.encode("utf-8")).hexdigest()}
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        raise ValueError("event audit requires the host SQLite or PostgreSQL database")

    # The single write statement also checks pre-migration rows. New writes
    # contend on the unique derived key, not on an in-process cache or a
    # read-then-insert race. Historical duplicate rows are never deleted.
    source = select(
        *(literal(value, type_=model.__table__.c[key].type) for key, value in values.items())
    ).where(~exists().where(model.event_id == event_id))
    statement = (
        insert(model)
        .from_select(list(values), source)
        .on_conflict_do_nothing(index_elements=["audit_key"])
    )
    db.execute(statement)
    rows = db.scalars(select(model).where(model.event_id == event_id).order_by(model.id)).all()
    if not rows:
        raise ValueError("audit identity conflict: original event not found")
    # Retry-time trace spans and cache effects may change; do not rewrite the
    # original observation. Different business content must not get its ACK.
    fields = ("event_type", "domain", "source", "correlation_id", "causation_id")
    expected_payload = json.dumps(json.loads(values["payload"]), sort_keys=True, ensure_ascii=False)
    for row in rows:
        if any(getattr(row, field) != values[field] for field in fields) or json.dumps(
            json.loads(row.payload), sort_keys=True, ensure_ascii=False
        ) != expected_payload:
            raise ValueError("audit identity conflict: original projection differs")
    return int(rows[0].id)


def _persist_event_log(
    event: NeuroEvent, *, side_effect: str = "", raise_on_failure: bool = False
) -> int | None:
    """将一条已消费事件持久化到 ``neuro_event_log``，返回行 id（兼容调用失败返回 None；总线消费者传播失败）。

    durable side-effect：写应用主库一行。表按需惰性创建（``checkfirst``），因此无需依赖
    ``init_db`` 的建表顺序，在 dev/test/prod 任意环境都成立。
    """
    try:
        from app.db import SessionLocal
        from app.db.models.neuro_event_log import NeuroEventLog

        meta = event.metadata
        with SessionLocal() as db:
            bind = db.get_bind()
            if bind is not None and id(bind) not in _ensured_binds:
                cast("Table", NeuroEventLog.__table__).create(bind=bind, checkfirst=True)
                _ensured_binds.add(id(bind))

            row_id = _write_audit_once(
                db,
                NeuroEventLog,
                {
                    "created_at": datetime.now(),
                    "event_type": event.event_type,
                    "domain": getattr(meta, "domain", "") or "",
                    "source": getattr(meta, "source", "") or "",
                    "correlation_id": getattr(meta, "correlation_id", "") or "",
                    "event_id": meta.event_id,
                    "causation_id": meta.causation_id,
                    "trace_id": meta.trace_id,
                    "span_id": meta.span_id,
                    "parent_span_id": meta.parent_span_id,
                    "payload": _audit_payload(event),
                    "side_effect": side_effect,
                },
            )
            db.commit()
            logger.debug(
                "[ApplicationConsumers] 持久化事件 %s -> neuro_event_log#%s",
                event.event_type,
                row_id,
            )
            return row_id
    except RECOVERABLE_ERRORS as exc:  # 总线层已隔离，这里只保证不静默丢可观测性
        logger.warning(
            "[ApplicationConsumers] 持久化事件失败 type=%s: %s",
            event.event_type,
            type(exc).__name__,
        )
        if raise_on_failure:
            raise
        return None


def _invalidate_product_cache_best_effort() -> bool:
    """尽力失效产品读缓存（无 Redis 时安全 no-op）。返回是否成功调用失效。"""
    try:
        from app.domain.shared_services.products_service import ProductsService

        ProductsService()._invalidate_product_cache()
        return True
    except RECOVERABLE_ERRORS as exc:
        logger.debug("[ApplicationConsumers] 产品缓存失效跳过: %s", exc)
        return False


async def handle_products_imported(event: NeuroEvent) -> dict[str, Any]:
    """消费 ``application.products.imported``：持久落库 + 失效产品列表缓存。"""
    invalidated = _invalidate_product_cache_best_effort()
    row_id = _persist_event_log(
        event,
        side_effect="product_cache_invalidated" if invalidated else "persisted",
        raise_on_failure=True,
    )
    return {"success": row_id is not None, "event_log_id": row_id, "cache_invalidated": invalidated}


async def handle_conversation_message_saved(event: NeuroEvent) -> dict[str, Any]:
    """消费 ``application.conversation.message_saved``：持久落库（会话消息投影）。"""
    return await handle_application_observation(event)


async def handle_customer_changed(event: NeuroEvent) -> dict[str, Any]:
    """消费 ``application.customer.changed``：持久落库 + 失效产品/客户读缓存。

    客户增删改会影响以客户维度聚合的产品/单位列表缓存，故一并尽力失效。
    """
    invalidated = _invalidate_product_cache_best_effort()
    row_id = _persist_event_log(
        event,
        side_effect="customer_cache_invalidated" if invalidated else "persisted",
        raise_on_failure=True,
    )
    return {"success": row_id is not None, "event_log_id": row_id, "cache_invalidated": invalidated}


async def handle_application_observation(event: NeuroEvent) -> dict[str, Any]:
    """Persist observations, not business success or authorization facts."""
    row_id = _persist_event_log(event, side_effect="persisted", raise_on_failure=True)
    return {"success": row_id is not None, "event_log_id": row_id}


# 发布端 event_type → 消费者 的精确映射（与 application_neuro_bridge 的 _publish 一一对应）。
_CONSUMERS: tuple[tuple[str, Any], ...] = (
    ("application.products.imported", handle_products_imported),
    ("application.conversation.message_saved", handle_conversation_message_saved),
    ("application.customer.changed", handle_customer_changed),
    ("application.chat.received", handle_application_observation),
    ("application.chat.completed", handle_application_observation),
    ("application.approval.changed", handle_application_observation),
)


def register_application_event_consumers(bus) -> int:
    """注册核心 app service 的真实消费者到总线。返回注册数量。"""
    count = 0
    for event_type, handler in _CONSUMERS:
        subscribe_domain_consumer(bus, event_type, handler)
        count += 1
    logger.info(
        "[ApplicationConsumers] 已注册 %s 个核心 app service 消费者: %s",
        count,
        ", ".join(t for t, _ in _CONSUMERS),
    )
    return count
