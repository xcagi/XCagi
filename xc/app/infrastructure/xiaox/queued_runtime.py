"""Adapt the existing SQL task queue to the fixed runtime's durable request ledger."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session
from xcagi_core import (
    bound_queue_turn,
    queue_effects_open,
    queue_initial,
    queue_worker_claim,
    queue_worker_finish,
    queue_worker_start,
    queue_worker_turn,
    runtime_request_key,
)

from app.application.agent_orchestrator.queue_claim_filters import lock_queue_snapshot
from app.application.agent_orchestrator.run_models import (
    AgentRun,
    RunContextScope,
    utc_now_iso,
)
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_models import AgentTaskExecution
from app.application.agent_orchestrator.task_execution_repository import (
    get_task_execution_repository,
)
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.worker_repository import (
    TaskStorageMismatch,
    assert_shared_task_storage,
    claimed_write,
)
from app.domain.task_lifecycle.adapters import (
    canonicalize,
    execution_requeue_allowed,
)
from app.domain.task_lifecycle.agent_runtime_result_base import QUEUE_NOTICE
from app.domain.task_lifecycle.agent_runtime_results import (
    base_runtime_result,
    interrupted_queue_result,
    receipt_verified,
    withhold_runtime_output,
)
from app.infrastructure.xiaox.binding import (
    XiaoxBindingError,
    XiaoxBindingStore,
    validate_model_routes,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def first_queue_claim(run, turn_id):
    queued = run.metadata.get("_xiaox_queued_request") or {}
    state = run.metadata.get("xiaox_runtime") or {}
    return (
        bool(turn_id) and turn_id == bound_queue_turn(run, queued.get("request_key"))
        and queue_initial(state, queued)
        and not state.get("runtime_config") and len(run.metadata.get("runtime_requests", {})) == 1
    )


def switch_initial_route(run, turn_id, previous, route, authorized_routes):
    """Recheck the initial, unpaid business turn under the original queue claim lock."""
    if not first_queue_claim(run, turn_id) or run.metadata.get("runtime_route") != previous:
        raise XiaoxBindingError("binding_conflict", "原任务已开始，不能更换模型")
    validate_model_routes(run, [previous["route_identity"], *(
        row["route_identity"] for row in previous.get("fallback_routes", [])
    )])
    run.metadata.update(runtime_route_identity=route.identity,
                        runtime_route=route.runtime_identity(),
                        runtime_authorized_model_routes=authorized_routes)
    run.add_event("runtime.model.switched", "供应商额度不足，已切换备用模型。",
                  {"from": previous["model"], "to": route.model})


def admit_runtime_request(run: AgentRun, key: str, digest: str, turn_id: str) -> None:
    """Bind a newly admitted request and its outer chat identity in the owning CAS."""
    requests = run.metadata.setdefault("runtime_requests", {})
    pending = run.metadata.get("_xiaox_queued_request") or {}
    outer_key = pending.get("request_key")
    worker = bool(turn_id) and turn_id == bound_queue_turn(run, outer_key)
    requests[key] = {
        "digest": digest,
        "state": "admitted",
        "turn_id": turn_id,
        "created_at": utc_now_iso(),
    }
    run.metadata["runtime_current_request_key"] = outer_key if worker else key


def record_runtime_request_result(
    store: XiaoxBindingStore,
    run_id: str,
    request_key: str,
    result: dict[str, Any],
    *,
    failed_before_execution: bool = False,
) -> None:
    def finish(run: AgentRun, metadata: dict[str, Any]) -> None:
        request = run.metadata["runtime_requests"][request_key]
        request.update(state="returned", result=copy.deepcopy(result), returned_at=utc_now_iso())
        uncertain_execution = (
            result.get("execution_state") == "unknown"
            and result.get("reconciliation_required") is True
        )
        if (
            (failed_before_execution or uncertain_execution)
            and not metadata.get("coordinator_active")
            and run.status in {"queued", "planning"}
        ):
            run.status = "blocked"
            run.error = str(result.get("error") or "运行未能启动")
            run.final_output["xiaox_result"] = copy.deepcopy(result)
            run.add_event(
                "runtime.execution.uncertain"
                if uncertain_execution
                else "runtime.admission.failed",
                run.error,
                {"error_code": result.get("error_code")},
            )

    try:
        committed = store.update(run_id, finish).run
    except RECOVERABLE_ERRORS:
        # A commit ACK can be lost. Read this exact request before reporting an
        # uncertain receipt; never replace its committed outcome with a failure.
        current = store.repository.get(run_id)
        request = (
            (current.metadata.get("runtime_requests") or {}).get(request_key) if current else None
        )
        if not (
            current is not None
            and isinstance(request, dict)
            and request.get("state") == "returned"
            and request.get("result") == result
        ):
            raise
        committed = current

    # Observe the final SQL payload after the request acknowledgement, not an
    # earlier terminal snapshot whose digest the acknowledgement would change.
    if isinstance(store.repository, SQLAlchemyAgentRunRepository):
        from app.application.agent_orchestrator.run_knowledge import (
            record_terminal_learning_feedback,
        )

        record_terminal_learning_feedback(committed)


def durable_queue(repository: SQLAlchemyAgentRunRepository) -> SQLAlchemyTaskExecutionRepository:
    queue = get_task_execution_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository) or not isinstance(
        queue, SQLAlchemyTaskExecutionRepository
    ):
        raise XiaoxBindingError("durable_storage_required", "后台运行需要持久化任务队列")
    try:
        assert_shared_task_storage(repository, queue)
    except TaskStorageMismatch as exc:
        raise XiaoxBindingError("durable_storage_required", "任务和队列必须使用同一数据库") from exc
    return queue


def stage_queued_request(
    run: AgentRun, request_key: str, payload: dict[str, Any]
) -> dict[str, Any]:
    XiaoxBindingStore._reject_legacy_binding(run)
    result = {
        **base_runtime_result(run.run_id),
        "execution_state": "queued",
        "exit_status": "queued",
        "resume_required": True,
        "output": QUEUE_NOTICE,
    }
    run.status = "queued"
    run.error = ""
    run.metadata["runtime_current_request_key"] = request_key
    run.metadata["_xiaox_queued_request"] = {
        **copy.deepcopy(payload),
        "request_key": request_key,
        "worker_turn_id": queue_worker_turn(run.run_id, request_key),
        "generation": run.metadata["xiaox_runtime"].get("generation", 0),
        "state": "queued",
    }
    from app.application.agent_orchestrator.run_state_dimensions import run_state_dimensions

    result["state_dimensions"] = run_state_dimensions(run)
    run.metadata["runtime_requests"][request_key].update(
        state="queued", result=copy.deepcopy(result)
    )
    run.final_output["xiaox_result"] = copy.deepcopy(result)
    run.add_event("runtime.queued", "原任务已进入后台执行队列")
    return result


def resume_candidates(repository: SQLAlchemyAgentRunRepository, query: Any, cursor: dict | None, limit: int):
    """Read a stable page inside the caller's transaction, including malformed rows for cursor progress."""
    from sqlalchemy import and_, or_

    from app.db.models.agent import AgentRunRecord

    updated, identity = AgentRunRecord.updated_at, AgentRunRecord.run_id
    if cursor:
        after = and_(updated == cursor["updated_at"], identity > cursor["run_id"])
        query = query.filter(or_(updated > cursor["updated_at"], after))
    return [
        (repository._record_to_run(row), row.updated_at, row.run_id)
        for row in query.order_by(updated, identity).limit(limit).all()
    ]


