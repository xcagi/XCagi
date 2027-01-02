"""Bind real repair actions to a released main host before customer confirmation."""

from __future__ import annotations

import logging
import os
import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, Callable, Iterable

import httpx
from fastapi import HTTPException

from modstore_server.customer_delivery_receipts import (
    canonical_sha256,
    trusted_host_release,
)
from modstore_server.customer_issue_delivery_contract import (
    issue_resolution,
    repair_verification,
    team_succeeded,
)
from modstore_server.customer_issue_release_provenance import REPOSITORY, current_host_revisions
from modstore_server.customer_service_tools import json_dumps, json_loads
from modstore_server.incident_team_handler_digest import change_request_refs
from modstore_server.models import EmployeeChangeRequest
from modstore_server.models_cs import CustomerServiceAction
from modstore_server.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS
from modstore_server.release_convergence import _fetch_json

_API = f"https://api.github.com/repos/{REPOSITORY}"


class _ReleaseProofBatch:
    """A single read batch shares detached GitHub snapshots, never customer verdicts."""

    def __init__(self) -> None:
        self._snapshots: dict[str, Any] = {}

    def read(self, key: str, fetch: Callable[[], Any]) -> Any:
        if key not in self._snapshots:
            self._snapshots[key] = deepcopy(fetch())
        return deepcopy(self._snapshots[key])


def bind_shared_release_batch(
    db: Any, tickets: Iterable[Any], host_sha: str
) -> Iterable[tuple[Any, dict[str, Any] | None]]:
    """Reuse proof reads only within this batch; keep each ticket's lineage checks."""
    proofs = _ReleaseProofBatch()
    for ticket in tickets:
        yield ticket, bind_shared_release(db, ticket, host_sha, proofs=proofs)


def _pulls_for_commit(head: str) -> list[dict[str, Any]]:
    token = os.environ.get("XCMAX_GITHUB_TOKEN", "").strip()
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with httpx.Client(timeout=10, trust_env=False) as client:
        response = client.get(f"{_API}/commits/{head}/pulls", headers=headers)
        response.raise_for_status()
        result = response.json()
    return result if isinstance(result, list) else []


def record_worker_repair(db: Any, ticket: Any, event_id: int, rows: list[dict[str, Any]]) -> None:
    """Called only by incident execution, never by a customer write endpoint."""
    if not team_succeeded(rows):
        return
    fixes = [row for row in rows if row.get("role") == "fix"]
    if len(fixes) != 1:
        return
    fix = fixes[0]
    refs = set(change_request_refs([fix.get("result"), fix.get("handler_outputs")]))
    if len(refs) != 1 or 0 in refs:
        return
    reference = refs.pop()
    cr = db.get(EmployeeChangeRequest, reference)
    if cr is None or cr.source_employee_id != fix.get("employee_id"):
        return
    key = f"issue-repair:{int(ticket.id)}:{int(event_id)}:{reference}"
    action = db.query(CustomerServiceAction).filter_by(idempotency_key=key).first()
    if action is None:
        action = CustomerServiceAction(
            ticket_id=ticket.id,
            user_id=ticket.user_id,
            action_type="issue.repair.result",
            target_type="employee_change_request",
            target_id=str(reference),
            status="completed",
            idempotency_key=key,
            request_json=json_dumps(
                {"incident_event_id": int(event_id), "worker_id": fix["employee_id"]}
            ),
            result_json=json_dumps({"team_verified": True, "change_request_id": reference}),
        )
        db.add(action)
        db.flush()
    from modstore_server.customer_corp_download_case import register_corp_download_case

    evidence = json_loads(ticket.evidence_json, {})
    resolution = issue_resolution(ticket, evidence)
    if (
        action.id > int(resolution.get("reopen_after_action_id") or 0)
        and resolution.get("incident_event_id") == event_id
    ):
        register_corp_download_case(db, ticket, evidence)
        if evidence.get("corp_download_case"):
            evidence["corp_download_repair_action_id"] = int(action.id)
            ticket.evidence_json = json_dumps(evidence)


