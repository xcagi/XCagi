"""
任务上下文服务：维护用户当前结构化任务状态，支持多轮补齐。
"""

from __future__ import annotations

from app.neuro_bus.event_publisher_mixin import NeuroEventPublisherMixin
from app.utils.async_task.task_context import TaskContextService as _TaskContextService


class TaskContextService(_TaskContextService, NeuroEventPublisherMixin):
    """Legacy domain facade retaining method-level NeuroBus tracing.

    Explicit aliases allow the existing instrumentation to wrap methods in this
    class's namespace without changing the uninstrumented utility class.
    """

    get = _TaskContextService.get
    set = _TaskContextService.set
    clear = _TaskContextService.clear
    set_last_customer = _TaskContextService.set_last_customer
    get_last_customer = _TaskContextService.get_last_customer
    cleanup = _TaskContextService.cleanup


_task_context_service: TaskContextService | None = None


def get_task_context_service() -> TaskContextService:
    global _task_context_service
    if _task_context_service is None:
        _task_context_service = TaskContextService()
    return _task_context_service


# NEURO-DDD: 为 Services 层类添加 instrumentation
from app.neuro_bus.neuro_service_instrumentation import instrument_service_layer_class

instrument_service_layer_class(
    TaskContextService, "app.domain.shared_services.task_context_service"
)