def stage_resume_request(
    run: AgentRun, key: str, digest: str, source: str, *, task: str | None = None, checkpoint: str | None = None
) -> None:
    """Stage only in the owning transaction. stage_queued_request snapshots the full payload."""
    resume = {"model_checkpoint_request_id": checkpoint} if checkpoint else {}
    run.metadata.setdefault("runtime_requests", {})[key] = {
        "digest": digest, "state": "admitted", "created_at": utc_now_iso(), "source": source, **resume,
    }
    stage_queued_request(run, key, {
        "task": run.message if task is None else task,
        **resume,
        "input_data": run.metadata.get("_xiaox_input_data"),
        "history": run.metadata.get("_xiaox_history"),
        "answer_to_waiting_input": False,
    })


def _return_queue_result(run: AgentRun, key: str, result: dict[str, Any]) -> None:
    run.metadata["_xiaox_queued_request"]["state"] = "returned"
    run.metadata["runtime_requests"][key].update(
        state="returned", result=copy.deepcopy(result), returned_at=utc_now_iso()
    )


def recover_abandoned_goal_verification(
    store: XiaoxBindingStore,
    run_id: str,
    *,
    claimed: bool = False,
    now: float | None = None,
) -> bool:
    from app.infrastructure.xiaox.goal_verification_recovery import (
        recover_abandoned_goal_verification as recover_checkpoint,
    )

    return recover_checkpoint(
        store,
        run_id,
        stage_resume_request=stage_resume_request,
        return_queue_result=_return_queue_result,
        claimed=claimed,
        now=now,
    )