def _merged_repair(
    cr: Any, host_sha: str, *, proofs: _ReleaseProofBatch | None = None
) -> dict[str, Any] | None:
    """GitHub, not employee output, proves merge identity and required CI."""
    head = str(cr.staged_commit_sha or "")
    if cr.status != "applied" or not re.fullmatch(r"[0-9a-f]{40}", head):
        return None

    def fetch(url: str) -> Any:
        return proofs.read(url, lambda: _fetch_json(url)) if proofs else _fetch_json(url)

    pulls = (
        proofs.read(f"{_API}/commits/{head}/pulls", lambda: _pulls_for_commit(head))
        if proofs
        else _pulls_for_commit(head)
    )
    if not isinstance(pulls, list):
        return None
    for hint in pulls:
        number = int(hint.get("number") or 0)
        pr = fetch(f"{_API}/pulls/{number}")
        merge_sha = str(pr.get("merge_commit_sha") or "")
        repo = (pr.get("base") or {}).get("repo") or {}
        if (
            pr.get("merged") is not True
            or (pr.get("base") or {}).get("ref") != "main"
            or repo.get("full_name") != REPOSITORY
            or repo.get("id") != 1484367460
            or (pr.get("head") or {}).get("sha") != head
            or not re.fullmatch(r"[0-9a-f]{40}", merge_sha)
        ):
            continue
        protection = fetch(f"{_API}/branches/main/protection/required_status_checks")
        required = set(protection.get("contexts") or []) | {
            row["context"] for row in protection.get("checks", []) if row.get("context")
        }
        checks = fetch(f"{_API}/commits/{head}/check-runs?per_page=100")
        rows = checks.get("check_runs") or []
        if not required or int(checks.get("total_count") or 0) != len(rows):
            continue
        passed = {
            row.get("name")
            for row in rows
            if row.get("head_sha") == head
            and row.get("status") == "completed"
            and row.get("conclusion") == "success"
        }
        if not required.issubset(passed):
            continue
        compare = fetch(f"{_API}/compare/{merge_sha}...{host_sha}")
        if (
            compare.get("status") not in {"ahead", "identical"}
            or (compare.get("merge_base_commit") or {}).get("sha") != merge_sha
        ):
            continue
        return {
            "fix_sha": merge_sha,
            "head_sha": head,
            "pull_request": pr.get("html_url"),
            "required_checks": sorted(required),
            "change_request_id": int(cr.id),
        }
    return None


