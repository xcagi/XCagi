"""Verified customers answer staff questions on the original solution work order."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from modstore_server.api.deps import get_current_user, get_db
from modstore_server.customer_service_tools import begin_immediate_write
from modstore_server.db.enterprise_solutions import EnterpriseSolution
from modstore_server.db.identity import LandingContactSubmission, User
from modstore_server.db.work_orders import WorkOrderEvent
from modstore_server.production_line_business import MissingEvidence, bind_prospect_to_customer
from modstore_server.solution_reception import _original, solution_followup_fields
from modstore_server.work_order_api import _append_event
from modstore_server.work_order_core import derive_wo_id

router = APIRouter()
MarketDB = Annotated[Session, Depends(get_db)]
Customer = Annotated[User, Depends(get_current_user)]
AnswerKey = Literal["integration", "schedule", "sample"]
AnswerText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]


class FollowupReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: dict[AnswerKey, AnswerText] = Field(min_length=1, max_length=3)


def _answer_record(db, sid):
    return db.scalar(
        select(WorkOrderEvent).where(
            WorkOrderEvent.wo_id == derive_wo_id(f"landing-contact:{sid}"),
            WorkOrderEvent.source == "solution_customer",
            WorkOrderEvent.event == "followup_answer",
        )
    )


def solution_customer_followup_answer(db, sid) -> dict[str, str]:
    row = _answer_record(db, sid)
    return json.loads(row.ref)["answers"] if row is not None else {}


def _customer_case(db, sid, user, *, writing=False):
    hidden = HTTPException(404, "此账号没有可查看的需求。请使用提交时的已验证邮箱登录。")
    if sid <= 0 or not isinstance(user, User):
        raise hidden
    query = select(LandingContactSubmission).where(LandingContactSubmission.id == sid)
    if writing:
        begin_immediate_write(db)
        query = query.with_for_update()
    lead = db.scalar(query)
    if (
        not lead
        or user.is_admin
        or user.deleted_at
        or user.account_state in {"deleted", "disabled", "suspended", "blocked"}
    ):
        raise hidden
    try:
        meta = json.loads(lead.meta_json or "{}")
        if not isinstance(meta, dict) or (
            meta.get("market_user_id") is not None and meta["market_user_id"] != user.id
        ):
            raise hidden
        bind_prospect_to_customer(db, user, sid)
        if meta.get("market_user_id") is None:
            candidates = db.scalars(
                select(User.id)
                .where(
                    User.verified_email_sha256 == user.verified_email_sha256,
                )
                .limit(2)
            ).all()
            if candidates != [user.id]:
                raise hidden
        _, source, events = _original(db, sid)
    except (MissingEvidence, ValueError, AttributeError, TypeError, HTTPException):
        raise hidden from None
    plan = db.get(EnterpriseSolution, sid)
    record = _answer_record(db, sid)
    if (plan is not None and plan.market_user_id != user.id) or (
        record is not None and json.loads(record.ref)["customer_user_id"] != user.id
    ):
        raise hidden
    fields = solution_followup_fields(db, sid)
    answered = json.loads(record.ref)["answers"] if record is not None else {}
    closed = plan is not None or "partner_brief" in events or "partner_read" in events
    status = (
        "answered" if answered else "closed" if closed else "questions" if fields else "waiting"
    )
    return source, {
        "status": status,
        "fields": fields if status == "questions" else [],
        "answers": answered,
    }


@router.get("/{sid}/followup")
def customer_followup(sid: int, db: MarketDB, user: Customer):
    return _customer_case(db, sid, user)[1]


@router.post("/{sid}/followup")
def reply_to_followup(sid: int, body: FollowupReply, db: MarketDB, user: Customer):
    source, state = _customer_case(db, sid, user, writing=True)
    if state["status"] == "answered" and state["answers"] == body.answers:
        return state
    if state["status"] != "questions" or set(body.answers) != set(state["fields"]):
        raise HTTPException(409, "原需求的待核对事项已更新，请刷新进度。")
    _append_event(
        db,
        commit=False,
        event={
            "wo_id": source["work_order_id"],
            "event": "followup_answer",
            "source": "solution_customer",
            "ref": {
                "customer_user_id": user.id,
                "requirements_sha256": source["requirements_sha256"],
                "answers": body.answers,
            },
        },
    )
    db.commit()
    return {"status": "answered", "fields": [], "answers": body.answers}
