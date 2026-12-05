"""AI 员工执行持久审计（Run Ledger）。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from app.db.models.employee_run_log import EmployeeRunLog
from app.db.session import get_db
from app.domain.task_lifecycle.adapters import (
    LegacyTransitionError,
    assert_legacy_transition,
    canonicalize,
)
from app.domain.task_lifecycle.control import SessionBook

logger = logging.getLogger(__name__)

EMPLOYEE_APPROVAL_TIMEOUT_SECONDS = 86400


class EmployeeRunNotFound(LookupError):
    """No log in the caller's employee and tenant scope."""


def create_employee_run_log(
    *,
    employee_id: str,
    input_payload: dict[str, Any] | None = None,
    tenant_id: int | None = None,
    session_id: str | None = None,
    user_id: int | None = None,
    agent_admission: dict[str, str] | None = None,
) -> int:
    tenant_id = _require_tenant(tenant_id)
    with get_db() as db:
        row = EmployeeRunLog(
            employee_id=str(employee_id or "").strip(),
            tenant_id=tenant_id,
            session_id=(str(session_id).strip() if session_id else None),
            user_id=user_id,
            status="running",
            input_json=json.dumps(input_payload or {}, ensure_ascii=False),
        )
        db.add(row)
        db.flush()
        run_id = int(row.id)
        if agent_admission:
            book = SessionBook(db)
            body = book.get("employee", str(tenant_id), str(run_id))
            body["agent_admission"] = agent_admission
            book.put("employee", str(tenant_id), str(run_id), body)
        db.commit()
        return run_id


def finish_employee_run_log(
    run_id: int,
    *,
    status: str,
    tenant_id: int | None = None,
    output: dict[str, Any] | None = None,
    error: str = "",
    attempts: int = 1,
    verified: bool = False,
    error_code: str = "",
    approver: str = "",
    jitter_ratio: float = 0.2,
) -> None:
    tenant_id = _require_tenant(tenant_id)
    with get_db() as db:
        from app.domain.task_lifecycle.control import (
            failure_retries,
            jittered_delay,
            remember,
        )

        row = db.get(EmployeeRunLog, int(run_id))
        if row is None or row.tenant_id != tenant_id:
            return
        current = row.status or "running"
        target = str(status or "failed")
        book = SessionBook(db)
        body = book.get("employee", str(tenant_id), str(run_id))
        if (
            target == "failed"
            and error_code == "timeout"
            and not failure_retries(int(attempts), error_code or "")
        ):
            target = "timed_out"
        scheduled = target == "failed" and failure_retries(int(attempts), error_code or "")
        try:
            assert_legacy_transition("employee", current, "failed" if scheduled else target)
        except LegacyTransitionError as exc:
            raise ValueError(str(exc)) from exc
        if (
            not scheduled
            and canonicalize("employee", current) == canonicalize("employee", target)
            and current != "running"
        ):
            return
        if target == "awaiting_approval":
            body["approver"] = str(approver or body.get("approver") or "")
            body["approval_requested_at"] = datetime.now(UTC).isoformat()
        if scheduled:
            import random
            from datetime import timedelta

            delay = jittered_delay(
                int(attempts), jitter_ratio=jitter_ratio, rng=random.Random(run_id)
            )
            target = "pending"
            body["available_at"] = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
            attempts = int(attempts) + 1
        row.status = target[:32]
        remember(
            body,
            at=datetime.now(UTC).isoformat() if scheduled else "",
            source=current,
            target=target,
            code=error_code,
            actor=str(tenant_id),
        )
        body["validation_scope"] = "execution_envelope"
        book.put("employee", str(tenant_id), str(run_id), body)
        row.output_json = json.dumps(output or {}, ensure_ascii=False)
        row.error_text = str(error or "")[:4000]
        row.attempts = max(1, int(attempts))
        # Retain the legacy argument for callers, but it is never independent proof.
        # This ledger does not yet bind an original AgentRun/ToolCall readback.
        row.verified = 0
        row.finished_at = (
            datetime.now(UTC).replace(tzinfo=None)
            if canonicalize("employee", row.status)
            in {"succeeded", "failed", "timed_out", "cancelled", "rejected"}
            else None
        )
        db.commit()