def recover_interrupted_queue_request(
    repository: SQLAlchemyAgentRunRepository, run: AgentRun, key: str
) -> dict[str, Any] | None:
    """After owner authorization, publish only this terminal queue receipt in the host DB."""
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord
    from app.domain.shared_services.conversation_service import (
        ConversationRevisionError,
        lock_conversation_session,
    )

    if not isinstance(repository, SQLAlchemyAgentRunRepository) or not interrupted_queue_result(
        run, key
    ):
        return None
    context = run.metadata.get("runtime_context") or {}
    owner = run.user_id
    session = str(context.get("session_id") or context.get("conversation_id") or "")
    revision = context.get("_conversation_revision")
    if not session or type(revision) is not int or not owner.isdecimal():
        return None
    scope = RunContextScope(
        str(context.get("tenant_id")),
        str(context.get("mod_id") or context.get("active_mod_id") or ""),
        session,
        revision,
    )
    with repository.transaction() as db:
        row = db.get(AgentRunRecord, run.run_id)
        current = repository._record_to_run(row) if row is not None else None
        if current is None or current.user_id != owner or not scope.matches(current):
            return None
        receipt = (current.metadata.get("runtime_requests") or {}).get(key) or {}
        turn = receipt.get("turn_id")
        if not turn or runtime_request_key(turn, owner) != key:
            return None
        if receipt.get("state") == "returned":
            return copy.deepcopy(receipt.get("result"))
        result = interrupted_queue_result(current, key)
        if (
            result is None
            or current.metadata.get("non_retryable") is not True
            or (current.metadata.get("recovery") or {}).get("state")
            != "manual_reconciliation_required"
        ):
            return None
        try:
            lock_conversation_session(
                db, session_id=session, user_id=int(owner), expected_revision=revision
            )
        except (ConversationRevisionError, PermissionError):
            return None
        execution = AgentTaskExecutionRecord
        # The conditional write fences claim/requeue on SQLite as well as SQL engines with row locks.
        fenced = (
            db.query(execution)
            .filter(
                execution.run_id == current.run_id,
                execution.user_id == owner,
                execution.tenant_id == scope.tenant_id,
                execution.state == "failed",
                execution.finished_at.is_not(None),
                execution.lease_owner.is_(None),
                execution.lease_expires_at.is_(None),
            )
            .update({execution.state: "failed"}, synchronize_session=False)
        )
        if fenced != 1:
            return None
        returned = copy.deepcopy(current)
        _return_queue_result(returned, key, result)
        return result if repository.save_if_unchanged_in_session(db, returned, current) else None


