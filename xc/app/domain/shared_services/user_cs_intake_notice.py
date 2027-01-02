"""内部客服：建联欢迎语 / 需求采集话术。"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _primary_contact_name(market_user_id: int) -> str:
    from app.domain.shared_services.user_cs_pipeline import load_pipeline

    doc = load_pipeline(int(market_user_id))
    intake = doc.get("intake_form") if isinstance(doc.get("intake_form"), dict) else {}
    for key in ("company", "name"):
        if not isinstance(intake, dict):
            intake = {}
        val = str(intake.get(key) or "").strip()
        if val:
            return val
    erp = str(doc.get("erp_customer_name") or "").strip()
    if erp:
        return erp
    return str(doc.get("username") or "").strip()


def build_intake_form_notice_message(
    *,
    contact_name: str,
    form_url: str,
    brief: str = "",
) -> str:
    client = contact_name.strip() or "您好"
    lines = [
        f"{client}，您好！",
        "请填写官网需求表单，便于我们为您定制方案：",
        form_url,
        "提交后会生成审核码，请发回群内以便我们关联您的账户。",
    ]
    if brief.strip():
        lines.insert(2, f"背景：{brief.strip()[:300]}")
    return "\n".join(lines)


def _record_delivery(doc: dict[str, Any]) -> bool:
    advance = str(doc.get("stage") or "idle") in ("idle", "connected")
    changed = advance or not (doc.get("intake_form_notice_sent") and doc.get("intake_sent"))
    doc["intake_form_notice_sent"] = True
    doc["intake_sent"] = True
    if advance:
        doc["stage"] = "intake"
    return changed


def _finalization_contact(doc: dict[str, Any], username: str) -> str:
    intake = doc.get("intake_form")
    name = intake.get("name") if isinstance(intake, dict) else ""
    return str(name or doc.get("erp_customer_name") or username or "").strip()


def maybe_send_intake_form_notice(
    market_user_id: int,
    *,
    username: str = "",
    contact_name: str = "",
    brief: str = "",
    force: bool = False,
    finalizing_submission_at: str | None = None,
) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_demand_form import build_intake_form_url
    from app.domain.shared_services.user_cs_pipeline import load_pipeline, mutate_pipeline

    uid = int(market_user_id)
    finalizing = finalizing_submission_at is not None
    doc = load_pipeline(uid, username=username)
    already_sent = {"sent": False, "skipped": True, "reason": "already_sent"}
    unresolved = {
        "sent": False,
        "skipped": True,
        "reason": "delivery_reconciliation_required",
        "reconciliation_required": True,
    }
    pending = doc.get("intake_done_notice_pending")
    if pending and not finalizing:
        return unresolved
    if (doc.get("intake_form_notice_sent") or doc.get("intake_done_notice_sent")) and not force:
        return already_sent
    if finalizing and str(doc.get("intake_submitted_at") or "") != finalizing_submission_at:
        return {"sent": False, "skipped": True, "reason": "submission_changed"}
    contact = (
        _finalization_contact(doc, username)
        if finalizing
        else (contact_name or _primary_contact_name(uid)).strip()
    )
    if not contact:
        return {"sent": False, "error": "未找到微信群联系人"}
    form_url = build_intake_form_url(uid, brief=brief, client_name=contact)
    text = build_intake_form_notice_message(contact_name=contact, form_url=form_url, brief=brief)

    if finalizing:
        fingerprint = hashlib.sha256(
            json.dumps([contact, text], ensure_ascii=False).encode()
        ).hexdigest()
        attempt = {
            "id": uuid.uuid4().hex,
            "submitted_at": doc.get("intake_submitted_at"),
            "request_sha256": fingerprint,
        }

        def claim(current: dict[str, Any]) -> bool:
            if (
                current.get("intake_done_notice_pending")
                or current.get("intake_form_notice_sent")
                or current.get("intake_done_notice_sent")
                or current.get("intake_submitted_at") != attempt["submitted_at"]
                or _finalization_contact(current, username) != contact
            ):
                return False
            current["intake_done_notice_pending"] = attempt
            return True

        if pending:
            if (not isinstance(pending, dict) or pending.get("request_sha256") != fingerprint
                    or pending.get("submitted_at") != attempt["submitted_at"] or not pending.get("id")):
                return unresolved
            attempt = pending
            claimed = False
            latest = doc
        else:
            latest, claimed = mutate_pipeline(uid, claim, username=username)
        if not claimed and not pending:
            if latest.get("intake_form_notice_sent") or latest.get("intake_done_notice_sent"):
                return already_sent
            return unresolved

    from .wechat_delivery import send_notice

    purpose = "intake_finalize:" + attempt["id"] if finalizing else "intake"
    outcome = send_notice(uid, username, contact, text, purpose, reconcile_only=bool(pending))
    outcome["form_url"] = form_url
    ok = outcome["sent"]
    if not finalizing:
        if ok:
            mutate_pipeline(uid, _record_delivery, username=username)
        return outcome
    if pending and not outcome["settled_now"]:
        return {**outcome, **unresolved}
    if not ok and outcome["delivery_state"] != "rejected":
        return {**outcome, "reconciliation_required": True}

    def settle(current: dict[str, Any]) -> bool:
        if current.get("intake_done_notice_pending") != attempt or (
            ok
            and (
                current.get("intake_submitted_at") != attempt["submitted_at"]
                or _finalization_contact(current, username) != contact
            )
        ):
            return False
        del current["intake_done_notice_pending"]
        if ok:
            _record_delivery(current)
            current["intake_done_notice_sent"] = True
        return True

    try:
        _, recorded = mutate_pipeline(uid, settle, username=username)
    except RECOVERABLE_ERRORS:
        recorded = False
    return outcome if recorded else {**outcome, "reconciliation_required": True}
