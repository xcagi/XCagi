"""在 Service / Mixin 上复用的 NeuroBus 领域事件发布逻辑。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.neuro_bus.bus import get_neuro_bus
from app.neuro_bus.events.events_base import EventPriority, NeuroEvent
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def build_domain_event(
    event_type: str, payload: dict[str, Any], *, source: str, priority: EventPriority,
    parent: NeuroEvent | None = None,
) -> NeuroEvent:
    if parent is not None and "task_id" in parent.payload:
        payload = {"task_id": parent.payload["task_id"], **payload}
    return NeuroEvent(
        event_type=event_type,
        payload=payload,
        source=source,
        priority=priority,
        metadata=parent.metadata.child() if parent is not None else None,
    ).with_source(source)


def publish_domain_event(
    event_type: str,
    payload: dict[str, Any],
    *,
    source: str,
    priority: EventPriority,
    bus_factory: Callable[[], Any],
    event_logger: logging.Logger,
    bus=None,
    parent: NeuroEvent | None = None,
) -> str:
    """Publish through the existing bus; preserve the caller's source and failure policy."""
    try:
        if bus is None:
            bus = bus_factory()
        event = build_domain_event(event_type, payload, source=source, priority=priority, parent=parent)
        if not bus.publish(event):
            event_logger.warning("事件未入队 %s", event_type)
            return ""
        return event.metadata.event_id
    except RECOVERABLE_ERRORS as exc:
        event_logger.warning("发布事件失败 %s: %s", event_type, exc)
        return ""


class NeuroEventPublisherMixin:
    """为服务类提供统一的 ``_publish_event``，避免各处复制粘贴。"""

    def _publish_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        priority: EventPriority | None = None,
        *,
        bus=None,
        parent: NeuroEvent | None = None,
    ) -> str:
        if priority is None:
            priority = EventPriority.NORMAL
        return publish_domain_event(
            event_type,
            payload,
            source=self.__class__.__name__,
            priority=priority,
            bus_factory=get_neuro_bus,
            event_logger=logger,
            bus=bus,
            parent=parent,
        )