def model_route_recovery(run: AgentRun, *, waiting: bool = False) -> tuple[str, str] | None:
    """Defer only a portable, first model turn with an authorized next route."""
    from app.infrastructure.xiaox.lifecycle import released_dispatch

    if run.status != "blocked" or run.tool_calls or run.steps:
        return None
    meta = run.metadata
    native = meta.get("xiaox_runtime") or {}
    if not isinstance(native, dict) or native.get("close_reason") != "reconciliation_required":
        return None
    try:
        requests = native["model_requests"]
        if len(requests) != 1 or native["calls"] or native["coordinator_active"] or native.get("waiting_input"):
            return None
        key, call = next(iter(requests.items()))
        config = native["runtime_config"]
        context = meta["runtime_context"]
        original = runtime_request_key(context["turn_id"], run.user_id)
        pending = meta["_xiaox_queued_request"]
        result = run.final_output["xiaox_result"]
        route = meta["runtime_route"]
        routes = [route, *route["fallback_routes"]]
        identities = [row["route_identity"] for row in routes]
        if (
            not context["turn_id"] or context.get("parent_run_id") or not context.get("conversation_id")
            or native.get("released_model_attempt") or meta.get("stream_interruption")
            or native["generation"] != native["runtime_attempt"]["generation"] or native["generation"] != 1
            or original != meta["runtime_current_request_key"] or original != pending["request_key"]
            or meta.get("delivery_receipts") or pending["state"] != "returned"
            or pending["task"] != run.message or pending["input_data"] != meta["_xiaox_input_data"]
            or pending["history"] != meta["_xiaox_history"] or pending.get("answer_to_waiting_input") is not False
            or len(meta["runtime_requests"]) != 2
            or meta["runtime_requests"][original].get("state") != "returned"
            or meta["runtime_requests"][original].get("turn_id") != context["turn_id"]
            or result.get("failure_kind") != "model_usage_unknown" or result.get("reconciliation_required") is not True
            or native["first_failure"]["kind"] != "usage_unsettled"
            or call.get("portable_fallback") is not True or call["purpose"] != "execution"
            or call["gateway_kind"] != "market" or call["diagnostic"].get("output_started") is not False
            or call["diagnostic"].get("http_status") != 409
            or call["receipt_scope"]["key_source"] != "platform"
            or any(row["gateway_kind"] != "market" or row["key_source"] != "platform" for row in routes[:2])
            or len(identities) < 2 or len(set(identities)) != len(identities)
            or identities != meta["runtime_authorized_model_routes"] or identities != config["authorized_model_routes"]
            or identities[0] != call["route_identity"] or identities[0] != meta["runtime_effective_model_route"]
            or time.time() >= min(call["started_at"] + 120, native["expires_at"], native["execution_deadline_at"])
            or len(requests) >= config["max_model_calls"] or meta.get("ai_cost_budget_exceeded")
            or ("ai_cost_budget_units" in meta and meta["ai_cost_budget_remaining_units"] <= 0)
        ):
            return None
        validate_model_routes(run, identities)
        if waiting and call["state"] == "unknown" and call["diagnostic"]["failure_kind"] == "usage_unsettled":
            return key, identities[1]
        if released_dispatch(native, key) and meta.get("reserved_cost_units") == 0:
            return key, identities[1]
    except (AttributeError, KeyError, TypeError, ValueError, XiaoxBindingError):
        return None
    return None


def _latest_queued_turn(db: Session, run: AgentRun) -> bool:
    """A new user turn or an already committed reply supersedes an automatic retry."""
    from app.db.models.ai import AIConversation
    from app.domain.conversation.message_visibility import public_messages
    from app.domain.shared_services.conversation_service import (
        lock_conversation_session,
        queued_chat_binding,
        read_chat_metadata,
    )
    from app.infrastructure.tenant_scope import tenant_scope

    context = run.metadata["runtime_context"]
    try:
        with tenant_scope(int(context["tenant_id"])):
            session = lock_conversation_session(
                db, session_id=context["conversation_id"], user_id=int(run.user_id),
                expected_revision=context["_conversation_revision"],
            )
            latest = db.query(AIConversation).filter(
                AIConversation.session_id == session.session_id, AIConversation.user_id == run.user_id,
                public_messages(db),
            ).order_by(AIConversation.id.desc()).first()
    except (PermissionError, KeyError, TypeError, ValueError):
        return False
    if latest is None or latest.role != "assistant":
        return False
    metadata = read_chat_metadata(latest.conversation_metadata) or {}
    binding = queued_chat_binding(metadata)
    return bool(binding and binding[:2] == (context["turn_id"], run.run_id) and metadata["summary"].get("status") == "queued")