def employee_lifecycle(run_id: int, *, tenant_id: int) -> dict[str, Any]:
    tenant_id = _require_tenant(tenant_id)
    with get_db() as db:
        row = db.get(EmployeeRunLog, int(run_id))
        if row is None or row.tenant_id != tenant_id:
            return {}
        return SessionBook(db).get("employee", str(tenant_id), str(run_id))


def decide_employee_run_log(
    run_id: int,
    *,
    tenant_id: int,
    decision: str,
    actor: str,
    employee_id: str | None = None,
    original_key: str = "",
) -> dict[str, str]:
    """Record an idempotent historical decision or identify the original Agent authority."""
    from app.domain.task_lifecycle.control import approval_actor_allowed, remember

    tenant_id = _require_tenant(tenant_id)
    target = {"approve": "pending", "reject": "rejected"}.get(decision)
    if target is None:
        raise ValueError("未知审批决定")
    with get_db() as db:
        query = db.query(EmployeeRunLog).filter_by(id=int(run_id), tenant_id=tenant_id)
        if employee_id is not None:
            query = query.filter_by(employee_id=employee_id)
        row = query.with_for_update().one_or_none()
        if row is None:
            raise EmployeeRunNotFound("员工执行记录不存在")
        book = SessionBook(db)
        scope = ("employee", str(tenant_id), str(run_id))
        body = book.get(*scope)
        if not approval_actor_allowed(body, actor):
            raise ValueError("无权审批该任务")
        admission = body.get("agent_admission")
        if admission is not None or original_key:
            if admission is not None and (
                not isinstance(admission, dict)
                or not admission.get("run_id")
                or not admission.get("call_id")
                or not admission.get("request_key")
                or original_key
                and admission["request_key"] != original_key
            ):
                raise ValueError("原执行绑定无效")
            return admission or {"request_key": original_key}

        assert_legacy_transition("employee", "awaiting_approval", target)
        # The compare-and-set also fences SQLite, where SELECT FOR UPDATE is a no-op.
        now = datetime.now(UTC)
        if row.status == "awaiting_approval" and _expire_employee_approval(
            query, book, scope, body, now, EMPLOYEE_APPROVAL_TIMEOUT_SECONDS
        ):
            db.commit()
            raise ValueError("审批已经到期")
        changed = query.filter_by(status="awaiting_approval").update(
            {
                EmployeeRunLog.status: target,
                EmployeeRunLog.finished_at: now.replace(tzinfo=None)
                if target == "rejected"
                else None,
            },
            synchronize_session=False,
        )
        if not changed:
            db.rollback()
            row = query.one_or_none()
            history = book.get(*scope).get("history") or []
            last = history[-1] if history else {}
            if not (
                row
                and row.status == target
                and isinstance(last, dict)
                and last.get("from") == "awaiting_approval"
                and last.get("to") == target
                and last.get("code") == decision
                and last.get("actor") == actor
            ):
                raise ValueError("原审批不存在或已经改变")
            return {}
        remember(
            body,
            at=now.isoformat(),
            source="awaiting_approval",
            target=target,
            code=decision,
            actor=actor,
        )
        book.put(*scope, body)
        db.commit()
        return {}


def request_employee_approval(run_id: int, *, tenant_id: int, approver: str) -> None:
    tenant_id = _require_tenant(tenant_id)
    with get_db() as db:
        row = db.get(EmployeeRunLog, int(run_id))
        if row is None or row.tenant_id != tenant_id:
            return
        book = SessionBook(db)
        body = book.get("employee", str(tenant_id), str(run_id))
        body["approver"] = approver
        body["approval_requested_at"] = datetime.now(UTC).isoformat()
        book.put("employee", str(tenant_id), str(run_id), body)
        db.commit()
    finish_employee_run_log(
        run_id, tenant_id=tenant_id, status="awaiting_approval", error="approval_requested"
    )


