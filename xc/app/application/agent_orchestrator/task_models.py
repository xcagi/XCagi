"""Durable task and control-command models shared by API and repositories."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from xcagi_core import attention_for_status as attention_for_status
from xcagi_core import control_conflict, task_outcome_uncertain
from xcagi_core import control_stops_execution as control_stops_execution

from app.application.agent_orchestrator.run_audit_scope import _step_results
from app.application.agent_orchestrator.run_model_support import record_layout
from app.application.agent_orchestrator.run_models import AgentRun, utc_now_iso
from app.application.agent_orchestrator.task_context import task_context_of, task_id_of_run
from app.application.agent_orchestrator.task_progress import (
    fallback_task_progress_snapshot,
    progress_snapshot_of_task_metadata,
    task_progress_snapshot,
)
from app.domain.task_lifecycle.results import (
    STATE_DIMENSION_PROTOCOL,
    StepOutputs,
)

TaskAttention = Literal[
    "", "approval_required", "input_required", "blocked", "failed", "result_unread"
]
TaskControlAction = Literal["pause", "cancel", "resume"]
TaskControlStatus = Literal["requested", "applied", "superseded", "rejected"]


def mod_id_of_run(run: AgentRun) -> str:
    runtime = run.metadata.get("runtime_context") or {}
    binding = runtime.get("_mod_authorization") or {}
    return str(binding.get("mod_id") or "")


def tenant_id_of_run(run: AgentRun) -> str:
    runtime = run.metadata.get("runtime_context")
    runtime = runtime if isinstance(runtime, dict) else {}
    return str(runtime.get("tenant_id") or "")


def usage_scope_of_run(run: AgentRun) -> dict[str, str]:
    """Attribute charges to the persisted task and its admitted execution context."""
    runtime = run.metadata.get("runtime_context")
    runtime = runtime if isinstance(runtime, dict) else {}
    return {
        "task_id": task_id_of_run(run),
        "tenant_id": tenant_id_of_run(run),
        "employee_id": str(runtime.get("employee_id") or ""),
    }


@dataclass
class AgentTask:
    task_id: str
    user_id: str
    title: str
    status: str = "queued"
    tenant_id: str = ""
    source: str = "agent"
    task_type: str = "agent"
    attention_state: TaskAttention = ""
    active_run_id: str = ""
    root_run_id: str = ""
    conversation_id: str = ""
    workspace_id: str = ""
    workspace_path: str = ""
    workspace_isolation: str = "business_workspace"
    attempt: int = 1
    run_count: int = 1
    archived_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def touch(self) -> None:
        self.updated_at = utc_now_iso()

    def result_read_version(self) -> str:
        """Bind clients to the same result and revision as the repository CAS."""
        if self.status != "completed":
            return ""
        identity = [
            self.tenant_id, self.user_id, self.task_id, self.active_run_id, self.attempt,
            self.updated_at, self.metadata.get("business_result"), self.metadata.get("artifacts"),
        ]
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        from app.application.agent_orchestrator.run_state_dimensions import STATE_DIMENSION_FIELDS

        snapshot = self.metadata.get("state_dimensions")
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        dimensions = {key: str(snapshot.get(key) or "unknown") for key in STATE_DIMENSION_FIELDS}
        attention = self.attention_state
        if self.status in {"waiting_user", "waiting_input"} or attention in {
            "approval_required",
            "input_required",
        }:
            attention = attention_for_status(
                self.status,
                approval_status=dimensions["approval_status"],
                input_required=self.metadata.get("input_required") is True,
            )
        progress = progress_snapshot_of_task_metadata(self.metadata)
        if not progress:
            progress = fallback_task_progress_snapshot(
                status=self.status,
                attempt=self.attempt,
                updated_at=self.updated_at,
            )
        return {
            **_TASK_ID.dump(self),
            "state_protocol": STATE_DIMENSION_PROTOCOL,
            **dimensions,
            "attention_state": attention,
            "result_read_version": self.result_read_version(),
            "unread_count": int(attention == "result_unread"),
            "approval_required": dimensions["approval_status"] == "pending",
            **_AGENTTASK.dump(self),
            "progress": progress,
            "archived_at": self.archived_at,
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class TaskControlCommand:
    task_id: str
    run_id: str
    action: TaskControlAction
    requested_by: str = ""
    status: TaskControlStatus = "requested"
    command_id: str = field(default_factory=lambda: f"taskcmd_{uuid.uuid4().hex}")
    created_at: str = field(default_factory=utc_now_iso)
    applied_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def request(cls, run: AgentRun | None, run_id: str, action: str, requested_by: str) -> TaskControlCommand:
        if error := control_conflict(run, action):
            from app.application.agent_orchestrator.task_execution_models import (
                ExecutionControlConflict,
            )

            raise ExecutionControlConflict(error)
        return cls(task_id_of_run(run), str(run_id or ""), cast(TaskControlAction, str(action)), requested_by)

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], _TASKCONTROLCOMMAND.dump(self))


def run_outcome_uncertain(run: AgentRun) -> bool:
    return task_outcome_uncertain(run, _step_results, StepOutputs)


def task_from_run(run: AgentRun, *, existing: AgentTask | None = None) -> AgentTask:
    return _project_task(run, existing)


def _project_task(run: AgentRun, existing: AgentTask | None, *, dimensions=None) -> AgentTask:
    from app.application.agent_orchestrator.run_state_dimensions import (
        run_requires_input,
        run_state_dimensions,
    )

    context = task_context_of(run)
    runtime = run.metadata.get("runtime_context")
    runtime = runtime if isinstance(runtime, dict) else {}
    task_id = str(context.get("task_id") or run.run_id)
    attempt = max(1, int(context.get("attempt") or 1))
    current = existing or AgentTask(
        task_id=task_id,
        user_id=run.user_id,
        title=str(context.get("title") or run.message or task_id),
        created_at=run.created_at,
    )
    if existing is not None and (
        attempt < existing.attempt
        or (
            attempt == existing.attempt
            and existing.active_run_id
            and existing.active_run_id != run.run_id
        )
    ):
        return existing
    current.user_id = run.user_id
    current.tenant_id = str(runtime.get("tenant_id") or current.tenant_id or "")[:128]
    current.title = str(context.get("title") or current.title or run.message or task_id)[:160]
    current.source = str(runtime.get("source") or current.source or "agent")[:48]
    current.task_type = str(runtime.get("task_type") or current.task_type or "agent")[:48]
    current.status = str(run.status or "queued")
    if dimensions is None:
        dimensions = run_state_dimensions(run)
    input_required = run_requires_input(run)
    current.attention_state = attention_for_status(
        current.status,
        approval_status=dimensions["approval_status"],
        input_required=input_required,
    )
    is_new_run = existing is not None and existing.active_run_id != run.run_id
    if is_new_run:
        current.metadata.pop("execution_target", None)
    current.active_run_id = run.run_id
    current.root_run_id = str(current.root_run_id or context.get("root_run_id") or run.run_id)
    current.conversation_id = str(context.get("conversation_id") or "")[:160]
    current.workspace_id = str(context.get("workspace_id") or "")[:160]
    current.workspace_path = str(context.get("workspace_path") or "")
    current.workspace_isolation = str(context.get("isolation") or "business_workspace")[:48]
    if existing is not None and attempt > existing.attempt:
        current.archived_at = ""
    current.attempt = attempt
    current.run_count = max(current.run_count + int(is_new_run), attempt)
    employee_assignments = [
        {
            "employee_id": str(step.params.get("employee_id") or step.params.get("pack_id")),
            "step_id": step.step_id,
            "status": step.status,
        }
        for step in run.steps
        if step.tool_id == "employee"
        and (step.params.get("employee_id") or step.params.get("pack_id"))
    ]
    if not employee_assignments and run.metadata.get("management_dispatch_sha256"):
        from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

        selected = (run.metadata.get("_xiaox_input_data") or {}).get("employee_call") or {}
        if (
            selected.get("employee_id")
            and canonical_digest(selected) == run.metadata["management_dispatch_sha256"]
        ):
            employee_assignments.append(
                {"employee_id": selected["employee_id"], "step_id": "", "status": run.status}
            )
    employee_ids = {row["employee_id"] for row in employee_assignments}
    active_employee_ids = {
        row["employee_id"]
        for row in employee_assignments
        if row["status"] in {"running", "retrying"}
    }
    current_ids = active_employee_ids or employee_ids
    current.metadata = {
        **dict(current.metadata or {}),
        **({"execution_target": run.metadata["execution_target"]}
           if run.metadata.get("execution_target") in ("cloud", "desktop", "host") else {}),
        "state_dimensions": dimensions,
        "input_required": input_required,
        "task_model_version": int(runtime.get("task_model_version") or 1),
        "task_request": dict(run.metadata.get("task_request") or {}),
        "task_request_fingerprint": str(run.metadata.get("task_request_fingerprint") or ""),
        # Explicit execution identity survives the lightweight task SSE snapshot.
        # Never copy runtime credentials or infer an assignee from a task title.
        "employee_id": (next(iter(current_ids)) if len(current_ids) == 1 else "")
        if employee_assignments
        else str(runtime.get("employee_id") or ""),
        "employee_assignments": employee_assignments,
        "reconciliation_required": run_outcome_uncertain(run),
        "parent_run_id": str(context.get("parent_run_id") or ""),
        "parent_task_id": str(runtime.get("parent_task_id") or ""),
        "progress": task_progress_snapshot(run),
        "business_result": dict(run.final_output.get("business_result") or {})
        if isinstance(run.final_output.get("business_result"), dict)
        else {},
        # Files must stay reachable from the lightweight task snapshot; the SSE
        # payload deliberately omits full run evidence.
        "artifacts": [artifact.to_dict() for artifact in run.artifacts[:20]],
    }
    if run.intent == "support.employee_origin" and run.metadata.get("support_review"):
        reason = run.metadata["support_review"]
        current.metadata["support_case"] = {
            "origin": run.run_id, "reason": reason, "accepted": False,
            "state": reason if reason in ("wait_customer", "refused") else "review_due",
        }
    elif isinstance(case := current.metadata.get("support_case"), dict) and case.get("state") in {
        "review_due", "queued", "running", "waiting_user", "reconcile"
    } and run.intent == "xiaox.runtime" and (
        run.metadata.get("_xiaox_input_data") or {}
    ).get("support_origin_id") == case.get("origin") and case.get("origin") and case.get("accepted") is False:
        # Completion of the internal review is never customer acceptance.
        state = run.status if run.status in {"queued", "running", "waiting_user"} else "reconcile"
        if run.status == "completed" and not run.error and not current.metadata["reconciliation_required"]:
            state = "awaiting_customer_binding"
        current.metadata["support_case"] = {**case, "state": state}
    case = current.metadata.get("support_case")
    if isinstance(case, dict) and case.get("accepted") is False:
        state = case.get("state")
        if not case.get("binding") and state not in {"wait_customer", "refused", "human", "accepted"}:
            current.metadata["support_case_next_action"] = {
                "action": "bind_verified_customer_ticket",
                "required": ["support_tenant", "verified_customer_owner", "market_customer_id",
                             "ticket_or_delivery_id", "original_event_attestation"],
                "blocked_on": "customer_binding_unverified",
                "endpoint": "/api/xcmax/admin/customer-service/tickets/{ticket_id}/support-review",
                "instruction": "由获授权客服管理员核对原接待事件、企业账号和同一正式工单，取得关联码，由原客户在该单补充，"
                               "确认归属后绑定。未绑定客户不得查询私有工单、联系客户或关闭任务。",
            }
    current.updated_at = run.updated_at
    return current


def assert_backfill_run_authority(candidate: AgentRun, runs: list[AgentRun]) -> None:
    """A missing projection may only be rebuilt from the unique latest scoped run."""
    identity = (candidate.user_id, tenant_id_of_run(candidate), task_id_of_run(candidate))
    attempts = {}
    for run in [*runs, candidate]:
        if (run.user_id, tenant_id_of_run(run), task_id_of_run(run)) == identity:
            attempts[run.run_id] = max(1, int(task_context_of(run).get("attempt") or 1))
    highest = max(attempts.values())
    if attempts[candidate.run_id] != highest or list(attempts.values()).count(highest) != 1:
        raise ValueError("任务账本恢复要求唯一最高执行轮次")


def acknowledge_task_projection(
    current: AgentTask,
    candidate: AgentTask,
    run: AgentRun | None,
    *,
    session: Any = None,
) -> AgentTask:
    """Only acknowledge an existing authoritative result, never accept a new state."""
    if (current.active_run_id, current.attempt, current.updated_at) != (
        candidate.active_run_id,
        candidate.attempt,
        candidate.updated_at,
    ):
        return copy.deepcopy(current)
    observed = candidate.metadata.get("observed_read_version")
    if observed is not None and current.result_read_version() != observed:
        return copy.deepcopy(current)
    saved = copy.deepcopy(current)
    if run is not None:
        saved = task_from_run(run, existing=saved)
    saved.updated_at = current.updated_at
    read_at = candidate.metadata.get("read_at")
    attention = current.attention_state
    if (
        run is not None
        and run.status == "completed"
        and attention == "approval_required"
        and read_at
    ):
        from app.application.agent_orchestrator.cross_module_execution import settled_import_status

        if settled_import_status(run, session) is not None:
            attention = "result_unread"
    if saved.status == current.status == "completed" and (
        attention == ""
        or (
            attention == "result_unread"
            and candidate.attention_state == ""
            and isinstance(read_at, str)
            and read_at
        )
    ):
        saved.attention_state = ""
        if attention == "result_unread":
            saved.metadata["read_at"] = read_at
    return saved


_TASK_ID = record_layout(AgentTask, ("task_id", "user_id", "tenant_id", "title", "source", "task_type", "status"))
_AGENTTASK = record_layout(AgentTask, (
    "active_run_id", "root_run_id", "conversation_id", "workspace_id", "workspace_path",
    "workspace_isolation", "attempt", "run_count",
))
agent_task_from_dict = _AGENTTASK.restore


_TASKCONTROLCOMMAND = record_layout(TaskControlCommand, (
    "command_id", "task_id", "run_id", "action", "status", "requested_by", "metadata", "created_at", "applied_at",
), action=("", "pause"))
task_control_from_dict = _TASKCONTROLCOMMAND.restore


__all__ = [
    "AgentTask",
    "TaskControlCommand",
    "agent_task_from_dict",
    "attention_for_status",
    "task_control_from_dict",
    "task_from_run",
    "tenant_id_of_run",
]
