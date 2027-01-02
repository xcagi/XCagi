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
from modstore_server.production_line_business import BusinessScope, MissingEvidence, _digest, _lead
from modstore_server.public_contact_payloads import format_contact_audit_code
from modstore_server.work_order_api import _append_event, _created_facts, _events_of
from modstore_server.work_order_core import derive_wo_id

router = APIRouter()
CUSTOMER = "user-customer-service-officer"
PARTNER = "ecosystem-partner-onboard-officer"
_SOURCE = "solution_reception_host"
IntakeField = Literal["integration", "schedule", "sample"]
_INTAKE_FIELDS = ("integration", "schedule", "sample")


def replay_contact(db, request_id, digest):
    """Serialize the request marker with the original lead and work order."""
    begin_immediate_write(db)
    if db.get_bind().dialect.name == "postgresql":
        lock = int.from_bytes(request_id.bytes[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    event = db.scalar(
        select(WorkOrderEvent).where(
            WorkOrderEvent.event == "contact_request",
            WorkOrderEvent.source == "public_contact",
            WorkOrderEvent.dedup_key == str(request_id),
        )
    )
    if event is None:
        return None
    original = json.loads(event.ref)
    if original["digest"] != digest:
        raise HTTPException(409, "此提交编号已关联其他内容，请重新核对。")
    sid = original["landing_contact_id"]
    return {
        "ok": True,
        "id": sid,
        "audit_code": format_contact_audit_code(sid),
        "work_order_id": event.wo_id,
    }


def record_request(db, work_order_id, sid, request_id, digest):
    _append_event(
        db,
        commit=False,
        event={
            "wo_id": work_order_id,
            "event": "contact_request",
            "source": "public_contact",
            "dedup_key": str(request_id),
            "ref": {"digest": digest, "landing_contact_id": sid},
        },
    )


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    scope: str = Field(min_length=1, max_length=1000)
    acceptance: str = Field(min_length=1, max_length=1000)
    dependencies: str = Field(min_length=1, max_length=1000)


class Progress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor: str = Field(pattern=r"^[0-9a-f]{64}$")
    review: Review | None = None
    employee_id: (
        Literal["user-customer-service-officer", "ecosystem-partner-onboard-officer"] | None
    ) = None
    parent_run_id: str = Field(default="", max_length=160)
    child_run_id: str = Field(default="", max_length=160)
    requirements_sha256: str = Field(default="", max_length=64)
    assessment: str = Field(default="", max_length=3500)
    questionnaire_sha256: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")
    include_intake: bool = False
    public_contact: bool = Field(default=False, strict=True)
    missing_fields: list[IntakeField] | None = Field(default=None, max_length=3)


def _original(db, sid, *, public_contact=False):
    try:
        lead, original = _lead(db, BusinessScope(landing_contact_id=sid))
    except MissingEvidence as exc:
        raise HTTPException(409, "无法核对已同意的原需求。") from exc
    meta = json.loads(lead.meta_json)
    solution = lead.source == "solutions" or (
        lead.source == "cs_intake" and meta.get("solution_origin") is True
    )
    if solution == public_contact:
        raise HTTPException(409, "原始咨询来源与接待类型不符。")
    wo = derive_wo_id(f"landing-contact:{sid}")
    reason, source, context = _created_facts(db, wo)
    if (source, reason) != ("landing_contact", "prospect_requirement") or any(
        context.get(key) != original[key] for key in ("source_id", "requirements_sha256")
    ):
        raise HTTPException(409, "原工单与需求不一致。")
    events = {row.event: json.loads(row.ref) for row in _events_of(db, wo) if row.source == _SOURCE}
    return (
        lead,
        {
            "landing_contact_id": sid,
            "work_order_id": wo,
            "requirements_sha256": original["requirements_sha256"],
        },
        events,
    )


def solution_followup_fields(db, sid: int) -> list[str]:
    """Read only the verified partner's customer-facing question identifiers."""
    _, source, events = _original(db, sid)
    receipt = events.get("partner_intake", {})
    fields = receipt.get("missing_fields")
    if (
        not receipt.get("parent_run_id")
        or not receipt.get("child_run_id")
        or receipt["parent_run_id"] == receipt["child_run_id"]
        or receipt.get("requirements_sha256") != source["requirements_sha256"]
        or not isinstance(fields, list)
    ):
        return []
    return [key for key in _INTAKE_FIELDS if key in fields]


def solution_intake_business(lead) -> dict[str, str]:
    """Read the business sections of the confirmed website questionnaire."""
    questionnaire = json.loads(lead.meta_json or "{}").get("questionnaire") or lead.message
    if not isinstance(questionnaire, str) or not questionnaire.startswith(
        "【修茈科技 · 客户需求问卷】"
    ):
        return {}
    sections = {
        "您是做什么的": ("岗位角色", "行业/业务", "日常在忙"),
        "眼下最头疼的": ("最想改善", "期望方向（可多选）"),
        "现在怎么做事": ("流程步骤", "最费时间/易出错", "样例说明"),
        "时间与对接": ("期望时间", "预算", "桌面系统", "手机端安装包", "系统对接"),
    }
    fields: dict[str, list[str]] = {}
    section = key = ""
    for line in questionnaire.splitlines()[1:]:
        if line.startswith("■ "):
            section = line[2:].strip()
            key = "补充" if section == "补充" else ""
            if key:
                fields[key] = []
            continue
        label, separator, value = line.partition("：")
        if separator and label in sections.get(section, ()):
            key = label
            fields[key] = [value]
        elif key:
            fields[key].append(line)
    placeholders = {"", "—", "（未勾选）", "（未填，可回访再发）"}
    return {
        key: value
        for key, lines in fields.items()
        if (value := "\n".join(lines).strip()) not in placeholders
    }


def _intake_inputs(lead, questionnaire):
    labels = {"integration": "系统对接", "schedule": "期望时间", "sample": "样例说明"}
    known = [
        key
        for key, label in labels.items()
        if questionnaire.get(label) and "待补充" not in questionnaire[label]
    ]
    # Free-text consultation and subsequent manual answers remain distinguishable.
    requirements = lead.message
    if requirements.startswith("【修茈科技 · 客户需求问卷】"):
        requirements = "已提交业务问卷"
    return {
        "intake_requirements": requirements,
        "known_fields": known,
        "confirmed_questionnaire": questionnaire,
    }


def review_questionnaire(db, lead) -> dict[str, str]:
    frozen = db.scalar(
        select(WorkOrderEvent.ref).where(
            WorkOrderEvent.wo_id == derive_wo_id(f"landing-contact:{lead.id}"),
            WorkOrderEvent.event == "intake_snapshot",
            WorkOrderEvent.source == _SOURCE,
        )
    )
    return json.loads(frozen) if frozen is not None else solution_intake_business(lead)


def verified_solution_reception(db, landing_contact_id: int) -> dict:
    _, source, events = _original(db, landing_contact_id)
    first = events.get("service_read", {})
    second = events.get("partner_read", {})
    if (
        not first
        or not second
        or not events.get("partner_brief")
        or second.get("customer_service_run_id") != first.get("child_run_id")
        or first.get("requirements_sha256") != source["requirements_sha256"]
        or second.get("requirements_sha256") != source["requirements_sha256"]
    ):
        raise HTTPException(409, "等待用户客服与生态伙伴的原任务回执。")
    return {
        **source,
        "customer_service_run_id": first["child_run_id"],
        "partner_run_id": second["child_run_id"],
        "assessment": second["assessment"],
        "review": events["partner_brief"],
        **(
            {
                "confirmed_questionnaire": events["intake_snapshot"],
                "partner_intake_run_id": events["partner_intake"]["child_run_id"],
            }
            if events.get("brief_intake") and "partner_intake" in events
            else {}
        ),
        **({"customer_answers": events["brief_answers"]} if events.get("brief_answers") else {}),
    }


@router.post("/internal/solution-receptions/{sid}/progress")
def progress(sid: int, body: Progress, request: Request):
    from modstore_server.market_auth_api import _require_internal_api_key

    _require_internal_api_key(request)
    if sid <= 0:
        raise HTTPException(400, "需求单号无效。")
    with get_session_factory()() as db:
        begin_immediate_write(db)
        db.scalar(
            select(LandingContactSubmission)
            .where(LandingContactSubmission.id == sid)
            .with_for_update()
        )
        if body.public_contact and (body.employee_id not in (None, CUSTOMER) or body.review
                or body.include_intake or body.assessment or body.missing_fields is not None):
            raise HTTPException(409, "普通咨询仅允许客服核对原需求。")
        lead, source, events = _original(db, sid, public_contact=body.public_contact)

        def record(name: str, ref: dict):
            old = events.get(name)
            if old is not None and old != ref:
                raise HTTPException(409, "原交接记录与本次请求不同。")
            if old is None:
                _append_event(
                    db,
                    commit=False,
                    event={
                        "wo_id": source["work_order_id"],
                        "event": name,
                        "source": _SOURCE,
                        "ref": ref,
                    },
                )
                events[name] = ref

        # Seal the initial mode while holding the original lead lock. A service
        # task admitted through the historical host must keep its original params.
        if "host_claim" not in events and body.include_intake:
            record("service_intake", {"included": True})
        record("host_claim", {"actor": body.actor})
        if (
            body.include_intake
            and "intake_snapshot" not in events
            and "partner_brief" not in events
        ):
            record("intake_snapshot", solution_intake_business(lead))
        if body.review is not None:
            if "service_read" not in events:
                raise HTTPException(409, "用户客服尚未完成需求核对。")
            if body.include_intake and "partner_intake" not in events:
                raise HTTPException(409, "请先读取生态伙伴前期核对的原任务回执。")
            if "partner_brief" not in events and events.get("intake_snapshot"):
                # Material for an admitted task is immutable, including on retry.
                record("brief_intake", {"included": True})
            if "partner_brief" not in events and "partner_intake" in events:
                from modstore_server.solution_customer_followup import (
                    solution_customer_followup_answer,
                )

                answers = solution_customer_followup_answer(db, sid)
                if answers:
                    record("brief_answers", answers)
            record("partner_brief", body.review.model_dump())
        if body.employee_id:
            if (
                not body.parent_run_id
                or not body.child_run_id
                or body.parent_run_id == body.child_run_id
                or body.requirements_sha256 != source["requirements_sha256"]
            ):
                raise HTTPException(409, "宿主回执缺少原任务关联。")
            receipt = {
                "parent_run_id": body.parent_run_id,
                "child_run_id": body.child_run_id,
                "requirements_sha256": body.requirements_sha256,
            }
            intake_bound = (
                body.missing_fields is not None
                or (body.employee_id == CUSTOMER and events.get("service_intake"))
                or (body.employee_id == PARTNER and events.get("brief_intake"))
            )
            snapshot = events.get("intake_snapshot") if intake_bound else None
            digest = _digest(snapshot) if snapshot else ""
            if body.questionnaire_sha256 != digest:
                raise HTTPException(409, "员工回执与原任务已确认的业务问卷不一致。")
            if digest:
                receipt["questionnaire_sha256"] = digest
            if body.missing_fields is not None:
                if (
                    body.employee_id != PARTNER
                    or body.assessment
                    or body.missing_fields
                    != [k for k in _INTAKE_FIELDS if k in body.missing_fields]
                ):
                    raise HTTPException(409, "前期核对回执缺少有效的员工或资料字段。")
                if any(
                    {body.parent_run_id, body.child_run_id}
                    & {prior.get("parent_run_id"), prior.get("child_run_id")}
                    for prior in (events.get("service_read", {}), events.get("partner_read", {}))
                ):
                    raise HTTPException(409, "前期核对必须使用本次原任务回执。")
                record("partner_intake", {**receipt, "missing_fields": body.missing_fields})
            elif {body.parent_run_id, body.child_run_id} & {
                events.get("partner_intake", {}).get("parent_run_id"),
                events.get("partner_intake", {}).get("child_run_id"),
            }:
                raise HTTPException(409, "前期核对与正式交接需要分别核验原任务。")
            elif body.employee_id == CUSTOMER:
                record("service_read", receipt)
            else:
                first = events.get("service_read", {})
                if (
                    not first
                    or "partner_brief" not in events
                    or not body.assessment.strip()
                    or {body.parent_run_id, body.child_run_id}
                    & {first["child_run_id"], first["parent_run_id"]}
                ):
                    raise HTTPException(409, "生态伙伴回执缺少客服交接或可复核方案。")
                record(
                    "partner_read",
                    {
                        **receipt,
                        "assessment": body.assessment,
                        "customer_service_run_id": first["child_run_id"],
                    },
                )
        details = {}
        if body.include_intake:
            from modstore_server.solution_customer_followup import solution_customer_followup_answer

            questionnaire = (
                events["intake_snapshot"]
                if "intake_snapshot" in events
                else solution_intake_business(lead)
            )
            details = {
                **_intake_inputs(lead, questionnaire),
                "intake_receipt": events.get("partner_intake"),
                "customer_answers": solution_customer_followup_answer(db, sid),
            }
        db.commit()
        if "partner_read" in events:
            return {"status": "assessed", **verified_solution_reception(db, sid), **details}
        first = events.get("service_read")
        return {
            **source,
            **details,
            "brief_answers": events.get("brief_answers"),
            "service_questionnaire": (
                events.get("intake_snapshot") if events.get("service_intake") else None
            ),
            "brief_questionnaire": (
                events.get("intake_snapshot") if events.get("brief_intake") else None
            ),
            "status": (
                ("partner" if "partner_brief" in events else "awaiting_review")
                if first
                else "service"
            ),
            "requirements": lead.message,
            "review": events.get("partner_brief"),
            "customer_service_run_id": first["child_run_id"] if first else "",
        }
