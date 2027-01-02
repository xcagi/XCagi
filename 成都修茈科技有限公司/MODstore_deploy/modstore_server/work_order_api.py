"""Shared Work Order and customer-intake API."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from modstore_server import business_acceptance as business
from modstore_server.api.deps import get_current_user, get_db, require_admin
from modstore_server.db.work_orders import WorkOrderEvent
from modstore_server.models import User
from modstore_server.work_order_core import (
    WO_TRACKS,
)
from modstore_server.work_order_core import _json_object as _loads
from modstore_server.work_order_core import (
    acceptance_plan,
    classify_track,
    derive_wo_id,
    fold,
    is_valid_wo_id,
    validate_transition,
)

router = APIRouter(prefix="/api/work-orders", tags=["work-orders"])
_CUSTOMER_ROUTABLE_STATES = "routed in_dev merged released verifying closed reopened".split()


class CandidateBody(BaseModel):
    source: str = Field(default="", max_length=64)
    dedup_key: str = Field(..., max_length=96)
    reason: str = Field(default="", max_length=64)
    context: dict[str, Any] = Field(default_factory=dict)


class CustomerCandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["client_ai_product_issue"] = "client_ai_product_issue"
    dedup_key: str = Field(..., min_length=1, max_length=96)
    reason: Literal["product_defect"] = "product_defect"
    expected: str = Field(..., min_length=1, max_length=1000)
    actual: str = Field(..., min_length=1, max_length=1000)
    confidence: float = Field(..., ge=0.8, le=1)
    support_bundle_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    client_instance_id: str = Field(..., min_length=1, max_length=128)
    product_version: str = Field(..., min_length=1, max_length=64)
    git_sha: str = Field(..., pattern=r"^[0-9a-f]{40}$")
    platform: str = Field(..., min_length=1, max_length=64)


class TransitionBody(BaseModel):
    wo_id: str = Field(..., max_length=32)
    to_state: str = Field(..., max_length=16)
    ref: dict[str, Any] = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)
    source: str = Field(default="api", max_length=64)


class AcceptanceBody(BaseModel):
    issue_number: int = Field(..., gt=0)
    release_version: str = Field(..., max_length=64)
    verdict: str = Field(..., max_length=16)
    evidence: dict[str, Any] = Field(default_factory=dict)


class GateReceiptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wo_id: str = Field(..., max_length=32)
    gate: str = Field(..., min_length=1, max_length=64)
    gate_status: str = Field(..., min_length=1, max_length=64)
    evidence: dict[str, Any] = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)
    source: str = Field(default="self_heal_loop", max_length=64)


def _append_event(db: Session, *, event: dict[str, Any], commit: bool = True) -> None:
    row = WorkOrderEvent(
        wo_id=str(event["wo_id"]),
        event=str(event["event"]),
        source=str(event.get("source") or ""),
        dedup_key=str(event.get("dedup_key") or ""),
        reason=str(event.get("reason") or ""),
        context=json.dumps(event.get("context") or {}, ensure_ascii=False),
        from_state=str(event.get("from_state") or ""),
        to_state=str(event.get("to_state") or ""),
        ref=json.dumps(event.get("ref") or {}, ensure_ascii=False),
        note=str(event.get("note") or "")[:500],
        at=datetime.now(UTC),
        ts_unix=datetime.now(UTC).timestamp(),
    )
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()


def _events_of(db: Session, wo_id: str) -> list[WorkOrderEvent]:
    return (
        db.query(WorkOrderEvent)
        .filter(WorkOrderEvent.wo_id == wo_id)
        .order_by(WorkOrderEvent.id.asc())
        .all()
    )


def _view(db: Session, wo_id: str) -> dict[str, Any] | None:
    if not is_valid_wo_id(wo_id):
        return None
    return fold(_events_of(db, wo_id)).get(wo_id)


def _created_facts(db: Session, wo_id: str) -> tuple[str, str, dict[str, Any]]:
    """创建事件的 (reason, source, context)，供 routed 缺省分类。"""
    for rec in _events_of(db, wo_id):
        if str(rec.event) == "created":
            return (
                str(rec.reason or ""),
                str(rec.source or ""),
                _loads(rec.context),
            )
    return "", "", {}


@router.post("/candidate")
def create_candidate(
    body: CandidateBody,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    return _create_candidate(db, body)


def _create_candidate(db: Session, body: CandidateBody, *, commit: bool = True) -> dict[str, Any]:
    key = str(body.dedup_key or "").strip()
    if not key:
        return {
            "wo_id": "",
            "created": False,
            "status": "",
            "reason": "empty_dedup_key",
        }
    source = str(body.source or "").strip() or "unknown"
    wo_id = derive_wo_id(key)
    existing = _view(db, wo_id)
    if existing:
        return {"wo_id": wo_id, "created": False, "status": existing["status"]}
    _append_event(
        db,
        commit=commit,
        event={
            "wo_id": wo_id,
            "event": "created",
            "source": source,
            "dedup_key": key,
            "reason": str(body.reason or ""),
            "context": body.context or {},
        },
    )
    return {"wo_id": wo_id, "created": True, "status": "candidate"}


@router.post("/customer-candidate")
def create_customer_candidate(
    body: CustomerCandidateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Allow a logged-in customer to create a candidate, but not route or advance it."""
    context = {
        "customer_user_id": int(user.id),
        "tenant_id": int(user.id),
        "customer_reported": True,
        "expected": body.expected,
        "actual": body.actual,
        "confidence": body.confidence,
        "support_bundle_sha256": body.support_bundle_sha256,
        "client_instance_id": body.client_instance_id,
        "product_version": body.product_version,
        "git_sha": body.git_sha,
        "platform": body.platform,
    }
    scoped_key = hashlib.sha256(str(body.dedup_key).encode()).hexdigest()
    scoped = CandidateBody(
        source=body.source,
        dedup_key=f"customer:{int(user.id)}:{scoped_key}",
        reason=body.reason,
        context=context,
    )
    return _create_candidate(db, scoped)


