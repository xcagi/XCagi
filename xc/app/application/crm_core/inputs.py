"""Validate the CRM command fields before touching the sales ledger."""

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from app.domain.product.sales_quote_inputs import validated_quote_items


class CrmError(ValueError):
    def __init__(self, message: str, status: int = 400, *, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.detail = {"message": message, **details} if details else message


def text_field(data, key, limit, *, required=False):
    value = data.get(key)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise CrmError(f"{key} 必须是文本")
    value = value.strip()
    if required and not value:
        raise CrmError(f"缺少字段 {key}")
    if len(value) > limit:
        raise CrmError(f"{key} 最长 {limit} 个字符")
    return value or None


def record_id(value):
    if type(value) is int and 0 < value < 2**63:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        number = int(value)
        if 0 < number < 2**63:
            return number
    raise CrmError("记录编号必须是有效的正整数")


def amount_field(value):
    try:
        amount = Decimal(str(value))
        if (
            not amount.is_finite()
            or not 0 <= amount < 10**16
            or amount != amount.quantize(Decimal(".01"))
        ):
            raise ValueError
    except (ValueError, InvalidOperation):
        raise CrmError("商机金额必须是非负数，最多两位小数") from None
    return amount


def due_date(value):
    if value in (None, ""):
        return None
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise CrmError("下次跟进时间格式无效") from None
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


def digest(values):
    encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return sha256(encoded.encode()).hexdigest()


def quote_fields(data):
    raw = data.get("items")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 200:
        raise CrmError("每张报价单需要 1 至 200 条明细")
    try:
        rows = validated_quote_items(raw)
    except ValueError as exc:
        raise CrmError(str(exc)) from exc
    items = []
    total = Decimal(0)
    for raw_item in rows:
        item = {}
        for key, limit in (
            ("product_name", 200),
            ("model_number", 100),
            ("unit", 20),
            ("specification", 200),
        ):
            value = text_field(raw_item, key, limit)
            if value:
                item[key] = value
        if raw_item.get("product_id") not in (None, ""):
            item["product_id"] = record_id(raw_item["product_id"])
        if not any(key in item for key in ("product_id", "product_name", "model_number")):
            raise CrmError("报价明细需要产品名称、型号或编号")
        for key in ("quantity", "unit_price"):
            value = raw_item[key]
            if value >= 10**14 or value != value.quantize(Decimal(".0001")):
                raise CrmError("报价数量或单价超出范围，最多四位小数")
            item[key] = format(value.normalize(), "f")
        total += raw_item["unit_price"] * raw_item["quantity"]
        if total >= 10**16:
            raise CrmError("报价总额超出范围")
        items.append(item)
    currency = (text_field(data, "currency", 3) or "CNY").upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise CrmError("币种必须是三位字母代码")
    return {"items": items, "currency": currency}
