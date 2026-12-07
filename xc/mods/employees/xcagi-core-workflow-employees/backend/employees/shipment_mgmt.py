"""打印后从宿主按购买单位回读出货记录。"""

from __future__ import annotations

import json
from pathlib import Path

from app.mod_sdk.errors import RECOVERABLE_ERRORS

EMPLOYEE_ID = "shipment_mgmt"


async def _audit_items(ctx: dict, unit: str) -> list[dict] | None:
    read = ctx.get("http_get")
    if not callable(read):
        return None
    base = str(ctx.get("host_base_url") or "http://127.0.0.1:5000").rstrip("/")
    response = await read(
        base + "/api/shipment/shipment-records/records",
        params={"unit": unit, "per_page": 5},
        timeout=30,
    )
    if (
        not isinstance(response, dict)
        or response.get("ok") is not True
        or response.get("status") != 200
    ):
        return None
    body = json.loads(response.get("text") or "null")
    if (
        not isinstance(body, dict)
        or body.get("success") is not True
        or body.get("ok", True) is not True
        or not isinstance(body.get("data"), list)
    ):
        return None
    items = []
    for row in body["data"][:5]:
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not int
            or row["id"] <= 0
            or not isinstance(row.get("purchase_unit"), str)
            or (unit and row["purchase_unit"].strip() != unit)
            or "tenant_id" not in row
            or row["tenant_id"] != (ctx.get("tenant_id") or None)
        ):
            return None
        items.append({key: row.get(key) for key in ("id", "purchase_unit", "status")})
    if items:
        # Keep the legacy preview field limited to the verified business columns.
        items[0]["snippet"] = json.dumps({"success": True, "data": items}, ensure_ascii=False)[:500]
    return items


async def run(payload: dict, ctx: dict) -> dict:
    action = str(payload.get("action") or "status").strip() or "status"
    if action == "status":
        from app.mod_sdk.mods_bus import workflow_employee_entry

        return workflow_employee_entry(Path(__file__).resolve().parents[2], EMPLOYEE_ID)["status"]
    meta = {"employee_id": EMPLOYEE_ID, "action": action}
    items = []
    if action == "audit_summary":
        try:
            items = await _audit_items(ctx, str(payload.get("purchaseUnit") or "").strip())
        except RECOVERABLE_ERRORS:
            items = None
        if items is None:
            error = "无法核对当前账号的出货回执"
        else:
            error = "" if items else "当前查询未返回可核对的出货记录"
    else:
        meta["supported"] = ["status", "audit_summary"]
        error = f"不支持的 action: {action}"[:400]
    return {
        "ok": not error,
        "summary": error or f"购买单位出货记录查询返回 {len(items)} 条，单笔打印与签收状态待核对",
        "items": items or [],
        "warnings": [],
        "error": error,
        "meta": meta,
    }
