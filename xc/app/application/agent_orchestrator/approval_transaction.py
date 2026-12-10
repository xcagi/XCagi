"""Commit approval consumption, run state and dispatch as one durable operation."""

import copy
import json
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.agent_orchestrator.approval_grant import (
    _EVIDENCE_KEY,
    ApprovalGrantError,
    ApprovalGrantStorageError,
    ManualApprovalRequired,
    _consume_validated_approval,
    _params_hash,
    approval_receipt_claims,
    latest_wait_event,
    validate_approval_grant,
    waiting_step,
)
from app.application.agent_orchestrator.run_models import (
    AgentRun,
    AgentStep,
    agent_run_from_dict,
    utc_now_iso,
)
from app.application.agent_orchestrator.run_repository import InMemoryAgentRunRepository
from app.application.agent_orchestrator.run_sql_repository import (
    SQLAlchemyAgentRunRepository,
)
from app.application.agent_orchestrator.session_renewal import renew_approval_session
from app.application.agent_orchestrator.task_background import apply_approved_step
from app.application.agent_orchestrator.task_execution_repository import (
    InMemoryTaskExecutionRepository,
)
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.worker_repository import (
    TaskStorageMismatch,
    execution_queue_for_runs,
)
from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord
from app.db.models.agent_approval import AgentApprovalConsumption
from app.domain.task_lifecycle.adapters import (
    AGENT_TERMINAL_STATES,
    LEASED_STATES,
    LegacyTransitionError,
    execution_requeue_allowed,
)
from app.domain.task_lifecycle.control import (
    SessionBook,
    TaskLifecycleError,
    approval_actor_allowed,
)


def _legacy_tail_metadata(run: AgentRun) -> dict[str, Any] | None:
    plan = run.metadata.get("plan") or {}
    metadata = plan.get("metadata") or {}
    return metadata if "legacy_elt_tail_recheck" in metadata else None


def _legacy_tail_matches(
    runs: SQLAlchemyAgentRunRepository,
    run: AgentRun,
    step: AgentStep,
    approved_by: str,
    context: dict[str, Any],
) -> bool:
    metadata = _legacy_tail_metadata(run)
    if metadata is None:
        return True

    from app.application.agent_orchestrator.task_context import task_context_of
    from app.application.elt.batch_continuation import (
        BatchContinuationBlocked,
        build_legacy_batch_continuation,
    )

    parent_id = metadata.get("continued_from_run_id")
    task = task_context_of(run)
    if (
        metadata.get("legacy_elt_tail_recheck") is not True
        or metadata.get("source") != "elt_batch_continuation"
        or not isinstance(parent_id, str)
        or not parent_id
        or task.get("parent_run_id") != parent_id
        or approved_by != run.user_id
    ):
        return False
    parent = runs.get(parent_id)
    if parent is None or parent.user_id != run.user_id:
        return False
    try:
        verified = build_legacy_batch_continuation(parent, context)
    except BatchContinuationBlocked:
        return False
    if verified is None:
        return False
    expected, lineage = verified
    node = expected.nodes[0]
    return (
        expected.plan_id == run.plan_id
        and (step.node_id, step.tool_id, step.action, step.params)
        == (node.node_id, node.tool_id, node.action, node.params)
        and (task.get("task_id"), task.get("root_run_id"), task.get("attempt"))
        == (lineage["task_id"], lineage["root_run_id"], lineage["task_attempt"])
    )


def reserve_approval_queue(db: Session, execution: AgentTaskExecutionRecord | None) -> bool:
    """Keep the observed, unclaimed execution stable until the approval transaction commits."""
    if execution is None:
        return True
    if (
        execution.state in LEASED_STATES
        or execution.lease_owner
        or execution.lease_expires_at
        or not execution_requeue_allowed(execution.state)
    ):
        return False
    return (
        db.query(AgentTaskExecutionRecord)
        .filter_by(
            run_id=execution.run_id,
            task_id=execution.task_id,
            tenant_id=execution.tenant_id,
            user_id=execution.user_id,
            state=execution.state,
            updated_at=execution.updated_at,
            execution_count=execution.execution_count,
            lease_owner=execution.lease_owner,
            lease_expires_at=execution.lease_expires_at,
        )
        .update(
            {AgentTaskExecutionRecord.updated_at: AgentTaskExecutionRecord.updated_at},
            synchronize_session=False,
        )
        == 1
    )


