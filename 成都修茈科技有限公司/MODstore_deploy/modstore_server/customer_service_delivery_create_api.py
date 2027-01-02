# mypy: disable-error-code="arg-type, assignment, index, union-attr"
"""客户定制交付创建与交付前免费变更 API。"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modstore_server.account_license_plans import (
    account_license_plan,
    account_license_priority,
    is_legacy_account_license_plan_id,
)
from modstore_server.api.deps import get_current_user, get_db
from modstore_server.customer_delivery_failure import start_failure_message
from modstore_server.customer_delivery_quote_policy import (
    GOVERNED_QUOTE_SCHEMA,
    company_quote_policy_configured,
    governed_quote,
)
from modstore_server.customer_service_api_helpers import (
    _schedule_customer_ticket_incident,
)
from modstore_server.customer_service_delivery_api import (
    _custom_delivery_payload,
    _start_custom_delivery_run,
)
from modstore_server.customer_service_delivery_models import (
    CustomDeliveryCreateBody,
    custom_delivery_crm,
)
from modstore_server.customer_service_delivery_models import (
    custom_delivery_evidence as _custom_delivery_evidence,
)
from modstore_server.customer_service_orchestrator import (
    audit,
    enqueue_customer_service_event,
)
from modstore_server.customer_service_tools import json_dumps, json_loads
from modstore_server.models import Entitlement, User, UserPlan
from modstore_server.models_cs import (
    CustomerServiceMessage,
    CustomerServiceSession,
    CustomerServiceTicket,
)
from modstore_server.operational_errors import RECOVERABLE_ERRORS

router = APIRouter()
_get_current_user = get_current_user


def _active_permanent_purchase(db: Session, user_id: int) -> dict[str, Any] | None:
    plans = db.query(UserPlan).filter_by(user_id=user_id, is_active=True)
    plan_rows = plans.order_by(UserPlan.id.desc()).all()
    plan_rows.sort(key=lambda row: account_license_priority(row.plan_id), reverse=True)
    for plan_row in plan_rows:
        plan_id = str(plan_row.plan_id or "")
        plan = account_license_plan(plan_id) or {}
        if str(plan.get("license_type") or "") != "permanent":
            continue
        grants = db.query(Entitlement).filter_by(
            user_id=user_id, entitlement_type="plan", is_active=True
        )
        key, grant_id, order = f"user-plan:{plan_row.id}", None, ""
        for grant in grants.order_by(Entitlement.id.desc()):
            meta = json_loads(grant.metadata_json, {})
            if (
                isinstance(meta, dict)
                and str(meta.get("plan_id")) == plan_id
                and (grant.source_order_id or "").strip()
            ):
                key, grant_id, order = f"entitlement:{grant.id}", grant.id, grant.source_order_id
                break
        return {
            "purchase_key": key,
            "user_plan_id": plan_row.id,
            "entitlement_id": grant_id,
            "source_order_id": order,
            "plan_id": plan_id,
            "plan_title": str(plan.get("title") or plan_id),
            "account_tier": str(plan.get("account_tier") or "normal"),
        }
    return None


@router.post("/custom-deliveries")
async def create_custom_delivery(
    body: CustomDeliveryCreateBody,
    db: Session = Depends(get_db),
    user: User = Depends(_get_current_user),
):
    return await create_delivery_order(body, db, user)


async def create_delivery_order(
    body: CustomDeliveryCreateBody, db: Session, user: User, *, effort=None
):
    sid, mid = body.landing_contact_id, body.source_message_id
    if (sid and mid) or (body.approval_digest and not sid):
        raise HTTPException(409, "请按原始来源续办，不可合并两个来源")
    links: dict[str, dict[str, Any]] = {}
    if sid:
        from modstore_server.enterprise_solution_api import (
            check_delivery_binding,
            confirmed_delivery_source,
        )

        binding, approved = confirmed_delivery_source(db, sid, user.id)
        if binding["approval_digest"] != body.approval_digest:
            raise HTTPException(409, "请刷新并重新确认原方案版本")
        links["prospect_binding"] = binding
    purchase = _active_permanent_purchase(db, user.id)
    if purchase is None:
        raise HTTPException(403, "请先开通软件永久授权，再提交独立定制需求")
    if mid:
        message = (
            db.query(CustomerServiceMessage)
            .filter_by(id=mid, user_id=user.id, role="user")
            .join(
                CustomerServiceSession,
                CustomerServiceSession.id == CustomerServiceMessage.session_id,
            )
            .filter(CustomerServiceSession.user_id == user.id)
            .one_or_none()
        )
        if message is None:
            raise HTTPException(404, "未找到当前客户的原始需求消息")
        links["source_customer_message"] = {
            "message_id": mid,
            "session_id": message.session_id,
            "message_sha256": hashlib.sha256(message.content.encode()).hexdigest(),
        }
    includes_initial = is_legacy_account_license_plan_id(purchase["plan_id"])
    source_ticket_no = ""
    if links:
        fields = body.model_dump(mode="json", exclude={"approval_digest"})
        request = json.dumps(fields, ensure_ascii=False, sort_keys=True)
        for link in links.values():
            link["request_sha256"] = hashlib.sha256(request.encode()).hexdigest()
        key = f"{user.id}:{mid}" if mid else f"{user.id}:landing:{sid}"
        source_ticket_no = "CDSOURCE" + hashlib.sha256(key.encode()).hexdigest()[:32].upper()

    async def replay(ticket):
        evidence = _custom_delivery_evidence(ticket)
        if sid:
            if not evidence.get("prospect_binding"):
                raise HTTPException(409, "原工单缺失方案凭据，请复核")
            check_delivery_binding(
                db, ticket, evidence, verified=(links["prospect_binding"], approved)
            )
        elif any(evidence.get(k) != v for k, v in links.items()):
            raise HTTPException(409, f"请在原工单 {ticket.ticket_no} 复核变更范围")
        return await _custom_delivery_payload(ticket)

    if body.source_mode == "versioned_main":
        from modstore_server.customer_delivery_versioned import (
            MOD_ID,
            assert_owner_source,
            release_source,
        )

        if body.kind != "module" or body.suggested_id != MOD_ID:
            raise HTTPException(400, "主线私有交付仅支持已登记的太阳鸟 Mod")
        try:
            assert_owner_source(int(user.id), MOD_ID)
            release_source()
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise HTTPException(409, f"主线私有 Mod 源尚未就绪：{exc}") from exc
    prior = db.query(CustomerServiceTicket).filter_by(user_id=user.id, intent="custom_delivery")
    if mid:
        existing = prior.filter_by(ticket_no=source_ticket_no).one_or_none()
        if existing is not None:
            return await replay(existing)
    active_initial = None
    consumed = False
    for ticket in prior.order_by(CustomerServiceTicket.id) if sid or includes_initial else ():
        evidence = _custom_delivery_evidence(ticket)
        binding = evidence.get("prospect_binding")
        if sid and (
            ticket.ticket_no == source_ticket_no
            or isinstance(binding, dict)
            and binding.get("landing_contact_id") == sid
        ):
            return await replay(ticket)
        terms = evidence.get("delivery_terms")
        terms = terms if isinstance(terms, dict) else {}
        initial = terms.get("pricing_mode") == "initial_included"
        if ticket.status in {"resolved", "closed", "done"}:
            consumed |= initial or not str(terms.get("purchase_key") or "").strip()
        elif initial and active_initial is None:
            active_initial = ticket
    if sid and links["prospect_binding"]["quote_ticket_id"]:
        raise HTTPException(409, "请核对报价关联的原工单")
    if links and includes_initial:
        raise HTTPException(409, "历史含首次交付权益请从原定制入口继续")
    if sid and (body.requirements.strip(), body.acceptance_criteria.strip()) != approved:
        raise HTTPException(409, "请按已确认的交付范围和验收标准提交")
    now_iso = datetime.now(UTC).isoformat()
    if includes_initial and active_initial is not None:
        active_evidence = _custom_delivery_evidence(active_initial)
        if (
            body.source_mode == "versioned_main"
            or active_evidence.get("source_mode") == "versioned_main"
        ):
            raise HTTPException(409, "现成主线私包不接受交付前追加，请先完成原工单")
        previous_kind = str(active_evidence.get("kind") or "")
        if previous_kind and previous_kind != body.kind:
            active_evidence["kind"] = "bundle"
        change = {
            "title": body.title.strip(),
            "requirements": body.requirements.strip(),
            "acceptance_criteria": body.acceptance_criteria.strip(),
            "suggested_id": str(body.suggested_id or "").strip(),
            "submitted_at": now_iso,
            "included_in_purchase": True,
        }
        changes = [
            row for row in active_evidence.get("pre_delivery_changes", []) if isinstance(row, dict)
        ]
        changes.append(change)
        active_evidence["pre_delivery_changes"] = changes[-50:]
        active_evidence["requirements"] = (
            f"{str(active_evidence.get('requirements') or '').strip()}\n\n"
            f"【交付前免费追加】{change['title']}\n{change['requirements']}"
        ).strip()
        active_evidence["acceptance_criteria"] = (
            f"{str(active_evidence.get('acceptance_criteria') or '').strip()}\n\n"
            f"【追加验收标准】{change['acceptance_criteria']}"
        ).strip()
        active_evidence["acceptance_status"] = "pending"
        for key in (
            "accepted_at",
            "accepted_by_user_id",
            "acceptance_actor",
            "internal_approved_at",
            "delivery_artifacts",
            "download_grants",
        ):
            active_evidence.pop(key, None)
        runs = [row for row in active_evidence.get("runs", []) if isinstance(row, dict)]
        try:
            run = await _start_custom_delivery_run(
                ticket_id=int(active_initial.id),
                user_id=int(user.id),
                evidence=active_evidence,
                attempt=len(runs) + 1,
                rework_note=(
                    f"交付前免费追加需求：{change['title']}\n"
                    f"{change['requirements']}\n追加验收：{change['acceptance_criteria']}"
                ),
            )
            active_evidence["runs"] = [*runs, run]
            active_evidence.pop("start_error", None)
        except RECOVERABLE_ERRORS as exc:
            active_evidence["start_error"] = start_failure_message("revision", type(exc).__name__)
        active_initial.evidence_json = json_dumps(active_evidence)
        active_initial.status = "processing"
        active_initial.decision_status = "pending"
        active_initial.closed_at = None
        active_initial.updated_at = datetime.now(UTC)
        db.add(
            CustomerServiceMessage(
                session_id=int(active_initial.session_id),
                ticket_id=int(active_initial.id),
                user_id=int(user.id),
                role="user",
                content=(
                    f"【交付前免费追加需求】{change['title']}\n"
                    f"{change['requirements']}\n验收标准：{change['acceptance_criteria']}"
                ),
                payload_json=json_dumps({"delivery_change": change, "included_in_purchase": True}),
            )
        )
        audit(
            db,
            event_type="custom_delivery_pre_delivery_change_added",
            session_id=int(active_initial.session_id),
            ticket_id=int(active_initial.id),
            actor=user,
            actor_type="user",
            detail={
                "included_in_purchase": True,
                "source": "desktop_private_delivery",
                "change": change,
            },
        )
        enqueue_customer_service_event(
            db,
            event_type="customer_service.custom_delivery_pre_delivery_change_added",
            aggregate_id=str(active_initial.ticket_no),
            payload={
                "ticket_id": int(active_initial.id),
                "ticket_no": str(active_initial.ticket_no),
                "user_id": int(user.id),
                "included_in_purchase": True,
            },
        )
        db.commit()
        db.refresh(active_initial)
        return await _custom_delivery_payload(active_initial)
    pricing_mode = (
        "initial_included" if includes_initial and not consumed else "post_delivery_addon"
    )
    crm = custom_delivery_crm({})
    crm["assignment"] = {
        "status": "assigned",
        "owner_name": "生产员工",
        "assigned_at": now_iso,
        "note": "按购买账户交付规则自动指派",
    }
    waived = {"status": "waived", "updated_at": now_iso}
    crm["contract"] = {**waived, "note": "沿用购买账户与原项目约定"}
    if pricing_mode == "initial_included":
        waived["currency"] = "CNY"
        crm["quote"] = {**waived, "amount": 0, "note": "首次交付前开发已包含在购买账户内"}
        crm["payment"] = {**waived, "amount_paid": 0, "note": "首次交付沿用永久账户购买款"}
    evidence: dict[str, Any] = {
        **links,
        "schema_version": 3,
        "delivery_managed_by": "custom_delivery",
        "kind": body.kind,
        "title": body.title.strip(),
        "requirements": body.requirements.strip(),
        "acceptance_criteria": body.acceptance_criteria.strip(),
        "suggested_id": str(body.suggested_id or "").strip(),
        "source_mode": body.source_mode,
        "acceptance_status": "pending",
        "runs": [],
        "install_receipts": [],
        "crm": crm,
        "delivery_terms": {
            "pricing_mode": pricing_mode,
            "initial_development_free": pricing_mode == "initial_included",
            "requires_new_quote_and_payment": pricing_mode == "post_delivery_addon",
            "classified_at": now_iso,
            **purchase,
        },
    }
    if pricing_mode == "post_delivery_addon" and (links or company_quote_policy_configured()):
        evidence["delivery_terms"]["quote_governance"] = GOVERNED_QUOTE_SCHEMA
    session = CustomerServiceSession(
        user_id=int(user.id),
        channel="desktop_private_delivery",
        status="open",
        title=body.title.strip(),
        intent="custom_delivery",
        context_json=json_dumps({"source": "desktop_private_delivery", "kind": body.kind}),
        last_message=body.requirements.strip()[:2000],
    )
    db.add(session)
    db.flush()
    ticket = CustomerServiceTicket(
        session_id=int(session.id),
        user_id=int(user.id),
        ticket_no=source_ticket_no
        or (
            f"CD{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}"
            f"{int(user.id):04d}{uuid.uuid4().hex[:6].upper()}"
        ),
        title=body.title.strip(),
        intent="custom_delivery",
        subject_type=f"custom_{body.kind}",
        status="processing",
        priority="normal",
        evidence_json=json_dumps(evidence),
        summary=body.requirements.strip()[:2000],
        decision_status="pending",
        automation_level="assisted",
    )
    db.add(ticket)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if not source_ticket_no:
            raise
        existing = prior.filter_by(ticket_no=source_ticket_no).one_or_none()
        if existing is None:
            raise
        return await replay(existing)

    db.add(
        CustomerServiceMessage(
            session_id=int(session.id),
            ticket_id=int(ticket.id),
            user_id=int(user.id),
            role="user",
            content=body.requirements.strip(),
            payload_json=json_dumps({"acceptance_criteria": body.acceptance_criteria.strip()}),
        )
    )
    if mid and effort and pricing_mode == "post_delivery_addon":
        try:
            offer = governed_quote(
                db,
                ticket,
                evidence,
                actor_market_user_id=None,
                revision=1,
                requested_amount=None,
                now=datetime.now(UTC),
                **effort.model_dump(),
            )
        except ValueError as exc:
            detail = {"blocked": str(exc)}
        else:
            crm["quote"] = offer
            ticket.evidence_json = json_dumps(evidence)
            detail = {"terms_sha256": offer["terms_sha256"], "effort": effort.model_dump()}
        audit(
            db,
            event_type="custom_delivery_auto_quote",
            session_id=int(session.id),
            ticket_id=int(ticket.id),
            actor_type="system",
            detail=detail,
        )
    audit(
        db,
        event_type="custom_delivery_created",
        session_id=int(session.id),
        ticket_id=int(ticket.id),
        actor=user,
        actor_type="user",
        detail={"kind": body.kind, "source": "desktop_private_delivery", **links},
    )
    enqueue_customer_service_event(
        db,
        "customer_service.custom_delivery_created",
        ticket.ticket_no,
        {"ticket_id": int(ticket.id), "ticket_no": ticket.ticket_no, "kind": body.kind},
    )
    from modstore_server.customer_issue_intake import enqueue_issue

    enqueue_issue(db, ticket, revision="initial")
    db.commit()

    if pricing_mode == "initial_included":
        try:
            run = await _start_custom_delivery_run(
                ticket_id=int(ticket.id),
                user_id=int(user.id),
                evidence=evidence,
                attempt=1,
            )
            evidence["runs"] = [run]
        except RECOVERABLE_ERRORS as exc:
            evidence["start_error"] = start_failure_message("initial", type(exc).__name__)
        ticket.evidence_json = json_dumps(evidence)
        ticket.updated_at = datetime.now(UTC)
        db.commit()
    db.refresh(ticket)

    _schedule_customer_ticket_incident(
        {
            "subject_id": ticket.ticket_no,
            "ticket_id": int(ticket.id),
            "ticket_no": ticket.ticket_no,
            "title": ticket.title,
            "intent": "custom_delivery",
            "issue_domain": "custom",
            "status": ticket.status,
            "summary": ticket.summary,
            "user_id": int(user.id),
            "session_id": int(session.id),
            "scope": "modstore",
            "source": "customer_ticket",
            "delivery_managed_by": "custom_delivery",
            "raw": {"title": ticket.title, "body": ticket.summary, "kind": body.kind},
        }
    )
    return await _custom_delivery_payload(ticket)
