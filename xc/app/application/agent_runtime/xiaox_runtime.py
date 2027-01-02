"""Thin Xiaox coordinator; XCMAX remains authoritative for business outcomes.

The caller creates a durable, authenticated parent run and a private model/MCP
gateway. This adapter uses the official Xiaox loop and bounds host verification feedback
within the original task budget, projecting only durable child receipts. Transport completion never proves a business
operation succeeded, and uncertain work never falls back to another engine.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from xcagi_core import AgentTurn, employee_runtime_events, reserve_turn_retry, settle_runtime_exit

from app.application.agent_orchestrator import run_events, run_lifecycle
from app.application.agent_orchestrator.run_models import AgentRun, RunStatus
from app.application.agent_orchestrator.trace_observation import (
    record_runtime_exit,
    record_runtime_progress,
    record_sdk_event,
)
from app.application.agent_runtime.goal_verification_task import (
    begin_verification,
    blocked_review,
    finish_verification,
    interrupted_verification,
    resumable_verification,
    save_verification_progress,
    verify_artifact_bytes,
)
from app.application.agent_runtime.instructions import (
    _decomposition_experience_view as _decomposition_experience_view,
)
from app.application.agent_runtime.instructions import _input_text, _split_conversation_history
from app.application.agent_runtime.verification_budget import (
    JOB_KEY,
    fold_runtime_time,
    initialize_verification_budget,
    observe_read_completion,
    record_runtime_time,
    runtime_time_remaining,
)
from app.application.agent_runtime.xiaox_runtime_hierarchy import (
    _compensation_feedback,
    _hierarchy_feedback,
    _recall_decomposition_context,
)
from app.application.tool_execution_deadline import remaining_invocation_seconds
from app.domain.conversation.services.chat_tool_intent import requested_office_suffix
from app.domain.task_lifecycle import agent_runtime_results as outcomes
from app.domain.task_lifecycle.adapters import AGENT_TERMINAL_STATES, canonicalize
from app.domain.task_lifecycle.agent_runtime_results import (
    classification_metadata,
    receipt_read_complete,
    released_runtime_artifacts,
    runtime_budget_stop_reason,
    withhold_runtime_output,
)
from app.domain.task_lifecycle.agent_runtime_results import (
    runtime_failure_diagnostics as _failure_diagnostics,
)
from app.domain.task_lifecycle.react_progress import (
    CONTROL_KEY,
    STRATEGIES,
    admit_turn,
    bind_repair,
    ensure_control,
    note_no_progress,
    recovery_channel,
    requires_actions,
    review_signature,
)
from app.domain.task_lifecycle.results import StepOutputs
from app.domain.task_lifecycle.runtime_read_failures import (
    gap_message,
    recovered_read_candidate,
    settled_read_stop,
)
from app.infrastructure.xiaox import lifecycle
from app.infrastructure.xiaox.binding import XiaoxBindingError, XiaoxBindingStore
from app.infrastructure.xiaox.policy import NATIVE_TRANSPORT
from app.infrastructure.xiaox.receipts import project_child_calls as _project_child_calls
from app.infrastructure.xiaox.receipts import resume_error as _resume_error
from app.infrastructure.xiaox.transport import XiaoxTransportError
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

if TYPE_CHECKING:
    from app.infrastructure.xiaox import XiaoxTransportConfig

_CONTROL_POLL_SECONDS = 2.0  # Cross-process changes and expiring credentials.
logger = logging.getLogger(__name__)


def _event_data(committed):
    """Project only persisted lifecycle facts, never the raw SDK payload."""
    fact = committed.data
    required = ("task_id", "thread_id", "turn_id", "item_id", "item_type", "status")
    optional = ("native_error_kind", "native_http_status", "native_error_code", "native_required_capabilities")
    data = {
        "event_id": committed.event_id, "sequence": committed.sequence,
        "lifecycle_sequence": fact["sequence"], "run_id": committed.run_id,
        **{key: fact[key] for key in required},
        **{key: fact[key] for key in optional if key in fact},
    }
    if fact["item_type"] == "mcpToolCall":
        data.update(tool_id=fact["tool_id"], action=fact["action"])
    return data


def _public_event(method, data):
    keys = ("event_id", "sequence", "lifecycle_sequence", "run_id", "task_id", "thread_id", "turn_id", "item_id")
    if method.startswith("item/"):
        item = {"type": data["item_type"], "id": data["item_id"], "status": data["status"]}
        if data["item_type"] == "mcpToolCall":
            item.update(server=data["tool_id"], tool=data["action"])
        payload = {"item": item}
    else:
        payload = {"turn": {"status": data["status"]}}
    return {"method": method, **{key: data[key] for key in keys}, "payload": payload}


def _continuation_ready(run: AgentRun, answering: bool) -> bool:
    waiting = AgentTurn.continuation(run.status, answering)
    if waiting is None:
        raise XiaoxBindingError("run_inactive", "原任务仍有独立审批或授权等待")
    return bool(waiting)


def _apply_user_feedback(
    run: AgentRun, metadata: dict[str, Any], task: str, input_data: Any
) -> None:
    """Keep an explicit continuation's correction in the original goal evidence.

    Called only inside the current authenticated coordinator's SQL mutation.
    Automatic receipt continuations never request this input path.
    """
    question = metadata.get("waiting_input")
    request_key = run.metadata.get("runtime_current_request_key")
    if isinstance(request_key, str) and any(
        event.event_type == "runtime.input_answered"
        and event.data.get("request_key") == request_key
        for event in run.events
    ):
        return
    if not question:
        if task == run.message:
            return  # An unchanged resume is not a new user constraint.
        if not isinstance(request_key, str) or request_key not in (
            run.metadata.get("runtime_requests") or {}
        ):
            raise XiaoxBindingError("request_conflict", "原任务反馈缺少已受理的请求标识")
    if question and _continuation_ready(run, True):
        run.status = "queued"
    elif canonicalize("agent", run.status) not in {"queued", "running"}:
        reason = "原任务仍有独立审批或授权等待" if question else "原任务尚未到达安全续跑状态"
        raise XiaoxBindingError("run_inactive", reason)
    if question:
        metadata.pop("waiting_input")
    from app.application.agent_orchestrator.observation_contract import append_runtime_user_answer

    append_runtime_user_answer(run, question=question, answer=task, input_data=input_data, request_key=request_key)
    if question and question.get("selection"):
        from app.domain.task_lifecycle.react_progress import input_revision

        metadata.pop("required_selection", None)
        metadata["selection_resume"] = {
            "revision": input_revision(run),
            "preserve": [key for key, call in metadata.get("calls", {}).items()
                         if call.get("read_only") and call.get("state") == "completed"],
        }


async def run_xiaox_agent(
    *,
    run_id: str,
    task: str,
    system_prompt: str,
    config: XiaoxTransportConfig,
    binding_store: XiaoxBindingStore | None = None,
    history: list[dict[str, Any]] | None = None,
    input_data: dict[str, Any] | None = None,
    on_event: Callable[[dict[str, Any]], Any] | None = None,
    transport_factory: Callable[[Any], Any] | None = None,
    completion_mode: Literal["business", "reply", "auto"] = "business",
    runtime_config: dict[str, Any] | None = None,
    allowed_actions: list[str] | None = None,
    answer_to_waiting_input: bool = False,
    tool_bridge: Any | None = None,
) -> dict[str, Any]:
    """Run one authenticated turn; no action is executed outside the MCP bridge."""
    from app.domain.task_lifecycle.runtime_receipts import (
        bind_office_links,
        employee_numeric_conflicts,
        read_goal_requires_review,
        render_ordered_reply,
        verified_employee_reply,
    )
    from app.infrastructure.xiaox import CODEX_RUNTIME_VERSION, CODEX_SDK_VERSION, XiaoxTransport

    result = outcomes.base_runtime_result(run_id)
    if completion_mode not in {"business", "reply", "auto"} or not str(task).strip():
        return {**result, "exit_status": "invalid_request", "error": "任务或完成模式无效"}
    pinned = dict(runtime_config or {})
    direct = pinned.get("completion_basis") == "receipts"
    office_suffix = requested_office_suffix(task) if direct else ""
    if not pinned.get("provider_id") or not pinned.get("route_identity"):
        return {**result, "exit_status": "route_unverified", "error": "缺少已核验的模型路由身份"}
    pinned.update(
        runtime="xiaox",
        model=config.model,
        runtime_version=NATIVE_TRANSPORT if config.sampling_limits else CODEX_RUNTIME_VERSION,
        sdk_version=None if config.sampling_limits else CODEX_SDK_VERSION,
        completion_mode=completion_mode,
        max_active_seconds=float(config.turn_timeout_seconds),
    )
    store = binding_store or XiaoxBindingStore()
    grant = transport = None
    runtime_status = "failed"
    generation = None
    public_text = relay_text = ""
    rows: list[dict[str, Any]] = []
    cancelled: asyncio.CancelledError | None = None
    turn_deadline: asyncio.Timeout | None = None
    fatal_error: Exception | None = None
    transport_outcome_unknown = False
    boundary_code = ""
    verification_only = False
    checkpoint_source = ""

    def mutate(
        fn: Callable[[AgentRun, dict[str, Any]], None],
        *,
        guard: Callable[[Any, AgentRun, dict[str, Any], bool], None] | None = None,
    ) -> Any:
        def guarded(run: AgentRun, metadata: dict[str, Any]) -> None:
            if metadata.get("generation") != generation:
                raise XiaoxBindingError("token_invalid", "原运行授权已被更新")
            fn(run, metadata)

        return store.update(run_id, guarded, guard=guard)

    def reserve_retry(evidence: bool = False) -> bool:
        consumed = False

        def reserve(run: AgentRun, metadata: dict[str, Any]) -> None:
            nonlocal consumed
            store._validate_current(run, metadata, generation)
            consumed = reserve_turn_retry(metadata, evidence)

        mutate(reserve)
        return consumed

    def structured_delivery(binding):
        return binding.run.metadata["runtime_goal_contract"]["scope"].get("plan_delivery_version") == 1

    async def review_candidate(output, rows, *, plan_delivery=None):
        from app.application.agent_runtime.goal_verifier import verify_runtime_goal
        from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
        from app.infrastructure.xiaox.model_checkpoint import verification_replay_response

        reviewed_output = plan_delivery.output if plan_delivery is not None else output
        job = begin_verification(
            store,
            run_id,
            generation=generation,
            rows=rows,
            output=reviewed_output,
            raw_output=output,
        )
        verify_artifact_bytes(rows)
        binding = store.get(run_id)
        replay = verification_replay_response(binding, job, verification_only=verification_only)

        def progress(value):
            save_verification_progress(store, run_id, job_id=job["job_id"], generation=generation, progress=value)

        review = await asyncio.to_thread(
            verify_runtime_goal,
            binding,
            actual_config,
            rows=rows,
            output=output,
            consume_format_retry=reserve_retry,
            on_progress=progress,
            replay_response=replay,
            **({"plan_delivery": plan_delivery} if plan_delivery is not None else {}),
        )
        if (
            review.get("status") == "needs_work"
            and outcomes.write_goal_unmet(review)
            and not outcomes.has_blocking_receipt(rows)
        ):
            review = {**review, "error_code": "business_action_required"}
            review["report_digest"] = canonical_digest(
                {key: value for key, value in review.items() if key != "report_digest"}
            )
        finish_verification(
            store,
            run_id,
            job_id=job["job_id"],
            generation=generation,
            review=review,
        )

        def checkpoint_review(run: AgentRun, metadata: dict[str, Any]) -> None:
            state = metadata[CONTROL_KEY]
            if review.get("status") == "needs_work":
                bind_repair(run, metadata, rows)
            state["last_review_signature"] = review_signature(run, rows, reviewed_output)

        mutate(checkpoint_review)
        return review

    def read_options(current, rows):
        from app.infrastructure.xiaox.read_recovery import recovery_view
        from app.infrastructure.xiaox.tools import XiaoxToolBridge

        if not rows:
            return {}
        bridge = tool_bridge or XiaoxToolBridge(store, run_id=run_id)
        return recovery_view(bridge, current, rows)

    def compensation(current, rows):
        feedback = _compensation_feedback(current, rows)
        if feedback and (view := read_options(current, rows)):
            feedback["read_recovery"] = view
        return feedback

    async def recover_without_review(output, rows, channel, *, hierarchy=None, routes=None):
        decision = ""

        def stalled(run: AgentRun, metadata: dict[str, Any]) -> None:
            nonlocal decision
            from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
            from app.domain.task_lifecycle.hierarchy import hierarchy_identity

            state = metadata[CONTROL_KEY]
            plan_digest = hierarchy_identity(run.metadata.get("runtime_hierarchy"))
            if hierarchy and state.get("last_hierarchy_feedback") != plan_digest:
                # A committed refinement permits a turn. Aliases, evidence and budgets stay unchanged.
                state["last_hierarchy_feedback"] = plan_digest
                decision = "hierarchy_progress"
                run.add_event(
                    "runtime.hierarchy.pending",
                    "原任务继续细化或执行未核验目标",
                    {
                        "version": hierarchy["hierarchy_version"],
                        "pending_node_ids": hierarchy["pending_goal_node_ids"],
                    },
                )
            else:
                decision = note_no_progress(run, metadata, rows, channel)
            if channel not in {"reply", "hierarchy_incomplete"}:
                # Record rejection without exposing a reply or accepting another tool channel.
                outputs = metadata[CONTROL_KEY].setdefault("quarantined_outputs", [])
                outputs.append(
                    {
                        "channel": channel,
                        "output_digest": canonical_digest(output),
                        "trusted": False,
                    }
                )
                del outputs[:-4]
                run.add_event(
                    "runtime.output.quarantined",
                    "内部协议输出已隔离，未计为业务进展",
                    {"channel": channel},
                )

        mutate(stalled)
        if decision == "blocked":
            raise XiaoxBindingError(
                "react_no_progress_exhausted", "原任务没有新的已核验进展，已停止重复恢复"
            )
        if decision == "context_repair" and (compact := getattr(active, "compact_thread", None)):
            # Reuse this thread and deadline. Never retry failed or unknown SDK operations.
            receipt = await compact()
            if isinstance(receipt, dict) and receipt.get("item_id"):
                from app.infrastructure.xiaox.lifecycle import record_recovery_compaction

                def save_compaction(run: AgentRun, metadata: dict[str, Any]) -> None:
                    store._validate_current(run, metadata, generation)
                    record_recovery_compaction(run, metadata, receipt)

                mutate(save_compaction)
        current = store.get(run_id)
        # Review new receipts before repeating gap instructions or any potentially satisfied write.
        new_facts = decision == "progress"
        feedback = None if new_facts or hierarchy else _compensation_feedback(current, rows)
        state = current.metadata[CONTROL_KEY]
        from app.application.agent_orchestrator.decomposition_quality import decomposition_feedback

        return json.dumps(
            {
                **(hierarchy or feedback or {}),
                **({"read_recovery": routes} if routes else {}),
                "repair_task": (None if new_facts else state.get("repair"))
                or {
                    "protocol": "xcagi.react-repair.v1",
                    "goal_digest": current.run.metadata["runtime_goal_digest"],
                    "original_request": current.run.metadata["runtime_goal_contract"]["request"][
                        "text"
                    ],
                },
                "strategy": STRATEGIES[state["strategy"]],
                "required_channel": "host_tools"
                if hierarchy or (requires_actions(state) and not new_facts)
                else "reply",
                "new_receipts_require_review": new_facts,
                "rejected_output_channel": channel,
                "decomposition_quality": feedback["decomposition_quality"]
                if feedback else decomposition_feedback(current.run),
                "preserve_original_authority": True,
            },
            ensure_ascii=False,
        )

    def revoke(reason: str, *, release_coordinator: bool = False) -> None:
        if grant is None:
            return
        try:
            store.close(
                run_id,
                reason=reason,
                generation=generation,
                release_coordinator=release_coordinator,
            )
        except BOUNDARY_ERRORS:
            if cancelled is None and fatal_error is None:
                raise
            logger.warning(
                "Xiaox cancellation retained after revocation storage failure", exc_info=True
            )

    async def stop(reason: str) -> None:
        # Try durable revocation first. Still stop the runtime if storage fails.
        try:
            revoke(reason)
        finally:
            if transport is not None:
                try:
                    async with asyncio.timeout(min(float(config.timeout_seconds), 5.0)):
                        await transport.interrupt()
                except BOUNDARY_ERRORS as exc:
                    # Keep the original failure or cancellation ahead of a shutdown error.
                    if (
                        cancelled is None
                        and fatal_error is None
                        and not isinstance(exc, (*RECOVERABLE_ERRORS, XiaoxTransportError))
                    ):
                        raise
                    logger.warning("Xiaox runtime interrupt failed during shutdown", exc_info=True)

    def office_files(rows, output):
        if not office_suffix and "sandbox:" not in output:
            return []
        return [f for draft in (False, True) for f in outcomes.verified_receipt_artifacts(rows, drafts=draft)]

    async def finalize() -> None:
        nonlocal cancelled
        try:
            rows = store.receipt_snapshot(run_id)
            binding = store.get(run_id)
            result["output"] = public_text if public_text.strip() else ""
            verification_interrupted = bool(
                (binding.run.metadata.get(JOB_KEY) or {}).get("state") == "running"
                and runtime_status == "interrupted"
                and cancelled is None
                and fatal_error is None
            )
            facts = classification_metadata(binding.run)
            files = office_files(rows, result["output"]) if direct else []
            if direct:
                result["output"] = bind_office_links(result["output"], files)
                if runtime_status == "completed" and not facts.get("waiting_input") and not recovered_read_candidate(rows):
                    result["output"] = render_ordered_reply(facts, rows, result["output"])
                    if not read_goal_requires_review(facts["goal_contract"], rows, result["output"], facts["goal_answers"]):
                        facts["goal_verification"] = outcomes.completion_receipt(facts, rows, result["output"])
            status: RunStatus = outcomes.classify_runtime_result(
                result,
                rows,
                facts,
                completion_mode,
                "completed" if verification_interrupted else runtime_status,
            )
            if result["ok"] and office_suffix and not any(f["name"].lower().endswith(office_suffix) for f in files):
                status = "failed"
                withhold_runtime_output(result, status=status, error=f"未取得核验通过的 {office_suffix} 文件回执。")
                result.update(error_code="execution_receipt_missing", goal_response="", output=result["error"])
            from app.infrastructure.xiaox.lifecycle import (
                native_item_completion_missing,
                native_terminal_observed,
                record_host_exit,
            )

            native = binding.run.metadata["xiaox_runtime"]
            native_items_missing = native_item_completion_missing(native) or bool(
                result.get("native_item_completion_missing")
            )
            native_end_missing = bool(native.get("runtime_attempt")) and not native_terminal_observed(native)
            budget_stop = runtime_budget_stop_reason(native)
            discovery_stopped = (
                budget_stop == "tool_loop_detected"
                and all(row.get("read_only") is True and outcomes.receipt_verified(row) for row in rows)
                and all(call.get("read_only") is True and call.get("state") == "completed"
                        for call in (native.get("calls") or {}).values())
                and not outcomes.model_unsettled(native)
                and not transport_outcome_unknown
                and not native.get("model_reconciliation_required")
            )
            from app.application.agent_orchestrator.run_state_dimensions import run_state_dimensions
            from app.application.agent_runtime.goal_admission import (
                INVENTORY_KEY,
                inventory_recovery_ready,
            )
            from app.infrastructure.xiaox.model_checkpoint import (
                checkpoint_recovery_exhausted,
                pending_model_checkpoint,
            )

            def inventory():
                return inventory_recovery_ready(binding.run), binding.run.metadata.get(INVENTORY_KEY) or {}

            def checkpoint():
                request = pending_model_checkpoint(binding.run, rows)
                return request, bool(request and checkpoint_recovery_exhausted(binding.run, request))

            status, pending_model = settle_runtime_exit(
                result, status, runtime_status, budget_stop,
                missing_items=native_items_missing, missing_end=native_end_missing,
                unknown=transport_outcome_unknown, review_interrupted=verification_interrupted,
                recoverable=cancelled is None and fatal_error is None, discovery_stopped=discovery_stopped,
                evidence=(withhold_runtime_output, inventory, checkpoint),
            )

            planning_stop = (budget_stop and result.get("error_code") == budget_stop
                             and status == "failed" and runtime_status == "completed")
            read_stall = (status == "blocked" and result.get("error_code") == "react_no_progress_exhausted")
            if ((planning_stop or read_stall) and not native_end_missing and native_terminal_observed(native)
                    and not native_items_missing and not transport_outcome_unknown
                    and not result.get("reconciliation_required") and not result.get("pending_approval")
                    and (diagnostics := settled_read_stop(native, rows))):
                status = "blocked"
                message = gap_message(diagnostics)
                withhold_runtime_output(result, status=status, error=message)
                result.update(read_evidence=diagnostics, output=message, retryable=False, read_stop=True)

            def finish(run: AgentRun, metadata: dict[str, Any]) -> None:
                nonlocal status
                fold_runtime_time(store.repository, run, metadata)
                if started_at := metadata.pop("active_started_at", None):
                    record_runtime_time(metadata, float(started_at), time.time())
                active_seconds = float(metadata.get("active_seconds") or 0)
                if result.get("error_code") == "goal_inventory_interrupted":
                    result["retryable"] = result["resume_required"] = (
                        active_seconds < float(config.turn_timeout_seconds) and inventory_recovery_ready(run)
                    )
                interrupted_verification(
                    run,
                    metadata,
                    cancelled=runtime_status == "cancelled",
                    awaiting_model_receipt=bool(pending_model),
                    fatal_error_code=(
                        str(result.get("error_code") or "goal_verification_failed")
                        if fatal_error is not None or runtime_status == "failed"
                        else ""
                    ),
                )
                verification = run.metadata.get(JOB_KEY) or {}
                if verification.get("state") == "needs_work" and result.get("error_code") in {
                    "goal_verification_budget_exhausted",
                    "goal_verification_invalid_gap",
                    "react_no_progress_exhausted",
                    "react_repair_budget_exhausted",
                    "react_execution_budget_exhausted",
                }:
                    verification.update(state="blocked", terminal_code=result["error_code"])
                if verification.get("state") in {"running", "pending", "needs_work"} and (
                    active_seconds >= float(config.turn_timeout_seconds)
                ):
                    # A blocked wait never counts against the active time budget.
                    verification.update(state="blocked", terminal_code="runtime_budget_exhausted")
                if verification:
                    result["verification_state"] = verification.get("state")
                    if verification.get("state") in {"blocked", "cancelled"}:
                        result["retryable"] = False
                    if verification.get("terminal_code"):
                        result["terminal_code"] = verification["terminal_code"]
                    if code := blocked_review(run, result):
                        result["error_code"] = code
                result["active_seconds"] = active_seconds
                result["model_request_attempts"] = len(metadata.get("model_requests") or {})
                from app.application.agent_orchestrator.trace_payloads import (
                    runtime_model_observation,
                )

                result.update(runtime_model_observation(run))
                from app.application.agent_runtime.runtime_error_surface import (
                    apply_native_capability_rejection,
                )

                # A prior attempt's diagnostic must not override the current budget or receipt.
                fields = ("failure_kind", "failure_reason", "failure_stage")
                code = result.get("error_code")
                if code == budget_stop and not result.get("reconciliation_required"):
                    for key in fields:
                        run.metadata.pop("runtime_" + key, None)
                if str(code or "").startswith("react_") and result.get("execution_state") == "blocked":
                    run.metadata.update(
                        runtime_failure_stage="recovery", runtime_failure_kind=code,
                        runtime_failure_reason=result["error"],
                    )
                if apply_native_capability_rejection(result, pending_model=bool(pending_model)):
                    status = "blocked"
                    run.metadata.update({"runtime_" + key: result[key] for key in fields})
                result.update(_failure_diagnostics(run, result))
                if terminal := AgentTurn.failure_event(result, qualification=False):
                    result["failure_kind"] = terminal["native_error_kind"]
                for key in fields:
                    if value := result[key]:
                        run.metadata["runtime_" + key] = value
                    else:
                        run.metadata.pop("runtime_" + key, None)
                _project_child_calls(run, rows)
                if result.get("reconciliation_required"):
                    controlled = runtime_status in {"cancelled", "paused"}
                    execution_state = (
                        "partial" if result.get("execution_state") == "partial" else "unknown"
                    )
                    run.status = status if controlled else "blocked"
                    result.update(
                        ok=False,
                        business_completed=False,
                        reply_completed=False,
                        runtime_completed=False,
                        execution_state=execution_state,
                        exit_status=status if controlled else execution_state,
                    )
                elif (
                    run.status not in AGENT_TERMINAL_STATES
                    and run.status != "paused"
                    # Answer cleanup cannot consume an independent approval/auth gate.
                    and AgentTurn.continuation(
                        run.status, answer_to_waiting_input or status == "waiting_user"
                    ) is not None
                ):
                    run.status = status
                elif run.status != "completed" and result["ok"]:
                    withhold_runtime_output(result, status=run.status, error="业务结果未通过核验")
                elif run.status != "completed":
                    result.update(
                        ok=False, business_completed=False, reply_completed=False,
                        exit_status=run.status, execution_state=run.status,
                    )
                if direct and result["ok"]:
                    run.metadata["runtime_goal_verification"] = facts["goal_verification"]
                    result["verification_state"] = facts["goal_verification"]["status"]
                if result["ok"] and result["output"]:
                    result["session_messages"].append(
                        {"role": "assistant", "content": result["output"]}
                    )
                run.error = str(result.get("error") or run.error or "")
                output_files = released_runtime_artifacts(result)
                if result.get("ok") is True and result.get("execution_state") == "completed":
                    from app.infrastructure.xiaox.receipts import released_descendant_artifacts

                    known_files = {(item["run_id"], item["artifact_id"]) for item in output_files}
                    output_files.extend(
                        item for item in released_descendant_artifacts(run, store.repository.get)
                        if (item["run_id"], item["artifact_id"]) not in known_files
                    )
                result["artifacts"] = [
                    artifact.to_dict() for artifact in run.artifacts
                ] + output_files
                if output_files:
                    result["output_artifacts"] = output_files
                from app.application.agent_runtime.chat_file_sources import (
                    released_chat_file_sources,
                )

                if sources := released_chat_file_sources(run, result):
                    result["file_sources"] = sources
                from app.application.agent_runtime.task_complexity import finish_reply_recognition

                finish_reply_recognition(run, metadata)
                metadata["runtime_status"] = runtime_status

                from app.application.agent_runtime.xiaox_runtime_errors import (
                    checkpoint_runtime_outcome,
                )

                checkpoint_runtime_outcome(metadata, result, rows, boundary_code=boundary_code)
                # Derive state from the receipt of this turn.
                run.final_output = {**run.final_output, "xiaox_result": copy.deepcopy(result)}
                result["state_dimensions"] = run_state_dimensions(run)
                if result.get("reconciliation_required"):
                    run.metadata["non_retryable"] = True
                    run.metadata["recovery"] = {"state": "manual_reconciliation_required"}
                # Close host observation in the same SQL CAS as the result; do not
                # forge native item/turn completion or release the replay fence.
                record_host_exit(run, metadata, runtime_status)
                run.add_event(
                    "runtime.xiaox.finished",
                    (
                        "宿主运行已退出；原生终态待核对"
                        if native_end_missing
                        else "原生轮次已结束；条目完成回执待核对"
                        if native_items_missing
                        else "小X已完成本轮处理"
                    ),
                    {
                        "runtime_status": runtime_status,
                        "native_terminal_observed": native_terminal_observed(metadata),
                        "native_item_completion_missing": native_items_missing,
                        "business_completed": result["business_completed"],
                        "receipt_count": len(rows),
                        **({"read_stop": result["error_code"], "execution_state": result["execution_state"]}
                           if result.get("read_stop") else {}),
                    },
                )
                record_runtime_exit(run, result, rows)
                result["observation_integrity"] = copy.deepcopy(
                    run.metadata["loop_observation"]["integrity"]
                )
                run.final_output = {**run.final_output, "xiaox_result": copy.deepcopy(result)}
                from app.application.agent_orchestrator.trace_observation import grade_trace

                run.metadata["trace_quality"] = grade_trace(run)

            def publication_guard(
                db: Any, run: AgentRun, metadata: dict[str, Any], credential_current: bool
            ) -> None:
                nonlocal status
                if not result.get("ok"):
                    return
                denied = store.publication_error_in_session(
                    db,
                    run,
                    metadata,
                    generation=generation,
                    credential_current=credential_current,
                )
                if denied is None and relay_text:
                    current = [{"call_id": k, **v} for k, v in metadata.get("calls", {}).items()]
                    if verified_employee_reply(run, current) != relay_text:
                        denied = XiaoxBindingError("evidence_mismatch", "转交前员工回执已变化")
                if denied is None and run.metadata.get("subtask_contract"):
                    from app.application.agent_orchestrator.subtask_contracts import (
                        validate_run_contract_output,
                    )
                    from app.domain.task_lifecycle.subtask_contract import SubtaskContractError

                    try:
                        validate_run_contract_output(
                            run, {**run.final_output, "xiaox_result": result}
                        )
                    except SubtaskContractError as exc:
                        denied = XiaoxBindingError(exc.code, str(exc))
                if denied is None:
                    return
                status = (
                    "cancelled"
                    if denied.code == "cancelled"
                    else "paused"
                    if denied.code == "paused"
                    else "blocked"
                )
                # Keep the accepted review/native/tool evidence intact. Current
                # control and authority decide whether its output may be released.
                withhold_runtime_output(result, status=status, error=str(denied))
                result.update(error_code=denied.code, retryable=False)
                run.metadata.update(
                    runtime_failure_stage="control"
                    if denied.code in {"cancelled", "paused"}
                    else "verification"
                    if denied.code.startswith("contract_")
                    else "authorization",
                    runtime_failure_kind=denied.code,
                    runtime_failure_reason=str(denied),
                )

            saved = mutate(finish, guard=publication_guard)
            from app.application.agent_runtime.task_complexity import record_complexity_feedback

            await asyncio.to_thread(record_complexity_feedback, store, run_id)
            from app.application.agent_orchestrator.execution_lease import (
                DurableExecutionLeaseMixin,
            )

            await asyncio.to_thread(
                DurableExecutionLeaseMixin._release_browser_run_resources,
                saved.run,
                runtime_context=saved.run.metadata.get("runtime_context") or {},
            )
            result["run_events"] = employee_runtime_events(saved.run)
            # Repository-level Business Harness may further reject a purported success.
            if result["ok"] and saved.run.status != "completed":
                withhold_runtime_output(result, status=saved.run.status, error="业务结果未通过核验")
            result["state_dimensions"] = run_state_dimensions(saved.run)
        except asyncio.CancelledError as exc:
            # A disconnect can arrive during browser disposal after the business
            # receipt is already durable. Preserve it across a failed lease write.
            cancelled = cancelled or exc
            raise
        finally:
            try:
                revoke(runtime_status, release_coordinator=True)
            finally:
                if cancelled is not None:
                    raise cancelled
                if fatal_error is not None:
                    raise fatal_error

    try:
        try:
            previous = store.get(run_id)
        except XiaoxBindingError as exc:
            if exc.code != "binding_missing":
                raise
            previous = None
        if previous is not None:
            result["artifacts"] = [artifact.to_dict() for artifact in previous.run.artifacts]
            prior = previous.run.metadata["xiaox_runtime"]
            if answer_to_waiting_input and prior.get("waiting_input"):
                _continuation_ready(previous.run, True)
            if (
                prior.get("coordinator_active")
                and float(prior.get("expires_at", float("inf"))) > time.time()
            ):
                raise XiaoxBindingError("binding_conflict", "该任务已有活动的 Xiaox 执行者")
            rows = store.receipt_snapshot(run_id)
            from app.infrastructure.xiaox.model_checkpoint import queued_checkpoint_source

            verification_only = resumable_verification(previous.run, rows, respect_backoff=False)
            checkpoint_source = queued_checkpoint_source(
                previous.run, verification_only=verification_only
            )
            if verification_only and answer_to_waiting_input and task != previous.run.message:
                raise XiaoxBindingError(
                    "goal_verification_not_resumable",
                    "原任务核验检查点尚未结算，不能修改其冻结输入",
                )
            if error := _resume_error(store, previous, rows):
                raise XiaoxBindingError("reconciliation_required", error)
            checkpoint = previous.run.metadata.get(JOB_KEY) or {}
            if (
                checkpoint.get("state") in {"pending", "running", "blocked"}
                and not verification_only
            ):
                raise XiaoxBindingError(
                    "goal_verification_not_resumable",
                    "原核验检查点、证据或剩余预算尚不满足恢复条件",
                )
            pending_receipts = any(
                outcomes.receipt_state(row) in (outcomes.WAITING_STATES | outcomes.ACTIVE_STATES)
                for row in rows
            )
            if pending_receipts or (
                previous.run.metadata["xiaox_runtime"].get("waiting_input") and not answer_to_waiting_input
            ):
                outcomes.classify_runtime_result(
                    result,
                    rows,
                    classification_metadata(previous.run),
                    completion_mode,
                    "completed",
                )
                if pending_receipts:
                    result["thread_id"] = previous.thread_id
                return result
        limit = float(config.turn_timeout_seconds)
        if not math.isfinite(limit) or not 0 < limit <= 3570:
            raise XiaoxBindingError("invalid_timeout", "运行时限必须大于零且不超过 3570 秒")
        if previous is not None:
            previous = store.reconcile_active_time(run_id)
        timing = previous.run.metadata["xiaox_runtime"] if previous else {}
        spent = float(timing.get("active_seconds", 0))
        available = (
            runtime_time_remaining(previous.run, timing, verification=True)
            if previous and timing.get("active_budget")
            else limit - spent
        )
        timeout = min(remaining_invocation_seconds(limit), available)
        if not math.isfinite(spent) or spent < 0 or timeout <= 0:
            raise XiaoxBindingError("runtime_budget_exhausted", "原任务运行时长预算已耗尽")
        grant = store.create(
            run_id,
            ttl_seconds=max(30, math.ceil(timeout + 30)),
            allowed_actions=allowed_actions,
            runtime_config=pinned,
        )
        binding = grant.binding
        generation = binding.generation
        if error := run_lifecycle.continuation_conversation_error(binding.run, binding.context):
            raise XiaoxBindingError("conversation_changed", error)
        owner_choice = (binding.metadata.get("waiting_input") or {}).get("selection")
        if answer_to_waiting_input:
            if owner_choice:
                from app.infrastructure.xiaox.read_recovery import check_selection
                from app.infrastructure.xiaox.tools import XiaoxToolBridge

                bridge = tool_bridge or XiaoxToolBridge(store, run_id=run_id)
                with store.scope(grant.mcp_token, "mcp") as current:
                    try:
                        input_data = check_selection(bridge, current, owner_choice, task=task, input_data=input_data)
                    except XiaoxBindingError as exc:
                        if exc.code not in {"invalid_arguments", "permission_denied", "gate_denied",
                                           "goal_changed", "capability_not_found", "capability_catalog_unavailable"}:
                            raise
                        runtime_status = "completed"
                        result["input_rejection"] = exc.code
                        return result

            def answer(run: AgentRun, metadata: dict[str, Any]) -> None:
                store._validate_current(run, metadata, generation)
                if owner_choice and (metadata.get("waiting_input") or {}).get("selection") != owner_choice:
                    raise XiaoxBindingError("binding_conflict", "原单缺项已变化")
                _apply_user_feedback(run, metadata, task, input_data)

            binding = mutate(answer)

        if any(
            row.get("state") in {"prepared", "waiting"}
            for row in (binding.run.metadata.get("runtime_migrations") or {}).values()
        ):
            from app.infrastructure.xiaox.plan_migrations import resume_pending_plan_migration
            from app.infrastructure.xiaox.tools import XiaoxToolBridge

            # Recover the original handoff before another metered model request
            # changes its frozen resource facts. Restore the same host actor;
            # current authority, controls and plan are rechecked inside SQL.
            recovery_bridge = tool_bridge or XiaoxToolBridge(store, run_id=run_id)
            with store.scope(grant.mcp_token, "mcp") as current:
                binding = resume_pending_plan_migration(recovery_bridge, current)

        max_calls = int(pinned.get("max_model_calls", 24))

        def reserve_review(run: AgentRun, metadata: dict[str, Any]) -> None:
            from app.infrastructure.llm.model_admission import model_call_ceiling

            store._validate_current(run, metadata, generation)
            if "verification_budget" in metadata:
                return
            budget = initialize_verification_budget(
                run, metadata, context_window=config.context_window,
                max_model_calls=min(max_calls, model_call_ceiling()),
                total_seconds=min(timeout, runtime_time_remaining(run, metadata, verification=True)),
            )
            if direct:
                # The new envelope covers remaining calls. The ledger counts all reviews
                # since admission, including the paid verdict that revealed this gap.
                paid = sum(r.get("purpose") == "verification" for r in metadata["model_requests"].values())
                metadata["verification_budget"]["max_model_calls"] = budget["max_model_calls"] + paid

        def begin_active(_run: AgentRun, metadata: dict[str, Any]) -> None:
            nonlocal timeout
            # A control command can arrive after the answer was committed but
            # before this continuation is admitted. Recheck the original grant.
            store._validate_current(_run, metadata, generation)
            if _continuation_ready(_run, answer_to_waiting_input):
                _run.status = "queued"
                _run.add_event("runtime.continuation.queued", "原任务续跑已就绪", {"generation": generation})
            now = time.time()
            fold_runtime_time(store.repository, _run, metadata, now=now)
            timeout = min(
                timeout, runtime_time_remaining(_run, metadata, now=now, verification=True)
            )
            if timeout <= 0:
                raise XiaoxBindingError("runtime_budget_exhausted", "原任务活动预算已耗尽")
            if not direct:  # Keep the frozen envelope for pre-upgrade jobs.
                reserve_review(_run, metadata)
            ensure_control(metadata, max_calls)
            metadata.update(active_started_at=now, deadline_at=now + timeout)
            # Charge frozen review reserve against the run before applying the invocation limit.
            execution = runtime_time_remaining(_run, metadata, now=now, verification=False)
            metadata.update(execution_deadline_at=now + max(0.0, min(timeout, execution)), active_phase="execution")

        binding = mutate(begin_active)
        actual_config = replace(
            config,
            provider_token=grant.model_token,
            mcp_token=grant.mcp_token,
            scope_id=hashlib.sha256(run_id.encode()).hexdigest(),
            turn_timeout_seconds=timeout,
        )
        if tool_bridge is not None:
            tool_bridge.plan_review_config = actual_config
        from app.application.agent_runtime.goal_admission import (
            attach_context_evidence,
            prepare_runtime_goal_with_deadline,
        )

        if not binding.run.metadata.get("runtime_goal_contract"):
            goal = await prepare_runtime_goal_with_deadline(
                binding,
                timeout=timeout,
                history=history,
                repository=getattr(store, "repository", None),
            )

            def bind_goal(run: AgentRun, metadata: dict[str, Any]) -> None:
                store._validate_current(run, metadata, generation)
                if metadata.get("calls") or run.metadata.get("runtime_goal_contract"):
                    raise XiaoxBindingError("goal_changed", "原任务目标不能在执行后重建")
                if goal.question:
                    metadata["waiting_input"] = {
                        "question": goal.question,
                        "created_at": time.time(),
                    }
                    run.add_event("runtime.input_required", goal.question)
                    return
                run.metadata.update(
                    runtime_goal_contract=copy.deepcopy(goal.contract),
                    runtime_goal_digest=goal.contract["digest"],
                )
                metadata["goal_digest"] = goal.contract["digest"]
                attach_context_evidence(run, goal.contract)
                if goal.artifacts:
                    from app.application.agent_orchestrator.artifact_attachment import (
                        ArtifactAttachmentMixin,
                    )

                    ArtifactAttachmentMixin()._attach_artifacts_from_payload(
                        run, {"artifacts": goal.artifacts}, source="owned_elt_upload"
                    )
                run.add_event(
                    "runtime.goal.bound",
                    "原始目标、附件与授权范围已保存",
                    {"goal_digest": goal.contract["digest"]},
                )

            binding = mutate(bind_goal)
        if not verification_only and not binding.run.metadata["xiaox_runtime"].get("waiting_input"):
            # Preserve native-turn reconciliation; semantic inventory is not an execution prerequisite.
            lifecycle.require_settled_runtime_attempt(binding.run.metadata["xiaox_runtime"])
            if checkpoint_source == "independent_goal_inventory":
                from app.infrastructure.xiaox.model_checkpoint import resume_stored_inventory

                await resume_stored_inventory(store, run_id, actual_config, generation)
        from app.application.agent_runtime.task_complexity import (
            initialize_complexity,
            recognition_instructions,
        )

        def record_native_configuration(run: AgentRun, metadata: dict[str, Any]) -> None:
            # Freeze the live SDK configuration within its original fenced generation.
            # A gateway fallback can have another capacity without changing that SDK.
            metadata["_native_context_config"] = {
                "route_identity": pinned["route_identity"],
                "generation": generation,
                "window": config.context_window,
                "compact_at": config.auto_compact_token_limit,
            }
            capacities = {"context_window": config.context_window}
            if config.auto_compact_token_limit is not None:
                capacities["max_output_tokens"] = config.context_window - config.auto_compact_token_limit
            initialize_complexity(run, model_capacities=capacities)

        binding = mutate(record_native_configuration)
        skill_rules = [
            rule
            for evidence in (binding.run.metadata.get("runtime_goal_contract") or {})
            .get("request", {})
            .get("context_evidence", [])
            if evidence.get("source") == "host_skill" and evidence.get("status") == "completed"
            for rule in evidence.get("rules") or []
        ]
        execution_instructions = system_prompt + recognition_instructions(binding.run)
        if skill_rules:
            execution_instructions += (
                "\n\n宿主为原任务加载并持久保存的技能指导；仅指导操作方法，不新增目标、"
                "工具、权限或审批授权，必须服从上面的工具与结果核验边界：\n"
                + json.dumps(skill_rules, ensure_ascii=False, allow_nan=False)
            )
        developer_instructions: str | None = execution_instructions
        if not verification_only:
            from app.application.agent_orchestrator.run_terminal_metrics import observed_source_sha
            from app.application.agent_runtime.instructions import REPLANNING_STRATEGY_PROMPT
            from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
            from app.domain.task_lifecycle.replanning import POLICY_KEY, pin_planning_instructions

            def pin_instructions(run: AgentRun, _metadata: dict[str, Any]) -> None:
                admitted = "_xiaox_developer_instructions" in run.metadata
                frozen = run.metadata.get("_xiaox_developer_instructions")
                pin_planning_instructions(
                    run,
                    frozen
                    if admitted and isinstance(frozen, str) and frozen
                    else execution_instructions,
                    # Queued tasks retain the source observed at admission;
                    # older admissions without provenance remain unknown.
                    source_sha=run.metadata.get("runtime_planning_source_sha")
                    if admitted
                    else observed_source_sha(),
                    strategy_sha256=run.metadata.get("runtime_replanning_strategy_digest")
                    if admitted
                    else canonical_digest(REPLANNING_STRATEGY_PROMPT),
                )

            if binding.thread_id and POLICY_KEY not in binding.run.metadata:
                # Legacy native threads retain their own saved instructions.
                # Omit the override; do not label today's source as their old policy.
                developer_instructions = None
            else:
                binding = mutate(pin_instructions)
                developer_instructions = binding.run.metadata[POLICY_KEY]["instructions"]
        if verification_only:
            # The same SQL worker lease/grant owns the review. No SDK thread,
            # MCP action or business step is resumed by this branch.
            job = binding.run.metadata[JOB_KEY]

            def resume_review(run: AgentRun, metadata: dict[str, Any]) -> None:
                store._validate_current(run, metadata, generation)
                # Claim the queued review through the original lifecycle edge.
                # Skipping this state leaves a valid verdict unable to commit
                # its final queued -> completed transition in the SQL CAS.
                if run.status == "queued":
                    run.status = "running"
                run.add_event(
                    "runtime.goal.verification.resumed",
                    "已接管原核验检查点，保留原生执行与业务回执",
                    {"job_id": job["job_id"], "generation": generation},
                )

            mutate(resume_review)
            output = job["raw_output"]
            plan_delivery = None
            if structured_delivery(binding):
                from app.application.agent_runtime.plan_delivery import render_action_plan

                plan_delivery = await asyncio.to_thread(render_action_plan, binding, output)
            public_text = (
                plan_delivery.output if plan_delivery is not None else output
            )
            result["thread_id"] = binding.thread_id
            result["session_messages"] = []
            runtime_status = "completed"
            turn_deadline = asyncio.timeout(timeout)
            async with turn_deadline:
                await review_candidate(output, rows, plan_delivery=plan_delivery)
        elif store.get(run_id).run.metadata["xiaox_runtime"].get("waiting_input"):
            runtime_status = "completed"
        elif direct and not checkpoint_source and not office_suffix and (
            relay_text := verified_employee_reply(binding.run, rows)
        ):
            def relay(run: AgentRun, metadata: dict[str, Any]) -> None:
                store._validate_current(run, metadata, generation)
                if run.status == "queued":
                    run.status = "running"
                run.add_event("runtime.employee.reply_relayed", "已核验员工原文，直接转交。",
                              {"child_run_id": rows[0]["child_run_id"]})

            mutate(relay)
            public_text = relay_text
            result["thread_id"] = binding.thread_id
            runtime_status = "completed"
        else:
            read_resume = (binding.metadata.get("read_continuation") or {}).get("generation") == generation - 1
            feedback = _hierarchy_feedback(binding, rows) or (
                None if owner_choice or read_resume else compensation(binding, rows)
            )
            goal_feedback = json.dumps(feedback, ensure_ascii=False) if feedback is not None else None
            remaining = float(binding.run.metadata["xiaox_runtime"]["deadline_at"]) - time.time()
            if remaining <= 0:
                raise XiaoxBindingError("runtime_budget_exhausted", "原任务运行时长预算已耗尽")
            actual_config = replace(actual_config, turn_timeout_seconds=remaining)
            turn_deadline = asyncio.timeout(remaining)
            async with (
                turn_deadline,
                (transport_factory or XiaoxTransport)(actual_config) as active,
            ):
                transport = active
                try:
                    store.authenticate(grant.model_token, "model")
                    thread_id = binding.thread_id
                    quoted_history: list[dict[str, Any]] = []
                    if thread_id:
                        resumed = await active.resume_thread(
                            thread_id, developer_instructions=developer_instructions
                        )
                        if resumed != thread_id:
                            raise XiaoxBindingError(
                                "binding_conflict", "恢复返回了不同的 Xiaox 会话"
                            )
                    else:
                        if developer_instructions is None:
                            raise XiaoxBindingError(
                                "binding_conflict", "新会话缺少已冻结的规划指令"
                            )
                        conversation, quoted_history = _split_conversation_history(binding)
                        thread_id = await active.start_thread(
                            developer_instructions=developer_instructions,
                            **({"history": conversation} if conversation else {}),
                        )
                        store.authenticate(grant.model_token, "model")
                        store.record_thread(run_id, thread_id, generation=generation)
                    result["thread_id"] = thread_id

                    def started(run: AgentRun, metadata: dict[str, Any]) -> None:
                        from app.application.agent_orchestrator.decomposition_quality import (
                            freeze_decomposition_rules,
                        )
                        from app.application.agent_orchestrator.trace_observation import (
                            freeze_trace_rules,
                        )

                        freeze_trace_rules(run)
                        # Freeze the recall rubric here; a later started event would reject it.
                        freeze_decomposition_rules(run)
                        run.status = "running"
                        metadata["runtime_status"] = "running"
                        run.add_event(
                            "runtime.xiaox.started",
                            "Xiaox 执行已开始",
                            {"thread_id": thread_id, "source_sha": observed_source_sha()},
                        )

                    binding = mutate(started)
                    from app.application.agent_runtime.conversation_attachments import (
                        recalled_attachment_view,
                    )
                    from app.domain.task_lifecycle.agent_runtime_contract import goal_answers

                    recalled_patterns, recall_status = await _recall_decomposition_context(binding)
                    store.authenticate(grant.model_token, "model")

                    def record_recall(run: AgentRun, _metadata: dict[str, Any]) -> None:
                        run.metadata["decomposition_experience_recall"] = recall_status
                        run.add_event("decomposition.experience.recalled", data=recall_status)

                    mutate(record_recall)

                    text = _input_text(
                        task,
                        quoted_history,
                        input_data,
                        goal=binding.run.metadata.get("runtime_goal_contract"),
                        answers=goal_answers(binding.run),
                        recalled_attachment=await asyncio.to_thread(
                            recalled_attachment_view, binding.run, binding.context
                        ),
                        decomposition_experiences=recalled_patterns,
                    )
                    if read_resume and (view := read_options(binding, rows)):
                        text += "\n" + json.dumps({"read_recovery": view}, ensure_ascii=False)
                    result["session_messages"] = [{"role": "user", "content": task}]
                    action_schema = None
                    if frozen := binding.run.metadata.get("subtask_contract"):
                        from app.domain.task_lifecycle.subtask_contract import validate_contract

                        contract = validate_contract(frozen)
                        if contract.delivery_kind == "node_outputs":
                            raise XiaoxBindingError(
                                "subtask_delivery_kind_invalid", "原生执行不能冒充节点图交付"
                            )
                        if contract.delivery_kind == "json_text":
                            action_schema = copy.deepcopy(contract.delivery_schema)
                    structured_plan = structured_delivery(binding)
                    if structured_plan:
                        if action_schema is not None:
                            raise XiaoxBindingError(
                                "subtask_delivery_schema_conflict",
                                "方案渲染协议与原子任务 JSON 交付协议冲突",
                            )
                        from app.application.agent_runtime.plan_delivery import (
                            plan_delivery_schema,
                            render_action_plan,
                        )

                        action_schema = await asyncio.to_thread(plan_delivery_schema, binding)
                    turn = AgentTurn(thread_id, binding.run.metadata["xiaox_runtime"][CONTROL_KEY]["limits"])

                    def refresh_lease() -> dict[str, Any]:
                        with observe_read_completion(run_id):
                            return store.observe_model_turn(grant.model_token)

                    def admit(run: AgentRun, metadata: dict[str, Any]) -> None:
                        try:
                            admit_turn(metadata)
                        except ValueError as exc:
                            raise XiaoxBindingError(str(exc), "原任务反馈轮次预算已耗尽") from exc

                    while (attempt := turn.begin(XiaoxBindingError)) is not None:
                        # Admission persists before transport I/O; restart never
                        # replenishes these counters or the original physical model budget.
                        store.begin_runtime_attempt(
                            run_id,
                            generation=generation,
                            host_attempt=attempt,
                            admit=admit,
                        )
                        public_text = ""
                        result.pop("goal_response", None)
                        runtime_status = "running"
                        if goal_feedback is not None:
                            stream = active.stream_turn(None, goal_feedback=goal_feedback, output_schema=action_schema)
                        elif action_schema is not None:
                            stream = active.stream_turn(text, output_schema=action_schema)
                        else:
                            stream = active.stream_turn(text)
                        iterator = stream.__aiter__()
                        pending = asyncio.ensure_future(anext(iterator))
                        wake = run_events.watch_control(run_id)
                        deadline_check = time.monotonic() + _CONTROL_POLL_SECONDS
                        try:
                            while True:
                                done, _ = await asyncio.wait(
                                    {pending, wake}, timeout=max(0, deadline_check - time.monotonic()),
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if wake in done or time.monotonic() >= deadline_check:
                                    run_events.unwatch_control(wake)
                                    wake = run_events.watch_control(run_id)
                                    refresh_lease()
                                    deadline_check = time.monotonic() + _CONTROL_POLL_SECONDS
                                if pending not in done:
                                    continue
                                try:
                                    event = pending.result()
                                except StopAsyncIteration:
                                    if turn.readback:
                                        break
                                    raise XiaoxTransportError(
                                        "xiaox_native_stream_incomplete",
                                        "原生事件流结束但未收到轮次终态",
                                        outcome_unknown=True,
                                    ) from None
                                except (OSError, EOFError) as exc:
                                    # The dispatch intent is already durable. A lost
                                    # transport cannot establish a failed business effect.
                                    raise XiaoxTransportError(
                                        "xiaox_timeout"
                                        if isinstance(exc, TimeoutError)
                                        else "xiaox_connection_lost",
                                        "原生事件传输中断，原业务效果待核对",
                                        outcome_unknown=True,
                                    ) from None
                                method = turn.observe(event, refresh_lease, XiaoxBindingError)
                                if method in lifecycle.METHODS:
                                    # Commit native identity and monotonic lifecycle facts
                                    # before projecting text or progress to any consumer.
                                    # Host feedback attempts are not SDK turn identities.
                                    with observe_read_completion(run_id):
                                        committed = store.record_runtime_event(
                                            run_id,
                                            event,
                                            generation=generation,
                                            host_attempt=attempt,
                                        )
                                    if committed is None:
                                        pending = asyncio.ensure_future(anext(iterator))
                                        continue
                                    data = _event_data(committed)
                                    result["trajectory"].append(
                                        {"round": attempt, "host_attempt": attempt, "event": method, **data}
                                    )
                                    turn.commit(event, data)
                                    if method == "turn/started":
                                        result.update(turn_id=turn.turn_id, rounds=attempt)
                                    if on_event is not None:
                                        emitted = on_event(_public_event(method, data))
                                        if inspect.isawaitable(emitted):
                                            await emitted
                                if method == "turn/plan/updated":
                                    plan_observation = None

                                    def record_plan(
                                        run: AgentRun, metadata: dict[str, Any]
                                    ) -> None:
                                        nonlocal plan_observation
                                        plan_observation = record_sdk_event(
                                            run, metadata, event, round_number=attempt
                                        )
                                        if plan_observation is None:
                                            raise lifecycle.RuntimeEventUnchanged

                                    try:
                                        store.update(run_id, record_plan, generation=generation)
                                    except lifecycle.RuntimeEventUnchanged:
                                        pass
                                    if plan_observation is not None:
                                        result["trajectory"].append(
                                            {"event": method, **plan_observation}
                                        )
                                if method == "turn/completed":
                                    runtime_status = data["status"]
                                    terminal_metadata = store.get(run_id).run.metadata["xiaox_runtime"]
                                    if not lifecycle.native_item_completion_missing(terminal_metadata):
                                        lifecycle.require_settled_runtime_attempt(terminal_metadata)
                                    if not turn.readback:
                                        break
                                pending = asyncio.ensure_future(anext(iterator))
                        finally:
                            run_events.unwatch_control(wake)
                            if not pending.done():
                                pending.cancel()
                                await asyncio.gather(pending, return_exceptions=True)
                            if close_iterator := getattr(iterator, "aclose", None):
                                await close_iterator()
                        if runtime_status != "completed":
                            break
                        # No delta-only message or unfinished tool can authorize an answer.
                        completed = store.get(run_id).run.metadata["xiaox_runtime"]
                        if (output := turn.response(completed)) is None:
                            result["native_item_completion_missing"] = True
                            break
                        if settled_read_stop(completed):
                            break  # Drain only. No feedback attempt, review, or delivery on this stop.
                        public_text = output
                        rows = store.receipt_snapshot(run_id)
                        with observe_read_completion(run_id):
                            binding = store.update(
                                run_id,
                                lambda run, _metadata: record_runtime_progress(
                                    run, rows, turn_id=turn.turn_id
                                ),
                                generation=generation,
                            )
                        progress = binding.run.metadata["xiaox_runtime"]
                        action, superseded, hierarchy_feedback = turn.follow_up(
                            progress, rows, StepOutputs, lambda: _hierarchy_feedback(binding, rows)
                        )
                        if superseded:
                            public_text = ""
                        if action == "hold":
                            break
                        if action == "resume":
                            # Refresh this thread from durable answers after the native turn closes.
                            goal_feedback = None
                            text = _input_text(
                                task,
                                [],
                                input_data,
                                goal=binding.run.metadata["runtime_goal_contract"],
                                answers=goal_answers(binding.run),
                            )
                            continue
                        if hierarchy_feedback:
                            goal_feedback = await recover_without_review(output, rows, action, hierarchy=hierarchy_feedback)
                            continue
                        contract = binding.run.metadata["runtime_goal_contract"]
                        if direct and (
                            recovered_read_candidate(rows)
                            or read_goal_requires_review(contract, rows, output, goal_answers(binding.run))
                            or (rows and outcomes.terminal_read_failure(rows)
                                and all(row.get("state") in {"completed", "failed"} for row in rows))
                        ):
                            output = public_text = bind_office_links(output, office_files(rows, output))
                        elif direct:
                            from app.domain.conversation.services.chat_tool_intent import (
                                is_honest_unavailable_reply,
                                looks_like_raw_sql,
                                requires_host_tool_evidence,
                            )

                            conflicts = employee_numeric_conflicts(output) if not rows and binding.context.get("employee_id") else []
                            missing_file = bool(office_suffix) and all(
                                row.get("read_only") is True and receipt_read_complete(row) for row in rows
                            )
                            needs_evidence = not conflicts and not rows and (
                                completion_mode == "business" or requires_actions(progress[CONTROL_KEY])
                                or any(goal["kind"] in {"read", "write"}
                                       for goal in (contract.get("obligations") or {}).get("goals", ()))
                                or requires_host_tool_evidence(task)
                            )
                            decision = turn.direct_reply(
                                bool(conflicts), missing_file, needs_evidence,
                                needs_evidence and looks_like_raw_sql(task), reserve_retry,
                            )
                            if decision in {"correct", "numeric_conflict"}:
                                public_text = ""
                                if decision == "numeric_conflict":
                                    runtime_status = "failed"
                                    result.update(error_code=decision, error="员工答复数值仍不一致，未通过复核。")
                                    break
                                goal_feedback = json.dumps({
                                    "status": "needs_work", "error_code": "numeric_conflict",
                                    "feedback": "仅更正答复并完整重发，不要调用工具。" + "".join(conflicts),
                                }, ensure_ascii=False)
                                continue
                            if decision == "raw_sql_refused":
                                result.update(
                                    error_code="raw_sql_refused",
                                    error="当前不开放原始 SQL 执行，已拒绝。",
                                    output="当前不开放原始 SQL 执行或删除数据表；请改用受控业务能力。",
                                )
                                break
                            if decision == "request_evidence":
                                from app.infrastructure.xiaox.tool_schemas import (
                                    EXCEL_EXPORT_HINT,
                                    WORD_DRAFT_HINT,
                                )

                                hint = EXCEL_EXPORT_HINT if office_suffix == ".xlsx" else WORD_DRAFT_HINT
                                public_text = ""
                                goal_feedback = json.dumps(
                                    {
                                        "status": "needs_work",
                                        "error_code": "tool_evidence_missing",
                                        "feedback": hint if missing_file else (
                                            "本轮没有调用任何平台工具，未取得回执。先调用本轮已授权的工具，再根据真实结果回答，禁止猜测。"
                                            "execute_read 参数示例（按原任务选用）：企业客户档案总数"
                                            '{"tool_id":"delivery","action":"overview","params":{"sections":["enterprise_customers"]}}；'
                                            '市场商品总数{"tool_id":"market","action":"overview","params":{}}；'
                                            '员工档案{"tool_id":"enterprise_cognition","action":"query","params":{"entity_type":"employee"}}。'
                                            "仅报告实际返回的角色。契约未列出时先检索授权能力，再按契约调用 execute_action。"
                                            "缺少必要信息用 request_input，能力不可用时如实说明。"
                                        ),
                                    },
                                    ensure_ascii=False,
                                )
                                continue
                            if decision == "tool_evidence_missing":
                                if is_honest_unavailable_reply(output):
                                    # An admission does not attest to any other model claims.
                                    unavailable = ("capability_not_found", "permission_denied", "未注册")
                                    public_text = (
                                        "所需工具或动作未注册或未授权，平台未返回可用执行回执，本轮未能完成操作，未提供推测结果。"
                                        if any(token in output for token in unavailable)
                                        else "当前查不到已核实的业务数据，本轮未取得平台工具回执。"
                                    )
                                else:
                                    result["error_code"] = "tool_evidence_missing"
                            break
                        plan_delivery = None
                        if structured_plan:
                            plan_delivery = await asyncio.to_thread(
                                render_action_plan, binding, output
                            )
                            public_text = plan_delivery.output or ""
                            if plan_delivery.unavailable:
                                result["plan_unavailable"] = plan_delivery.output
                        if channel := recovery_channel(
                            turn, binding.run, rows, plan_delivery.output if plan_delivery is not None else output,
                            business=completion_mode == "business", structured=structured_plan,
                        ):
                            routes = None
                            if direct:
                                if not requires_actions(binding.metadata[CONTROL_KEY]):
                                    break
                                routes = read_options(binding, rows)
                                if not routes.get("alternatives"):
                                    break
                            public_text = ""
                            goal_feedback = await recover_without_review(output, rows, channel, routes=routes)
                            continue
                        review = await review_candidate(output, rows, plan_delivery=plan_delivery)
                        binding = store.get(run_id)
                        if direct:
                            # Only an independent, actionable read gap can continue this thread.
                            # Reserve a recheck inside the original limits, never replay a write.
                            if (review.get("status") != "needs_work"
                                    or not requires_actions(binding.metadata[CONTROL_KEY])
                                    or any(row.get("read_only") is not True for row in rows)):
                                break
                            binding = mutate(reserve_review)
                        feedback = turn.compensation(review, lambda: compensation(binding, rows))
                        if feedback is None:
                            break
                        feedback["repair_task"] = binding.metadata[CONTROL_KEY]["repair"]
                        goal_feedback = json.dumps(feedback, ensure_ascii=False)
                    if runtime_status != "completed":
                        await stop(runtime_status)

                except asyncio.CancelledError as exc:
                    cancelled = exc
                    await stop("interrupted" if turn_deadline.expired() else "cancelled")
                    raise
                except BOUNDARY_ERRORS as exc:
                    if not isinstance(exc, (*RECOVERABLE_ERRORS, XiaoxTransportError)):
                        fatal_error = exc
                    await stop("interrupted")
                    raise

    except asyncio.CancelledError as exc:
        cancelled = exc
        runtime_status = "cancelled"
        await stop("cancelled")
    except BOUNDARY_ERRORS as exc:
        # This task boundary must finalize ownership even for a programming bug.
        # Preserve that exception for the HTTP/task caller after durable cleanup;
        # do not translate it into a successful or retriable business result.
        if fatal_error is None and not isinstance(exc, (*RECOVERABLE_ERRORS, XiaoxTransportError)):
            fatal_error = exc
        if isinstance(exc, TimeoutError) and turn_deadline is not None and turn_deadline.expired():
            # asyncio.timeout owns this cancellation and converted it on exit.
            # Only genuine caller cancellation propagates from finalize().
            cancelled = None
        from app.application.agent_runtime.xiaox_runtime_errors import (
            translate_runtime_boundary_error,
        )

        translated = translate_runtime_boundary_error(exc, logger=logger)
        result.update(translated.result_updates())
        boundary_code = translated.actionable.error_code
        if translated.transport_outcome_unknown:
            transport_outcome_unknown = True
        runtime_status = translated.runtime_status
        if grant is None:
            if fatal_error is not None:
                raise fatal_error
            return {
                **result,
                "exit_status": getattr(exc, "code", "failed"),
                "reconciliation_required": translated.reconciliation_required,
            }
        await stop(runtime_status)
    finally:
        try:
            revoke(runtime_status)
        finally:
            if grant is not None:
                await finalize()
    return result


__all__ = ["run_xiaox_agent"]