def enqueue_claimed_workspace_approval(
    runs: SQLAlchemyAgentRunRepository,
    queue: SQLAlchemyTaskExecutionRepository,
    *,
    run: AgentRun,
    previous: AgentRun,
    step: AgentStep,
    approved_by: str,
    runtime_context: dict[str, Any],
) -> bool:
    """Atomically publish the already claimed Approval Workspace run to the host queue."""
    from app.db.models.approval import ApprovalRequest
    from app.db.session import get_db

    receipt = run.metadata["approval_receipt"]
    if not approved_by:
        return False
    with get_db() as db:
        tenant = str(runtime_context.get("tenant_id") or "")
        if not tenant.isdigit():
            return False
        approval = (
            db.query(ApprovalRequest)
            .filter_by(request_no=receipt["approval_request_id"], tenant_id=int(tenant))
            .one_or_none()
        )
        if approval is None or str(approval.status) not in {
            "pending",
            "in_progress",
            "approved",
        }:
            return False
        try:
            body = json.loads(approval.business_data or "{}")
        except (TypeError, ValueError):
            return False
        claim = body.get("agent_execution_claim") if isinstance(body, dict) else None
        if (
            not isinstance(claim, dict)
            or claim.get("agent_run_id") != run.run_id
            or claim.get("approved_step_id") not in {step.step_id, step.node_id}
            or "workflow_execution" in body
        ):
            return False

    if not _legacy_tail_matches(runs, run, step, approved_by, runtime_context):
        return False
    receipt.update(queue_approval="workspace_claim", params_sha256=_params_hash(step))
    apply_approved_step(run, step, approved_by=approved_by, runtime_context=runtime_context)
    from app.application.agent_orchestrator.elt_checkpoint_recovery import (
        ELT_CHECKPOINT_PROTOCOL,
    )

    run.metadata["dispatch"]["elt_checkpoint_protocol"] = ELT_CHECKPOINT_PROTOCOL
    return publish_workspace_approval(runs, queue, run, previous, requested_by=approved_by)


def publish_workspace_approval(
    runs: SQLAlchemyAgentRunRepository,
    queue: SQLAlchemyTaskExecutionRepository,
    run: AgentRun,
    previous: AgentRun,
    *,
    requested_by: str,
    priority: int = 100,
    cross_module_decision: tuple[str, str] | None = None,
) -> bool:
    """Release the original approved run and its queue in one host transaction."""
    from app.application.agent_orchestrator.task_execution_models import same_execution_run
    from app.application.agent_orchestrator.worker_repository import assert_shared_task_storage
    from app.db.models.agent import AgentTaskCommandRecord
    from app.domain.task_lifecycle.control import SessionBook

    assert_shared_task_storage(runs, queue)
    with runs.transaction() as db:
        current = db.get(AgentTaskExecutionRecord, run.run_id)
        if cross_module_decision is not None and (
            current is None or current.state != "waiting_approval"
        ):
            return False
        if current is not None and not same_execution_run(previous, current):
            return False
        if queue.expire_approval_if_due_in_session(db, current, SessionBook(db), utc_now_iso()):
            return False
        if not reserve_approval_queue(db, current):
            return False
        if (
            db.query(AgentTaskCommandRecord.command_id)
            .filter(
                AgentTaskCommandRecord.run_id == run.run_id,
                AgentTaskCommandRecord.status == "requested",
                AgentTaskCommandRecord.action.in_(("pause", "cancel")),
            )
            .first()
        ):
            return False
        if not runs.save_if_unchanged_in_session(db, run, previous):
            return False
        queue.enqueue_in_session(
            db, run, requested_by=requested_by, priority=priority, require_new=current is None
        )
        if cross_module_decision is not None:
            from app.application.workflow.approval_persistence import claim_agent_approval

            approved_by, step_id = cross_module_decision
            checkpoint = run.metadata["runtime_context"]["cross_module_checkpoint"]
            if not claim_agent_approval(
                run.metadata["approval_request_id"],
                agent_run_id=run.run_id,
                approved_step_id=step_id,
                approved_by=approved_by,
                session=db,
                cross_module_checkpoint=checkpoint,
            ):
                raise ApprovalGrantError("原审批已改变，无法提交队列")
    return True


def _validate_signed_approval(
    run: AgentRun,
    token: str,
    principal_id: str,
    lifecycle: dict[str, Any],
) -> dict[str, Any]:
    if not approval_actor_allowed(lifecycle, principal_id):
        raise ApprovalGrantError("无权审批该任务")
    if _legacy_tail_metadata(run) is not None:
        raise ApprovalGrantError("原导入续接需在审批工作台重新核对附件回执")
    return validate_approval_grant(token, run=run, principal_id=principal_id)


