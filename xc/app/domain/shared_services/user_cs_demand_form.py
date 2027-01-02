"""内部客服需求表单：落地页链接、审核码与 pipeline 同步。"""

from __future__ import annotations

import hmac
import logging
import os
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _landing_base_url(base_url: str = "") -> str:
    raw = (base_url or os.environ.get("XCAGI_LANDING_BASE_URL") or "https://xiu-ci.com").strip()
    return raw.rstrip("/")


def build_intake_form_url(
    market_user_id: int,
    *,
    brief: str = "",
    client_name: str = "",
    base_url: str = "",
) -> str:
    base = _landing_base_url(base_url)
    params: dict[str, str] = {"market_user_id": str(int(market_user_id))}
    if client_name.strip():
        params["client"] = client_name.strip()[:128]
    if brief.strip():
        params["brief"] = brief.strip()[:500]
    return f"{base}/contact.html?{urlencode(params)}"


def verify_webhook_secret(header: str | None) -> bool:
    expected = (
        os.environ.get("INTAKE_WEBHOOK_SECRET")
        or os.environ.get("XCAGI_CS_INTAKE_WEBHOOK_SECRET")
        or ""
    ).strip()
    return bool(expected) and hmac.compare_digest(
        (header or "").strip().encode(), expected.encode()
    )


class IntakeConflict(ValueError):
    """Existing customer demand needs review before the intake can be changed."""


def apply_landing_submission_to_pipeline(payload: dict[str, Any]) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_pipeline import (
        apply_pipeline_stage,
        mutate_pipeline,
    )

    uid = int(payload.get("market_user_id") or 0)
    source = str(payload.get("intake_source") or payload.get("source") or "").strip()[:64]
    intake = {
        "name": str(payload.get("name") or "").strip(),
        "email": str(payload.get("email") or "").strip(),
        "phone": str(payload.get("phone") or "").strip(),
        "company": str(payload.get("company") or "").strip(),
        "message": str(payload.get("message") or "").strip(),
        "desktop_os": str(payload.get("desktop_os") or "").strip(),
        "need_mobile": bool(payload.get("need_mobile", True)),
        "intake_source": source,
        "campaign": str(payload.get("campaign") or "").strip()[:128],
        "medium": str(payload.get("medium") or "").strip()[:64],
        "content": str(payload.get("content") or "").strip()[:128],
        "privacy_agreed": bool(payload.get("privacy_agreed")),
        "privacy_version": str(payload.get("privacy_version") or "").strip()[:32],
        "privacy_url": str(payload.get("privacy_url") or "").strip()[:256],
        "privacy_agreed_at": str(payload.get("privacy_agreed_at") or "").strip(),
        "audit_code": str(payload.get("audit_code") or "").strip()[:32],
    }
    sid = int(payload.get("landing_contact_id") or 0)

    if sid:
        from app.domain.shared_services.user_cs_crm_store import _connect
        from app.utils.path_io.json_records import canonical_digest

        if payload.get("privacy_agreed") is not True or sid <= 0 or uid < 0:
            raise IntakeConflict("缺少有效的原始需求和客户许可")
        signature = canonical_digest([uid, intake])
        with _connect() as db:
            db.execute("INSERT OR IGNORE INTO cs_crm_intakes VALUES (?, ?)", (sid, signature))
            stored = db.execute(
                "SELECT payload_sha256 FROM cs_crm_intakes WHERE landing_contact_id=?", (sid,)
            ).fetchone()
            if not stored or stored[0] != signature:
                raise IntakeConflict("原始需求或客户归属已变化，须复核原工单")
        if not uid:
            return {"anonymous_lead": True, "landing_contact_id": sid, "crm_opportunity_id": None}
    if uid <= 0:
        raise IntakeConflict("缺少原始需求编号")

    def submit(doc):
        if doc.get("landing_contact_id"):
            if sid != doc["landing_contact_id"] or intake != doc.get("intake_form"):
                raise IntakeConflict("原商机已绑定需求，变更须复核")
            return False
        if sid and doc.get("stage") not in {"idle", "connected", "intake"}:
            raise IntakeConflict("已有商机须先核对原需求")
        doc["intake_form"] = intake
        if intake["company"]:
            doc["erp_customer_name"] = intake["company"]
        doc["intake_submitted_at"] = str(payload.get("submitted_at") or _now_iso())
        if sid:
            doc["landing_contact_id"] = sid
        apply_pipeline_stage(doc, "intake_done", "landing", "")
        return True

    return mutate_pipeline(uid, submit, username=str(payload.get("username") or ""))[0]


async def _submission(uid: int, code: str | None = None) -> dict[str, Any] | None:
    from app.application.modstore_local_client import internal_auth_headers, modstore_get

    if type(uid) is not int or uid <= 0 or not internal_auth_headers():
        raise ValueError("缺少已授权的客户和市场身份")
    query = {"market_user_id": str(uid)}
    path = "/api/internal/cs-intake/latest"
    if code is not None:
        path = "/api/internal/contact/by-audit-code"
        query.update(code=code, bind="false")
    result = await modstore_get(path, query=urlencode(query), timeout=8)
    row = result.get("submission")
    if result.get("ok") is True and code is None and row is None:
        return None
    if (result.get("ok") is not True or not isinstance(row, dict)
            or type(row.get("market_user_id")) is not int or row["market_user_id"] != uid
            or type(row.get("landing_contact_id")) is not int or row["landing_contact_id"] <= 0
            or row.get("privacy_agreed") is not True
            or (code is not None and row.get("audit_code") != code)):
        raise IntakeConflict("原需求未绑定当前客户")
    return row


async def fetch_submission_by_audit_code(audit_code: str, market_user_id: int) -> dict[str, Any]:
    row = await _submission(market_user_id, audit_code.strip().upper())
    if not row:
        raise IntakeConflict("未找到原始需求")
    return row


async def redeem_submission_by_audit_code(
    market_user_id: int, audit_code: str, *, username: str = ""
) -> dict[str, Any]:
    row = await fetch_submission_by_audit_code(audit_code, market_user_id)
    return apply_landing_submission_to_pipeline({**row, "username": username})


async def sync_intake_from_market_if_newer(
    market_user_id: int, *, username: str = ""
) -> dict[str, Any] | None:
    if not (os.environ.get("XCAGI_MARKET_BASE_URL") or "").strip():
        return None
    try:
        row = await _submission(market_user_id)
    except IntakeConflict:
        raise
    except RECOVERABLE_ERRORS:
        logger.debug("sync_intake_from_market_if_newer skipped", exc_info=True)
        return None
    return apply_landing_submission_to_pipeline({**row, "username": username}) if row else None
