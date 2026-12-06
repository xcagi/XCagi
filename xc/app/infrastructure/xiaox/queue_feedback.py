"""Original queue feedback serialized with worker admission and native turn completion."""

from __future__ import annotations

import copy
from typing import Any

from app.application.agent_orchestrator.run_lifecycle import requires_retry_reconciliation
from app.application.agent_orchestrator.run_models import AgentRun, utc_now_iso
from app.db.models.agent import AgentTaskExecutionRecord
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.domain.task_lifecycle.agent_runtime_results import (
    ACTIVE_STATES,
    WAITING_STATES,
    receipt_state,
)
from app.infrastructure.xiaox.binding import XiaoxBindingError, XiaoxBindingStore
from app.infrastructure.xiaox.lifecycle import native_terminal_observed


def _before_first_claim(
    current: AgentRun,
    metadata: dict[str, Any],
    pending: dict[str, Any],
    execution: AgentTaskExecutionRecord,
) -> bool:
    return (
        execution.state == "queued"
        and execution.execution_count == 0
        and not execution.lease_owner
        and not execution.lease_expires_at
        and current.status == "queued"
        and metadata.get("generation") == 0
        and not metadata.get("coordinator_active")
        and metadata.get("runtime_status") == "not_started"
        and not (
            metadata.get("calls") or metadata.get("model_requests") or metadata.get("thread_id")
        )
        and not pending.get("answer_to_waiting_input")
        and pending.get("generation") == 0
    )


def _require_active_feedback_window(
    store: XiaoxBindingStore,
    current: AgentRun,
    metadata: dict[str, Any],
    pending: dict[str, Any],
    execution: AgentTaskExecutionRecord,
    source_turn: str | None,
) -> None:
    attempt = metadata.get("runtime_attempt") or {}
    window = metadata.get("user_feedback_window") or {}
    worker_key = canonical_digest(
        {"turn_id": pending.get("worker_turn_id"), "owner": current.user_id}
    )
    if (
        not source_turn
        or current.status != "running"
        or execution.state not in {"running", "claimed"}
        or window.get("execution_count") != execution.execution_count
        or window.get("lease_owner") != execution.lease_owner
        or not execution.lease_owner
        or (execution.lease_expires_at or "") <= utc_now_iso()
        or not metadata.get("coordinator_active")
        or metadata.get("runtime_status") != "running"
        or (current.metadata["runtime_requests"].get(worker_key) or {}).get("state") != "admitted"
        or window.get("generation") != metadata.get("generation")
        or not window
        or not attempt
        or attempt.get("host_exit")
        or any(window.get(k) != attempt.get(k) for k in ("generation", "host_attempt"))
        or native_terminal_observed(metadata)
        or metadata.get("waiting_input")
        or metadata.get("model_reconciliation_required")
        or any(
            row.get("state") == "unknown" for row in (metadata.get("model_requests") or {}).values()
        )
        or any(
            receipt_state(row) in ACTIVE_STATES | WAITING_STATES | {"unknown"}
            for row in (metadata.get("calls") or {}).values()
        )
    ):
        raise XiaoxBindingError("binding_conflict", "原任务当前无法接收执行中反馈")
    store._validate_grant(current, metadata, window["generation"])


def accept_queue_feedback(
    store: XiaoxBindingStore,
    parent: AgentRun,
    *,
    request_id: str,
    message: str,
    source_turn: str | None = None,
) -> str:
    """Serialize original-turn corrections against the queue lease and native turn boundary."""
    from app.application.agent_orchestrator.observation_contract import append_runtime_user_answer
    from app.application.agent_orchestrator.task_models import task_id_of_run, tenant_id_of_run
    from app.application.aiopen.service import api_key_execution_publication_scope
    from app.db.models.agent import AgentRunRecord
    from app.db.models.user import Session as UserSession
    from app.db.models.user import User

    context = parent.metadata["runtime_context"]
    key = canonical_digest({"turn_id": request_id, "owner": parent.user_id})
    digest = canonical_digest({"queued_feedback": message})
    with (
        api_key_execution_publication_scope(context) as credential_current,
        store.repository.transaction() as db,
    ):
        # Every worker write locks this same queue row before the run CAS.
        record = AgentTaskExecutionRecord
        fenced = (
            db.query(record)
            .filter_by(
                run_id=parent.run_id,
                task_id=task_id_of_run(parent),
                user_id=parent.user_id,
                tenant_id=tenant_id_of_run(parent),
            )
            .update({record.updated_at: record.updated_at}, synchronize_session=False)
        )
        if fenced != 1:
            raise XiaoxBindingError("binding_conflict", "原任务执行队列或归属已变化")
        execution = db.get(record, parent.run_id)
        row = db.get(AgentRunRecord, parent.run_id)
        current = store.repository._record_to_run(row) if row is not None else None
        if (
            current is None
            or current.user_id != parent.user_id
            or (current.metadata.get("runtime_context") != context)
        ):
            raise XiaoxBindingError("owner_changed", "原任务归属或会话已变化")
        metadata = current.metadata["xiaox_runtime"]
        db.get(User, int(current.user_id), with_for_update=True)
        db.get(UserSession, context["_actor_authorization"]["session_row_id"], with_for_update=True)
        store._validate_authority(current, metadata, db, credential_current=credential_current)
        store._validate_goal(current, metadata)
        requests = current.metadata["runtime_requests"]
        pending = current.metadata.get("_xiaox_queued_request") or {}
        receipt = requests.get(key) or {}
        source_key = receipt.get("feedback_source_key", pending.get("request_key"))
        if source_turn is not None and source_key != canonical_digest(
            {"turn_id": source_turn, "owner": current.user_id}
        ):
            raise XiaoxBindingError("binding_conflict", "原回执与当前轮次不一致")
        if key in requests:
            if receipt.get("digest") == digest and receipt.get("feedback_event_id"):
                return receipt["feedback_event_id"]
            raise XiaoxBindingError("request_conflict", "原请求标识已用于其他内容")
        store._validate_control(current)
        if requires_retry_reconciliation(current):
            raise XiaoxBindingError("reconciliation_required", "原任务结果尚需核对")
        if (
            pending.get("state") != "queued"
            or pending.get("worker_turn_id") == request_id
            or pending.get("request_key") != current.metadata.get("runtime_current_request_key")
            or (requests.get(pending.get("request_key")) or {}).get("state") != "queued"
            or context.get("parent_run_id")
            or current.metadata.get("subtask_contract")
        ):
            raise XiaoxBindingError("binding_conflict", "反馈未绑定到原队列请求")
        initial = _before_first_claim(current, metadata, pending, execution)
        if not initial:
            _require_active_feedback_window(
                store, current, metadata, pending, execution, source_turn
            )
        # Reserve one request slot for the worker itself.
        if len(requests) >= 255:
            raise XiaoxBindingError("request_limit", "运行任务已达到反馈请求上限")
        previous = copy.deepcopy(current)
        event = append_runtime_user_answer(
            current, question=None, answer=message, input_data=None, request_key=key
        )
        if not initial:
            metadata["user_feedback_window"]["received"] = True
        requests[key] = {
            "turn_id": request_id,
            "state": "returned",
            "digest": digest,
            "feedback_event_id": event.event_id,
            "feedback_source_key": pending["request_key"],
            "returned_at": event.created_at,
        }
        if not store.repository.save_if_unchanged_in_session(
            db, current, previous, require_uncontrolled=True
        ):
            raise XiaoxBindingError("binding_conflict", "原任务状态已变化，请重新读取")
        return event.event_id