def _bind_continuation_session(
    run: AgentRun,
    principal_id: str,
    runtime_context: dict[str, Any],
    authenticated_binding: dict[str, Any] | None,
    authenticated_actor_binding: dict[str, Any] | None,
) -> None:
    if runtime_context.get("source") == "chat_approval_full_auto":
        context = run.metadata.get("runtime_context") or {}
        if (
            set(runtime_context) != {"source"}
            or run.user_id != principal_id
            or not authenticated_actor_binding
            or authenticated_actor_binding != context.get("_actor_authorization")
            or authenticated_binding != context.get("_mod_authorization")
        ):
            raise ManualApprovalRequired("自动续跑需要原账号和原登录会话，请在原任务中确认")
        return
    renew_approval_session(
        run,
        principal_id=principal_id,
        authenticated_binding=authenticated_binding,
        authenticated_actor_binding=authenticated_actor_binding,
    )


def _stage_automatic_continuation(run: AgentRun, claims: dict[str, Any], principal_id: str) -> None:
    from app.application.agent_orchestrator.run_repair import RunRepair
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial

    step = waiting_step(run)
    context = run.metadata.get("runtime_context") or {}
    event = latest_wait_event(run, step) if step is not None else None
    if (
        step is None
        or step.tool_id == "catalog_products_v1"
        or event is None
        or claims.get("waiting_event_id") != event.event_id
        or event.data.get("reason")
        or "idempotent" not in event.data
        or step.output.get("requires_user_decision")
        or actor_tool_denial(step.tool_id, step.action, context, step.params) is not None
        or RunRepair.auto_execution_decision(step, context, waiting_continuation=True, preview=True)
        is None
    ):
        raise ManualApprovalRequired("此步骤需要你在原任务中确认")
    binding = {
        key: claims[key]
        for key in ("step_id", "tool_id", "action", "jti", "exp", "waiting_event_id")
    }
    binding.update(approval_receipt_claims(run, step, claims=claims))
    step.status, run.status, run.error = "pending", "queued", ""
    run.metadata["dispatch"] = {
        "state": "queued",
        "queued_at": utc_now_iso(),
        "requested_by": principal_id,
        "automatic_continuation": binding,
    }
    run.add_event(
        "task.queued",
        "已提交自动续跑，执行前将复核本步骤权限",
        {
            "step_id": step.step_id,
            "grant_id": claims["jti"],
            "requested_by": principal_id,
            "source": "chat_approval_full_auto",
        },
    )


def _apply_signed_approval(
    run: AgentRun,
    token: str,
    claims: dict[str, Any],
    principal_id: str,
    runtime_context: dict[str, Any],
) -> None:
    if runtime_context.get("source") == "chat_approval_full_auto":
        _stage_automatic_continuation(run, claims, principal_id)
        return
    if claims["tool_id"] == "catalog_products_v1":
        evidence = dict(run.metadata.get(_EVIDENCE_KEY) or {})
        step_id = str(claims["step_id"])
        if step_id in evidence and evidence[step_id] != token:
            raise ApprovalGrantError("目录审批原始凭据不可替换")
        evidence[step_id] = token
        run.metadata[_EVIDENCE_KEY] = evidence
    apply_approved_step(
        run,
        waiting_step(run),
        approved_by=principal_id,
        runtime_context=runtime_context,
        approval_claims=claims,
    )
    run.metadata["approval_receipt"] = {
        **run.metadata["approval_receipt"],
        "grant_id": str(claims["jti"]),
        "step_id": str(claims["step_id"]),
        "tool_id": str(claims["tool_id"]),
        "action": str(claims["action"]),
        "approved_by": principal_id,
        "params_sha256": str(claims["params_sha256"]),
    }


def _consume_and_enqueue(
    db: Session,
    runs: SQLAlchemyAgentRunRepository,
    queue: SQLAlchemyTaskExecutionRepository,
    run: AgentRun,
    *,
    token: str,
    claims: dict[str, Any],
    old_payload: str,
    require_new: bool,
    principal_id: str,
    runtime_context: dict[str, Any],
) -> None:
    db.add(
        AgentApprovalConsumption(
            jti=str(claims["jti"]),
            run_id=run.run_id,
            step_id=str(claims["step_id"]),
            consumed_at=utc_now_iso(),
        )
    )
    db.flush()
    # The payload comparison also protects SQLite, where FOR UPDATE is ignored.
    changed = (
        db.query(AgentRunRecord)
        .filter(
            AgentRunRecord.run_id == run.run_id,
            AgentRunRecord.payload_json == old_payload,
        )
        .update({AgentRunRecord.status: "queued"}, synchronize_session=False)
    )
    if changed != 1:
        raise ApprovalGrantError("审批任务已变化")
    if runtime_context.get("source") != "chat_approval_full_auto":
        from app.application.agent_orchestrator.registered_approval import (
            settle_registered_write_approval,
        )

        settle_registered_write_approval(db, run, principal_id)
    _apply_signed_approval(run, token, claims, principal_id, runtime_context)
    runs.save_in_session(db, run)
    queue.enqueue_in_session(db, run, requested_by=principal_id, require_new=require_new)


