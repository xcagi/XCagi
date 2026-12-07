"""Staff reception events on the original prospect work order."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from modstore_server.customer_service_tools import begin_immediate_write
from modstore_server.db.identity import LandingContactSubmission
from modstore_server.db.work_orders import WorkOrderEvent
from modstore_server.models import get_session_factory
from modstore_server.production_line_business import BusinessScope, MissingEvidence, _lead
from modstore_server.public_contact_payloads import format_contact_audit_code
from modstore_server.work_order_api import _append_event, _created_facts, _events_of
from modstore_server.work_order_core import derive_wo_id

router = APIRouter()
CUSTOMER = "user-customer-service-officer"
PARTNER = "ecosystem-partner-onboard-officer"
_SOURCE = "solution_reception_host"


def replay_contact(db, request_id, digest):
    """Serialize the request marker with the original lead and work order."""
    begin_immediate_write(db)
    if db.get_bind().dialect.name == "postgresql":
        lock = int.from_bytes(request_id.bytes[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    event = db.scalar(select(WorkOrderEvent).where(
        WorkOrderEvent.event == "contact_request",
        WorkOrderEvent.source == "public_contact",
        WorkOrderEvent.dedup_key == str(request_id),
    ))
    if event is None:
        return None
    original = json.loads(event.ref)
    if original["digest"] != digest:
        raise HTTPException(409, "此提交编号已关联其他内容，请重新核对。")
    sid = original["landing_contact_id"]
    return {"ok": True, "id": sid, "audit_code": format_contact_audit_code(sid), "work_order_id": event.wo_id}


def record_request(db, work_order_id, sid, request_id, digest):
    _append_event(db, commit=False, event={
        "wo_id": work_order_id, "event": "contact_request", "source": "public_contact",
        "dedup_key": str(request_id), "ref": {"digest": digest, "landing_contact_id": sid},
    })


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    scope: str = Field(min_length=1, max_length=1000)
    acceptance: str = Field(min_length=1, max_length=1000)
    dependencies: str = Field(min_length=1, max_length=1000)


class Progress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: str = Field(pattern=r"^[0-9a-f]{64}$")
    review: Review | None = None
    employee_id: Literal["user-customer-service-officer", "ecosystem-partner-onboard-officer"] | None = None
    parent_run_id: str = Field(default="", max_length=160)
    child_run_id: str = Field(default="", max_length=160)
    requirements_sha256: str = Field(default="", max_length=64)
    assessment: str = Field(default="", max_length=3500)


def _original(db, sid):
    try:
        lead, original = _lead(db, BusinessScope(landing_contact_id=sid))
    except MissingEvidence as exc:
        raise HTTPException(409, "无法核对已同意的原需求。") from exc
    meta = json.loads(lead.meta_json)
    if lead.source != "solutions" and not (lead.source == "cs_intake" and meta.get("solution_origin")):
        raise HTTPException(409, "此记录没有解决方案来源。")
    wo = derive_wo_id(f"landing-contact:{sid}")
    reason, source, context = _created_facts(db, wo)
    if (source, reason) != ("landing_contact", "prospect_requirement") or any(
        context.get(key) != original[key] for key in ("source_id", "requirements_sha256")
    ):
        raise HTTPException(409, "原工单与需求不一致。")
    events = {row.event: json.loads(row.ref) for row in _events_of(db, wo) if row.source == _SOURCE}
    return lead, {"landing_contact_id": sid, "work_order_id": wo,
                  "requirements_sha256": original["requirements_sha256"]}, events


def verified_solution_reception(db, landing_contact_id: int) -> dict:
    _, source, events = _original(db, landing_contact_id)
    first = events.get("service_read", {})
    second = events.get("partner_read", {})
    if (not first or not second or not events.get("partner_brief")
            or second.get("customer_service_run_id") != first.get("child_run_id")
            or first.get("requirements_sha256") != source["requirements_sha256"]
            or second.get("requirements_sha256") != source["requirements_sha256"]):
        raise HTTPException(409, "等待用户客服与生态伙伴的原任务回执。")
    return {**source, "customer_service_run_id": first["child_run_id"],
            "partner_run_id": second["child_run_id"], "assessment": second["assessment"],
            "review": events["partner_brief"]}


@router.post("/internal/solution-receptions/{sid}/progress")
def progress(sid: int, body: Progress, request: Request):
    from modstore_server.market_auth_api import _require_internal_api_key

    _require_internal_api_key(request)
    if sid <= 0:
        raise HTTPException(400, "需求单号无效。")
    with get_session_factory()() as db:
        begin_immediate_write(db)
        db.scalar(select(LandingContactSubmission).where(LandingContactSubmission.id == sid).with_for_update())
        lead, source, events = _original(db, sid)

        def record(name: str, ref: dict):
            old = events.get(name)
            if old is not None and old != ref:
                raise HTTPException(409, "原交接记录与本次请求不同。")
            if old is None:
                _append_event(db, commit=False, event={
                    "wo_id": source["work_order_id"], "event": name, "source": _SOURCE, "ref": ref,
                })
                events[name] = ref

        record("host_claim", {"actor": body.actor})
        if body.review is not None:
            if "service_read" not in events:
                raise HTTPException(409, "用户客服尚未完成需求核对。")
            record("partner_brief", body.review.model_dump())
        if body.employee_id:
            if (not body.parent_run_id or not body.child_run_id
                    or body.parent_run_id == body.child_run_id
                    or body.requirements_sha256 != source["requirements_sha256"]):
                raise HTTPException(409, "宿主回执缺少原任务关联。")
            receipt = {"parent_run_id": body.parent_run_id, "child_run_id": body.child_run_id,
                       "requirements_sha256": body.requirements_sha256}
            if body.employee_id == CUSTOMER:
                record("service_read", receipt)
            else:
                first = events.get("service_read", {})
                if (not first or "partner_brief" not in events or not body.assessment.strip()
                        or {body.parent_run_id, body.child_run_id} & {first["child_run_id"], first["parent_run_id"]}):
                    raise HTTPException(409, "生态伙伴回执缺少客服交接或可复核方案。")
                record("partner_read", {**receipt, "assessment": body.assessment,
                       "customer_service_run_id": first["child_run_id"]})
        db.commit()
        if "partner_read" in events:
            return {"status": "assessed", **verified_solution_reception(db, sid)}
        first = events.get("service_read")
        return {**source, "status": ("partner" if "partner_brief" in events else "awaiting_review") if first else "service",
                "requirements": lead.message, "review": events.get("partner_brief"),
                "customer_service_run_id": first["child_run_id"] if first else ""}
