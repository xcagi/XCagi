"""MODstore 订单事件桥接：payment.paid → FHD NeuroBus + 回款核销样板。

实现 `AI_EMPLOYEE_ORDER_HANDLING_SSOT.md` §6 P0-3：让「支付成功」事件进入 FHD 编排层，
消除「AI 不知道订单」断点。消费方依据 `PAYMENT_CONTRACT.md` §4 envelope 契约，
禁止在桥接层自定义事件格式。

职责：
  1. 验签（HMAC-SHA256，见 PAYMENT_CONTRACT HTTP 投递头）。
  2. 解析 `payment.paid` envelope 并校验必填字段。
  3. 幂等去重（envelope.id = "<type>:<aggregate_id>"）。
  4. 发布 `order.paid` 到 FHD NeuroBus。
  5. 履约样板：自动挂回款核销，把订单串进客户流水线（闭环终点）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from contextlib import closing
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from app.utils.operational_errors import RECOVERABLE_ERRORS

if TYPE_CHECKING:
    from app.neuro_bus.events.events_base import EventMetadata

logger = logging.getLogger(__name__)

PAID_EVENT_TYPE = "payment.paid"
REQUIRED_PAID_FIELDS = ("out_trade_no", "user_id", "subject", "total_amount")


def bridge_secret() -> str:
    """读取接收订单通知使用的共享密钥。"""
    return (os.environ.get("MODSTORE_ORDER_WEBHOOK_SECRET") or "").strip()


def verify_signature(
    raw: bytes,
    signature: str | None,
    *,
    timestamp: str | None = None,
    event_id: str | None = None,
) -> bool:
    """校验 `X-Modstore-Webhook-Signature: sha256=<hmac>` 头。

    与 MODstore ``webhook_dispatcher._signature`` 保持一致：
    ``HMAC-SHA256(secret, "{timestamp}.{event_id}.{body}")``。
    """
    secret = bridge_secret()
    if not secret:
        logger.warning("modstore webhook 未配置签名密钥 (event_id=%s)", event_id)
        return False
    if not signature:
        logger.warning(
            "modstore webhook 缺少 X-Modstore-Webhook-Signature 头 (event_id=%s)", event_id
        )
        return False
    msg = f"{timestamp or ''}.{event_id or ''}.".encode() + raw
    expected = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    sig = signature.strip()
    ok = sig.isascii() and hmac.compare_digest(f"sha256={expected}", sig)
    if ok:
        logger.info("modstore webhook 验签通过 (event_id=%s)", event_id)
    else:
        logger.warning("modstore webhook 验签失败 (event_id=%s, timestamp=%s)", event_id, timestamp)
    return ok


def event_dedup_key(envelope: dict[str, Any]) -> str:
    """幂等键：优先 envelope.id，回退 aggregate_id。"""
    return str(envelope.get("id") or envelope.get("aggregate_id") or "").strip()


def parse_paid_envelope(envelope: dict[str, Any]) -> dict[str, Any] | None:
    """按 PAYMENT_CONTRACT §4 解析 `payment.paid` envelope，返回 data 或 None。"""
    if not isinstance(envelope, dict):
        logger.warning("modstore webhook body 非 dict: %r", type(envelope).__name__)
        return None
    if envelope.get("type") != PAID_EVENT_TYPE:
        logger.warning(
            "modstore webhook 事件类型不符，期望 %s 实际 %r",
            PAID_EVENT_TYPE,
            envelope.get("type"),
        )
        return None
    data = envelope.get("data")
    if not isinstance(data, dict):
        logger.warning("modstore webhook envelope.data 非 dict (id=%s)", envelope.get("id"))
        return None
    for field in REQUIRED_PAID_FIELDS:
        if field not in data:
            logger.warning("payment.paid 缺必填字段 %s (id=%s)", field, envelope.get("id"))
            return None
    try:
        amount = Decimal(str(data["total_amount"]))
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    logger.info(
        "modstore webhook 解析成功 type=%s id=%s out_trade_no=%s",
        PAID_EVENT_TYPE,
        envelope.get("id"),
        data.get("out_trade_no"),
    )
    return data


def emit_paid_event(
    data: dict[str, Any], *, parent: EventMetadata | None = None
) -> bool:
    """发布 `order.paid` 到 FHD NeuroBus；总线不可用时降级为日志（不阻断）。"""
    try:
        from app.neuro_bus.bus import get_neuro_bus
        from app.neuro_bus.events.events_base import NeuroEvent

        event = (
            NeuroEvent(
                event_type="order.paid",
                payload={
                    "out_trade_no": data["out_trade_no"],
                    "user_id": data.get("user_id"),
                    "subject": data.get("subject", ""),
                    "total_amount": data.get("total_amount", ""),
                    "order_kind": data.get("order_kind", ""),
                    "_source": "modstore-payment.paid",
                },
                metadata=parent.child() if parent is not None else None,
            )
            .with_source("modstore")
            .with_domain("order")
        )
        ok = bool(get_neuro_bus().publish(event))
        if ok:
            logger.info("order.paid 已发布到 NeuroBus (out_trade_no=%s)", data["out_trade_no"])
        else:
            logger.warning(
                "order.paid 发布到 NeuroBus 返回 False (out_trade_no=%s)", data["out_trade_no"]
            )
        return ok
    except RECOVERABLE_ERRORS:
        logger.exception("emit order.paid failed out_trade_no=%s", data.get("out_trade_no"))
        return False


def _record_reconciliation_if_user(data: dict[str, Any]) -> bool:
    """履约样板：payment.paid → 自动挂回款核销，把订单串进客户流水线。"""
    try:
        uid = int(data.get("user_id") or 0)
        if uid <= 0:
            logger.info("payment.paid 无 user_id，跳过核销: %s", data["out_trade_no"])
            return True
        from app.domain.shared_services.user_cs_pipeline import record_reconciliation

        record_reconciliation(
            uid,
            amount_yuan=str(data["total_amount"]),
            order_ref=str(data["out_trade_no"]),
            source="order_bridge:payment.paid",
        )
        logger.info(
            "payment.paid 已挂回款核销 user_id=%s out_trade_no=%s amount=%s",
            uid,
            data.get("out_trade_no"),
            data.get("total_amount"),
        )
        return True
    except RECOVERABLE_ERRORS:
        logger.exception("record_reconciliation failed out_trade_no=%s", data["out_trade_no"])
        return False


def ingest_paid_event(
    envelope: dict[str, Any],
    *,
    hmac_signature: str | None = None,
    raw: bytes | None = None,
    timestamp: str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """处理一个 `payment.paid` envelope，返回处理结果。"""
    if any(value is not None for value in (raw, hmac_signature, timestamp, event_id)):
        if raw is None or not verify_signature(
            raw, hmac_signature, timestamp=timestamp, event_id=event_id
        ):
            logger.warning("ingest_paid_event 拒绝：验签失败 (event_id=%s)", event_id)
            return {"accepted": False, "reason": "invalid_signature"}

    data = parse_paid_envelope(envelope)
    if data is None:
        logger.warning("ingest_paid_event 拒绝：envelope 无效 (event_id=%s)", event_id)
        return {"accepted": False, "reason": "invalid_envelope"}

    from app.desktop_runtime.desktop_runtime_paths import get_desktop_data_dir
    from app.neuro_bus.bus import get_neuro_bus
    from app.neuro_bus.event_store import EventStore, EventStoreMode, InvalidEventError
    from app.neuro_bus.events.events_base import EventMetadata, NeuroEvent
    from app.utils.process_lock import exclusive_file_lock

    key = event_dedup_key(envelope) or str(data.get("out_trade_no") or "").strip()
    if not key:
        return {"accepted": False, "reason": "invalid_envelope"}
    correlation_id = hashlib.sha256(key.encode()).hexdigest()
    identity = "modstore.payment.paid:" + correlation_id
    fingerprint = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    receipt_data = {"fingerprint": fingerprint}
    complete_id = identity + ":complete"
    unknown = {"accepted": False, "reason": "delivery_unknown", "reconciliation_required": True}
    result = {"accepted": True, "out_trade_no": data["out_trade_no"], "emitted": True}
    directory = get_desktop_data_dir() / "data"
    directory.mkdir(parents=True, exist_ok=True)
    # First-open WAL negotiation competes before SQLite's transaction lock is active.
    # Release the bootstrap lock before claiming an order or publishing anything.
    with exclusive_file_lock(
        directory / "order_event_receipts.init.lock", blocking=True, timeout=5, reject_symlink=True
    ):
        store = EventStore(EventStoreMode.SQLITE, str(directory / "order_event_receipts.sqlite"))
    with closing(store):
        previous = store.get_admitted_event(identity)
        if previous is not None:
            if previous.payload != receipt_data:
                return {"accepted": False, "reason": "event_identity_conflict"}
            if store.get_admitted_event(complete_id) is not None:
                return {**result, "deduped": True}
            return unknown
        # A stopped bus has received nothing. Leave both the order and its
        # claim untouched so the sender can redeliver after service recovery.
        if not get_neuro_bus().is_running:
            return {"accepted": False, "reason": "bus_unavailable", "retryable": True}

        def marker(
            marker_id: str, kind: str, *, parent: EventMetadata | None = None
        ) -> NeuroEvent:
            metadata = (
                parent.child()
                if parent is not None
                else EventMetadata(correlation_id=correlation_id)
            )
            metadata.event_id = marker_id
            metadata.source = "modstore"
            metadata.domain = "order"
            return NeuroEvent(
                kind, receipt_data, metadata=metadata, preserve_queue_identity=True
            )

        started = marker(identity, "order.delivery.started")
        try:
            claim = store.admit(started)
        except InvalidEventError:
            # A concurrent owner may have admitted the same ID since our read.
            winner = store.get_admitted_event(identity)
            if winner is None:
                raise
            if winner.payload != receipt_data:
                return {"accepted": False, "reason": "event_identity_conflict"}
            return unknown
        if not claim.newly_admitted:
            return unknown
        emitted = emit_paid_event(data, parent=started.metadata)
        reconciled = _record_reconciliation_if_user(data)
        # An unconfirmed transport result or an interruption after the claim
        # might already have caused effects. Never blindly dispatch it again.
        if not emitted or not reconciled:
            return {**unknown, "emitted": emitted}
        store.admit(marker(complete_id, "order.delivery.completed", parent=started.metadata))
        return {**result, "deduped": False}


__all__ = [
    "PAID_EVENT_TYPE",
    "bridge_secret",
    "event_dedup_key",
    "ingest_paid_event",
    "parse_paid_envelope",
    "verify_signature",
]