def bind_shared_release(
    db: Any, ticket: Any, host_sha: str, *, proofs: _ReleaseProofBatch | None = None
) -> dict[str, Any] | None:
    evidence = json_loads(ticket.evidence_json, {})
    from modstore_server.customer_ticket_intake_review import intake_dispatch_block_reason

    if (intake_dispatch_block_reason(ticket)
            or evidence.get("admin_disposition") or evidence.get("corp_download_case")):
        return None
    resolution = issue_resolution(ticket, evidence)
    private_prerequisite = resolution.get("route") == "private_mod" and evidence.get(
        "shared_core_prerequisite"
    )
    if (resolution.get("route") != "shared_core" and not private_prerequisite) or resolution.get(
        "repair_verified"
    ) is not True:
        return None
    if evidence.get("fault_remains"):
        from modstore_server.customer_corp_download_reconciliation import _latest_signed_fault_at

        fault = _latest_signed_fault_at(evidence)
        try:
            if not fault or datetime.fromisoformat(resolution["repair_verified_at"]) <= fault:
                return None
        except (KeyError, ValueError, TypeError):
            return None
    release = trusted_host_release(host_sha)
    if not release:
        return None
    existing = resolution.get("release_target") or {}
    shared_link = None
    if resolution.get("shared_repair_action_id"):
        from modstore_server.customer_issue_shared_repairs import active_shared_repair

        shared_link = active_shared_repair(db, ticket)
    actions = (
        db.query(CustomerServiceAction)
        .filter_by(
            ticket_id=ticket.id,
            user_id=ticket.user_id,
            status="completed",
        )
        .filter(
            CustomerServiceAction.action_type.in_(["issue.repair.result", "issue.repair.shared"])
        )
        .filter(CustomerServiceAction.id > int(resolution.get("reopen_after_action_id") or 0))
        .order_by(CustomerServiceAction.id.desc())
        .all()
    )
    for action in actions:
        if resolution.get("shared_repair_action_id") or action.action_type == "issue.repair.shared":
            if not shared_link or shared_link["action_id"] != action.id:
                continue
        request = json_loads(action.request_json, {})
        if not isinstance(request, dict) or not str(action.target_id).isdigit():
            continue
        if action.action_type == "issue.repair.result":
            result = json_loads(action.result_json, {})
            event = request.get("incident_event_id")
            if (
                type(event) is not int or event <= 0 or event != resolution.get("incident_event_id")
                or action.target_type != "employee_change_request"
                or not isinstance(result, dict) or result.get("team_verified") is not True
                or result.get("change_request_id") != int(action.target_id)
            ):
                continue
        cr = db.get(EmployeeChangeRequest, int(action.target_id))
        if cr is None or not cr.source_employee_id or cr.source_employee_id != request.get("worker_id"):
            continue
        try:
            repair = (
                _merged_repair(cr, host_sha, proofs=proofs)
                if proofs
                else _merged_repair(cr, host_sha)
            )
        except BOUNDARY_ERRORS:
            continue
        if not repair:
            continue
        # The release proof can take time. Do not notify from a stale ticket snapshot.
        original = (ticket.user_id, ticket.session_id, ticket.evidence_json)
        lineage = (action.request_json, action.result_json, action.target_type, action.action_type)
        db.refresh(ticket, with_for_update=True)
        db.refresh(action, with_for_update=True)
        db.refresh(cr, with_for_update=True)
        if (ticket.status != "processing" or ticket.closed_at
                or original != (ticket.user_id, ticket.session_id, ticket.evidence_json)
                or lineage != (action.request_json, action.result_json, action.target_type, action.action_type)
                or action.ticket_id != ticket.id or action.user_id != ticket.user_id
                or action.status != "completed" or action.target_id != str(cr.id)
                or cr.source_employee_id != request.get("worker_id") or cr.status != "applied"
                or cr.staged_commit_sha != repair["head_sha"]):
            raise HTTPException(409, "工单处理状态已变化，请重新获取发布目标")
        same_fix = all(existing.get(k) == v for k, v in {
            "ticket_id": ticket.id, "owner_user_id": ticket.user_id, "action_id": action.id,
            "fix_sha": repair["fix_sha"], "change_request_id": cr.id,
        }.items())
        target = {
            **repair,
            "host_sha": host_sha,
            "version": release["version"],
            "release_id": release["release_id"],
            "signed_metadata_sha256": release["signed_metadata_sha256"],
            "release_artifacts": release["artifacts"],
            "owner_user_id": int(ticket.user_id),
            "ticket_id": int(ticket.id),
            "action_id": int(action.id),
            "verification_mode": "customer_confirmation",
            "case_id": f"customer-confirmation:{int(ticket.id)}:{repair['fix_sha']}",
        }
        if all(existing.get(key) == value for key, value in target.items()):
            return existing
        target["bound_at"] = datetime.now(UTC).isoformat()
        evidence.pop("fault_remains", None)
        resolution.update(state="awaiting_customer_verification", release_target=target)
        evidence["resolution"] = resolution
        if private_prerequisite:
            from modstore_server.customer_issue_intake import enqueue_issue

            evidence["shared_core_prerequisite_release"] = target
            resolution["state"] = "queued_private_production"
        ticket.evidence_json = json_dumps(evidence)
        if private_prerequisite:
            enqueue_issue(db, ticket, revision=f"prerequisite-released:{target['fix_sha']}")
        elif not same_fix:
            from modstore_server.customer_service_api_helpers import append_original_assistant_message

            append_original_assistant_message(
                db, ticket,
                f"工单 {ticket.ticket_no} 的修复已随版本 {target['version']} 提供。"
                "请用该版本复测原问题，确认修复后再验收。如仍有问题，请在原工单反馈。",
                now=datetime.now(UTC), origin="shared_release_available",
                actor={"action_id": action.id, "fix_sha": repair["fix_sha"]},
            )
        db.flush()
        return target
    return None