def enqueue_resume(
    store: XiaoxBindingStore,
    parent: AgentRun,
    mutation: Callable[[AgentRun, dict[str, Any]], None] | None,
    *,
    receipt_continuation: bool = False,
    model_checkpoint: str | None = None,
    released_route: tuple[str, str] | None = None,
) -> AgentRun:
    """Publish atomically, or return the unchanged blocked parent at a verified read ceiling."""
    from app.application.agent_orchestrator.task_models import task_from_run
    from app.db.models.agent import AgentTaskExecutionRecord
    from app.domain.task_lifecycle.control import SessionBook, remember
    from app.infrastructure.xiaox.receipt_projection import (
        stage_continuation_checkpoint,
        validate_synchronous_continuation_receipts,
    )

    store._reject_legacy_binding(parent)
    repository = store.repository
    queue = durable_queue(repository)
    current = copy.deepcopy(parent)
    metadata = current.metadata.setdefault("xiaox_runtime", {})
    # Conversation authorization can take a write lock in the same SQLite
    # database. Check it before the queue CAS and again in the claimed worker.
    store._validate_authority(current, metadata)
    with repository.transaction() as db:
        execution = db.get(AgentTaskExecutionRecord, parent.run_id)
        if released_route and (execution is None or model_route_recovery(current) != released_route):
            raise XiaoxBindingError("binding_conflict", "原模型回执或预算已变化")
        if execution is not None:
            task = task_from_run(parent)
            if (execution.user_id, str(execution.tenant_id or ""), execution.task_id) != (
                parent.user_id,
                task.tenant_id,
                task.task_id,
            ):
                raise XiaoxBindingError("owner_changed", "原执行队列不属于当前任务")
            book = SessionBook(db)
            control = book.get("agent", task.tenant_id, parent.run_id, strict=bool(released_route))
            if released_route:
                if (
                    execution.state != "unknown" or execution.last_error_code != "needs_verification"
                    or execution.lease_owner or execution.lease_expires_at or control.get("effects")
                    or not lock_queue_snapshot(db, parent.run_id, execution)
                    or not _latest_queued_turn(db, current)
                ):
                    raise XiaoxBindingError("binding_conflict", "原执行权、业务效果或会话已变化")
                now = utc_now_iso()
                remember(control, at=now, source="unknown", target="failed", code="original_not_executed",
                         actor="xiaox_receipt_reconciliation")
                book.put("agent", task.tenant_id, parent.run_id, control)
                execution.state, execution.last_error_code, execution.updated_at = "failed", "original_not_executed", now
                db.flush()
            if (
                execution.lease_owner
                or execution.lease_expires_at
                or execution.last_error_code == "needs_verification"
                or control.get("effects")
            ):
                raise XiaoxBindingError("reconciliation_required", "原执行权或业务效果尚未核对")
            if not execution_requeue_allowed(str(execution.state), retryable=True):
                raise XiaoxBindingError("binding_conflict", "原任务仍有执行权或已经结束")
            if not lock_queue_snapshot(db, parent.run_id, execution):
                raise XiaoxBindingError("binding_conflict", "任务执行权已变化")
        read_resume = None
        if current.status == "blocked":
            from app.infrastructure.xiaox.model_checkpoint import settled_model_checkpoint

            result = current.final_output.get("xiaox_result") or {}
            if result.get("pending_model_checkpoint"):
                rows = [{"call_id": key, **row} for key, row in metadata.get("calls", {}).items()]
                if not model_checkpoint or not settled_model_checkpoint(
                    current, rows, model_checkpoint
                ):
                    raise XiaoxBindingError("reconciliation_required", "原检查点尚无已核验响应")
            elif not released_route and result.get("retryable") is not True:
                from app.application.agent_runtime.goal_verification_task import blocked_review
                from app.infrastructure.xiaox.read_recovery import resume_read_stop

                if mutation is not None and not receipt_continuation and not model_checkpoint and execution is not None:
                    read_resume = ("blocked" if blocked_review(current, result)
                                   else resume_read_stop(current, metadata, result))
                if not read_resume:
                    raise XiaoxBindingError("run_inactive", "原任务尚不满足安全续跑条件")
            # Explicit new request admission and the durable queue claim share
            # this CAS. Preserve all original goals, receipts and budget use;
            # existing pause/cancel, parent controls and unknown-effect guards
            # still apply below before the transaction can commit.
            if released_route:
                from app.infrastructure.xiaox.receipt_projection import project_released_model

                if project_released_model(current) is None:
                    raise XiaoxBindingError("binding_conflict", "原模型请求或预算已变化")
            else:
                current.status = "running"
                current.error = ""
                current.add_event("run.resumed", "按用户新请求继续原 Xiaox 任务")
        store._validate_control(current)
        pending = parent.metadata.get("_xiaox_queued_request") or {}
        if metadata.get("coordinator_active"):
            raise XiaoxBindingError("binding_conflict", "原任务已有待执行或活动的运行请求")
        if pending.get("state") == "queued":
            turn = bound_queue_turn(current, pending.get("request_key"))
            if (
                metadata.get("close_reason") != "paused"
                or metadata.get("generation", 0) != pending.get("generation")
                or not turn or runtime_request_key(turn, current.user_id) in current.metadata["runtime_requests"]
            ):
                raise XiaoxBindingError("binding_conflict", "原排队请求尚未安全结束")
            # A pause before worker admission has no runtime turn to reconcile.
            # Settle that request; the explicit resume receives its own identity.
            current.metadata["runtime_requests"][pending["request_key"]].update(
                state="returned",
                returned_at=utc_now_iso(),
                result={
                    **base_runtime_result(current.run_id),
                    "execution_state": "paused",
                    "exit_status": "paused",
                    "resume_required": True,
                },
            )
        if queue_effects_open(metadata):
            raise XiaoxBindingError("reconciliation_required", "原任务结果尚未确定，不能重放")
        expected, first_admission = parent, False
        if canonicalize("agent", parent.status) == "running":
            first_admission = stage_continuation_checkpoint(db, queue, current, execution)
        if first_admission or receipt_continuation or read_resume:
            # Parent queue -> child queue/run -> parent run. Existing and first
            # queues must both settle exact original effects before admitting
            # another decision turn; a final parent CAS rolls all changes back.
            validate_synchronous_continuation_receipts(db, parent, first_admission=first_admission)
            if read_resume == "blocked":
                if execution.state != "blocked":
                    raise XiaoxBindingError("binding_conflict", "原任务队列与停止原因不一致")
                return parent  # No admission, mutation, new lease or budget replenishment.
        if canonicalize("agent", parent.status) == "running":
            if not repository.save_if_unchanged_in_session(db, current, parent):
                raise XiaoxBindingError("binding_conflict", "原任务状态已变化，请重新读取")
            expected = copy.deepcopy(current)
            # Commands share this run fence. Recheck after acquiring it, while
            # the original parent still supplies its resumable control state.
            store._validate_control(parent)
        if not released_route:
            assert mutation is not None
            mutation(current, metadata)
            if read_resume:
                request = current.metadata.get("_xiaox_queued_request") or {}
                if (request.get("answer_to_waiting_input") is not True or request.get("state") != "queued"
                        or request.get("request_key") == pending.get("request_key")):
                    raise XiaoxBindingError("run_inactive", "读取续办需要原会话的新请求")
        if not repository.save_if_unchanged_in_session(
            db, current, expected, allow_verified_xiaox_recovery=bool(released_route),
            require_uncontrolled=bool(released_route),
        ):
            raise XiaoxBindingError("binding_conflict", "原任务状态已变化，请重新读取")
        if not first_admission:
            queue.enqueue_in_session(db, current, requested_by=current.user_id, retryable=True)
    return current