@router.post("/transition")
def transition(
    body: TransitionBody,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    wo_id = str(body.wo_id or "").strip()
    target = str(body.to_state or "").strip()
    view = _view(db, wo_id)
    if view is None or not is_valid_wo_id(wo_id):
        return {"ok": False, "reason": "unknown_work_order", "wo_id": wo_id}
    current = str(view.get("status") or "")
    if target == "closed" and view["context"].get("business_acceptance_required"):
        return {"ok": False, "reason": "business_acceptance_required"}
    invalid = validate_transition(current, target)
    if invalid == "already_in_state":
        return {
            "ok": True,
            "reason": "already_in_state",
            "wo_id": wo_id,
            "status": current,
        }
    if invalid:
        return {"ok": False, "reason": invalid, "wo_id": wo_id, "status": current}

    ref = dict(body.ref or {})
    if target == "routed":
        track = str(ref.get("track") or "").strip()
        if track and track not in WO_TRACKS:
            return {
                "ok": False,
                "reason": "unknown_track",
                "wo_id": wo_id,
                "track": track,
            }
        if not track:
            reason, source, context = _created_facts(db, wo_id)
            track = classify_track(source=source, reason=reason, context=context)
        ref["track"] = track

    _append_event(
        db,
        event={
            "wo_id": wo_id,
            "event": "transition",
            "from_state": current,
            "to_state": target,
            "ref": ref,
            "note": str(body.note or "")[:500],
            "source": str(body.source or "api"),
        },
    )
    return {"ok": True, "wo_id": wo_id, "from": current, "to": target}


def _customer_view(db: Session, wo_id: str, user: User) -> dict[str, Any] | None:
    view = _view(db, wo_id)
    context = (view or {}).get("context") or {}
    if (
        not view
        or view.get("source") != "client_ai_product_issue"
        or not context.get("customer_reported")
        or int(context.get("customer_user_id") or 0) != int(user.id)
    ):
        return None
    return view


def record_customer_decision(
    db: Session,
    *,
    wo_id: str,
    user: User,
    decision: str,
    ticket_id: int,
    idempotency_key: str = "",
) -> dict[str, Any]:
    """The ticket owner's verdict is a gate receipt; it moves the WO only inside its window."""
    view = _customer_view(db, wo_id, user)
    if view is None:
        return {"ok": False, "reason": "client_work_order_mismatch", "wo_id": wo_id}
    target, window = (
        ("closed", {"released", "verifying"})
        if decision == "resolved"
        else ("reopened", {"verifying", "closed"})
    )
    gate_status = "RESOLVED" if decision == "resolved" else "REOPENED"
    gate_evidence = {
        "customer_ticket_id": ticket_id,
        "decision": decision,
        "idempotency_key": idempotency_key,
    }
    gate_saved = idempotency_key and any(
        row.get("event") == "gate"
        and row.get("ref", {}).get("gate") == "customer_decision"
        and row.get("ref", {}).get("gate_status") == gate_status
        and row.get("ref", {}).get("evidence") == gate_evidence
        for row in view.get("history") or []
    )
    transition_ref = {
        "customer_ticket_id": ticket_id,
        "customer_decision": decision,
        "idempotency_key": idempotency_key,
    }
    transition_saved = idempotency_key and any(
        row.get("event") == "transition"
        and row.get("to") == target
        and row.get("ref") == transition_ref
        for row in view.get("history") or []
    )
    if not gate_saved:
        gate = record_gate_receipt(
            GateReceiptBody(
                wo_id=wo_id,
                gate="customer_decision",
                gate_status=gate_status,
                evidence=gate_evidence,
                source="customer_issue_decision",
            ),
            db=db,
            _user=user,
        )
        if gate.get("ok") is not True:
            return gate
    if transition_saved:
        return {"ok": True, "wo_id": wo_id, "reason": "decision_already_applied"}
    if view.get("status") not in window:
        return {"ok": True, "wo_id": wo_id, "status": view.get("status")}
    return transition(
        TransitionBody(
            wo_id=wo_id,
            to_state=target,
            ref=transition_ref,
            note="客户本人决定",
            source="customer_issue_decision",
        ),
        db=db,
        _user=user,
    )


def route_customer_issue(
    db: Session,
    *,
    wo_id: str,
    user: User,
    support_bundle_sha256: str,
    ticket_id: int | None,
    ticket_no: str = "",
) -> dict[str, Any]:
    view = _customer_view(db, wo_id, user)
    if view is None or not support_bundle_sha256:
        return {"ok": False, "reason": "client_work_order_mismatch", "wo_id": wo_id}
    status = view.get("status")
    if status != "candidate" and status not in _CUSTOMER_ROUTABLE_STATES:
        return {"ok": False, "reason": "work_order_not_routable", "wo_id": wo_id}
    if ticket_id is None:
        return {"ok": True, "wo_id": wo_id}
    if status == "candidate":
        transition(
            TransitionBody(
                wo_id=wo_id,
                to_state="routed",
                ref={
                    "track": "product_line",
                    "customer_ticket_id": ticket_id,
                    "customer_ticket_no": ticket_no,
                },
                source="customer_issue_intake",
            ),
            db=db,
            _user=user,
        )
    history = view.get("history") or []
    receipts = {
        event["ref"]["gate"]: event["ref"]
        for event in history
        if event.get("event") == "gate" and event.get("ref", {}).get("gate")
    }
    for gate, gate_status, evidence in (
        (
            "intake",
            "ROUTED",
            {"customer_ticket_id": ticket_id, "customer_ticket_no": ticket_no},
        ),
        ("evidence", "COLLECTED", {"support_bundle_sha256": support_bundle_sha256}),
    ):
        previous = receipts.get(gate, {})
        if previous.get("gate_status") == gate_status and previous.get("evidence") == evidence:
            continue
        record_gate_receipt(
            GateReceiptBody(wo_id=wo_id, gate=gate, gate_status=gate_status, evidence=evidence),
            db=db,
            _user=user,
        )
    return {"ok": True, "wo_id": wo_id}


@router.post("/gate")
def record_gate_receipt(
    body: GateReceiptBody,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    """Append a verified gate receipt to the shared Work Order event stream."""
    wo_id = str(body.wo_id or "").strip()
    if not is_valid_wo_id(wo_id) or _view(db, wo_id) is None:
        return {"ok": False, "reason": "unknown_work_order", "wo_id": wo_id}
    if body.gate.strip() == business.GATE:
        _lock_order(db, wo_id)
        view = _view(db, wo_id)
        if (body.gate_status.strip() != "verified" or not business.project(view, body.evidence)
                or _find_by_issue(db, view["issue_number"]) != view):
            return {"ok": False, "reason": "unverified_business_stage"}
    evidence_json = json.dumps(body.evidence or {}, ensure_ascii=False, separators=(",", ":"))
    if len(evidence_json.encode("utf-8")) > 16_384:
        return {"ok": False, "reason": "evidence_too_large", "wo_id": wo_id}
    _append_event(
        db,
        event={
            "wo_id": wo_id,
            "event": "gate",
            "source": str(body.source or "self_heal_loop"),
            "ref": {
                "gate": str(body.gate).strip(),
                "gate_status": str(body.gate_status).strip(),
                "evidence": body.evidence or {},
            },
            "note": str(body.note or "")[:500],
        },
    )
    return {
        "ok": True,
        "wo_id": wo_id,
        "gate": str(body.gate).strip(),
        "gate_status": str(body.gate_status).strip(),
    }


@router.post("/acceptance")
def acceptance(
    body: AcceptanceBody,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    issue_number = int(body.issue_number)
    view = _find_by_issue(db, issue_number)
    if view is None:
        return {"ok": False, "reason": "issue_not_linked", "issue_number": issue_number}
    wo_id = str(view["wo_id"])
    current = str(view.get("status") or "")
    requires_proof = view["context"].get("business_acceptance_required") or "business_receipt_sha256" in body.evidence
    if body.verdict == "accepted" and requires_proof:
        from modstore_server.update_installation_api import get_release_acceptance

        _lock_order(db, wo_id)
        view = _view(db, wo_id)
        current = view["status"]
        record = business.project(view)
        if (set(body.evidence) != {"build_sha", "business_receipt_sha256", "per_platform"}
                or not record or record["issue_number"] != issue_number or record["version"] != body.release_version
                or record["build_sha"] != body.evidence.get("build_sha")
                or business.canonical_sha256(record) != body.evidence.get("business_receipt_sha256")):
            return {"ok": False, "reason": "unverified_business_receipt"}
        actual = get_release_acceptance(body.release_version, "stable", record["build_sha"], db, _user)
        if (actual["verdict"] != "accepted" or actual.get("business_receipts", {}).get(str(issue_number)) != record
                or business.canonical_sha256(actual["per_platform"]) != business.canonical_sha256(body.evidence["per_platform"])):
            return {"ok": False, "reason": "stale_acceptance_evidence"}
    plan = acceptance_plan(
        current=current,
        issue_number=issue_number,
        release_version=body.release_version,
        verdict=body.verdict,
        evidence=body.evidence or None,
        seen_version=str(view.get("release_version") or ""),
    )
    target = str(plan.get("target") or "")
    if not plan.get("ok"):
        out: dict[str, Any] = {"ok": False, "wo_id": wo_id, "status": current}
        out.update({k: v for k, v in plan.items() if k not in ("ok", "target")})
        return out
    if not target:
        # already_terminal：幂等成功，不重复写事件
        return {
            "ok": True,
            "reason": plan.get("reason", "already_terminal"),
            "wo_id": wo_id,
            "status": current,
        }
    _append_event(
        db,
        event={
            "wo_id": wo_id,
            "event": "transition",
            "from_state": current,
            "to_state": target,
            "ref": plan.get("ref")
            or {"issue_number": issue_number, "release_version": body.release_version},
            "note": str(plan.get("note") or "验收判定"),
            "source": "acceptance",
        },
    )
    if requires_proof and body.verdict == "accepted" and target != "closed":
        return {"ok": False, "wo_id": wo_id, "reason": "window_correction", "status": target}
    return {"ok": True, "wo_id": wo_id, "from": current, "to": target}


def _lock_order(db, wo_id):
    db.query(WorkOrderEvent).filter_by(wo_id=wo_id, event="created").with_for_update().one()


def _issue_links(db):
    links = {}
    for wo_id, ref in db.query(WorkOrderEvent.wo_id, WorkOrderEvent.ref).filter(
        WorkOrderEvent.event.in_(["transition", "github_linked"])
    ):
        number = str(_loads(ref).get("issue_number") or "")
        if number:
            links.setdefault(number, set()).add(wo_id)
    return links


def _find_by_issue(db: Session, issue_number: int) -> dict[str, Any] | None:
    matches = _issue_links(db).get(str(issue_number), set())
    if len(matches) == 1:
        view = _view(db, matches.pop())
        if view and view["issue_number"] == issue_number:
            return view
    return None


def business_receipts(db, version, sha):
    orders = db.query(WorkOrderEvent.wo_id).filter_by(event="gate").filter(
        WorkOrderEvent.ref.contains(business.GATE))
    events = db.query(WorkOrderEvent).filter(WorkOrderEvent.wo_id.in_(orders)).order_by(WorkOrderEvent.id)
    result, links = {}, _issue_links(db)
    for wo_id, view in fold(events).items():
        issue = str(view["issue_number"])
        if view["release_version"] != version or links.get(issue) != {wo_id}:
            continue
        record = business.project(view)
        if record and record["build_sha"] == sha:
            result[issue] = record
    return result


@router.get("/by-issue/{issue_number}")
def by_issue(
    issue_number: int = Path(..., gt=0),
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    view = _find_by_issue(db, int(issue_number))
    return view if view is not None else {}


@router.get("")
def list_orders(
    status: str = Query(default="", max_length=16),
    limit: int = Query(default=200, ge=1, le=500),
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    views = fold(db.query(WorkOrderEvent).order_by(WorkOrderEvent.id.asc()).all()).values()
    items = [view for view in views if not status or view["status"] == status]
    items.sort(key=lambda view: str(view.get("updated_at") or ""), reverse=True)
    return {"items": items[:limit], "count": len(items)}


@router.get("/{wo_id}")
def get_order(
    wo_id: str,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
) -> dict[str, Any]:
    view = _view(db, wo_id)
    return view if view is not None else {}


__all__ = ["router"]
