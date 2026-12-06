"""ETL target adapter registry."""

from app.application.elt.errors import EltError
from app.application.elt.targets.targets_base import (
    PreviewDecision,
    TargetAdapter,
    TargetField,
    json_safe,
)
from app.application.elt.targets.batch import (
    AbnormalAdapter,
    AttendanceAdapter,
    ExportCsvAdapter,
    ExportXlsxAdapter,
    WebhookAdapter,
)
from app.application.elt.targets.customer_products import CustomerProductsAdapter
from app.application.elt.targets.customers import CustomerAdapter
from app.application.elt.targets.products import ProductAdapter
from app.application.elt.targets.dynamic import DynamicTableAdapter
from app.application.elt.targets.knowledge import KnowledgeAdapter
from app.application.elt.targets.helpers import assert_safe_webhook_url as _assert_safe_webhook_url
from app.application.elt.targets.orders import PurchaseOrderAdapter, ShipmentAdapter

_ADAPTERS: dict[str, TargetAdapter] = {
    adapter.type: adapter
    for adapter in (
        KnowledgeAdapter(),
        AbnormalAdapter(),
        DynamicTableAdapter(),
        CustomerProductsAdapter(),
        CustomerAdapter(),
        ProductAdapter(),
        PurchaseOrderAdapter(),
        ShipmentAdapter(),
        AttendanceAdapter(),
        ExportXlsxAdapter(),
        ExportCsvAdapter(),
        WebhookAdapter(),
    )
}


def get_adapter(target_type: str) -> TargetAdapter:
    adapter = _ADAPTERS.get(str(target_type or "").strip())
    if adapter is None:
        raise EltError("ELT_TARGET_UNSUPPORTED", f"不支持的目标类型: {target_type}")
    return adapter


def target_capabilities() -> list[dict]:
    return [adapter.capability() for adapter in _ADAPTERS.values()]


__all__ = [
    "PreviewDecision",
    "TargetAdapter",
    "TargetField",
    "get_adapter",
    "json_safe",
    "target_capabilities",
]
