"""
OCRService Domain Event Handlers (V2)

Auto-generated event handlers for ocr domain
"""

import logging
from typing import Any

from app.neuro_bus import bus as neuro_bus
from app.neuro_bus.bus_subscriptions import subscribe_domain_consumer
from app.neuro_bus.event_publisher_mixin import publish_domain_event
from app.neuro_bus.events.events_base import EventPriority, NeuroEvent
from app.neuro_bus.events.ocr_events import (
    OCRBatchProcessingCompletedEvent,
    OCRTaskCompletedEvent,
    OCRTaskSubmittedEvent,
)

logger = logging.getLogger(__name__)


def _publish_event(
    event_type: str,
    payload: dict[str, Any],
    *,
    bus=None,
    parent: NeuroEvent | None = None,
    source: str = "OCRServiceDomain",
    priority: EventPriority = EventPriority.NORMAL,
) -> str:
    """发布 NeuroBus 事件；任何异常仅记录日志。"""
    return publish_domain_event(
        event_type,
        payload,
        source=source,
        priority=priority,
        bus_factory=neuro_bus.get_neuro_bus,
        event_logger=logger,
        bus=bus,
        parent=parent,
    )


def archive_financial_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    """归档回单到财务流水（简化入口，供测试和未来兼容）。"""
    logger.warning("[OCRServiceDomain] No posted financial receipt for OCR input")
    return {"success": False, "transaction_id": None, "reconciliation_required": True}


async def handle_ocr_completed(event: NeuroEvent, *, bus=None) -> dict[str, Any]:
    """处理 ``ocr.completed`` 事件的兼容入口（供端到端测试使用）。"""
    payload = dict(event.payload or {})
    doc_type = str(payload.get("doc_type") or "").lower()
    request_id = payload.get("request_id") or payload.get("ocr_request_id") or ""
    fields = payload.get("fields") or {}

    if doc_type == "invoice":
        inbound_event = {
            "ocr_request_id": request_id,
            "supplier_id": fields.get("supplier_id"),
            "warehouse_id": fields.get("warehouse_id"),
            "items": fields.get("items") or [],
            "total_amount": fields.get("total_amount") or payload.get("total_amount") or 0,
            "invoice_no": fields.get("invoice_no"),
            "applicant_id": payload.get("applicant_id"),
            "doc_type": doc_type,
            "text": payload.get("text"),
        }
        event_id = _publish_event(
            "inventory.auto_inbound_requested",
            inbound_event,
            bus=bus,
            parent=event,
        )
        return {
            "success": bool(event_id),
            "event_type": "inventory.auto_inbound_requested",
            "event_id": event_id,
            **({} if event_id else {"reconciliation_required": True}),
        }

    if doc_type == "receipt":
        receipt = archive_financial_receipt(
            {
                "ocr_request_id": request_id,
                "amount": fields.get("amount"),
                "counterparty": fields.get("counterparty"),
                "transaction_date": fields.get("transaction_date"),
                "receipt_no": fields.get("receipt_no"),
                "text": payload.get("text"),
            }
        )
        transaction_id = receipt.get("transaction_id")
        if receipt.get("success") is not True or not transaction_id:
            return {
                "success": False,
                "event_type": event.event_type,
                "reconciliation_required": True,
                "transaction_id": None,
            }
        return {
            "success": True,
            "event_type": "financial_receipt.archived",
            "transaction_id": transaction_id,
        }

    logger.warning("[OCRServiceDomain] 未支持的 doc_type: %s", doc_type)
    return {"success": False, "event_type": "ocr.completed", "doc_type": doc_type}


class OCRServiceDomainHandlers:
    """OCRService 领域事件处理器"""

    def __init__(self, bus=None):
        self.bus = neuro_bus.get_neuro_bus() if bus is None else bus

    def register(self):
        """注册所有事件处理器"""
        subscribe_domain_consumer(self.bus, "ocr.task_submitted", self.handle_task_submitted)
        subscribe_domain_consumer(self.bus, "ocr.task_completed", self.handle_task_completed)
        subscribe_domain_consumer(self.bus, "ocr.completed", handle_ocr_completed, bind_bus=True)
        subscribe_domain_consumer(self.bus, "ocr.batch_started", self.handle_batch_started)
        logger.info("[OCRServiceDomain] 已注册事件处理器")

    async def handle_task_submitted(self, event: NeuroEvent) -> dict[str, Any]:
        """处理 task_submitted 事件"""
        logger.info("[OCRServiceDomain] 处理 task_submitted: %s", event.payload)
        if isinstance(event, OCRTaskSubmittedEvent):
            logger.info("[OCRServiceDomain] Task ID: %s", event.payload.get("task_id"))
        return {"success": True, "event_type": "ocr.task_submitted"}

    async def handle_task_completed(self, event: NeuroEvent) -> dict[str, Any]:
        """处理 task_completed 事件"""
        logger.info("[OCRServiceDomain] 处理 task_completed: %s", event.payload)
        if isinstance(event, OCRTaskCompletedEvent):
            logger.info("[OCRServiceDomain] Result: %s", event.payload.get("result"))
        return {"success": True, "event_type": "ocr.task_completed"}

    async def handle_batch_started(self, event: NeuroEvent) -> dict[str, Any]:
        """处理 batch_started 事件"""
        logger.info("[OCRServiceDomain] 处理 batch_started: %s", event.payload)
        if isinstance(event, OCRBatchProcessingCompletedEvent):
            logger.info("[OCRServiceDomain] Batch: %s", event.payload.get("batch_id"))
        return {"success": True, "event_type": "ocr.batch_started"}


# 全局处理器实例
_handlers: OCRServiceDomainHandlers | None = None


def get_ocr_handlers() -> OCRServiceDomainHandlers:
    """获取领域处理器单例"""
    global _handlers
    if _handlers is None:
        _handlers = OCRServiceDomainHandlers()
    return _handlers


def register_ocr_domain_handlers(bus):
    """注册所有 OCR 领域事件处理器到 NeuroBus"""
    handlers = OCRServiceDomainHandlers(bus)
    handlers.register()
    logger.info("[OCRDomain] 所有事件处理器已注册")
