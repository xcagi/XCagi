"""Purchase line precision, execution identifiers and matching original inbound receipts."""
import hashlib
import json
import logging
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.db.models import PurchaseInbound
from app.domain.shared_services.accounting_values import valid_journal_amount
from app.domain.shared_services.purchase_event_delivery import purchase_event_receipts
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _line_values(item):
    try:
        quantity = Decimal(str(item.get("quantity", 0)))
        price = Decimal(str(item.get("unit_price", 0)))
        if (
            not quantity.is_finite()
            or not price.is_finite()
            or quantity <= 0
            or price < 0
            or quantity != quantity.quantize(Decimal("0.0001"))
            or price != price.quantize(Decimal("0.0001"))
        ):
            raise ValueError("采购数量或单价无效")
        return quantity, price
    except InvalidOperation as exc:
        raise ValueError("采购数量或单价无效") from exc


def _line_amount(quantity: Decimal, price: Decimal) -> Decimal:
    """Per-line currency amount matches persisted NUMERIC(18, 2) and journal totals."""
    return (quantity * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _purchase_write_line(item):
    """Validate the existing NUMERIC(18,4) columns and numeric receipt before writing."""
    quantity, price = _line_values(item)
    scale = Decimal("0.0001")
    for value in (quantity, price):
        if value >= Decimal("100000000000000"):
            raise ValueError("采购数量或单价超出可存储精度")
        encoded = float(value)
        if Decimal(str(encoded)) != value or Decimal.from_float(encoded).quantize(scale) != value:
            raise ValueError("采购数量或单价超出可存储精度")
    try:
        amount = _line_amount(quantity, price)
    except InvalidOperation as exc:
        raise ValueError("采购明细金额超出可存储精度") from exc
    if not valid_journal_amount(amount):
        raise ValueError("采购明细金额超出可存储精度")
    return quantity, price, amount


def _purchase_write_total(total: Decimal) -> Decimal:
    if not valid_journal_amount(total):
        raise ValueError("采购单据总金额超出可存储精度")
    return total


def purchase_execution_number(action: str, run_id: str, step_id: str, tenant_id: str) -> str:
    """Use original AgentRun identity in the existing unique business document number."""
    if not all((run_id, step_id, tenant_id)):
        raise ValueError("采购执行缺少原任务身份")
    digest = hashlib.sha256(
        json.dumps([action, run_id, step_id, str(tenant_id)], separators=(",", ":")).encode()
    ).hexdigest()[:36]
    return ("AGPI-" if action == "create_inbound" else "AGPO-") + digest


def _existing_auto_inbound(db, numbers, data):
    """Compare only original accounting fields retained in the tenant's receipt."""
    receipts = db.query(PurchaseInbound).filter(PurchaseInbound.inbound_no.in_(numbers)).all()
    if not receipts:
        return None
    matches = False
    if len(receipts) == 1:
        receipt = receipts[0]
        fields = ("product_id", "order_item_id", "batch_no", "location_id", "remark")
        rows = sorted(receipt.items, key=lambda item: item.id)
        items = data.get("items") or []
        matches = (
            all(
                getattr(receipt, key) == data.get(key)
                for key in ("supplier_id", "warehouse_id", "order_id")
            )
            and len(rows) == len(items)
            and all(
                all(getattr(row, key) == item.get(key) for key in fields)
                and row.unit == item.get("unit", "个")
                and (row.quantity, row.unit_price) == _line_values(item)
                for row, item in zip(rows, items, strict=True)
            )
        )
    return {
        "success": False,
        "reconciliation_required": True,
        "event_receipts": purchase_event_receipts(db, receipts[0].id, receipts[0].tenant_id)
        if matches
        else [],
        "reason": "followup_unconfirmed" if matches else "event_receipt_conflict",
        "message": "原事件入库单已存在，后续审批投递结果待核对"
        if matches
        else "原事件与持久入库单不一致",
    }


def confirmed_order_receipt(service, expected):
    """Check the original row using a new tenant-scoped session after a lost commit reply."""
    try:
        readback = service.get_purchase_order(expected["id"])
    except RECOVERABLE_ERRORS:
        logger.warning("无法核实采购订单提交结果", exc_info=True)
        return False
    return readback.get("success") is True and all(
        readback["data"].get(key) == value for key, value in expected.items()
    )


def order_created_delivery(receipt, items, total_amount):
    try:
        from app.neuro_bus.domains.order_domain import get_order_domain

        queued = get_order_domain().emit_order_created(
            order_id=str(receipt["id"]),
            customer_id=str(receipt["supplier_id"] or ""),
            items=list(items),
            total_amount=total_amount,
        )
    except RECOVERABLE_ERRORS:
        logger.warning("采购订单已提交，事件入队结果待核对", exc_info=True)
        queued = False
    return {"status": "queued" if queued is True else "unconfirmed"}