class _ClaimedRuntimeRepository(SQLAlchemyAgentRunRepository):
    """Fence every runtime write, including CAS, with the existing queue lease."""

    def __init__(self, repository: SQLAlchemyAgentRunRepository, execution: AgentTaskExecution, owner: str):
        super().__init__(session_factory=repository._session_factory, auto_create=repository.allows_schema_setup)
        self._execution = copy.deepcopy(execution)
        self._owner = owner

    def _session_scope(self, *, read_only: bool = False):
        scope = super()._session_scope(read_only=read_only)
        return scope if read_only else claimed_write(scope, self._execution, self._owner)


def bind_worker_feedback_window(
    repository: SQLAlchemyAgentRunRepository,
    metadata: dict[str, Any],
    generation: int,
    host_attempt: int,
) -> None:
    """Only the worker holding the original SQL lease can promise to consume new input."""
    if isinstance(repository, _ClaimedRuntimeRepository):
        metadata["user_feedback_window"] = {
            "generation": generation,
            "host_attempt": host_attempt,
            "execution_count": repository._execution.execution_count,
            "lease_owner": repository._owner,
        }


def _execute_queued_runtime(
    repository: SQLAlchemyAgentRunRepository, execution: AgentTaskExecution, owner: str
) -> dict[str, Any]:
    """Consume one saved HTTP request; lease recovery cannot invent another turn."""
    from app.application.agent_runtime.gateway import _failure, run_runtime_task

    claimed = _ClaimedRuntimeRepository(repository, execution, owner)
    store = XiaoxBindingStore(claimed)
    if execution.recovery_count:
        recover_abandoned_goal_verification(store, execution.run_id, claimed=True)
    binding = store.get(execution.run_id)
    run = binding.run
    pending, worker_turn, saved = queue_worker_start(run, XiaoxBindingError, _failure)
    if worker_turn is None:
        assert saved is not None  # A terminal outer request always supplies its receipt.
        return copy.deepcopy(saved)
    if saved is not None:
        result = copy.deepcopy(saved)
    else:
        store._validate_authority(run, binding.metadata)
        store._validate_control(run)
        queue_worker_claim(run, pending, worker_turn, XiaoxBindingError)
        if run.metadata["runtime_requests"][pending["request_key"]].get("source") == "released_model_receipt":
            # A newer message can arrive while the requeued worker is waiting for a claim.
            native = binding.metadata
            original = native["model_requests"][native["released_model_attempt"]]
            with claimed.transaction() as db:
                if (
                    time.time() >= min(original["started_at"] + 120, native["expires_at"], native["execution_deadline_at"])
                    or run.metadata.get("delivery_receipts") or not _latest_queued_turn(db, run)
                ):
                    raise XiaoxBindingError("conversation_changed", "原模型回查窗口已结束或用户已进入下一轮")
        # Qualification may take several model round trips. Publish the real
        # lease before that wait, without admitting an SDK turn or a tool call.
        def report_claim(parent: AgentRun, current: dict[str, Any]) -> None:
            from app.application.agent_orchestrator.business_harness import harness_event_context

            requests = parent.metadata.get("runtime_requests") or {}
            outer = requests.get(pending["request_key"]) or {}
            queue_worker_claim(parent, pending, worker_turn, XiaoxBindingError, recheck=True)
            from app.node_role import company_platform_host
            from app.utils.deployment import is_desktop_mode

            parent.metadata["execution_target"] = (
                "cloud" if company_platform_host() else "desktop" if is_desktop_mode() else "host"
            )
            harness = harness_event_context(parent)
            if outer.get("turn_id"):
                harness["turn_id"] = outer["turn_id"]
            parent.add_event(
                "runtime.worker.claimed",
                "后台已接单，正在检查运行条件。",
                {"execution_count": execution.execution_count, "harness": harness},
            )

        store.update(run.run_id, report_claim)
        context = binding.context
        context["turn_id"] = worker_turn
        actions = run.metadata.get("runtime_allowed_actions")
        gate = None
        if run.metadata.get("runtime_gate_required"):
            from app.application.employee_runtime.agent import restore_xiaox_employee_gate

            restored, gate = restore_xiaox_employee_gate(
                str(context.get("employee_id") or ""),
                context,
                input_data=copy.deepcopy(run.metadata.get("_xiaox_input_data")),
            )
            if sorted(restored) != sorted(actions or []):
                raise XiaoxBindingError("owner_changed", "原员工能力范围已变化")
        try:
            result = run_runtime_task(
                run_id=run.run_id,
                task=pending["task"],
                system_prompt=run.metadata["_xiaox_system_prompt"],
                runtime_context=context,
                history=copy.deepcopy(pending.get("history")),
                input_data=copy.deepcopy(pending.get("input_data")),
                completion_mode=run.metadata["runtime_completion_mode"],
                allowed_actions=actions,
                gate=gate,
                answer_to_waiting_input=pending.get("answer_to_waiting_input", False),
                _repository=claimed,
            )
        except asyncio.CancelledError:
            interrupted = interrupted_queue_result(
                store.get(run.run_id).run, pending["request_key"]
            )
            if interrupted is None:
                raise
            result = interrupted

    def finish(parent: AgentRun, current: dict[str, Any]) -> None:
        from app.infrastructure.xiaox.model_checkpoint import pending_model_checkpoint

        def rows():
            return ({"call_id": key, **row} for key, row in current.get("calls", {}).items())

        status = queue_worker_finish(
            parent, pending, worker_turn, result, XiaoxBindingError,
            lambda: pending_model_checkpoint(parent, list(rows())),
            lambda: bool(current.get("calls")) and all(receipt_verified(row) for row in rows()),
            withhold_runtime_output,
        )
        _return_queue_result(parent, pending["request_key"], result)
        if status:
            parent.status = status
            parent.final_output["xiaox_result"] = copy.deepcopy(result)

    store.update(run.run_id, finish)
    return result


from app.infrastructure.xiaox.transport import execute_queued_runtime  # noqa: F401
