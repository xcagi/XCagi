# mypy: disable-error-code="arg-type, assignment"
"""Authenticated, idempotent intake for existing customer defects and private rework."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modstore_server.api.deps import get_current_user, get_db
from modstore_server.customer_issue_acceptance import customer_issue_decision_permissions
from modstore_server.customer_issue_delivery_contract import (
    issue_resolution,
    repair_verification,
)
from modstore_server.customer_issue_intake import enqueue_issue, request_identity
from modstore_server.customer_issue_shared_repairs import router as shared_repairs_router
from modstore_server.customer_service_customer_view import customer_issue_row as _issue_row
from modstore_server.customer_service_customer_view import (
    customer_ticket_row,
)
from modstore_server.customer_service_orchestrator import CLOSED_CUSTOMER_ISSUE_STATES as _CLOSED
from modstore_server.customer_service_tools import audit, json_dumps, json_loads
from modstore_server.customer_ticket_intake_review import (
    intake_dispatch_block_reason,
    pending_intake_review,
    review_report_async,
)
from modstore_server.models import User, UserMod
from modstore_server.models_cs import (
    CustomerServiceAction,
    CustomerServiceMessage,
    CustomerServiceSession,
    CustomerServiceTicket,
)
from modstore_server.work_order_api import (
    record_customer_decision,
    route_customer_issue,
)

router = APIRouter()
router.include_router(shared_repairs_router)


def _wake_owner_intake(ticket_id: int, source: str) -> None:
    if source in {"customer_feedback", "customer_reopen"}:
        from modstore_server.customer_service_api import (
            _schedule_customer_ticket_incident,
        )

        _schedule_customer_ticket_incident({"ticket_id": int(ticket_id)})


def _route_work_order(
    db: Session,
    body: CustomerIssueIntakeBody,
    user: User,
    ticket: CustomerServiceTicket | None = None,
) -> None:
    if body.source != "customer_feedback" or not body.work_order_id:
        return
    outcome = route_customer_issue(
        db,
        wo_id=body.work_order_id,
        user=user,
        support_bundle_sha256=body.support_bundle_sha256,
        ticket_id=int(ticket.id) if ticket else None,
        ticket_no=str(ticket.ticket_no) if ticket else "",
    )
    if not outcome.get("ok"):
        raise HTTPException(409, "客户工单与产品问题 Work Order 不匹配")


def _bundle_customer_logs(bundle: bytes) -> list[str]:
    """Read customer-attached log names from the support zip manifest."""
    try:
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            raw = archive.read("manifest.json")
        manifest = json.loads(raw.decode("utf-8"))
    except (KeyError, zipfile.BadZipFile, json.JSONDecodeError, UnicodeError, ValueError):
        return []
    if not isinstance(manifest, dict):
        return []
    names = manifest.get("customerLogs") or []
    if not isinstance(names, list):
        return []
    return [str(name)[:200] for name in names[:20] if str(name).strip()]


class CustomerIssueIntakeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["private_mod_rework", "enterprise_portal", "customer_feedback"]
    source_ref: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=2, max_length=256)
    description: str = Field(min_length=4, max_length=8000)
    issue_domain: Literal["platform", "software", "custom"] = "platform"
    target_mod_id: str = Field(default="", max_length=128)
    installed_version: str = Field(default="", max_length=64)
    acceptance_criteria: str = Field(default="", max_length=6000)
    shared_core_prerequisite: str = Field(default="", max_length=2000)
    work_order_id: str = Field(default="", pattern=r"^$|^WO-[0-9a-f]{12}$")
    support_bundle_sha256: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    support_bundle_base64: str = Field(default="", max_length=350_000)
    customer_instance_id: str = Field(default="", max_length=128)
    product_version: str = Field(default="", max_length=64)
    git_sha: str = Field(default="", pattern=r"^$|^[0-9a-f]{40}$")


@router.post("/issues/intake")
async def intake_customer_issue(
    body: CustomerIssueIntakeBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if body.target_mod_id or body.issue_domain == "custom" or body.source == "private_mod_rework":
        if (
            not body.target_mod_id
            or not db.query(UserMod)
            .filter_by(user_id=int(user.id), mod_id=body.target_mod_id)
            .first()
        ):
            raise HTTPException(403, "当前账号未授权该客户私有 Mod")
    values = body.model_dump()
    bundle_b64 = str(values.get("support_bundle_base64") or "")
    bundle_sha = str(values.get("support_bundle_sha256") or "")
    if bool(bundle_b64) != bool(bundle_sha):
        raise HTTPException(400, "support bundle data and SHA256 must be supplied together")
    if bundle_b64:
        try:
            bundle = base64.b64decode(bundle_b64, validate=True)
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                entries = archive.infolist()
                if len(entries) > 500 or sum(item.file_size for item in entries) > 2_000_000:
                    raise ValueError("bundle expands beyond limits")
                if archive.testzip() is not None:
                    raise ValueError("corrupt zip")
        except (ValueError, zipfile.BadZipFile):
            raise HTTPException(400, "support bundle is not a valid ZIP") from None
        if len(bundle) > 256_000 or hashlib.sha256(bundle).hexdigest() != bundle_sha:
            raise HTTPException(400, "support bundle size or SHA256 is invalid")
        names = _bundle_customer_logs(bundle)
        if names:
            values["customerLogs"] = names
    stable_values = {
        key: value
        for key, value in values.items()
        if key not in {"support_bundle_sha256", "support_bundle_base64"}
    }
    request_digest = hashlib.sha256(
        json.dumps(stable_values, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    _route_work_order(db, body, user)
    if body.target_mod_id:
        # Runtime identity is trusted source configuration; the caller supplies
        # only the entitlement identity already checked against UserMod above.
        root = Path(__file__).resolve().parents[3]
        catalog = root / "xc/config/customer_delivery.json"
        if not catalog.is_file():
            catalog = root / "FHD/config/customer_delivery.json"
        if catalog.is_file():
            deliveries = json.loads(catalog.read_text(encoding="utf-8")).get("deliveries", [])
            delivery: dict[str, Any] = next(
                (row for row in deliveries if row.get("legacy_mod_id") == body.target_mod_id),
                {},
            )
            values["runtime_mod_id"] = str(delivery.get("runtime_mod_id") or body.target_mod_id)
    if body.source == "private_mod_rework":
        values["issue_domain"] = "custom"
    number = request_identity(int(user.id), body.source, body.source_ref)

    def response(ticket: CustomerServiceTicket, *, replayed: bool) -> dict[str, Any]:
        from modstore_server.customer_issue_support_reports import record_support_report

        saved = record_support_report(
            db,
            ticket,
            owner=user,
            values=values,
            request_digest=request_digest,
        )
        blocked = intake_dispatch_block_reason(ticket)
        if not blocked:
            _route_work_order(db, body, user, ticket)
            _wake_owner_intake(ticket.id, body.source)
        return {
            "success": True,
            "replayed": replayed,
            "ticket_id": ticket.id,
            "ticket_no": ticket.ticket_no,
            "ticket": customer_ticket_row(ticket),
            "dispatch_status": (
                "terminal"
                if blocked == "ticket_terminal"
                else (
                    "revoked"
                    if blocked == "ticket_dispatch_revoked"
                    else "pending_review" if blocked else "queued"
                )
            ),
            "support_bundle_saved": bool(bundle_b64) and saved,
            "support_bundle_sha256": bundle_sha if bundle_b64 and saved else "",
        }

    existing = (
        db.query(CustomerServiceTicket).filter_by(ticket_no=number, user_id=int(user.id)).first()
    )
    if existing:
        return response(existing, replayed=True)
    private_rework = body.source == "private_mod_rework"
    intent = "custom_delivery" if private_rework else "product_issue"
    intake_review = None
    if not private_rework:
        intake_review = await review_report_async(f"{body.title}\n{body.description}")
        if intake_review.disposition in {"invalid", "out_of_scope"}:
            intent = "general"
        elif intake_review.disposition == "actionable" and intake_review.intent != "product_issue":
            intake_review = pending_intake_review()
    if private_rework:
        values.update(
            kind="module",
            title=body.title,
            requirements=body.description,
            suggested_id=values.get("runtime_mod_id") or body.target_mod_id,
            delivery_managed_by="custom_delivery",
            acceptance_status="pending",
            delivery_terms={"pricing_mode": "initial_included"},
            runs=[],
        )
    session = CustomerServiceSession(
        user_id=int(user.id),
        channel="customer_issue_intake",
        status="open",
        title=body.title,
        intent=intent,
        last_message=body.description,
        context_json=json_dumps({"source": body.source, "source_ref": body.source_ref}),
    )
    db.add(session)
    db.flush()
    ticket = CustomerServiceTicket(
        session_id=session.id,
        user_id=int(user.id),
        ticket_no=number,
        title=body.title,
        intent=intent,
        subject_type="mod" if body.target_mod_id else "host",
        subject_id=body.target_mod_id,
        status="open",
        decision_status="pending",
        summary=body.description,
        evidence_json=json_dumps(
            {
                **values,
                "intake_request_sha256": request_digest,
                **({"intake_review": intake_review.model_dump()} if intake_review else {}),
            }
        ),
    )
    db.add(ticket)
    try:
        db.flush()
        db.add(
            CustomerServiceMessage(
                session_id=session.id,
                ticket_id=ticket.id,
                user_id=int(user.id),
                role="user",
                content=body.description,
                payload_json="{}",
            )
        )
        event_id = enqueue_issue(db, ticket, revision=request_digest[:24])
        audit(
            db,
            event_type="issue_intake",
            ticket_id=ticket.id,
            session_id=session.id,
            actor=user,
            actor_type="user",
            detail={"source_ref": body.source_ref, "event_id": event_id},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(CustomerServiceTicket)
            .filter_by(ticket_no=number, user_id=int(user.id))
            .first()
        )
        if not existing:
            raise
        return response(existing, replayed=True)
    db.refresh(ticket)
    return response(ticket, replayed=False)


class SharedRuntimeReceiptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_id: str = Field(min_length=1, max_length=128)
    client_instance_id: str = Field(min_length=1, max_length=128)
    host_sha: str = Field(pattern="^[0-9a-f]{40}$")
    version: str = Field(min_length=1, max_length=64)
    release_id: str = Field(min_length=1, max_length=128)
    signed_metadata_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    case_id: str = Field(min_length=1, max_length=160)
    customer_confirmed: bool = False
    confirmation_note: str = Field(default="", max_length=4000)


@router.get("/issues/pending-runtime")
def pending_issue_runtime(
    host_sha: str = Query(pattern="^[0-9a-f]{40}$"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from modstore_server.customer_issue_shared_release import bind_shared_release_batch

    rows = (
        db.query(CustomerServiceTicket)
        .filter_by(user_id=int(user.id), status="processing")
        .filter(CustomerServiceTicket.intent.in_(["product_issue", "custom_delivery"]))
        .order_by(CustomerServiceTicket.id.desc())
        .limit(50)
        .all()
    )
    items = []
    for row, target in bind_shared_release_batch(db, rows, host_sha):
        evidence = json_loads(row.evidence_json, {})
        resolution = evidence.get("resolution") or {}
        if resolution.get("route") != "shared_core":
            continue
        items.append(
            {
                "id": row.id,
                "ticket_no": row.ticket_no,
                "summary": row.summary,
                "state": resolution.get("state"),
                "verification_mode": "customer_confirmation",
                "expected_host_sha": (target or {}).get("host_sha", ""),
                "expected_case_id": (target or {}).get("case_id", ""),
                "target": target,
                "ready": bool(target),
            }
        )
    db.commit()
    return {"items": items}


@router.post("/issues/{ticket_id}/runtime-receipt")
def shared_issue_runtime_receipt(
    ticket_id: int,
    body: SharedRuntimeReceiptBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from modstore_server.customer_issue_shared_release import record_shared_runtime
    from modstore_server.customer_service_tools import begin_immediate_write

    begin_immediate_write(db)
    ticket = (db.query(CustomerServiceTicket).filter_by(id=ticket_id, user_id=int(user.id))
              .with_for_update().first())
    if ticket is None:
        raise HTTPException(404, "原工单不存在")
    outcome = record_shared_runtime(db, ticket, body.model_dump(), int(user.id))
    evidence = json_loads(ticket.evidence_json, {})
    if (ticket.status == "resolved" and outcome["record"]["verified"] is True
            and evidence["host_receipts"][-1] == outcome["record"]
            and evidence["resolution"].get("repair_verified_by") == "customer_runtime_receipt"):
        if not outcome["replayed"]:
            audit(db, actor=user, actor_type="user", ticket_id=ticket.id, session_id=ticket.session_id,
                  event_type="customer_runtime_confirmed",
                  detail={"request_sha256": outcome["record"]["request_sha256"]})
        _sync_customer_decision_work_order(
            db, ticket, evidence, user, "resolved",
            f"host-receipt:{ticket.id}:{outcome['record']['request_sha256']}",
        )
    db.commit()
    return {"success": True, "ticket": customer_ticket_row(ticket), "receipt": outcome}


class CustomerIssueDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["resolved", "reopen"]
    note: str = Field(min_length=4, max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=128)


def _sync_customer_decision_work_order(
    db: Session,
    ticket: CustomerServiceTicket,
    evidence: dict[str, Any],
    user: User,
    decision: str,
    key: str,
) -> None:
    wo_id = str(evidence.get("work_order_id") or "")
    if not wo_id:
        return
    result = record_customer_decision(
        db,
        wo_id=wo_id,
        user=user,
        decision=decision,
        ticket_id=int(ticket.id),
        idempotency_key=key,
    )
    if result.get("ok") is not True:
        raise HTTPException(409, "客户决策未能同步到原 Work Order")


@router.get("/issues/mine")
def my_product_issues(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    rows = (
        db.query(CustomerServiceTicket)
        .filter_by(user_id=int(user.id), intent="product_issue")
        .order_by(CustomerServiceTicket.id.desc())
        .limit(30)
        .all()
    )
    return {"items": [_issue_row(row) for row in rows]}


@router.post("/issues/{ticket_id}/decision")
def decide_product_issue(
    ticket_id: int,
    body: CustomerIssueDecisionBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Only the ticket owner closes or reopens; AI results never close a product issue."""
    ticket = (
        db.query(CustomerServiceTicket)
        .filter_by(id=ticket_id, user_id=int(user.id), intent="product_issue")
        .with_for_update()
        .first()
    )
    if ticket is None:
        raise HTTPException(404, "原工单不存在")
    note = body.note.strip()
    if len(note) < 4:
        raise HTTPException(400, "请说明原问题现在的使用结果（至少4个字）")
    evidence = json_loads(ticket.evidence_json, {})
    if evidence.get("admin_disposition"):
        raise HTTPException(409, "原工单已记录无效或无关处置")
    digest = hashlib.sha256(json.dumps([body.decision, note]).encode()).hexdigest()
    decisions = [r for r in evidence.get("customer_decisions") or [] if isinstance(r, dict)]
    prior = next((r for r in decisions if r.get("idempotency_key") == body.idempotency_key), None)
    if prior:
        if prior.get("request_sha256") != digest:
            raise HTTPException(409, "同一操作标识不可绑定不同内容")
        current = (
            body.decision == "resolved"
            and ticket.status in _CLOSED
            and (evidence.get("resolution") or {}).get("state") == "resolved"
        ) or (
            body.decision == "reopen"
            and ticket.status == "processing"
            and (evidence.get("resolution") or {}).get("state") == "reopened"
        )
        if decisions[-1].get("idempotency_key") == body.idempotency_key and current:
            _sync_customer_decision_work_order(
                db, ticket, evidence, user, body.decision, body.idempotency_key
            )
            if body.decision == "reopen" and prior.get("event_id"):
                _wake_owner_intake(ticket.id, "customer_reopen")
        return {"success": True, "replayed": True, "issue": _issue_row(ticket)}
    resolution = issue_resolution(ticket, evidence)
    permissions = customer_issue_decision_permissions(ticket)
    binding = evidence.get("retort_delivery")
    current_result = (
        ticket.status == "awaiting_customer"
        and resolution.get("state") == "awaiting_customer_verification"
        and resolution.get("verification_mode") == "customer_decision"
        and not resolution.get("release_target")
    )
    reopening_confirmed = (
        body.decision == "reopen"
        and ticket.status == "resolved"
        and resolution.get("state") == "resolved"
        and bool(decisions)
        and decisions[-1].get("decision") == "resolved"
        and decisions[-1].get("user_id") == int(user.id)
        and decisions[-1].get("retort_delivery") == binding
    )
    retort_delivery = binding if binding and (current_result or reopening_confirmed) else None
    now = datetime.now(UTC)
    event_id = ""
    if body.decision == "resolved":
        if not permissions["can_resolve"]:
            raise HTTPException(409, "问题尚未核验完成，不能关闭工单")
        ticket.status, ticket.decision_status, ticket.closed_at = (
            "resolved",
            "approved",
            now,
        )
        resolution.update(
            state="resolved",
            resolved_at=now.isoformat(),
            verification_mode="customer_decision",
            **repair_verification("customer_decision"),
            closed_by_user_id=int(user.id),
            handled_by=sorted(
                {
                    str(r["employee_id"])
                    for r in resolution.get("team") or []
                    if isinstance(r, dict) and r.get("employee_id")
                }
            ),
        )
    else:
        if not permissions["can_reopen"]:
            raise HTTPException(409, "工单仍在处理中，请等处理结果出来后再决定")
        evidence.pop("retort_delivery", None)
        history = [r for r in evidence.get("reopen_history") or [] if isinstance(r, dict)]
        evidence["reopen_history"] = [
            *history,
            {
                "at": now.isoformat(),
                "note": note,
                "previous_status": ticket.status,
                "previous_state": resolution.get("state"),
                "release_target": resolution.pop("release_target", None),
            },
        ]
        for key in (
            "resolved_at",
            "verification_mode",
            "closed_by_user_id",
            "handled_by",
        ):
            resolution.pop(key, None)
        resolution.update(
            state="reopened",
            **repair_verification(None),
            reopen_note=note,
            reopened_at=now.isoformat(),
            reopen_after_action_id=int(
                db.query(func.max(CustomerServiceAction.id))
                .filter(CustomerServiceAction.ticket_id == ticket.id)
                .scalar()
                or 0
            ),
        )
        ticket.status, ticket.decision_status, ticket.closed_at = (
            "processing",
            "accepted",
            None,
        )
    evidence["resolution"] = resolution
    from modstore_server.customer_ticket_loop import note_customer_decision

    note_customer_decision(evidence, body.decision)
    evidence["customer_decisions"] = [
        *decisions,
        {
            "idempotency_key": body.idempotency_key,
            "decision": body.decision,
            "request_sha256": digest,
            "user_id": int(user.id),
            "at": now.isoformat(),
            "event_id": event_id,
            **({"retort_delivery": retort_delivery} if retort_delivery else {}),
        },
    ][-50:]
    ticket.evidence_json = json_dumps(evidence)
    ticket.updated_at = now
    db.add(
        CustomerServiceMessage(
            session_id=ticket.session_id,
            ticket_id=ticket.id,
            user_id=int(user.id),
            role="user",
            content=note,
            payload_json=json_dumps({"customer_decision": body.decision}),
        )
    )
    if body.decision == "reopen":
        reopen = len(evidence["reopen_history"])
        event_id = enqueue_issue(db, ticket, revision=f"reopen:{reopen}")
        evidence = json_loads(ticket.evidence_json, {})
        evidence["customer_decisions"][-1]["event_id"] = event_id
        ticket.evidence_json = json_dumps(evidence)
        from modstore_server.retort_customer_feedback import queue_reopened_impact

        queue_reopened_impact(db, ticket, retort_delivery)
    audit(
        db,
        event_type=f"customer_issue_{body.decision}",
        ticket_id=ticket.id,
        session_id=ticket.session_id,
        actor=user,
        actor_type="user",
        detail={
            "note": note,
            "idempotency_key": body.idempotency_key,
            "event_id": event_id,
        },
    )
    db.commit()
    _sync_customer_decision_work_order(
        db, ticket, evidence, user, body.decision, body.idempotency_key
    )
    if event_id:
        _wake_owner_intake(ticket.id, "customer_reopen")
    db.refresh(ticket)
    return {"success": True, "replayed": False, "issue": _issue_row(ticket)}