def approve_and_enqueue(
    runs: SQLAlchemyAgentRunRepository | InMemoryAgentRunRepository,
    queue: SQLAlchemyTaskExecutionRepository | InMemoryTaskExecutionRepository,
    *,
    run_id: str,
    token: str,
    principal_id: str,
    runtime_context: dict[str, Any],
    authenticated_binding: dict[str, Any] | None = None,
    authenticated_actor_binding: dict[str, Any] | None = None,
) -> AgentRun:
    if isinstance(runs, InMemoryAgentRunRepository):
        try:
            queue = execution_queue_for_runs(runs, execution_queue=queue)
        except TaskStorageMismatch as exc:
            raise ApprovalGrantStorageError("审批和任务队列必须使用同一存储") from exc
        with queue._lock, runs._lock:
            previous = runs.get(run_id)
            if previous is None:
                raise ApprovalGrantError("审批任务不存在")
            claims = _validate_signed_approval(
                previous, token, principal_id, queue.lifecycle(run_id)
            )
            if queue.expire_approval_if_due(run_id):
                raise ApprovalGrantError("审批已超时")
            run = copy.deepcopy(previous)
            _bind_continuation_session(
                run,
                principal_id,
                runtime_context,
                authenticated_binding,
                authenticated_actor_binding,
            )
            _apply_signed_approval(run, token, claims, principal_id, runtime_context)
            try:
                return runs._publish_queued(
                    run,
                    queue,
                    previous=previous,
                    consume_approval=lambda: _consume_validated_approval(claims, run_id=run_id),
                )
            except LegacyTransitionError as exc:
                raise ApprovalGrantError("当前执行状态不能审批入队") from exc

    if not isinstance(runs, SQLAlchemyAgentRunRepository) or not isinstance(
        queue, SQLAlchemyTaskExecutionRepository
    ):
        raise ApprovalGrantStorageError("持久化审批需要持久化队列")
    jti = ""
    try:
        with runs.transaction() as db:
            with queue.transaction(read_only=True) as queue_db:
                if db.get_bind() is not queue_db.get_bind():
                    raise ApprovalGrantStorageError("审批和任务队列必须使用同一数据库")
            execution = db.get(AgentTaskExecutionRecord, run_id, with_for_update=True)
            # Expiry can hold this run while it waits for our queue lock.
            record = (
                db.query(AgentRunRecord)
                .filter_by(run_id=run_id)
                .with_for_update(nowait=True)
                .one_or_none()
            )
            if record is None:
                raise ApprovalGrantError("审批任务不存在")
            if execution is not None and execution.state in AGENT_TERMINAL_STATES:
                raise ApprovalGrantError("任务已结束，不能审批通过后执行")
            # SQLite ignores FOR UPDATE. Fence the queue before reading its approver.
            if not reserve_approval_queue(db, execution):
                raise ApprovalGrantError("当前执行状态不能审批入队")
            book = SessionBook(db)
            tenant = str(execution.tenant_id or "") if execution is not None else ""
            body = book.get("agent", tenant, run_id, strict=True)
            old_payload = record.payload_json
            run = agent_run_from_dict(json.loads(old_payload))
            claims = _validate_signed_approval(run, token, principal_id, body)
            if not queue.expire_approval_if_due_in_session(db, execution, book, utc_now_iso()):
                jti = str(claims["jti"])
                _bind_continuation_session(
                    run,
                    principal_id,
                    runtime_context,
                    authenticated_binding,
                    authenticated_actor_binding,
                )
                _consume_and_enqueue(
                    db,
                    runs,
                    queue,
                    run,
                    token=token,
                    claims=claims,
                    old_payload=old_payload,
                    require_new=execution is None,
                    principal_id=principal_id,
                    runtime_context=runtime_context,
                )
                return run
        # Commit the original queue and run expiry before signalling a late decision.
        raise ApprovalGrantError("审批已超时")
    except TaskLifecycleError as exc:
        raise ApprovalGrantError("当前执行状态不能审批入队") from exc
    except IntegrityError as exc:
        # Only an existing consumption proves replay; unrelated constraints are
        # storage failures. The enclosing scope has already rolled everything back.
        try:
            with runs.transaction(read_only=True) as db:
                if jti and db.get(AgentApprovalConsumption, jti) is not None:
                    raise ApprovalGrantError("审批已使用") from exc
        except SQLAlchemyError as storage_exc:
            raise ApprovalGrantStorageError("审批存储暂时不可用，请稍后重试") from storage_exc
        raise ApprovalGrantStorageError("审批存储暂时不可用，请稍后重试") from exc
    except SQLAlchemyError as exc:
        raise ApprovalGrantStorageError("审批存储暂时不可用，请稍后重试") from exc
