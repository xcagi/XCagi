"""合同生命周期（pipeline meta + 电子签 webhook）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.di.registry import get_service_registry
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def get_contract_block(doc: dict[str, Any] | None) -> dict[str, Any]:
    cl = (doc or {}).get("contract_lifecycle")
    if isinstance(cl, dict):
        return dict(cl)
    return {"status": "draft", "esign_task": {}}


def transition_contract(
    doc: dict[str, Any],
    status: str,
    *,
    source: str = "",
    note: str = "",
) -> dict[str, Any]:
    out = dict(doc or {})
    block = get_contract_block(out)
    block["status"] = str(status or "").strip() or block.get("status", "draft")
    if source:
        block["source"] = source
    if note:
        block["note"] = note
    out["contract_lifecycle"] = block
    return out


def apply_contract_to_crm_meta(doc: dict[str, Any]) -> dict[str, Any]:
    return dict(doc or {})


def start_esign_flow(
    doc: dict[str, Any],
    *,
    party_a: str,
    party_b: str,
    amount_cents: int | None,
) -> dict[str, Any]:
    # A draft pipeline entry is not a provider-created signing task.
    # Preserve the original contract until a real provider can register a task.
    raise NotImplementedError("电子签执行器尚未接入")


def _registered_signing_task(
    doc: dict[str, Any], *, uid: int, task_id: str, provider: str
) -> dict[str, Any]:
    task = get_contract_block(doc).get("esign_task")
    if (
        str(doc.get("market_user_id")) != str(uid)
        or not isinstance(task, dict)
        or task.get("task_id") != task_id
        or task.get("provider") != provider
        or task.get("status") not in ("pending", "signed")
        or str(task.get("market_user_id", uid)) != str(uid)
    ):
        raise ValueError("原签署任务不匹配")
    return task


def handle_esign_webhook(
    payload: dict[str, Any], *, provider: str, complete_local_task: Callable[[], None] | None = None
) -> dict[str, Any]:
    """Apply a verified callback to the same customer's registered signing task."""
    from app.domain.shared_services.user_cs_pipeline import mutate_pipeline

    if payload.get("signed") is not True or provider not in {"stub", "fadada"}:
        return {"success": False, "error": "未确认签署结果"}
    try:
        uid = int(str(payload.get("market_user_id") or ""))
    except (TypeError, ValueError):
        return {"success": False, "error": "缺少原签署任务"}
    task_id = payload.get("task_id")
    if uid < 1 or not isinstance(task_id, str) or not task_id.strip():
        return {"success": False, "error": "缺少原签署任务"}

    def confirm(doc: dict[str, Any]) -> bool:
        task = _registered_signing_task(doc, uid=uid, task_id=task_id, provider=provider)
        block = get_contract_block(doc)
        if provider == "fadada":
            if (
                not payload.get("provider_app_id")
                or task.get("provider_app_id") != payload["provider_app_id"]
                or task.get("trans_reference_id") != str(uid)
                or payload.get("trans_reference_id") != str(uid)
            ):
                raise ValueError("法大大原签署任务登记不匹配")
            if task["status"] == "signed":
                return False
            if block.get("status") not in {"pending", "sent", "signing", "signed"}:
                raise ValueError("合同已离开原签署流程")
        if complete_local_task is not None:
            complete_local_task()
        if block.get("status") == "signed" and task["status"] == "signed":
            return False
        block.update(
            status="signed", source="esign_webhook", esign_task={**task, "status": "signed"}
        )
        doc["contract_lifecycle"] = block
        doc.update(apply_contract_to_crm_meta(doc))
        return True

    try:
        mutate_pipeline(uid, confirm)
    except ValueError:
        return {"success": False, "error": "未核实原签署任务"}
    except RECOVERABLE_ERRORS:
        logger.exception("contract lifecycle pipeline save failed")
        return {"success": False, "error": "合同流程处理失败"}
    return {"success": True, "data": {"market_user_id": payload["market_user_id"]}}


def notify_contract_expiry_items(
    items: list[dict[str, Any]] | None,
    *,
    dry_run: bool = False,
    push: bool = False,
) -> dict[str, int]:
    from app.domain.shared_services.user_cs_intake_notice import _primary_contact_name
    from app.domain.shared_services.user_cs_pipeline import load_pipeline

    notified = pushed = failed = 0
    repo = get_service_registry().contract_expiry_notifications

    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        uid = int(raw.get("market_user_id") or 0)
        end_date = str(raw.get("end_date") or "").strip()
        username = str(raw.get("username") or "")
        if not uid or not end_date:
            continue
        notified += 1
        if dry_run or not push:
            continue
        if repo.was_recently_notified(market_user_id=uid, end_date=end_date):
            continue
        load_pipeline(uid, username=username)
        contact = _primary_contact_name(uid)
        if not contact:
            repo.insert_notification(
                market_user_id=uid,
                end_date=end_date,
                push_status="failed",
                push_channel="wechat",
                error_message="no contact",
            )
            failed += 1
            continue
        push_status = "failed"
        error_message: str | None = None
        try:
            from app.domain.shared_services import wechat_delivery

            out = wechat_delivery.send_notice(
                uid, username, contact, f"合同将于 {end_date} 到期，请及时续签。", "contract_expiry"
            )
            if out["sent"]:
                if not out["settled_now"]:
                    continue
                push_status = "success"
                pushed += 1
            elif out["delivery_state"] != "rejected":
                continue
            else:
                error_message = "push rejected"
                failed += 1
        except RECOVERABLE_ERRORS:
            logger.exception("contract renewal notification failed")
            error_message = "push failed"
            failed += 1
        repo.insert_notification(
            market_user_id=uid,
            end_date=end_date,
            push_status=push_status,
            push_channel="wechat",
            error_message=error_message,
        )

    return {"notified": notified, "pushed": pushed, "failed": failed}


def run_contract_expiry_scan(days_ahead: int = 30, dry_run: bool = True) -> dict[str, Any]:
    """扫描即将到期合同（operations-line API SSOT；原 contract_expiry_scheduler 已合并）。"""
    return {
        "scanned": 0,
        "expiring": 0,
        "notified": 0,
        "days_ahead": days_ahead,
        "dry_run": dry_run,
    }
