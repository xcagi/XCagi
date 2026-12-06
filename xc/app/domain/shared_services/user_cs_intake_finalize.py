"""需求表单提交后的 CRM/ERP 归档。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def finalize_intake_submission(
    market_user_id: int,
    doc: dict[str, Any],
    *,
    username: str = "",
    notify_wechat: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.domain.shared_services.user_cs_crm_store import sync_crm_from_pipeline_doc
    from app.domain.shared_services.user_cs_pipeline import load_pipeline, mutate_pipeline

    uid = int(market_user_id)

    def archive(current: dict[str, Any]) -> bool:
        # A new, unsaved intake can carry archival input. A versioned snapshot
        # cannot restore fields that have since been changed or removed.
        if not doc.get("updated_at"):
            for field in (
                "intake_form",
                "intake_submitted_at",
                "erp_customer_name",
                "erp_customer_id",
                "crm_opportunity_id",
            ):
                if not current.get(field) and doc.get(field):
                    current[field] = doc[field]
        intake = current.get("intake_form")
        intake = intake if isinstance(intake, dict) else {}
        company = str(intake.get("company") or current.get("erp_customer_name") or "").strip()
        if company and not current.get("erp_customer_name"):
            current["erp_customer_name"] = company
        if company and not current.get("erp_customer_id"):
            current["erp_customer_id"] = uid
        if not current.get("crm_opportunity_id"):
            current["crm_opportunity_id"] = uid
        current.update(sync_crm_from_pipeline_doc(current))
        current["crm_funnel_synced_at"] = _now_iso()
        return True

    archived, _ = mutate_pipeline(uid, archive, username=username)
    meta: dict[str, Any] = {
        "erp_linked": bool(archived.get("erp_customer_id") or archived.get("erp_customer_name")),
        "erp_customer_id": archived.get("erp_customer_id"),
        "erp_customer_name": archived.get("erp_customer_name"),
        "crm_funnel_synced_at": archived.get("crm_funnel_synced_at"),
        "crm_opportunity_id": archived.get("crm_opportunity_id"),
        "wechat_notice": {"sent": False},
    }
    if notify_wechat:
        from app.domain.shared_services.user_cs_intake_notice import maybe_send_intake_form_notice

        try:
            meta["wechat_notice"] = maybe_send_intake_form_notice(
                uid,
                username=username,
                finalizing_submission_at=str(archived.get("intake_submitted_at") or ""),
            )
        except RECOVERABLE_ERRORS:
            meta["wechat_notice"] = {"sent": False, "reconciliation_required": True}
        archived = load_pipeline(uid, username=username)
    return archived, meta