def _expire_employee_approval(query, book, scope, body, now, timeout_seconds) -> bool:
    from app.domain.task_lifecycle.control import remember

    started = body.get("approval_requested_at")
    if not started or "agent_admission" in body:
        return False
    if (now - datetime.fromisoformat(started)).total_seconds() < timeout_seconds:
        return False
    changed = query.filter_by(status="awaiting_approval").update(
        {
            EmployeeRunLog.status: "rejected",
            EmployeeRunLog.error_text: "approval_timeout",
            EmployeeRunLog.finished_at: now.replace(tzinfo=None),
        },
        synchronize_session=False,
    )
    if not changed:
        return False
    remember(
        body,
        at=now.isoformat(),
        source="awaiting_approval",
        target="rejected",
        code="approval_timeout",
        actor="",
    )
    book.put(*scope, body)
    return True


def expire_employee_approvals(
    *,
    tenant_id: int,
    timeout_seconds: float = EMPLOYEE_APPROVAL_TIMEOUT_SECONDS,
    employee_id: str | None = None,
) -> int:
    tenant_id = _require_tenant(tenant_id)
    now = datetime.now(UTC)
    with get_db() as db:
        query = db.query(EmployeeRunLog).filter_by(tenant_id=tenant_id, status="awaiting_approval")
        if employee_id is not None:
            query = query.filter_by(employee_id=employee_id)
        book = SessionBook(db)
        expired = 0
        for row in query.all():
            scope = ("employee", str(tenant_id), str(row.id))
            expired += _expire_employee_approval(
                query.filter_by(id=row.id), book, scope, book.get(*scope), now, timeout_seconds
            )
        db.commit()
        return expired


def employee_result_validation(
    *, status: str, legacy_result_valid: bool | None = None
) -> dict[str, Any]:
    """Final server projection; never feed its unavailable verdict into execution retry."""
    legacy = legacy_result_valid is not None
    failed = status in {"failed", "rejected", "cancelled"}
    result: dict[str, Any] = {
        "validation_scope": "legacy_execution_envelope" if legacy else "execution_envelope",
        "result_valid": status == "success" and (not legacy or legacy_result_valid is True),
        "verified": False,
        "independent_verified": False,
        "verification": {
            "status": "failed" if failed else "inconclusive",
            "code": "employee_result_invalid" if failed else "result_verifier_unavailable",
            "source": "employee_run_ledger",
            "accepted": False,
            "checks": [],
        },
    }
    if legacy:
        result["legacy_result_valid"] = legacy_result_valid
    return result


def list_employee_run_logs(
    employee_id: str, *, tenant_id: int | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    tenant_id = _require_tenant(tenant_id)
    eid = str(employee_id or "").strip()
    if not eid:
        return []
    with get_db() as db:
        rows = (
            db.query(EmployeeRunLog)
            .filter(EmployeeRunLog.employee_id == eid, EmployeeRunLog.tenant_id == tenant_id)
            .order_by(EmployeeRunLog.id.desc())
            .limit(max(1, min(limit, 200)))
            .all()
        )
        book = SessionBook(db)
        records = []
        for row in rows:
            body = book.get("employee", str(tenant_id), str(row.id))
            validation = employee_result_validation(
                status=row.status,
                legacy_result_valid=(
                    None
                    if body.get("validation_scope") == "execution_envelope"
                    else bool(row.verified)
                ),
            )
            records.append(
                {
                    "id": row.id,
                    "employee_id": row.employee_id,
                    "status": row.status,
                    "attempts": row.attempts,
                    **validation,
                    "error": row.error_text,
                    "created_at": row.created_at.isoformat() if row.created_at else "",
                    "finished_at": row.finished_at.isoformat() if row.finished_at else "",
                }
            )
        return records


def _require_tenant(tenant_id: int | None) -> int:
    if isinstance(tenant_id, bool) or not isinstance(tenant_id, int) or tenant_id <= 0:
        raise ValueError("employee run requires a trusted tenant")
    return tenant_id
