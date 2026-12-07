"""Approve a received enterprise requirement and hand its confirmed scope to XiaoC."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from modstore_server.account_license_plans import PERSONAL_PLAN_ID
from modstore_server.account_lifecycle import lifecycle_for_user
from modstore_server.api.deps import get_current_user, get_db, require_admin
from modstore_server.auth_service import verified_email_digest
from modstore_server.customer_service_tools import begin_immediate_write
from modstore_server.db.enterprise_solutions import EnterpriseSolution
from modstore_server.db.identity import LandingContactSubmission, User
from modstore_server.db.work_orders import WorkOrderEvent
from modstore_server.public_contact_payloads import format_contact_audit_code
from modstore_server.work_order_core import derive_wo_id
from modstore_server.solution_reception import verified_solution_reception


def _private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/enterprise-solutions",
    tags=["market"],
    dependencies=[Depends(_private_response)],
)

MarketDB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(require_admin)]
Customer = Annotated[User, Depends(get_current_user)]


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    approved: StrictBool
    market_user_id: int = Field(gt=0)
    enterprise_subject_id: str = Field(min_length=4, max_length=128)
    summary: str = Field(min_length=1, max_length=3000)
    delivery_scope: str = Field(min_length=1, max_length=3000)


class Accept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted: StrictBool
    approval_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    replace_code: StrictBool = False


class Redeem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^MXE1-[A-Za-z0-9_-]{43}$")
    workspace_life_id: UUID


def _now() -> datetime:
    # The market's SQLite/PostgreSQL business tables store UTC without an offset.
    return datetime.now(UTC).replace(tzinfo=None)


def _time(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat() if value else None


def _state(plan: EnterpriseSolution) -> str:
    if plan.redeemed_at:
        return "redeemed"
    if plan.revoked_at:
        return "revoked"
    if plan.code_hash:
        return "expired" if plan.expires_at <= _now() else "issued"
    return "authorized" if plan.authorized_at else "approved"


def _view(plan: EnterpriseSolution) -> dict:
    return {
        "landing_contact_id": plan.landing_contact_id,
        "work_order_no": plan.work_order_no,
        "market_user_id": plan.market_user_id,
        "enterprise_subject_id": plan.enterprise_subject_id,
        "summary": plan.summary,
        "delivery_scope": plan.delivery_scope,
        "pricing_status": "pending_quote",
        "approval_digest": plan.approval_digest,
        "status": _state(plan),
        "approved_at": _time(plan.approved_at),
        "accepted_at": _time(plan.accepted_at),
        "expires_at": _time(plan.expires_at),
        "redeemed_at": _time(plan.redeemed_at),
        "workspace_life_id": plan.workspace_life_id,
    }


def _locked_plan(db: Session, sid: int, owner_id: int | None = None) -> EnterpriseSolution:
    begin_immediate_write(db)
    query = select(EnterpriseSolution).where(EnterpriseSolution.landing_contact_id == sid)
    if owner_id is not None:
        query = query.where(EnterpriseSolution.market_user_id == owner_id)
    row = db.scalar(query.with_for_update())
    if row is None:
        raise HTTPException(404, "未找到此账号可操作的企业方案")
    return row


def _eligible(db: Session, user: User | None, subject: str) -> bool:
    if (
        user is None
        or user.deleted_at
        or user.is_admin
        or user.account_state in {"disabled", "deleted", "suspended", "blocked"}
        or not subject
        or user.enterprise_subject_id != subject
        or not user.enterprise_verified_at
        or not user.enterprise_verification_sha256
    ):
        return False
    license = lifecycle_for_user(db, user)
    return license.desktop_access and license.active_plan_id != PERSONAL_PLAN_ID


def _check_target(db: Session, owner_id: int, subject: str) -> User:
    target = db.scalar(select(User).where(User.id == owner_id).with_for_update())
    if not _eligible(db, target, subject):
        raise HTTPException(403, "目标账号需要已核验的同一企业主体和有效企业桌面权益")
    return target


@router.get("/queue/{before}")
def reception_queue(before: int, db: MarketDB, admin: Admin):
    """List open solution cases without exposing the customer's contact details."""
    if before < 0:
        raise HTTPException(422, "无效的分页位置")
    query = (
        select(LandingContactSubmission, EnterpriseSolution.approved_at)
        .outerjoin(EnterpriseSolution, EnterpriseSolution.landing_contact_id == LandingContactSubmission.id)
        .where(LandingContactSubmission.source.in_(("solutions", "cs_intake")),
               EnterpriseSolution.authorized_at.is_(None))
    )
    if before:
        query = query.where(LandingContactSubmission.id < before)
    rows = db.execute(query.order_by(LandingContactSubmission.id.desc()).limit(51)).all()
    pending = []
    for lead, approved in rows[:50]:
        try:
            meta = json.loads(lead.meta_json or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict) or meta.get("privacy_agreed") is not True or not lead.message:
            continue
        if lead.source == "cs_intake" and meta.get("solution_origin") is not True:
            continue
        order = derive_wo_id(f"landing-contact:{lead.id}")
        pending.append((lead.id, order, approved))
    events = {}
    if pending:
        for order, event in db.execute(select(WorkOrderEvent.wo_id, WorkOrderEvent.event).where(
            WorkOrderEvent.wo_id.in_([order for _, order, _ in pending]),
            WorkOrderEvent.source == "solution_reception_host",
        )):
            events.setdefault(order, set()).add(event)
    items = []
    for sid, order, approved in pending:
        recorded = events.get(order, set())
        stage = "received"
        for event, name in (("host_claim", "assigned"), ("service_read", "service_reviewed"), ("partner_read", "assessed")):
            if event in recorded:
                stage = name
        items.append({"audit_code": format_contact_audit_code(sid), "stage": "approved" if approved else stage})
    return {"items": items, "next": rows[49][0].id if len(rows) > 50 else 0}


