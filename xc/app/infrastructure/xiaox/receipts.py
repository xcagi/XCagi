"""Read original scoped business receipts; never dispatch or replay an action."""

from __future__ import annotations

import copy
import hashlib
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from typing import Any

from xcagi_core import (
    child_call_projection,
    child_completion,
    child_effects,
    latest_by_step,
    receipt_attempts,
    receipt_disposition,
    receipt_http_failure,
    receipt_identity_matches,
    receipt_index,
    receipt_snapshot_matches,
    record_receipt_file,
    registered_children,
    rejection_history,
    verified_receipt_step,
)
from xcagi_core import child_cost_units as _child_cost_units

from app.application.agent_orchestrator import run_lifecycle
from app.application.agent_orchestrator.run_model_support import read_result_history
from app.application.agent_orchestrator.run_models import (
    AgentArtifact,
    AgentRun,
    tool_call_from_dict,
)
from app.application.agent_orchestrator.task_models import mod_id_of_run, tenant_id_of_run
from app.application.agent_orchestrator.tool_permission import redact
from app.domain.task_lifecycle.action_feedback import recovery_choices, worker_failure
from app.domain.task_lifecycle.agent_runtime_results import (
    ACTIVE_STATES,
    model_unsettled,
    receipt_state,
    verified_receipt_artifacts,
)
from app.domain.task_lifecycle.results import (
    StepOutputs,
    execution_result_envelopes,
    execution_result_proven_not_executed,
    verification_supports_owned_screen_completion,
    verification_supports_surface_completion,
)
from app.domain.task_lifecycle.runtime_read_failures import ordered_call_ids as _ordered_ids, read_diagnostic
from app.infrastructure.xiaox.binding import (
    XiaoxBinding,
    XiaoxBindingError,
    XiaoxBindingStore,
    canonical_digest,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS


def project_child_calls(run: AgentRun, rows: list[dict[str, Any]]) -> None:
    """Display child receipts while retaining their original verification owner."""
    known = {call.call_id: i for i, call in enumerate(run.tool_calls)}
    # The child owns verification. Only exact legacy provenance suppresses a rename.
    legacy = {
        (c.call_id, c.metadata.get("child_run_id"), c.metadata.get("child_call_id"))
        for c in run.tool_calls if (c.metadata or {}).get("source") == "codex_child_receipt"
    }
    for row in rows:
        child_id = str(row.get("child_run_id") or "")
        receipt = row.get("receipt")
        if not child_id or not isinstance(receipt, dict):
            continue
        for raw in receipt.get("tool_calls") or []:
            if not isinstance(raw, dict) or not raw.get("call_id"):
                continue
            suffix = hashlib.sha256(f"{child_id}:{raw['call_id']}".encode()).hexdigest()[:40]
            projection_id = "xiaox_" + suffix
            if ("codex_" + suffix, child_id, raw["call_id"]) in legacy:
                continue
            index = known.get(projection_id)
            metadata = child_call_projection(raw, child_id, run.tool_calls[index] if index is not None else None)
            if metadata is None:
                continue
            payload = copy.deepcopy({**raw, "call_id": projection_id, "metadata": metadata})
            projected = tool_call_from_dict(payload)
            if index is None:
                known[projection_id] = len(run.tool_calls)
                run.tool_calls.append(projected)
            else:
                run.tool_calls[index] = projected


def resume_error(
    store: XiaoxBindingStore, binding: XiaoxBinding, rows: list[dict[str, Any]]
) -> str:
    if error := run_lifecycle.continuation_conversation_error(binding.run, binding.context):
        return error
    original_metadata = binding.metadata
    if model_unsettled(original_metadata):
        return "原模型请求或计量结果尚待核对，禁止自动恢复"
    for row in rows:
        state = receipt_state(row)
        if state == "unknown":
            return "业务结果尚未确定，禁止恢复模型执行或重放工具"
        child_id = str(row.get("child_run_id") or "")
        child = store.repository.get(child_id) if child_id else None
        if child is not None and child.status in {"failed", "blocked"}:
            original = original_metadata.get("calls", {}).get(str(row.get("call_id")))
            no_effect = failed_execution_receipt(child)
            if (
                no_effect is not None
                and not run_lifecycle.requires_retry_reconciliation(child)
                and state == "failed"
                and row["receipt"].get("execution") == no_effect
                and isinstance(original, dict)
                and receipt_identity_matches(row, original, strict=True)
                and read_call_receipt(store, binding, original) == row["receipt"]
            ):
                # Original rejection proves no write; continue without replaying this child.
                continue
            # Never retry a child here; still enforce the continuation guard first.
            if error := run_lifecycle.safe_continuation_error(child):
                return error
    return ""


def _same_owner(child: AgentRun, parent: AgentRun) -> bool:
    return (
        child.user_id == parent.user_id
        and tenant_id_of_run(child) == tenant_id_of_run(parent)
        and mod_id_of_run(child) == mod_id_of_run(parent)
    )


def _safe_output(value: Any) -> Any:
    return redact(value, omit_private=True)


def _unknown(call: dict[str, Any], *, claimed: bool = False) -> dict[str, Any]:
    base = {"success": False, "verified": False, "task_id": call["child_task_id"], "retryable": False}
    if claimed:
        return {**base, "status": "claimed", "run_id": "", "in_progress": True,
                "message": "原调用正在登记业务任务，请读取原调用状态"}
    return {
        **base, "status": "unknown", "outcome": "unknown",
        "run_id": call.get("child_run_id", ""), "reconciliation_required": True,
        "message": "原业务调用结果尚未确定；请核对原任务，不可重新提交相同操作",
    }


def _verified_step(run: AgentRun, step: Any, record: Any, *, latest: bool = False) -> bool:
    """A successful step needs its independently persisted matching tool call."""
    from app.application.agent_orchestrator import result_verification as checks

    if step is None or record is None:
        return False
    # A parked attempt may precede the final one. Its verification still belongs to the latest.
    current = record if latest else checks.latest_step_call(run, step)
    output = checks._verified_output_for_call(run, step, current)
    return verified_receipt_step(
        step, record, output, execution_result_envelopes(output), StepOutputs, latest,
    )


def _pending_step(run: AgentRun, step: Any, record: Any) -> bool:
    """An acknowledged effect can wait while its host is parked for readback."""
    from app.application.agent_orchestrator.result_verification import pending_execution_receipt

    if run.status != "blocked" or step is None or record is None:
        return False
    if step.status != "completed" or record.status != "completed" or not pending_execution_receipt(record.output):
        return False
    status = (record.metadata.get("verification") or {}).get("status")
    if status not in {"pending", "inconclusive", "verified"}:
        return False
    pending = (run.metadata.get("recovery") or {}).get("state") == "result_pending"
    if not (pending or _verified_step(run, step, record)) or receipt_http_failure(record.output, StepOutputs):
        return False
    return _bound_call(run, step, record)


def _bound_call(run: AgentRun, step: Any, record: Any) -> bool:
    from app.application.agent_orchestrator.result_verification import _binding_valid

    try:
        return _binding_valid(
            run, step, record, run.metadata.get("runtime_context") or {},
            record.metadata.get("verification_contract"),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _failed_execution_receipt(child: Any, step: Any, record: Any) -> dict[str, Any] | None:
    """Project only the bound, frozen original rejection; never infer from failure."""
    if (
        record is None
        or child.status != "failed"
        # Later attempts are not this frozen receipt; a new rejection cannot hide earlier effects.
        or len(child.tool_calls) != 1
        or bool(child.artifacts)
        or step.status != "failed"
        or record.status != "failed"
        or not execution_result_proven_not_executed(record.output)
        or not _bound_call(child, step, record)
    ):
        return None
    execution = record.output["execution"]
    return {key: execution[key] for key in ("outcome", "committed", "effect") if key in execution}


def _attest_attempt(child, step, record, report):
    from app.application.agent_orchestrator.result_verification import _accepted_report_valid

    verify = _accepted_report_valid if report else _bound_call
    return verify(child, replace(step, params=record.params, output=record.output), record)


def failed_execution_receipt(child: AgentRun) -> dict[str, Any] | None:
    """A revised failure is effect-free only when every original write proves it."""
    return _failure_proof(child, {})


def _failure_proof(
    child: AgentRun, settled: dict[str, str], *, steps: dict[str, Any] | None = None, compensations: list[Any] | None = None
) -> dict[str, Any] | None:
    if len(child.steps) == len(child.tool_calls) == 1:
        return _failed_execution_receipt(child, child.steps[0], child.tool_calls[0])
    from app.application.agent_orchestrator.compensation import registered_compensation_steps

    revised = (child.metadata.get("plan_revision") or {}).get("version")
    if child.status != "failed" or not child.tool_calls:
        return None
    if not revised and not (registered_compensation_steps(child) if compensations is None else compensations):
        return None
    if run_lifecycle.requires_retry_reconciliation(child):
        return None
    if steps is None:
        steps = latest_by_step(child.steps)
    calls = {record.call_id: record for record in child.tool_calls}
    if len(steps) != len(child.steps) or len(calls) != len(child.tool_calls):
        return None
    from app.application.agent_orchestrator.result_verification import _accepted_report_valid

    # Only the uniquely indexed original attempts may share a verdict.
    if not rejection_history(
        steps, calls, child, settled, StepOutputs,
        (_attest_attempt, execution_result_proven_not_executed, _accepted_report_valid),
    ):
        return None
    return {"outcome": "not_executed", "committed": False, "effect": "none"}


def _failed_step_detail(child: Any) -> str:
    """Return the concrete tool error so the next turn can repair the plan."""
    for step in getattr(child, "steps", None) or []:
        output = getattr(step, "output", None)
        if not isinstance(output, dict):
            continue
        if (getattr(step, "tool_id", None), getattr(step, "action", None)) in {
            ("market", "overview"), ("market", "operations_health"),
            ("delivery", "overview"), ("tasks", "query"),
        } and output.get("success") is False:
            code = output.get("error_code")
            if code in {"platform_read_timeout", "platform_read_unavailable", "platform_read_invalid_receipt",
                        "platform_read_permission_denied", "task_read_not_authorized", "task_read_unavailable"}:
                return f"{step.tool_id}.{step.action} [{code}] {output.get('message') or '查询未完成'}"
        payload = output.get("data")
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            continue
        for row in result.get("outputs") or []:
            inner = row.get("output") if isinstance(row, dict) else None
            if isinstance(inner, dict) and inner.get("error"):
                return str(inner["error"])
    return ""


def read_call_receipt(
    store: XiaoxBindingStore,
    binding: XiaoxBinding,
    call: dict[str, Any],
    *,
    read_child: Callable[[str], AgentRun | None] | None = None,
) -> dict[str, Any]:
    """Read business truth, never turn completion or MCP transport success."""
    store._validate_goal(binding.run, binding.run.metadata["xiaox_runtime"])
    result = _observe_call(store, binding, call, read_child)
    return result(store.repository.get) if callable(result) else result


def _observe_call(store, binding, call, read_child) -> dict[str, Any] | Callable[..., dict[str, Any]]:
    metadata = binding.run.metadata["xiaox_runtime"]
    if (call.get("tool_id"), call.get("action")) == ("xcmax_workflow", "execute"):
        return {**_unknown(call), "error_code": "retired_runtime_contract"}
    child_run_id = str(call.get("child_run_id") or "")
    # Lost ACKs and independent authorization checks always use live SQL.
    child = (read_child or store.repository.get)(child_run_id) if child_run_id else None
    if not child_run_id:
        task = store.repository.get_task(
            user_id=binding.run.user_id,
            task_id=call["child_task_id"],
            tenant_id=tenant_id_of_run(binding.run),
        )
        if task is not None:
            # A lost ACK may adopt only the original admission, not a later attempt's proof.
            if task.attempt != 1 or task.run_count != 1:
                return _unknown(call)
            child = store.repository.get(task.active_run_id)
    if child is None:
        claimed = (
            not child_run_id
            and call.get("state") == "claimed"
            and call.get("generation") == metadata.get("generation")
            and metadata.get("coordinator_active")
            and not metadata.get("revoked")
            and float(metadata.get("expires_at", 0)) > time.time()
        )
        return _unknown(call, claimed=claimed)
    context = child.metadata.get("runtime_context") or {}
    if (
        not _same_owner(child, binding.run)
        or context.get("parent_run_id") != binding.run_id
        or (child.metadata.get("task_context") or {}).get("task_id") != call["child_task_id"]
    ):
        raise XiaoxBindingError("owner_changed", "业务回执不属于当前运行范围")
    # Contract matching itself reads the original revision. Until it can be
    # checked, expose only the existing call identity and adopt no new child.
    def unreadable() -> dict[str, Any]:
        return {**_unknown(call), "error_code": "child_history_unreadable", "failure_stage": "receipt_readback"}

    history = read_result_history(child, require_plan=True)
    if history is None:
        # Duplicate IDs break graph indexing, but two readable nodes already
        # contradict the frozen single action when no revision was admitted.
        from xcagi_core import readable_plan

        plan = child.metadata.get("plan")
        nodes = plan.get("nodes") if isinstance(plan, dict) else None
        if (
            child.metadata.get("plan_revision", {}) == {}
            and isinstance(nodes, list) and len(nodes) > 1
            and all(readable_plan({**plan, "nodes": [node]}, required=True) for node in nodes)
        ):
            raise XiaoxBindingError("evidence_mismatch", "业务任务已偏离原调用动作")
        return unreadable()
    if child.metadata.get("subtask_contract"):
        from app.application.agent_orchestrator.subtask_contracts import validate_subtask_binding

        try:
            validate_subtask_binding(child, binding.run, current_goal=False)
        except ValueError as exc:
            raise XiaoxBindingError("evidence_mismatch", "原子任务合同与回执不一致") from exc
    total_cost = _child_cost_units(child)
    if total_cost is None:
        return {**unreadable(), "message": "子任务费用记录无法核对，请查看原任务，不可重复提交"}
    from app.application.agent_orchestrator.compensation import registered_compensation_steps
    from app.application.agent_orchestrator.result_verification import (
        _verified_effect_for_call,
        summarize_verification,
        verification_supports_preview_observation,
    )
    from app.application.agent_orchestrator.trace_payloads import project_call_receipts

    verification = summarize_verification(child)
    settled: dict[str, str] = {}
    steps = latest_by_step(child.steps)
    compensations = registered_compensation_steps(child)
    execution = _failure_proof(child, settled, steps=steps, compensations=compensations)
    if child.status in ACTIVE_STATES:
        pending_calls, unverified_effect = set(), False  # The live worker still owns QC.
    else:
        pending_calls, unverified_effect = child_effects(
            child, steps, settled, StepOutputs,
            (_pending_step, _attest_attempt, execution_result_proven_not_executed),
        )
    unknown = (
        bool(child.metadata.get("non_retryable"))
        and (child.metadata.get("recovery") or {}).get("state") == "manual_reconciliation_required"
    )
    nodes = (child.metadata.get("plan") or {}).get("nodes") or []
    superseded, _ = history
    undo = {step.step_id for step in compensations}
    active = [step for step in child.steps if step.step_id not in superseded]
    planned_steps = [step for step in active if step.step_id not in undo]
    revision = child.metadata.get("plan_revision") or {}
    if revision.get("version", 0):
        from app.infrastructure.xiaox.plan_revisions import revised_receipt_matches

        if not revised_receipt_matches(child, call):
            raise XiaoxBindingError("evidence_mismatch", "修订图不能绑定原调用和当前步骤")
    else:
        if len(nodes) != 1 or len(planned_steps) != 1:
            raise XiaoxBindingError("evidence_mismatch", "业务任务已偏离原调用动作")
        node, step = nodes[0], planned_steps[0]
        if (
            canonical_digest({key: node.get(key) for key in ("tool_id", "action", "params")})
            != call["fingerprint"]
            or node.get("node_id") != step.node_id
            or node.get("tool_id") != step.tool_id
            or node.get("action") != step.action
            or canonical_digest(node.get("params")) != canonical_digest(step.params)
            or list(node.get("depends_on") or []) != step.depends_on
        ):
            raise XiaoxBindingError("evidence_mismatch", "业务任务已偏离原调用动作")
    latest = None if unknown or unverified_effect else receipt_attempts(child.steps, child.tool_calls, StepOutputs)

    def evidence(records):
        return {
            "run_id": child.run_id, "child_updated_at": child.updated_at,
            "ai_cost_units_total": total_cost, "verification": _safe_output(verification),
            "tool_calls": [_safe_output(record.to_dict()) for record in records],
            "call_receipts": project_call_receipts(child),
        }

    if latest is None:
        failure = worker_failure(child, call) if unknown else {}
        return {**_unknown(call), **failure, **evidence(child.tool_calls)}
    completed_steps = [step for step in active if step.status != "skipped"]
    verified = (
        child.status == "completed"
        and bool(completed_steps)
        and verification["accepted"]
        and child_completion(
            child.metadata,
            (_verified_step(child, step, latest.get(step.step_id), latest=True) for step in completed_steps),
            (_verified_effect_for_call(child, step, latest.get(step.step_id)) for step in compensations),
            planned_steps,
        )
    )
    if verified and child.metadata.get("subtask_contract"):
        from app.application.agent_orchestrator.run_audit_scope import (
            _independently_verified_child,
            _native_child_run,
        )
        from app.application.agent_orchestrator.subtask_contracts import (
            validate_run_contract_output,
        )

        readback_failure: dict[str, Any] = {}
        try:
            validate_run_contract_output(child)
            if _native_child_run(child) or not any(
                step.action.startswith("browser_") for step in completed_steps
            ):
                verified = _independently_verified_child(
                    copy.deepcopy(child),
                    store.repository.get,
                    contracted=True,
                    require_business_completion=False,
                    readback_failure=readback_failure,
                )
        except ValueError:
            verified = False
        if not verified and readback_failure.get("code") in {
            "result_read_permission_unavailable",
            "verification_credential_denied",
        }:
            # Losing observe permission cannot relabel the original effect; fail before snapshot.
            raise XiaoxBindingError(
                str(readback_failure["code"]),
                "当前授权不足，无法重新核验；原业务执行回执保持不变",
            )
    from app.application.agent_orchestrator.run_audit_scope import observe_result_manifest

    confirm = observe_result_manifest(child, store.repository.get)

    def finish(read_current):
        status = child.status
        if status == "blocked" and any(record.call_id in pending_calls for record in latest.values()):
            status = "running"
        result_manifest = confirm(read_current)
        from app.domain.autonomy.browser_policy import BROWSER_OBSERVATIONS

        status, reconciliation_required, verdict, default_message = receipt_disposition(
            status, status == "completed" and result_manifest["state"] == "unknown",
            verified, verification, completed_steps, latest,
            BROWSER_OBSERVATIONS if verified and child.metadata.get("subtask_contract") else None,
            (verification_supports_owned_screen_completion, verification_supports_surface_completion,
             verification_supports_preview_observation),
        )
        approval_card = None
        clarification = None
        if status == "waiting_user":
            from app.application.workflow.approval_card import build_approval_card_payload

            waiting = []
            for step in child.steps:
                if step.status != "waiting_user":
                    continue
                if (step.tool_id, step.action) != ("clarify", "ask"):
                    waiting.append(step)
                elif clarification is None:
                    clarification = {
                        **_safe_output(step.output), "run_id": child.run_id, "step_id": step.step_id,
                    }
            if waiting:
                approval_card = build_approval_card_payload(
                    action="approval_pending",
                    inner={
                        "run_id": child.run_id, "plan_id": child.plan_id, "intent": child.intent,
                        "blocking_nodes": [step.node_id for step in waiting],
                        "approval_required": True,
                        "approval_nodes": [
                            {
                                "step_id": step.step_id, "node_id": step.node_id,
                                "tool_id": step.tool_id, "action": step.action,
                                "params": _safe_output(step.params),
                            }
                            for step in waiting
                        ],
                        "todo": [s.description or f"{s.tool_id}.{s.action}" for s in waiting],
                        "reason": "原任务的冻结业务操作需要用户审批",
                    },
                )
        message = str(child.error or default_message)
        if reconciliation_required:
            message = "原任务结果依赖缺少可核对回执，需先对账"
        elif execution is not None:
            message = _failed_step_detail(child) or message
        from app.application.agent_orchestrator.run_state_dimensions import run_state_dimensions

        recovery = {}
        if status in {"failed", "blocked"}:
            from app.application.agent_orchestrator.redecomposition import (
                build_redecomposition_context,
            )

            recovery = {"recovery": _safe_output(build_redecomposition_context(child))}
        from app.infrastructure.xiaox.plan_selection import selection_receipt

        diagnostic = worker_failure(child, call) if status == "failed" else {}
        if diagnostic:
            message = "任务派发失败，业务工具尚未启动"
        selection = selection_receipt(binding, child)
        details = {"candidate_selection": selection} if selection is not None else {}
        if revision.get("version", 0):
            details["plan_revision"] = {
                "version": revision["version"],
                "superseded_step_ids": revision.get("superseded_step_ids", []),
                "active_operations": [
                    {"node_id": item.node_id, "tool_id": item.tool_id, "action": item.action}
                    for item in planned_steps
                ],
            }
        result = {
            "state_dimensions": run_state_dimensions(child),
            **verdict,
            **recovery,
            **diagnostic,
            **details,
            "status": status,
            **evidence(latest.values()),
            "task_id": call["child_task_id"],
            "result_manifest": result_manifest,
            "pending_approval": approval_card is not None,
            "approval_card": approval_card,
            "needs_user_input": clarification is not None,
            "clarification": clarification,
            "retryable": False,
            "reconciliation_required": reconciliation_required,
            **({"definitive_failure": True} if status == "failed" and execution is not None else {}),
            **({"execution": execution} if execution is not None else {}),
            "message": message,
            "artifacts": [_safe_output(artifact.to_dict()) for artifact in child.artifacts],
        }

        if detail := read_diagnostic({**call, "state": status, "receipt": result}):
            result["read_diagnostic"] = detail
        return result

    return finish


def call_feedback(binding: XiaoxBinding, call_id: str) -> dict[str, Any]:
    """Give the existing SDK loop recovery choices from its original host receipt.

    This view grants no authority. Discovery and every proposed replacement
    still pass the ordinary live capability, budget and approval checks.
    """
    call = binding.call_snapshot(call_id)
    task = binding.run.metadata.get("task_context") or {}
    return {
        "parent_run_id": binding.run_id,
        "task_id": str(task.get("task_id") or binding.run_id),
        "turn_id": str(task.get("turn_id") or binding.context.get("turn_id") or ""),
        "call_id": call_id,
        "child_run_id": str(call.get("child_run_id") or ""),
        **recovery_choices(call),
    }


def action_parent(context: dict[str, Any]) -> tuple[XiaoxBindingStore, XiaoxBinding, Any] | None:
    """Resolve a child through host-owned SQL identity and the original call ledger."""
    if context.get("source") == "codex_runtime":
        raise PermissionError("原运行回执尚待迁移，不可绕过任务来源校验")
    if context.get("source") != "xiaox_runtime" or not context.get("parent_run_id"):
        return None
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    repository = get_agent_run_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        raise PermissionError("当前动作缺少原始持久任务登记")
    current = repository.get(str(context.get("run_id") or ""))
    parent = repository.get(str(context["parent_run_id"]))
    stored = (current.metadata.get("runtime_context") or {}) if current else {}
    if (
        current is None
        or parent is None
        or parent.metadata.get("runtime_type") != "xiaox"
        or not _same_owner(current, parent)
        or parent.user_id != str(context.get("user_id"))
        or str(tenant_id_of_run(parent)) != str(context.get("tenant_id"))
        or mod_id_of_run(current)
        != str(context.get("mod_id") or context.get("active_mod_id") or "")
        or stored.get("parent_run_id") != parent.run_id
        or any(
            stored.get(key) != context.get(key)
            for key in ("_actor_authorization", "_mod_authorization")
        )
    ):
        raise PermissionError("当前动作不属于原账号、租户与 Mod 任务")
    binding = XiaoxBinding(parent)
    metadata = parent.metadata["xiaox_runtime"]
    if metadata.get("goal_digest") != XiaoxBindingStore._validate_goal(parent, metadata):
        raise PermissionError("原任务目标绑定已变化")
    calls = (metadata.get("calls") or {}).values()
    if not any(
        call.get("child_run_id") == current.run_id
        and call.get("child_task_id") == (current.metadata.get("task_context") or {}).get("task_id")
        for call in calls
    ):
        raise PermissionError("当前动作没有原任务登记凭据")
    return XiaoxBindingStore(repository), binding, current


def browser_action_receipts(context: dict, tool_id: str) -> list[dict[str, Any]]:
    """Only verified prior actions may supply session generations or page evidence."""
    parent = action_parent(context)
    if parent is None:
        return []
    store, binding, current = parent
    records: dict[str, dict] = {}
    for identity, call in (binding.run.metadata["xiaox_runtime"].get("calls") or {}).items():
        child_id = str(call.get("child_run_id") or "")
        if call.get("tool_id") != tool_id or not child_id or child_id == current.run_id:
            continue
        if child_id in records:
            records[child_id]["call_ids"].append(identity)
            continue
        receipt = read_call_receipt(store, binding, call)
        if receipt.get("verified") is not True:
            continue
        child = store.repository.get(child_id)
        if child is None:
            raise PermissionError("已核验浏览器动作的原始任务不可用")
        step = child.steps[0]
        record = next(
            record for record in reversed(child.tool_calls) if record.step_id == step.step_id
        )
        records[child_id] = {
            "call_ids": [identity],
            "child": child,
            "step": step,
            "record": record,
            "created_at": call["created_at"],
        }
    return sorted(records.values(), key=lambda item: item["created_at"])


def read_action_artifact(file_path: str, context: dict[str, Any]) -> tuple[bytes, str] | None:
    """Open a verified prior child artifact through the same parent's durable calls."""
    match = re.fullmatch(
        r"/api/agent/runs/([A-Za-z0-9_-]{1,160})/artifacts/([A-Za-z0-9_-]{1,160})",
        file_path,
    )
    if match is None or not context.get("parent_run_id"):
        return None
    from app.application.agent_orchestrator.artifact_files import (
        artifact_path,
        read_verified_run_file,
    )
    from app.infrastructure.auth.agent_mod_scope import _bound_actor

    _bound_actor(context)
    parent = action_parent(context)
    if parent is None:
        return None
    store, binding, _current = parent
    calls = (binding.run.metadata["xiaox_runtime"].get("calls") or {}).values()
    source = next((call for call in calls if call.get("child_run_id") == match[1]), None)
    if source is None:
        raise PermissionError("产物来源不属于原任务的已登记动作")
    receipt = read_call_receipt(store, binding, source)
    if receipt.get("verified") is not True:
        raise PermissionError("原动作产物尚未核验，不可作为新动作输入")
    artifact = next(
        (row for row in receipt["artifacts"] if row.get("artifact_id") == match[2]), None
    )
    if artifact is None or artifact.get("uri") != file_path:
        raise PermissionError("产物引用与原动作回执不一致")
    return read_verified_run_file(match[1], artifact), artifact_path(match[1], match[2]).suffix


def attach_verified_child_artifacts(
    store: XiaoxBindingStore, run: AgentRun, rows: Iterable[dict[str, Any]]
) -> None:
    """Expose only the artifacts proven by the original owned child's receipt."""
    known = {(artifact.artifact_id, artifact.uri) for artifact in run.artifacts}
    seen: set[str] = set()
    for row in rows:
        child_id = str(row.get("child_run_id") or "")
        if not child_id or child_id in seen:
            continue
        seen.add(child_id)
        for draft in verified_receipt_artifacts([row], drafts=True):
            event_data = {"artifact_id": draft["artifact_id"], "child_run_id": child_id, "publication_status": "draft"}
            if not any(
                event.event_type == "artifact.attached"
                and all(event.data.get(k) == v for k, v in event_data.items())
                for event in run.events
            ):
                run.add_event("artifact.attached", "草稿已发布，待验收", event_data)
        proven = {
            (item["artifact_id"], item["uri"]): item["metadata"]["sha256"]
            for item in verified_receipt_artifacts([row])
            if (item["artifact_id"], item["uri"]) not in known
        }
        child = store.repository.get(child_id) if proven else None
        if child is None or not _same_owner(child, run):
            continue
        for artifact in child.artifacts:
            identity = (artifact.artifact_id, artifact.uri)
            if identity not in proven or artifact.metadata.get("sha256") != proven[identity]:
                continue
            copied = copy.deepcopy(artifact)
            copied.metadata = {**copied.metadata, "skip_dataset_ingest": True}
            run.artifacts.append(copied)
            del proven[identity]
            known.add(identity)
            run.metadata["artifact_count"] = len(run.artifacts)
            # The event wakes readers; only the current receipt proves availability.
            run.add_event("artifact.attached", "已核验中间成果可供下载",
                          {"artifact_id": artifact.artifact_id, "child_run_id": child_id})


def _artifact_calls(run):
    native = run.metadata.get("xiaox_runtime")
    calls = native.get("calls") if isinstance(native, dict) else None
    return calls.values() if isinstance(calls, dict) else ()


def released_descendant_artifacts(run: AgentRun, read_run: Any) -> list[dict[str, Any]]:
    """Project existing settled descendant file references, without another delivery gate."""
    from app.application.agent_orchestrator.artifact_files import manifest_artifact_record
    from app.domain.office_draft import DRAFT
    from app.domain.task_lifecycle.runtime_receipts import receipt_verified

    files: dict[tuple[str, str], dict[str, Any] | None] = {}
    for row in _artifact_calls(run):
        if not isinstance(row, dict) or not receipt_verified(row):
            continue
        manifest = (row.get("receipt") or {}).get("result_manifest") or {}
        root_id = row.get("child_run_id")
        if (
            not isinstance(manifest, dict) or not isinstance(root_id, str) or not root_id
            or manifest.get("root_run_id") != root_id
            or manifest.get("complete") is not True or manifest.get("state") != "completed"
            or manifest.get("conflicts") or manifest.get("user_id") != run.user_id
            or manifest.get("tenant_id") != tenant_id_of_run(run)
            or manifest.get("mod_id") != mod_id_of_run(run)
            or manifest.get("digest") != canonical_digest({
                key: value for key, value in manifest.items() if key != "digest"
            })
        ):
            continue
        records = manifest.get("sources") or []
        if not isinstance(records, list) or len(records) > 10000:
            continue
        sources = {source["run_id"]: source for source in records if isinstance(source, dict)
                   and isinstance(source.get("run_id"), str)}
        if len(sources) != len(records) or root_id not in sources:
            continue
        # Scope every recorded edge against the actual current run; no model URI
        # and no claimed child can join this tree without a registered parent edge.
        visited = set()
        pending = [(root_id, run, {root_id})]
        while pending:
            identity, parent, registered = pending.pop()
            if identity in visited:
                continue
            visited.add(identity)
            if identity not in registered:
                continue
            source = sources[identity]
            try:
                child = read_run(identity)
            except RECOVERABLE_ERRORS:
                continue
            if (
                not source or child is None or child.run_id != identity or not _same_owner(child, run)
                or child.status != "completed" or source.get("execution_status") != "completed"
                or source.get("parent_run_id") != parent.run_id
                or (child.metadata.get("runtime_context") or {}).get("parent_run_id") != parent.run_id
                or source.get("version") != child.updated_at
            ):
                continue
            if identity != root_id and identity.isascii():
                references = source.get("artifacts")
                for reference in references if isinstance(references, list) else []:
                    if isinstance(reference, dict):
                        artifact = manifest_artifact_record(source, reference, child)
                        if artifact is not None:
                            record_receipt_file(files, identity, artifact, DRAFT, None)
            descendants = source.get("children") or []
            if isinstance(descendants, list) and descendants:
                registered = set(registered_children(child.metadata))
                pending.extend((descendant, child, registered) for descendant in descendants
                               if isinstance(descendant, str) and descendant in sources)
    return [item for item in files.values() if item is not None]


def intermediate_artifacts(run: AgentRun, read_run: Any) -> list[dict[str, Any]]:
    """Read current scoped child receipts, independent of parent completion."""
    return [item for item, _, _ in intermediate_artifact_records(run, read_run)]


def published_drafts(
    run: AgentRun, read_run: Any, *, source_key: str | None = None
) -> list[dict[str, Any]]:
    key = source_key or run.metadata.get("runtime_current_request_key")
    records = intermediate_artifact_records(run, read_run, drafts=True, source_key=key)
    return [item for item, _, _ in records] if key else []


def intermediate_artifact_records(
    run: AgentRun,
    read_run: Any,
    *,
    version: dict[str, str] | None = None,
    drafts: bool = False,
    source_key: str | None = None,
    locked_db: Any = None,
    credential_current: bool | None = None,
) -> Iterator[tuple[dict[str, Any], AgentRun, AgentArtifact]]:
    """Resolve the current released projection and its owned SQL file record together."""
    from app.infrastructure.xiaox.office_drafts import draft_readable

    children: dict[str, AgentRun | None] = {}
    for item in verified_receipt_artifacts(list(_artifact_calls(run)), drafts=drafts):
        child_id, aid, digest = item["run_id"], item["artifact_id"], item["metadata"]["sha256"]
        if version is not None and (
            child_id != version["run_id"] or aid != version["artifact_id"] or digest != version["sha256"]
        ):
            continue
        if child_id not in children:
            children[child_id] = read_run(child_id)
        child = children[child_id]
        if (child is None or child.run_id != child_id or child_id == run.run_id
                or not _same_owner(child, run)
                or (child.metadata.get("runtime_context") or {}).get("parent_run_id") != run.run_id):
            continue
        for artifact in child.artifacts:
            if (artifact.artifact_id != aid or artifact.uri != item["uri"]
                    or artifact.artifact_type != item["artifact_type"]
                    or artifact.metadata.get("sha256") != digest):
                continue
            if not drafts or draft_readable(
                run, child, artifact, source_key, locked_db=locked_db, credential_current=credential_current
            ):
                yield item, child, artifact
            break


def sync_child_artifacts(store: XiaoxBindingStore, run_id: str, child_run_id: str) -> None:
    def attach(run: AgentRun, metadata: dict[str, Any]) -> None:
        rows = (metadata.get("calls") or {}).values()
        children = (row for row in rows if row.get("child_run_id") == child_run_id)
        attach_verified_child_artifacts(store, run, children)

    store.update(run_id, attach, skip_unchanged=True)


def _receipt_index(calls, *, snapshot) -> tuple[dict[str, list[str]], dict[str, Any], list[str]]:
    index = receipt_index(calls, _ordered_ids(calls), snapshot)
    if index is None:
        raise XiaoxBindingError("evidence_mismatch", "重复调用的原任务与成果身份冲突")
    return index


def receipt_groups(calls: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """One current read per original child, only after validating every alias."""
    return _receipt_index(calls, snapshot=False)[0]


def refresh_receipt_snapshot(store: XiaoxBindingStore, run_id: str) -> list[dict[str, Any]]:
    """Collect the bound result tree and publish one observation against the original call set."""
    from app.application.agent_orchestrator.run_audit_scope import artifact_conflict_owners
    from app.infrastructure.xiaox.lifecycle import fold_runtime_time
    from app.infrastructure.xiaox.qualification import apply_record_call

    binding = store.get(run_id)
    # The repository returns a detached run. This snapshot remains read only;
    # every CAS attempt receives its own independently loaded mutable parent.
    original = binding.run.metadata["xiaox_runtime"]
    store._validate_goal(binding.run, original)
    calls = original.get("calls", {})
    aliases, heads, bound = _receipt_index(calls, snapshot=True)
    # Only completed leaf reads share this frozen goal and two separate SQL
    # observations. Subtasks keep their own live permission and tree checks.
    many = getattr(store.repository, "get_many", None)
    batch = (many(bound) if len(bound) > 1 and callable(many) else None) or {}
    observed: dict[str, dict[str, Any]] = {}
    pending = {}
    for task_id, call in heads.items():
        child = batch.get(str(call.get("child_run_id") or ""))
        if call.get("read_only") is not True or child is None or child.status != "completed":
            observed[task_id] = read_call_receipt(store, binding, call)
        elif child.metadata.keys() & {"child_results", "subtask_contract", "xiaox_runtime"}:
            observed[task_id] = read_call_receipt(store, binding, call, read_child=batch.get)
        else:
            result = _observe_call(store, binding, call, batch.get)
            if callable(result):
                observed[task_id] = {}  # Preserve call order through the second read.
                pending[task_id] = (child.run_id, result)
            else:
                observed[task_id] = result
    if pending:
        assert callable(many)
        try:
            current = many([child_id for child_id, _ in pending.values()]).get
        except RECOVERABLE_ERRORS:
            current = None
        for task_id, (_, finish) in pending.items():
            observed[task_id] = finish(current)

    # Different branches may not count the same original result twice or
    # publish different bytes under one artifact identity. Preserve both
    # observations and their affected identities; never choose a winner.
    source_owners: dict[str, str] = {}
    conflicts: dict[str, list[dict[str, Any]]] = {}
    sources = []
    for task_id, receipt in observed.items():
        for source in (receipt.get("result_manifest") or {}).get("sources", []):
            sources.append((task_id, source))
            identity = source["run_id"]
            if identity in source_owners and source_owners[identity] != task_id:
                detail = {"code": "result_branch_overlap", "run_ids": [identity]}
                for owner in (task_id, source_owners[identity]):
                    conflicts.setdefault(owner, []).append(detail)
            source_owners[identity] = task_id
    artifacts = ((task, source["artifacts"]) for task, source in sources)
    for uri, owners in artifact_conflict_owners(artifacts).items():
        detail = {
            "code": "artifact_content_conflict",
            "run_ids": sorted({observed[owner]["run_id"] for owner in owners}),
            "uri": uri,
        }
        for owner in owners:
            conflicts.setdefault(owner, []).append(detail)
    for task_id, details in conflicts.items():
        receipt = observed[task_id]
        manifest = receipt["result_manifest"]
        affected = set(manifest["affected_run_ids"]) | {receipt["run_id"]}
        affected.update(identity for detail in details for identity in detail["run_ids"])
        manifest.update(
            complete=False,
            state="unknown",
            conflicts=sorted(manifest["conflicts"] + details, key=canonical_digest),
            affected_run_ids=sorted(affected),
            preserved_run_ids=sorted(set(manifest["preserved_run_ids"]) - affected),
        )
        manifest["digest"] = canonical_digest(
            {key: value for key, value in manifest.items() if key != "digest"}
        )
        receipt.update(
            success=False,
            verified=False,
            status="unknown",
            reconciliation_required=True,
            error_code="result_conflict",
            message="子任务成果冲突，保留原始回执并等待局部修复",
        )

    def collect(run: AgentRun, metadata: dict[str, Any]) -> None:
        store._validate_goal(run, metadata)
        if metadata.get("generation") != original.get("generation"):
            raise XiaoxBindingError("binding_conflict", "成果收集期间执行代次已变化")
        current = metadata.get("calls", {})
        if set(current) != set(calls):
            raise XiaoxBindingError("binding_conflict", "成果收集期间预期子任务集合已变化")
        if not receipt_snapshot_matches(current, calls):
            raise XiaoxBindingError("evidence_mismatch", "成果收集期间原调用身份已变化")
        # One pure metadata CAS for the complete observation. It retains
        # newer receipts and settles each aliased original task only once.
        for task_id, ids in aliases.items():
            receipt = observed[task_id]
            apply_record_call(
                store,
                run,
                metadata,
                ids[0],
                child_run_id=receipt.get("run_id", ""),
                receipt=receipt,
                observed_aliases=ids,
            )
        fold_runtime_time(store.repository, run, metadata)
        attach_verified_child_artifacts(store, run, current.values())

    # update() reopens the committed SQL row. Its fresh copy belongs to this
    # caller; the parent and the previously observed children are not borrowed.
    committed = store.update(run_id, collect, skip_unchanged=True)
    saved = committed.run.metadata["xiaox_runtime"].get("calls", {})
    return [{"call_id": key, **saved[key]} for key in _ordered_ids(saved)]
