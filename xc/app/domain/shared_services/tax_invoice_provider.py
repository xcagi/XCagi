"""自建 Stub 税控 / CRM 发票开具。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def issue_crm_invoice_for_pipeline(doc: dict[str, Any]) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_crm_store import create_crm_invoice_for_pipeline

    doc = dict(doc)
    uid = int(doc.get("market_user_id") or 0)
    payment = doc.get("payment") if isinstance(doc.get("payment"), dict) else {}
    if not isinstance(payment, dict):
        payment = {}
    amount_cents = int(payment.get("contract_amount_cents") or 0)
    inv = create_crm_invoice_for_pipeline(
        uid,
        opportunity_id=int(doc.get("crm_opportunity_id") or 0) or None,
        amount_cents=amount_cents,
        payment_reference=payment.get("reference") or "",
        username=str(doc.get("username") or ""),
    )
    doc["invoice"] = inv
    doc["crm_invoice_id"] = int(inv.get("id") or 0)
    doc["invoice_no"] = str(inv.get("invoice_no") or "")
    return doc