def record_shared_runtime(
    db: Any, ticket: Any, body: dict[str, Any], owner_id: int
) -> dict[str, Any]:
    if int(ticket.user_id) != owner_id:
        raise HTTPException(403, "只有原工单账号可以提交运行回执")
    evidence = json_loads(ticket.evidence_json, {})
    if issue_resolution(ticket, evidence).get("route") != "shared_core":
        raise HTTPException(409, "本工单仍需私有产物运行验证，宿主前置修复不能完成交付")
    records = evidence.get("host_receipts") or []
    digest = canonical_sha256(body)
    prior = next(
        (row for row in records if row.get("receipt_id") == body.get("receipt_id")),
        None,
    )
    if prior:
        if prior.get("request_sha256") != digest:
            raise HTTPException(409, "同一回执标识不可绑定不同内容")
        return {"replayed": True, "record": prior}
    if ticket.status in {"resolved", "closed", "expired", "rejected"}:
        raise HTTPException(409, "该工单已完成，新的问题请通过原交付返工入口受理")
    target = bind_shared_release(db, ticket, str(body.get("host_sha") or ""))
    if not target:
        raise HTTPException(409, "尚无包含本工单修复且通过主线发布核验的宿主")
    evidence = json_loads(ticket.evidence_json, {})
    if not body.get("receipt_id") or not body.get("client_instance_id"):
        raise HTTPException(409, "缺少稳定回执或客户端标识")
    if any(
        body.get(key) != target.get(key)
        for key in ("case_id", "version", "release_id", "signed_metadata_sha256")
    ):
        raise HTTPException(409, "客户端运行身份与本工单正式发布目标不匹配")
    confirmed = body.get("customer_confirmed") is True
    if confirmed and len(str(body.get("confirmation_note") or "").strip()) < 4:
        raise HTTPException(409, "请客户本人说明原问题的验证结果")
    row = {
        **body,
        "owner_user_id": owner_id,
        "ticket_id": int(ticket.id),
        "request_sha256": digest,
        "verified": confirmed,
        "received_at": datetime.now(UTC).isoformat(),
    }
    evidence["host_receipts"] = [*records, row]
    resolution = evidence["resolution"]
    if confirmed:
        ticket.status, ticket.decision_status, ticket.closed_at = (
            "resolved",
            "approved",
            datetime.now(UTC),
        )
        resolution.update(
            state="resolved",
            resolved_at=ticket.closed_at.isoformat(),
            verification_mode="customer_confirmation", closed_by_user_id=owner_id,
            **repair_verification("customer_runtime_receipt"),
        )
        from modstore_server.customer_ticket_loop import note_customer_decision

        note_customer_decision(evidence, "resolved")
    else:
        resolution["state"] = "awaiting_customer_verification"
    ticket.evidence_json = json_dumps(evidence)
    db.flush()
    return {"replayed": False, "record": row}


def reconcile_shared_releases() -> int:
    """Notify original sessions without waiting for a customer to install the fix."""
    from modstore_server.models import get_session_factory
    from modstore_server.models_cs import CustomerServiceTicket as Ticket

    factory = get_session_factory()
    with factory() as db:
        rows = db.query(Ticket.id, Ticket.evidence_json).filter_by(
            status="processing", intent="product_issue"
        ).filter(db.query(CustomerServiceAction.id).filter(
            CustomerServiceAction.ticket_id == Ticket.id,
            CustomerServiceAction.user_id == Ticket.user_id,
            CustomerServiceAction.action_type.in_(("issue.repair.result", "issue.repair.shared")),
            CustomerServiceAction.status == "completed",
        ).exists())
        ids = [tid for tid, raw in rows if _waiting(json_loads(raw, {}))]
    if not ids:
        return 0
    proofs = _ReleaseProofBatch()
    count = 0
    for sha in current_host_revisions():
        if not trusted_host_release(sha):
            continue
        for tid in ids:
            with factory() as db:
                try:
                    ticket = db.get(Ticket, tid)
                    if not ticket or ticket.status != "processing" or not _waiting(json_loads(ticket.evidence_json, {})):
                        continue
                    if bind_shared_release(db, ticket, sha, proofs=proofs):
                        db.commit()
                        count += 1
                except (HTTPException, *RECOVERABLE_ERRORS):
                    logging.getLogger(__name__).warning("shared release deferred ticket=%s", tid)
    return count


def _waiting(evidence: dict[str, Any]) -> bool:
    resolution = evidence.get("resolution") if isinstance(evidence, dict) else None
    return (
        isinstance(resolution, dict) and resolution.get("route") == "shared_core"
        and resolution.get("repair_verified") is True and not resolution.get("release_target")
        and not evidence.get("admin_disposition") and not evidence.get("corp_download_case")
    )


def register_shared_release_job(scheduler, *, track_job):
    from apscheduler.triggers.interval import IntervalTrigger

    name = "customer_shared_release_reconciliation"
    scheduler.add_job(
        lambda: track_job(name, reconcile_shared_releases), IntervalTrigger(minutes=5),
        id=name, replace_existing=True, coalesce=True, max_instances=1,
    )
