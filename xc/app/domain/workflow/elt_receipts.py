"""Native ELT receipt identity, preview summaries and mapping confirmation rules."""

from __future__ import annotations

import math
import re
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

CONFIRMATION_KEY = "execution_confirmation"
PREVIEW_PENDING = {"queued", "previewing"}


def _unconfirmed_mappings(mappings: Any) -> list[dict[str, Any]]:
    """Mappings below a confident match stay out of the warehouse until a person confirms them."""
    if not isinstance(mappings, list):
        return []
    pending: list[dict[str, Any]] = []
    for item in mappings:
        if not isinstance(item, dict) or not str(item.get("source") or "").strip():
            continue
        if item.get("confirmed") is True or "confidence" not in item:
            continue
        try:
            confidence = float(item["confidence"])
        except (TypeError, ValueError):
            pending.append(item)
            continue
        if not math.isfinite(confidence) or not 0.9 <= confidence <= 1:
            pending.append(item)
    return pending


def _pending_mappings(data: dict) -> list[dict]:
    """与执行阶段共用同一判定，避免把已自动确认的映射误报成待确认。"""
    return _unconfirmed_mappings((data.get("draft") or {}).get("field_mappings"))


def _linked_companion_preview(data: dict) -> dict[str, Any]:
    """Disclose the separate target without inheriting shipment execution consent."""
    raw_details = data.get("details")
    details = raw_details if isinstance(raw_details, dict) else {}
    link = details.get("linked_customer_products_preview") or {}
    if not isinstance(link, dict):
        return {}
    run_id = str(link.get("run_id") or "")
    if not run_id:
        return {}
    return {
        "run_id": run_id,
        "target_type": "customer_products",
        "status": str(link.get("status") or "queued"),
        "preview_revision": link.get("preview_revision"),
        "total_rows": link.get("total_rows"),
        "summary": link.get("summary") or {},
        "preview_only": link.get("status") in PREVIEW_PENDING | {"preview_ready"},
        "requires_user_confirmation": link.get("status") == "preview_ready",
    }


def _summary(data: dict) -> dict[str, Any]:
    return {
        "run_id": data.get("id"),
        **{
            key: data.get(key)
            for key in ("target_type", "status", "preview_revision", "stage", "total_rows")
        },
        **{
            f"{key}_rows": data.get("summary", {}).get(key)
            for key in ("new", "update", "skip", "error", "executed")
        },
        "error": data.get("error"),
        "reversible": data.get("reversible"),
        "customer_products": _linked_companion_preview(data),
    }


def _review_summary(data: dict) -> dict[str, Any]:
    return {
        **_summary(data),
        "mapping_pending": [
            f"{item.get('source') or '未指定来源'} → {item.get('target') or '未指定字段'}"
            for item in _pending_mappings(data)
        ],
        "preview_only": data.get("status") in PREVIEW_PENDING | {"preview_ready"},
        "requires_user_confirmation": data.get("status") == "preview_ready",
    }


def _linked_shipment_id(run: dict) -> str:
    if run.get("target_type") != "customer_products":
        return ""
    details = run.get("details") or {}
    return str(details.get("linked_from_shipment_preview") or "")


def _resumable_linked_preview(run: dict) -> bool:
    status = run.get("status")
    return (
        bool(_linked_shipment_id(run))
        and (
            status == "queued"
            or status in {"failed", "interrupted"}
            and (run.get("error") or {}).get("code")
            in {"ELT_EXECUTION_INTERRUPTED", "ELT_OPERATION_LEASE_LOST"}
        )
        and "confirmed_at" in run
        and run["confirmed_at"] is None
        and "executed_at" in run
        and run["executed_at"] is None
        and (run.get("summary") or {}).get("executed") == 0
    )


def _interrupted_linked_preview(run: dict) -> bool:
    return run.get("status") != "queued" and _resumable_linked_preview(run)


def _companion_summary(run: dict) -> dict:
    if not run:
        return {}
    summary = _review_summary(run)
    if summary["status"] == "preview_ready" and summary["total_rows"] == 0:
        summary["empty_preview"] = True
    if _interrupted_linked_preview(run):
        summary["preview_interrupted"] = True
    return summary


def _companion_is_empty(companion: dict) -> bool:
    return (
        companion.get("empty_preview") is True
        or (companion.get("error") or {}).get("code") == "ELT_PREVIEW_EMPTY"
    )


def _companion_preview_ready(companion: dict) -> bool:
    return (
        not companion
        or companion.get("status") in {"completed", "preview_ready"}
        or _companion_is_empty(companion)
    )


def _companion_is_deferred(companion: dict) -> bool:
    return not _companion_is_empty(companion) and (
        companion.get("status") in PREVIEW_PENDING | {"preview_ready"}
        or companion.get("preview_interrupted") is True
    )


def _split_run_ids(value: object) -> list[str]:
    """run_id 可能写成单个编号、逗号分隔字符串，或被包成只含一个字符串的数组。"""
    if isinstance(value, (list, tuple)):
        raw = [str(item) for item in value]
    else:
        raw = [str(value or "")]
    parts: list[str] = []
    for item in raw:
        parts.extend(re.split(r"[,;，；\s]+", item))
    return list(dict.fromkeys(part.strip() for part in parts if part.strip()))


def durable_elt_checkpoint_ids(run_id: str, step_id: str, upload_ids: list[str]) -> dict[str, str]:
    """Locate native ELT receipts for a previously authorized task and step."""
    try:
        if not all(
            isinstance(upload_id, str) and str(UUID(upload_id)) == upload_id
            for upload_id in upload_ids
        ):
            raise ValueError
    except ValueError as exc:
        raise PermissionError("导入批次需要原审批绑定的上传编号。") from exc
    return {
        upload_id: str(uuid5(NAMESPACE_URL, f"xcagi:elt:{run_id}:{step_id}:{upload_id}"))
        for upload_id in upload_ids
    }
