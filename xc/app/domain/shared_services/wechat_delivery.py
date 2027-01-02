"""Delivery receipts for the customer-service WeChat sender port."""

from __future__ import annotations

import json
import logging
from hashlib import sha256
from typing import Any, Callable, TypeGuard

from app.domain.task_lifecycle.results import (
    execution_result_envelopes,
    execution_result_facts,
    execution_result_proven_not_executed,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

Payload = dict[str, Any]


class _UnavailableWeChatSender:
    """Default host transport when no outbound WeChat backend is installed."""

    def send_wechat_message(self, contact: str, text: str) -> dict[str, Any]:
        return {
            "success": False,
            "message_sent": False,
            "error": "desktop automation backend not installed in this build",
        }


_sender_factory: Callable[[], Any] | None = None


def register_wechat_sender(factory: Callable[[], Any] | None) -> None:
    """Inject the host sender from the application layer; domain never imports outward."""
    global _sender_factory
    _sender_factory = factory


def get_wechat_sender() -> Any:
    if _sender_factory is not None:
        return _sender_factory()
    return _UnavailableWeChatSender()


def message_was_sent(receipt: object) -> bool:
    return (
        isinstance(receipt, dict)
        and receipt.get("success") is True
        and receipt.get("message_sent") is True
        and receipt.get("queued", False) is False
        and not any(receipt.get(k) for k in ("error", "clicked", "timed_out", "timeout", "uncertain"))
        and receipt.get("status") == "sent"
    )


_LABELS = {
    "submitting": "正在提交，请勿重复发送",
    "accepted": "任务已受理，尚未核实排队或发送",
    "queued": "已排队，尚未核实发送",
    "unknown": "发送结果待核实，请核对原回执，勿重发",
    "sent": "渠道已发送，尚未读回原消息",
    "readback": "已读回原发送记录，客户尚未确认",
    "confirmed": "已读回原发送记录，客户已确认",
    "rejected": "提交被拒绝",
}


def _delivery_state(raw: Payload, uid: int, contact: str, text: str) -> str:
    rows = list(execution_result_envelopes(raw, include_execution=True))
    states = {
        str(row[k]).strip().lower()
        for row in rows
        for k in ("status", "execution_state", "delivery_state", "outcome")
        if k in row
    }
    expected = {"market_user_id": uid, "contact": contact, "text": text}
    uncertain = (
        "clicked",
        "timeout",
        "timed_out",
        "uncertain",
        "requires_reconciliation",
        "reconciliation_required",
    )
    for row in rows:
        if any(row.get(k, v) != v for k, v in expected.items()) or any(row.get(k) for k in uncertain):
            return "unknown"
        if row is not raw and (
            row.get("queued")
            or row.get("error")
            or any(row.get(k) is False for k in ("success", "ok", "message_sent"))
        ):
            return "unknown"
    if (
        raw.get("message_sent") is False
        and not any(raw.get(k) for k in ("queued", "id", "request_id", "message_id"))
        and execution_result_proven_not_executed(raw)
    ):
        return "rejected"
    waiting, pending, unknown, reconcile = execution_result_facts(raw, include_execution=True)
    if unknown or waiting or states - {"accepted", "queued", "pending", "sent", "completed", "rejected"}:
        return "unknown"
    if raw.get("success") is not True or any(row.get("committed") is False for row in rows):
        return "unknown"
    if raw.get("error") or "rejected" in states or raw.get("ok") is False:
        return "unknown"
    if raw.get("queued") is True or "queued" in states:
        identifier = raw.get("id") or raw.get("request_id")
        return "queued" if isinstance(identifier, str) and identifier.strip() else "unknown"
    if raw.get("queued", False) is not False:
        return "unknown"
    if "accepted" in states or pending == "accepted" or raw.get("accepted") is True:
        return "accepted"
    if pending or reconcile:
        return "unknown"
    if not message_was_sent(raw):
        return "accepted" if "message_sent" not in raw else "unknown"

    def matches(row: object, direction: str) -> TypeGuard[Payload]:
        return (
            isinstance(row, dict)
            and row.get("direction") == direction
            and row.get("market_user_id") == uid
            and row.get("contact") == contact
            and isinstance(row.get("message_id"), str)
            and bool(row["message_id"].strip())
        )

    mid = raw.get("message_id")
    record, reply = raw.get("readback"), raw.get("confirmation")
    if not matches(record, "outbound") or record["message_id"] != mid or record.get("text") != text:
        return "sent"
    if (
        matches(reply, "inbound")
        and reply["message_id"] != mid
        and reply.get("reply_to") == mid
        and reply.get("confirmed") is True
    ):
        return "confirmed"
    return "readback"


class _NotSubmitted(Exception):
    """Stop a new claim before committing any customer state."""


def send_once(
    records: Any,
    sender: Any,
    uid: int,
    username: str,
    contact: str,
    text: str,
    *,
    purpose: str,
    reconcile_only: bool = False,
    on_sent: Callable[[Payload], None] | None = None,
) -> Payload:
    """Claim under the existing customer lock. Never hold it across the transport call."""
    key = sha256(json.dumps([purpose, contact, text]).encode()).hexdigest()

    def claim(doc: Payload) -> bool:
        if reconcile_only or key in doc.get("outbound_receipts", {}):
            return False
        if isinstance(sender, _UnavailableWeChatSender):
            raise _NotSubmitted("未配置桌面发送服务")
        check = getattr(type(sender), "customer_message_error", None)
        if callable(check) and (reason := check(sender, contact, text)):
            raise _NotSubmitted(reason)
        doc.setdefault("outbound_receipts", {})[key] = {"delivery_state": "submitting"}
        return True

    try:
        doc, claimed = records.mutate_pipeline(uid, claim, username=username)
        receipt = doc.get("outbound_receipts", {}).get(key)
    except _NotSubmitted as exc:
        claimed = False
        receipt = {"delivery_state": "rejected", "error": str(exc)}
    previous = receipt
    changed = False
    failure = ""
    reconcile = getattr(type(sender), "reconcile_customer_message", None)
    if claimed or (
        isinstance(previous, dict)
        and previous.get("delivery_state") in {"queued", "unknown"}
        and previous.get("id")
        and callable(reconcile)
    ):
        try:
            emit = getattr(type(sender), "send_customer_message", None)
            if claimed:
                result = (
                    emit(sender, uid, contact, text, key)
                    if callable(emit)
                    else sender.send_wechat_message(contact, text)
                )
            else:
                result = reconcile(sender, uid, contact, text, previous["id"], key)
        except RECOVERABLE_ERRORS as exc:
            logging.getLogger(__name__).warning("Unresolved outbound receipt (%s)", type(exc).__name__)
            failure = str(exc)[:300]
            result = None
        raw = result if isinstance(result, dict) else {}
        state = _delivery_state(raw, uid, contact, text)
        receipt = {
            "delivery_state": state,
            **{
                k: raw[k]
                for k in ("id", "request_id", "message_id", "binding")
                if isinstance(raw.get(k), str) and raw[k].strip()
            },
        }

        if not claimed:
            # Only the original queue can confirm submission; an ack is not an independent readback.
            if (
                raw.get("id") != previous["id"]
                or state not in ("sent", "queued")
                or (state == "queued" and previous["delivery_state"] == "unknown")
            ):
                state = "unknown"
            receipt = {**previous, "delivery_state": state}
            if "channel_state" in previous:
                receipt["channel_state"] = state
        elif state == "confirmed":
            receipt["confirmation_id"] = raw["confirmation"]["message_id"]

        if state in ("unknown", "rejected"):
            reason = raw.get("error")
            if isinstance(reason, str) and reason.strip():
                receipt.setdefault("error", reason.strip()[:300])
        else:
            receipt.pop("error", None)

        def settle(current: Payload) -> bool:
            receipts = current["outbound_receipts"]
            if receipts.get(key) != previous:
                if claimed:
                    raise ValueError("发送原单已变更，需核对回执")
                return False
            if receipt == previous:
                return False
            if state == "rejected":
                del receipts[key]
            else:
                receipts[key] = receipt
                if state in ("sent", "readback", "confirmed") and on_sent:
                    on_sent(current)
            return True

        saved, changed = records.mutate_pipeline(uid, settle, username=username)
        if not claimed:
            receipt = saved["outbound_receipts"].get(key)

    if not isinstance(receipt, dict) or receipt.get("delivery_state") not in _LABELS:
        receipt = {"delivery_state": "unknown"}
    state = receipt["delivery_state"]
    sent = state in ("sent", "readback", "confirmed")
    error = (failure or receipt.get("error") or _LABELS[state]) if state in ("unknown", "rejected") else ""
    data = {
        **receipt,
        "error": error,
        "success": sent,
        "message_sent": sent,
        "queued": state == "queued",
        "readback_verified": state in ("readback", "confirmed"),
        "recipient_received": state == "confirmed",
        "recipient_confirmed": state == "confirmed",
        "detail": _LABELS[state],
    }
    execution = {"rejected": "failed", "unknown": "unknown"}.get(state, "pending")
    return {
        "success": sent,
        "data": data,
        "delivery_state": state,
        "message": _LABELS[state],
        "retryable": False,
        "replayed": not claimed and state != "rejected",
        "settled_now": changed and sent,
        "reconciliation_required": state == "unknown",
        "error": error,
        "execution_state": "completed" if sent else execution,
    }


def notice_status(out: Payload) -> Payload:
    return {k: out[k] for k in ("delivery_state", "retryable", "reconciliation_required") if k in out}


def send_notice(
    uid: int, username: str, contact: str, text: str, purpose: str, *, reconcile_only: bool = False
) -> Payload:
    from .user_cs_pipeline import NoticeReceipts

    out = send_once(
        NoticeReceipts,
        get_wechat_sender(),
        uid,
        username,
        contact,
        text,
        purpose=purpose,
        reconcile_only=reconcile_only,
    )
    return {
        **notice_status(out),
        "sent": out["success"],
        "message": text,
        "settled_now": out.get("settled_now", False),
        "send_result": out["data"],
        "error": out.get("error", ""),
    }