@router.get("/admin/{sid}")
def admin_solution(sid: int, db: MarketDB, admin: Admin):
    lead = db.get(LandingContactSubmission, sid)
    if lead is None:
        raise HTTPException(404, "找不到原始需求")
    try:
        reception = {"status": "assessed", **verified_solution_reception(db, sid)}
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        reception = {"status": "waiting", "message": exc.detail}
    reception["requirements"] = lead.message
    candidates = db.scalars(
        select(User).where(
            User.verified_email_sha256 == verified_email_digest(lead.email)
        )
    ).all()
    target = None
    if len(candidates) == 1:
        candidate = candidates[0]
        if candidate.email and verified_email_digest(
            candidate.email
        ) == verified_email_digest(lead.email):
            target = {
                "market_user_id": candidate.id,
                "enterprise_subject_id": candidate.enterprise_subject_id,
                "enterprise_legal_name": candidate.enterprise_legal_name,
            }
    plan = db.get(EnterpriseSolution, sid)
    return {
        "ok": True,
        "plan": _view(plan) if plan else None,
        "reception": reception,
        "target": target,
    }


@router.post("/admin/{sid}/approve")
def approve(
    sid: int,
    body: Approve,
    db: MarketDB,
    admin: Admin,
):
    if not body.approved:
        raise HTTPException(422, "请明确批准已复核的方案及交付范围")
    begin_immediate_write(db)
    lead = db.scalar(
        select(LandingContactSubmission)
        .where(LandingContactSubmission.id == sid)
        .with_for_update()
    )
    if lead is None:
        raise HTTPException(404, "找不到原始需求")
    receipt = verified_solution_reception(db, sid)
    plan = db.get(EnterpriseSolution, sid, with_for_update=True)
    target = _check_target(db, body.market_user_id, body.enterprise_subject_id)
    email_digest = verified_email_digest(target.email or "")
    bound_user_id = json.loads(lead.meta_json or "{}").get("market_user_id")
    if (
        not target.email
        or email_digest != target.verified_email_sha256
        or email_digest != verified_email_digest(lead.email)
        or (bound_user_id and bound_user_id != target.id)
    ):
        raise HTTPException(409, "目标市场账号与原需求的已验证联系邮箱或账号绑定不一致")
    snapshot = json.dumps(receipt, sort_keys=True, ensure_ascii=False)
    content = json.dumps(
        [
            receipt,
            body.market_user_id,
            body.enterprise_subject_id,
            body.summary,
            body.delivery_scope,
            "pending_quote",
        ],
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(content.encode()).hexdigest()
    if plan is not None:
        if plan.approval_digest == digest:
            return {"ok": True, "plan": _view(plan)}
        raise HTTPException(409, "该原始需求已有不同的正式方案，请核对")
    plan = EnterpriseSolution(
        landing_contact_id=sid,
        work_order_no=receipt["work_order_id"],
        market_user_id=target.id,
        enterprise_subject_id=body.enterprise_subject_id,
        summary=body.summary,
        delivery_scope=body.delivery_scope,
        reception_evidence=snapshot,
        approval_digest=digest,
        approved_by=admin.id,
        approved_at=_now(),
    )
    db.add(plan)
    db.commit()
    return {"ok": True, "plan": _view(plan)}


@router.post("/admin/{sid}/invite")
def authorize_invite(sid: int, db: MarketDB, admin: Admin):
    plan = _locked_plan(db, sid)
    _check_target(db, plan.market_user_id, plan.enterprise_subject_id)
    if _state(plan) == "redeemed":
        raise HTTPException(409, "方案已经在小C工作区核销")
    if _state(plan) in {"approved", "revoked", "expired"}:
        plan.authorized_by = admin.id
        plan.authorized_at = _now()
        plan.revoked_at = plan.revoked_by = None
        plan.code_hash = plan.expires_at = plan.accepted_at = None
        db.commit()
    return {"ok": True, "plan": _view(plan)}


@router.post("/admin/{sid}/revoke")
def revoke_invite(sid: int, db: MarketDB, admin: Admin):
    plan = _locked_plan(db, sid)
    if _state(plan) == "redeemed":
        raise HTTPException(409, "已核销的邀请码不能撤回")
    if not plan.revoked_at:
        plan.revoked_by = admin.id
        plan.revoked_at = _now()
        plan.code_hash = None
        db.commit()
    return {"ok": True, "plan": _view(plan)}


def _own_plans(db: Session, user_id: int, *, redeemed: bool, workspace: str | None = None) -> list:
    target = db.get(User, user_id)
    if not target or not _eligible(db, target, target.enterprise_subject_id or ""):
        return []
    query = select(EnterpriseSolution).where(
        EnterpriseSolution.market_user_id == user_id,
        EnterpriseSolution.enterprise_subject_id == target.enterprise_subject_id,
        EnterpriseSolution.authorized_at.is_not(None),
    )
    if redeemed:
        query = query.where(EnterpriseSolution.redeemed_at.is_not(None))
    if workspace:
        query = query.where(EnterpriseSolution.workspace_life_id == workspace)
    return [
        _view(plan)
        for plan in db.scalars(query.order_by(EnterpriseSolution.approved_at.desc()))
    ]


@router.get("/offers")
def offers(db: MarketDB, user: Customer):
    return {"ok": True, "plans": _own_plans(db, user.id, redeemed=False)}


@router.post("/{sid}/accept")
def accept(sid: int, body: Accept, db: MarketDB, user: Customer):
    plan = _locked_plan(db, sid, user.id)
    _check_target(db, user.id, plan.enterprise_subject_id)
    if not body.accepted or body.approval_digest != plan.approval_digest:
        raise HTTPException(409, "请重新核对并确认当前版本的企业方案")
    state = _state(plan)
    if state not in {"authorized", "issued", "expired"}:
        raise HTTPException(409, "方案尚未开放领取或已经终止")
    if state in {"issued", "expired"} and not body.replace_code:
        raise HTTPException(409, "已签发邀请码。如需换码，请明确确认替换原码")
    code = "MXE1-" + secrets.token_urlsafe(32)
    plan.code_hash = hashlib.sha256(code.encode()).hexdigest()
    now = _now()
    plan.accepted_at = now
    plan.expires_at = now + timedelta(days=7)
    db.commit()
    return {
        "ok": True,
        "code": code,
        "expires_at": _time(plan.expires_at),
        "plan": _view(plan),
    }


@router.post("/redeem")
def redeem(body: Redeem, db: MarketDB, user: Customer):
    begin_immediate_write(db)
    digest = hashlib.sha256(body.code.encode()).hexdigest()
    plan = db.scalar(
        select(EnterpriseSolution)
        .where(
            EnterpriseSolution.code_hash == digest, EnterpriseSolution.market_user_id == user.id
        )
        .with_for_update()
    )
    if plan is None or _state(plan) != "issued":
        raise HTTPException(409, "邀请码无效、已过期或已使用")
    _check_target(db, user.id, plan.enterprise_subject_id)
    plan.redeemed_at = _now()
    plan.workspace_life_id = str(body.workspace_life_id)
    plan.code_hash = None
    db.commit()
    return {"ok": True, "plan": _view(plan)}


@router.get("/mine")
def mine(workspace_life_id: UUID, db: MarketDB, user: Customer):
    return {
        "ok": True,
        "plans": _own_plans(db, user.id, redeemed=True, workspace=str(workspace_life_id)),
    }
