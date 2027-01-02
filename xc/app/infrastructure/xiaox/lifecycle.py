"""Persist Codex lifecycle observations in the original run, without scheduling work."""

from __future__ import annotations

import copy
import json
import os
from typing import TYPE_CHECKING, Any, NoReturn

import xcagi_core as core

from app.application.agent_runtime.verification_budget import (
    fold_runtime_time as fold_runtime_time,
)
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

if TYPE_CHECKING:
    from app.application.agent_orchestrator.run_models import AgentRun, RunEvent
    from app.infrastructure.xiaox.binding import XiaoxBindingError

PROTOCOL = core.LIFECYCLE_PROTOCOL
METHODS = core.LIFECYCLE_METHODS
_MAX_EXECUTED_CALLS = 256
MAX_PARALLEL_READ_CEILING = 32


def host_parallel_read_limit() -> int:
    """Bound read concurrency by host configuration, never model input."""
    configured = os.environ.get("XCAGI_XIAOX_PARALLEL_READ_LIMIT")
    if configured is not None:
        try:
            return max(1, min(MAX_PARALLEL_READ_CEILING, int(configured)))
        except ValueError:
            return 1  # Invalid deployment configuration fails conservatively.
    affinity = getattr(os, "sched_getaffinity", None)
    try:
        cpus = len(affinity(0)) if affinity is not None else (os.cpu_count() or 1)
    except OSError:
        cpus = os.cpu_count() or 1
    return max(1, min(8, cpus))

_MAX_CALL_RECEIPT_IDENTITIES = 1024
_ATTEMPT_ADMITTED = "runtime.xiaox.attempt.admitted"
_HOST_EXIT = "runtime.xiaox.attempt.interrupted"
_RECOVERY_COMPACT = "runtime.xiaox.recovery_compaction.completed"


def _dispatch_window(metadata: dict, parallel: bool = True, fingerprint: str | None = None) -> tuple[int, int, int, str]:
    """Borrow immutable SQL snapshot references for the duration of the admission check."""
    limit = host_parallel_read_limit()
    active, slots, refusal = core.dispatch_window(
        metadata.get("calls") or {},
        metadata.get("model_requests") or {},
        (limit, _MAX_EXECUTED_CALLS, _MAX_CALL_RECEIPT_IDENTITIES),
        bool(metadata.get("model_reconciliation_required")), parallel, fingerprint,
    )
    return limit, active, slots, refusal


def parallel_read_capacity(metadata: dict[str, Any]) -> dict[str, int]:
    limit, active, slots, _ = _dispatch_window(metadata)
    held = metadata.get("waiting_input") or metadata.get("active_phase") == "verification"
    return {
        "max_active_children": limit,
        "max_active_write_children": 1,
        "active_children": active,
        "available_parallel_read_slots": 0 if held else slots,
    }


class RuntimeEventUnchanged(Exception):
    """An existing observation needs no SQL write or repeated public notification."""


def _conflict(message: str) -> NoReturn:
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    raise XiaoxBindingError("runtime_event_conflict", message)


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not core.valid_native_identity(value):
        _conflict("运行事件缺少有效的原生身份")
    return value


def _native_error_facts(error: Any) -> dict[str, Any]:
    return core.native_error_facts(error, _parse_diagnostic)


def _parse_diagnostic(raw: str) -> tuple[str, list[str]] | None:
    """Decode the first host envelope, excluding trailing SDK transport text."""
    from app.infrastructure.llm.response_completion import strict_json_loads

    try:
        _, end = json.JSONDecoder().raw_decode(raw)
        envelope = strict_json_loads(raw[:end])
    except (ValueError, RecursionError):
        return None
    facts: tuple[str, list[str]] | None = core.gateway_diagnostic(envelope, True)
    return facts


def _event_fact(event: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        fact, native = core.lifecycle_fact(event, copy.deepcopy)
    except ValueError as exc:
        _conflict(str(exc))
    core.annotate_native_event(fact, native, canonical_digest, _parse_diagnostic)
    return fact, native


native_terminal_observed = core.native_terminal_observed
native_attempt_unsettled = core.native_attempt_unsettled
native_item_completion_missing = core.native_item_completion_missing


def _reduce_host_exit(metadata: dict[str, Any], fact: dict[str, Any]) -> None:
    """Close the local observation, preserving the original native evidence."""
    prior = metadata.get("runtime_attempt") or {}
    if not prior or any(fact.get(key) != prior.get(key) for key in ("generation", "host_attempt", "turn_id")):
        _conflict("宿主中断不属于原派发意图")
    if fact.get("thread_id") != metadata.get("thread_id") or not native_attempt_unsettled(metadata):
        _conflict("宿主中断不得替换原生终态或跨会话")
    if fact.get("reason") not in {"failed", "interrupted", "running", "completed", "cancelled", "paused"}:
        _conflict("宿主中断原因无效")
    if prior.get("host_exit") is not None:
        _conflict("宿主中断已经记录")
    prior["host_exit"] = fact["reason"]
    turn = ((metadata.get("lifecycle") or {}).get("turns") or {}).get(prior.get("turn_id"))
    if turn:
        if turn["state"] not in core.TURN_ENDS:
            turn["state"] = "interrupted"
        for item in turn["items"].values():
            if item["state"] not in core.ITEM_ENDS:
                item["state"] = "interrupted"


def record_host_exit(run: Any, metadata: dict[str, Any], reason: str) -> None:
    prior = metadata.get("runtime_attempt") or {}
    if not native_attempt_unsettled(metadata) or prior.get("host_exit") is not None:
        return
    fact = {key: prior.get(key) for key in ("generation", "host_attempt", "turn_id")}
    fact.update(thread_id=metadata.get("thread_id"), reason=reason)
    _reduce_host_exit(metadata, fact)
    run.add_event(_HOST_EXIT, data=fact)


def released_dispatch(metadata: dict[str, Any], key: str) -> bool:
    """Original market release, no native output or business callbacks. Never invent turn/completed."""
    prior = metadata.get("runtime_attempt") or {}
    turn = ((metadata.get("lifecycle") or {}).get("turns") or {}).get(prior.get("turn_id")) or {}
    requests = metadata.get("model_requests") or {}
    call = requests.get(key) or {}
    diagnostic = call.get("diagnostic") or {}
    release = call.get("reconciled_rejection") or {}
    if call.get("gateway_receipt_state") == "completed":
        from app.infrastructure.billing.model_reservation import PlatformModelReceiptScope
        from app.infrastructure.llm.retry_policy import MODEL_QUOTA_EXHAUSTED, verified_refusal

        scope = PlatformModelReceiptScope(**call["receipt_scope"])
        proven = (
            release.get("code") == MODEL_QUOTA_EXHAUSTED and verified_refusal(scope, release, execution=True)
            and diagnostic.get("failure_kind") == "model_quota_exhausted"
        )
    else:
        proven = (
            call.get("gateway_receipt_state") == "failed"
            and release == {"client_request_id": key, "state": "failed", "retry_safe": True}
            and release.get("retry_safe") is True and diagnostic.get("failure_kind") == "model_request_released"
        )
    return (
        len(requests) == 1 and metadata.get("calls") == {} and not metadata.get("model_reconciliation_required")
        and prior.get("host_exit") == "failed" and prior.get("host_attempt") == 1
        and turn.get("generation") == prior.get("generation") and turn.get("state") == "interrupted"
        and turn.get("items") == {} and call.get("portable_fallback") is True
        and call.get("purpose") == "execution" and call.get("gateway_kind") == "market"
        and proven and call.get("state") == "failed" and (call.get("receipt_scope") or {}).get("key_source") == "platform"
        and diagnostic.get("output_started") is False and diagnostic.get("outcome") == "not_started"
        and call.get("cost_units") == 0 and (call.get("usage") or {}).get("total_tokens") == 0
        and not any(call.get(field) for field in ("observed_model", "provider_response_id", "provider_response_digest"))
    )


def require_settled_runtime_attempt(metadata: dict[str, Any]) -> None:
    """An unfinished native dispatch cannot be replayed from a later host start."""
    if native_attempt_unsettled(metadata):
        key = metadata.get("released_model_attempt")
        prior = metadata.get("runtime_attempt") or {}
        if key and metadata.get("generation") == prior.get("generation", 0) + 1 and released_dispatch(metadata, key):
            return
        from app.infrastructure.xiaox.binding import XiaoxBindingError

        raise XiaoxBindingError(
            "runtime_event_reconciliation_required", "原 SDK 派发意图尚无确定终态，请核对原回执"
        )


def begin_runtime_attempt(
    run: Any, metadata: dict[str, Any], *, generation: int, host_attempt: int
) -> None:
    """Fence the host intent before the SDK can call back with a tool request."""
    _admit_runtime_attempt(metadata, generation=generation, host_attempt=host_attempt)
    run.add_event(
        _ATTEMPT_ADMITTED,
        data={"generation": generation, "host_attempt": host_attempt},
    )


def _admit_runtime_attempt(metadata: dict[str, Any], *, generation: int, host_attempt: int) -> None:
    """Share dispatch-intent admission with the original SQL history replay."""
    if error := core.admit_lifecycle_attempt(metadata, generation, host_attempt, require_settled_runtime_attempt):
        _conflict(error)
    metadata["runtime_attempt"] = {
        "generation": generation,
        "host_attempt": host_attempt,
        "turn_id": "",
    }


def call_origin(metadata: dict[str, Any], *, generation: int) -> dict[str, Any]:
    """Bind the host intent, which may precede observation of the native Turn ID."""
    attempt = metadata.get("runtime_attempt") or {}
    if attempt.get("generation") == generation and metadata.get("thread_id"):
        return {
            "thread_id": metadata["thread_id"],
            "turn_id": attempt.get("turn_id") or "",
            "host_attempt": attempt["host_attempt"],
        }
    turn_id = metadata.get("turn_id")
    turn = ((metadata.get("lifecycle") or {}).get("turns") or {}).get(turn_id) or {}
    if turn.get("generation") == generation and turn.get("state") == "running":
        return {
            "thread_id": turn["thread_id"],
            "turn_id": turn_id,
            "host_attempt": turn["host_attempt"],
        }
    return {}


def _advance_lifecycle(
    metadata: dict[str, Any], fact: dict[str, Any], *, generation: int, host_attempt: int
) -> dict[str, Any]:
    """One reducer serves live observation and the SQL append-only contract."""
    if error := core.lifecycle_refusal(metadata, fact, generation, host_attempt):
        _conflict(error)
    attempt = metadata.get("runtime_attempt") or {}
    ledger = metadata.setdefault("lifecycle", {"version": 1, "sequence": 0, "turns": {}})
    turns = ledger["turns"]
    turn_id, item_id = fact["turn_id"], fact["item_id"]
    turn = turns.get(turn_id)
    if turn is None:
        turn = turns[turn_id] = {
            "thread_id": fact["thread_id"],
            "generation": generation,
            "host_attempt": host_attempt,
            "state": "unknown",
            "items": {},
            "seen": {},
        }
        metadata["turn_id"] = turn_id
    target: dict[str, Any] = turn
    if item_id is not None:
        target = turn["items"].setdefault(
            item_id, {"type": fact["item_type"], "state": "unknown", "seen": {}}
        )
    state = core.project_native_receipt(fact, turn, target, ledger, attempt, metadata)
    if state == "conflict":
        _conflict("相同运行事件身份出现不同的原始回执")
    if state == "unchanged":
        raise RuntimeEventUnchanged
    return target


_stage_summary = core.lifecycle_summary


def _matches_action(fact: dict, call: dict, server: Any, tool: Any) -> bool:
    """Correlate a native tool item, without granting dispatch or proving the effect."""
    return (
        (fact.get("item_type"), server, tool, fact.get("method"))
        == ("mcpToolCall", "xcmax", "execute_action", "item/completed")
        and all(call.get(k) == fact[k] for k in ("thread_id", "turn_id", "generation"))
    )


def reduce_runtime_event(
    run: AgentRun, metadata: dict[str, Any], event: dict[str, Any], *, generation: int, host_attempt: int
) -> RunEvent:
    """Pure mutation retried only by the existing SQL run CAS boundary."""
    fact, native = _event_fact(event)
    target = _advance_lifecycle(metadata, fact, generation=generation, host_attempt=host_attempt)
    arguments = native.get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}
    call_id = arguments.get("call_id")
    call = metadata.get("calls", {}).get(call_id) if isinstance(call_id, str) else None
    if call is not None and _matches_action(fact, call, native.get("server"), native.get("tool")):
        operation = {key: arguments.get(key) for key in ("tool_id", "action", "params")}
        if call.get("fingerprint") == canonical_digest(operation):
            target["call_id"] = call_id
            fact.update(call_id=call_id, child_run_id=call.get("child_run_id") or None)
    if summary := _stage_summary(fact, target):
        # The summary and its source observation share one immutable SQL event.
        # A duplicate SDK notice or failed CAS cannot publish a second summary.
        fact["stage_summary"] = summary
    return run.add_event("runtime.xiaox." + fact["method"].replace("/", "."), data=fact)


def _validate_recovery_compaction(metadata: dict[str, Any], fact: dict[str, Any]) -> None:
    attempt = metadata.get("runtime_attempt") or {}
    if (
        _identity(fact.get("thread_id")) != metadata.get("thread_id")
        or _identity(fact.get("turn_id")) == attempt.get("turn_id")
        or not native_terminal_observed(metadata)
        or fact.get("generation") != metadata.get("generation")
        or any(fact.get(key) != attempt.get(key) for key in ("generation", "host_attempt"))
    ):
        _conflict("恢复压缩回执与已结束的原执行轮次不匹配")
    _identity(fact.get("item_id"))


def record_recovery_compaction(run: Any, metadata: dict[str, Any], receipt: dict[str, Any]) -> None:
    # SDK maintenance uses a distinct turn. It is evidence for the original
    # run, without admitting another execution attempt or advancing its tools.
    fact = {key: receipt.get(key) for key in ("thread_id", "turn_id", "item_id")}
    attempt = metadata.get("runtime_attempt") or {}
    fact.update(
        protocol=PROTOCOL,
        generation=attempt.get("generation"),
        host_attempt=attempt.get("host_attempt"),
    )
    _validate_recovery_compaction(metadata, fact)
    run.add_event(_RECOVERY_COMPACT, data=fact)


def preserve_lifecycle_evidence(run: Any, previous: Any, *, cas: bool) -> None:
    """Ordinary stale saves cannot manufacture or erase native lifecycle history."""
    previous_metadata = previous.metadata.get("xiaox_runtime") or {}
    prior = previous_metadata.get("lifecycle")
    current = (run.metadata.get("xiaox_runtime") or {}).get("lifecycle")

    from app.application.agent_orchestrator.run_events import _RUNEVENT

    incoming = core.event_delta(
        previous, run, PROTOCOL, lifecycle=(_ATTEMPT_ADMITTED, _HOST_EXIT, _RECOVERY_COMPACT),
        layout=_RUNEVENT, retain=not cas,
    )
    if not cas:
        run.events = incoming
        if prior is None and current is not None:
            run.metadata["xiaox_runtime"].pop("lifecycle", None)
        return
    if incoming is None:
        _conflict("已持久化的运行事件不能改写")
    metadata = run.metadata.get("xiaox_runtime") or {}
    expected = {key: copy.deepcopy(metadata.get(key)) for key in ("thread_id", "generation")}
    expected["runtime_attempt"] = copy.deepcopy(previous_metadata.get("runtime_attempt"))
    expected["turn_id"] = previous_metadata.get("turn_id")
    if previous_metadata.get("released_model_attempt"):
        for field in ("released_model_attempt", "model_requests", "calls", "model_reconciliation_required"):
            expected[field] = previous_metadata.get(field)
    if prior is not None:
        expected["lifecycle"] = copy.deepcopy(prior)
    for event in incoming:
        fact = copy.deepcopy(event.data)
        if event.run_id != run.run_id or fact.get("run_id") != run.run_id:
            _conflict("新增运行事件没有绑定原任务")
        if event.event_type == _RECOVERY_COMPACT:
            if fact.get("protocol") != PROTOCOL:
                _conflict("恢复压缩回执协议无效")
            _validate_recovery_compaction(expected, fact)
            continue
        if event.event_type == _HOST_EXIT:
            _reduce_host_exit(expected, fact)
            continue
        if event.event_type == _ATTEMPT_ADMITTED:
            _admit_runtime_attempt(
                expected, generation=fact.get("generation"), host_attempt=fact.get("host_attempt")
            )
            continue
        method = fact.get("method")
        if method not in METHODS or event.event_type != "runtime.xiaox." + method.replace("/", "."):
            _conflict("新增运行事件没有绑定原任务和原生生命周期")
        try:
            core.validate_lifecycle_fact(fact)
        except ValueError as exc:
            _conflict(str(exc))
        try:
            target = _advance_lifecycle(
                expected,
                fact,
                generation=fact.get("generation"),
                host_attempt=fact.get("host_attempt"),
            )
        except RuntimeEventUnchanged:
            _conflict("重复原生事件不能再次推进持久版本")
        if any(
            fact.get(key) != event.data.get(key)
            for key in ("sequence", "previous_status", "next_status")
        ):
            _conflict("原生状态转换与原始事件不一致")
        # Older records/writers may lack a summary; never invent one on read.
        # New summaries must match the original lifecycle state in this transaction.
        if "stage_summary" in fact:
            summary = _stage_summary(fact, target)
            if not summary or fact["stage_summary"] != summary:
                _conflict("阶段性总结与原始运行事件不一致")
        if fact.get("call_id"):
            call = metadata.get("calls", {}).get(fact["call_id"]) or {}
            if (
                not _matches_action(fact, call, fact.get("tool_id"), fact.get("action"))
                or (call.get("child_run_id") or None) != fact.get("child_run_id")
            ):
                _conflict("原生条目没有对应的原业务调用身份")
            target["call_id"] = fact["call_id"]
    if current != expected.get("lifecycle") or (
        current is not None and metadata.get("turn_id") != expected.get("turn_id")
    ):
        _conflict("运行生命周期必须由同事务的原始事件归约")
    if metadata.get("runtime_attempt") != expected.get("runtime_attempt"):
        _conflict("原 SDK 派发意图必须保留并由同事务的原始事件归约")


def publication_error_in_session(
    store: Any,
    db: Any,
    run: AgentRun,
    metadata: dict[str, Any],
    *,
    generation: int | None = None,
    credential_current: bool | None = None,
) -> XiaoxBindingError | None:
    """Fence success publication without denying evidence or shutdown writes."""
    from app.application.agent_orchestrator.subtask_contract_sql import (
        _parent_reconciliation_required,
    )
    from app.application.agent_orchestrator.task_models import mod_id_of_run, tenant_id_of_run
    from app.db.models.agent import AgentRunRecord, AgentTaskCommandRecord
    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        _bound_actor,
    )
    from app.infrastructure.xiaox.binding import XiaoxBindingError, _identity

    def locked(model: Any, **scope: Any) -> Any:
        # Never publish from a stale identity map or wait on a concurrent revocation.
        query = db.query(model).filter_by(**scope).populate_existing()
        return query.with_for_update(skip_locked=True).one_or_none()

    try:
        if generation is not None and metadata.get("generation") != generation:
            raise XiaoxBindingError("token_invalid", "原运行授权已被更新")
        current, seen, contracted = run, set(), False
        for _ in range(16):
            if current.run_id in seen:
                raise XiaoxBindingError("owner_changed", "任务父子关联形成循环")
            seen.add(current.run_id)
            command = (
                db.query(AgentTaskCommandRecord)
                .filter_by(run_id=current.run_id)
                .order_by(
                    AgentTaskCommandRecord.created_at.desc(),
                    AgentTaskCommandRecord.command_id.desc(),
                )
                .first()
            )
            if command is not None and command.status in {"requested", "applied"}:
                if command.action in {"cancel", "pause"}:
                    code = "cancelled" if command.action == "cancel" else "paused"
                    raise XiaoxBindingError(code, "任务已请求取消或暂停，原回执保留")
            if current.status in {"cancelled", "paused"}:
                raise XiaoxBindingError(current.status, "任务已取消或暂停，原回执保留")
            if (
                (current.metadata.get("recovery") or {}).get("state") == "manual_reconciliation_required"
                or (
                    current.metadata.get("non_retryable")
                    and (not contracted or _parent_reconciliation_required(db, current))
                )
            ):
                raise XiaoxBindingError("reconciliation_required", "原业务效果尚需核对")
            parent_id = (current.metadata.get("runtime_context") or {}).get("parent_run_id")
            if not parent_id:
                break
            parent = locked(AgentRunRecord, run_id=parent_id)
            parent_run = store.repository._record_to_run(parent) if parent is not None else None
            if parent_run is None or (
                parent_run.user_id,
                tenant_id_of_run(parent_run),
                mod_id_of_run(parent_run),
            ) != (run.user_id, tenant_id_of_run(run), mod_id_of_run(run)):
                raise XiaoxBindingError("owner_changed", "原父任务归属或控制状态不可核验")
            contracted = bool(current.metadata.get("subtask_contract"))
            if contracted:
                from app.application.agent_orchestrator.subtask_contracts import (
                    validate_subtask_binding,
                )
                from app.domain.task_lifecycle.subtask_contract import SubtaskContractError

                try:
                    validate_subtask_binding(current, parent_run)
                except SubtaskContractError as exc:
                    raise XiaoxBindingError(exc.code, str(exc)) from exc
            current = parent_run
        else:
            raise XiaoxBindingError("owner_changed", "任务父子关联层级超限")
        context = run.metadata.get("runtime_context") or {}
        if "_credential_authorization" in context and credential_current is not True:
            raise XiaoxBindingError("owner_changed", "原调用凭据已失效或无法核验，输出未发布")
        binding = context.get("_actor_authorization") or {}
        if type(binding.get("session_row_id")) is not int or not str(run.user_id).isdecimal():
            raise AgentModAuthorizationError("原账号会话绑定无效")
        user = locked(User, id=int(run.user_id))
        session = locked(UserSession, id=binding["session_row_id"])
        if user is None or session is None:
            raise AgentModAuthorizationError("原账号会话已失效或正在变更")
        actor = _bound_actor(context, session=db)
        if str(actor.id) != run.user_id or metadata.get("identity_digest") != _identity(run):
            raise AgentModAuthorizationError("原账号或业务范围已变化")
        store._validate_goal(run, metadata)
        conversation = context.get("conversation_id") or context.get("session_id")
        if conversation and not context.get("_mod_authorization"):
            from app.db.models.ai import AIConversationSession
            from app.domain.conversation.storage_scope import storage_tenant

            row = locked(
                AIConversationSession, public_session_id=conversation, user_id=actor.id,
                scope_tenant_id=storage_tenant(actor.id, str(context.get("tenant_id") or "")),
                scope_mod_id="",
            )
            if (
                row is None
                or row.user_id != actor.id
                or row.deleted_at is not None
                or type(context.get("_conversation_revision")) is not int
                or row.revision != context["_conversation_revision"]
            ):
                raise XiaoxBindingError("conversation_changed", "原会话已变更，输出未发布")
    except AgentModAuthorizationError:
        return XiaoxBindingError("owner_changed", "原账号授权已变更，输出未发布")
    except XiaoxBindingError as exc:
        return exc
    return None


def claim_call_in_store(
    store: Any,
    run_id: str,
    call_id: str,
    *,
    tool_id: str,
    action: str,
    params: dict[str, Any],
    read_only: bool,
    generation: int,
    cost_units: int = 0,
    isolated_artifact: bool = False,
    parallel_read: bool = False,
    free_query: bool = False,
    goal_node_id: str = "",
    schema_digest: str | None = None,
) -> tuple[dict[str, Any], bool]:
    from app.application.agent_orchestrator.run_models import utc_now_iso
    from app.application.agent_runtime.verification_budget import _child_reader
    from app.application.tenant_workspace_prefs import workspace_execution_level
    from app.domain.task_lifecycle.budget import budget_exceeded_payload
    from app.domain.task_lifecycle.subtask_contract import schema_check_scope
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 160:
        raise XiaoxBindingError("invalid_call", "工具调用标识无效")
    if type(cost_units) is not int or cost_units < 0:
        raise XiaoxBindingError("invalid_cost", "工具计费契约无效")
    if type(parallel_read) is not bool or (
        parallel_read and (not read_only or isolated_artifact)
    ):
        raise XiaoxBindingError("invalid_arguments", "并行只允许宿主确认的低风险只读动作")
    if not isinstance(goal_node_id, str) or len(goal_node_id) > 80:
        raise XiaoxBindingError("hierarchy_node_required", "任务目标标识无效")
    fingerprint = canonical_digest({"tool_id": tool_id, "action": action, "params": params})
    # Business identity belongs to the server. A fresh model call id must not
    # create a second copy of the same effect within the same authorized turn.
    operation = canonical_digest([run_id, fingerprint, call_id if read_only else "effect"])
    # Task identity is a persistence protocol, not the display name.
    child_task_id = f"codex_{operation[:40]}"
    renamed_task_id = f"xiaox_{operation[:40]}"
    created = False

    @schema_check_scope()
    def claim(run: Any, metadata: dict[str, Any]) -> None:
        nonlocal created
        created = False
        operation_task_id, legacy_task_id = child_task_id, renamed_task_id
        repair_sources = []
        if metadata.get("active_phase") == "verification":
            raise XiaoxBindingError("verification_only", "独立核验阶段不能派发业务工具")
        if metadata.get("waiting_input"):
            raise XiaoxBindingError("waiting_user", "请先补充原任务所需信息")
        if not run.metadata.get("runtime_goal_contract"):
            raise XiaoxBindingError("goal_required", "原任务缺少持久目标合同")
        if not read_only and run.metadata.get("runtime_completion_mode") == "reply":
            raise XiaoxBindingError("goal_mismatch", "回复任务不能申请业务写入")
        calls = metadata.setdefault("calls", {})
        existing = calls.get(call_id)
        if existing is None and (resume := metadata.get("read_continuation")):
            if not read_only or isolated_artifact or tool_id in resume["origins"]:
                raise XiaoxBindingError("read_origin_closed", "原单只允许继续其他授权只读路径")
        if read_only and existing is None and calls:
            from app.infrastructure.xiaox.read_recovery import stopped_origin

            if stopped_origin(calls, tool_id, action, run.metadata.get("runtime_context")):
                raise XiaoxBindingError("read_origin_closed", "原来源已拒绝或限流，本轮禁止继续访问")
        if existing is not None and existing["fingerprint"] != fingerprint:
            raise XiaoxBindingError("call_conflict", "同一调用标识不能改变操作内容")
        plan = run.metadata.get("runtime_hierarchy")
        node: dict[str, Any] = {}
        if (plan and not goal_node_id) or (goal_node_id and not plan):
            raise XiaoxBindingError("hierarchy_node_required", "动作必须绑定原计划的原子目标")
        if existing is not None and existing.get("goal_node_id", "") != goal_node_id:
            raise XiaoxBindingError("hierarchy_call_conflict", "原调用不能改绑另一任务目标")
        if plan:
            planned_capability = ((plan.get("nodes") or {}).get(goal_node_id) or {}).get(
                "capability"
            ) or {}
            if planned_capability.get("schema_digest") != schema_digest:
                raise XiaoxBindingError(
                    "hierarchy_capability_mismatch",
                    "动作契约与目标计划不一致，请读取原任务回执",
                )

        def check_identity() -> str:
            # Recheck each SQL snapshot. A new alias needs a receipt slot but no dispatch.
            *_, reason = _dispatch_window(metadata, parallel_read, fingerprint)
            if reason == "receipt_limit":
                raise XiaoxBindingError("call_limit", "原回执别名已达到上限")
            return reason

        siblings = []
        # A direct read can also have settled siblings. Never group mixed or in-flight work.
        if read_only and existing is None and all(
            row.get("read_only") is True and row.get("state") == "completed"
            and bool(row.get("goal_node_id")) == bool(plan)
            and isinstance(row.get("child_run_id"), str) and row["child_run_id"]
            for row in calls.values()
        ):
            siblings = list(dict.fromkeys(row["child_run_id"] for row in calls.values()))
        if plan and existing is None:
            from app.domain.task_lifecycle.hierarchy import (
                HierarchyError,
                validate_hierarchy_call,
            )
            from app.infrastructure.xiaox.binding import XiaoxBinding
            from app.infrastructure.xiaox.receipts import read_call_receipt, receipt_groups

            issued = [row for row in calls.values() if row.get("goal_node_id") == goal_node_id]
            if issued:
                if any(row["fingerprint"] != fingerprint for row in issued):
                    raise XiaoxBindingError(
                        "hierarchy_call_conflict", "目标已有原业务调用，不能更换内容或重复执行"
                    )
                check_identity()
                calls[call_id] = copy.deepcopy(issued[0])
                return
            groups = receipt_groups(calls)
            dependencies = plan.get("execution_dependencies")
            if (
                plan.get("replacements") or not isinstance(dependencies, dict)
                or dependencies.get(goal_node_id) != []
            ):
                siblings = []
            read_child = _child_reader(store.repository, siblings)
            evidence = {}
            for ids in groups.values():
                row = calls[ids[0]]
                if row.get("goal_node_id"):
                    receipt = read_call_receipt(
                        store, XiaoxBinding(run), row, read_child=read_child
                    )
                    for identity in ids:
                        evidence[identity] = dict(
                            calls[identity], receipt=receipt, state=receipt["status"]
                        )
            try:
                node = validate_hierarchy_call(
                    plan,
                    evidence,
                    node_id=goal_node_id,
                    tool_id=tool_id,
                    action=action,
                    schema_digest=schema_digest,
                )
            except HierarchyError as exc:
                raise XiaoxBindingError(exc.code, str(exc)) from exc
            repair_sources = node.get("repair_sources", [])
            if repair_sources:
                if not read_only and any(
                    row["fingerprint"] == fingerprint
                    and row.get("goal_node_id") not in repair_sources
                    for row in calls.values()
                ):
                    raise XiaoxBindingError(
                        "hierarchy_call_conflict", "替代节点不能重放其他目标已登记的业务效果"
                    )
                # This explicit forward-repair attempt follows a proved
                # no-effect rejection. Keep its lineage and original failed
                # call, while retries of this new node share one identity.
                repair = canonical_digest(
                    [run_id, fingerprint, "repair", goal_node_id, repair_sources]
                )
                operation_task_id = legacy_task_id = f"codex_{repair[:40]}"
        matches = [
            c for c in calls.values() if c["child_task_id"] in (operation_task_id, legacy_task_id)
        ]
        if len({c["child_task_id"] for c in matches}) > 1 or any(
            c["fingerprint"] != fingerprint for c in matches
        ):
            raise XiaoxBindingError(
                "reconciliation_required", "同一业务操作存在冲突的历史子任务，禁止重放"
            )
        from app.domain.office_draft import DRAFT, OFFICE_ACTION

        draft = (tool_id, action) == OFFICE_ACTION and DRAFT in params
        if draft and (matches or existing):
            from app.infrastructure.xiaox.office_drafts import original_scope

            current_scope = original_scope(run)
            for row in matches or [existing]:
                if any(
                    (row.get("draft_scope") or {}).get(k) != v
                    for k, v in current_scope.items()
                ):
                    raise XiaoxBindingError("draft_scope_changed", "草稿原请求与本轮不同")
        if existing is not None:
            return
        refusal = check_identity()
        if matches:
            if any(row.get("goal_node_id", "") != goal_node_id for row in matches):
                raise XiaoxBindingError(
                    "hierarchy_call_conflict", "同一业务效果不能充当另一目标的新执行回执"
                )
            calls[call_id] = copy.deepcopy(matches[0])
            return
        store.check_tool_start(metadata, generation)
        from app.domain.employee.trigger_binding import event_repair_limits

        tokens, steps, _ = event_repair_limits(run.metadata.get("runtime_context") or {})
        if (tokens or steps) and tool_id in {"employee", "super_employee", "xcmax_workflow"}:
            raise XiaoxBindingError(
                "employee_patch_budget_scope", "专项修复不能委派至未纳入原预算的执行循环"
            )
        if refusal == "call_limit":
            raise XiaoxBindingError("call_limit", "任务工具调用已达到上限")
        from app.domain.task_lifecycle.execution_migration import (
            MigrationError,
            assert_dispatch_unfrozen,
        )

        try:
            assert_dispatch_unfrozen(run.metadata.get("runtime_migrations") or {}, goal_node_id)
        except MigrationError as exc:
            raise XiaoxBindingError(exc.code, str(exc)) from exc
        # Isolated file outputs retain write receipts and reservations, but
        # they do not spend the enterprise's business mutation allowance.
        # Owner memory is a write subject to the selected level, approval and
        # reservations, but does not require enterprise business entitlements.
        owner_memory = tool_id == "memory_v2" and action in {
            "propose_candidate", "confirm", "reject", "correct", "delete",
        }
        level = (
            workspace_execution_level(
                run.metadata.get("runtime_context") or {}, business_write=not owner_memory
            )
            if not read_only and not isolated_artifact
            else None
        )
        if level == 1:
            raise XiaoxBindingError("autonomy_level_denied", "当前为 L1，仅可对话和只读查询")
        if level == 2 and (
            tool_id in {"xcmax_workflow", "employee"}
            or any(
                not (item.get("read_only") or item.get("isolated_artifact"))
                for item in calls.values()
            )
        ):
            raise XiaoxBindingError("autonomy_level_denied", "L2 每项任务仅允许一次明确的业务操作")
        if refusal:
            code, message = {
                "reconciliation_required": ("reconciliation_required", "原模型计量结果尚待核对，未创建业务任务"),
                "reserved": ("call_in_progress", "原模型请求尚未结束，请先等待其计量回执"),
                "waiting_user": ("waiting_user", "请先处理原业务任务的审批"),
                "call_in_progress": ("call_in_progress", "原业务任务尚未结束，请先读取其回执"),
            }[refusal]
            raise XiaoxBindingError(code, message)
        from app.application.agent_orchestrator.subtask_contracts import (
            recorded_budget_units,
            unaccounted_child_budget,
        )
        from app.application.agent_runtime.verification_budget import (
            parent_model_step_headroom,
            verification_reserve,
        )
        from app.domain.task_lifecycle.subtask_contract import SubtaskContractError

        _, verification_cost = verification_reserve(metadata)
        try:
            reserved = recorded_budget_units(run.metadata, "reserved_cost_units")
            # Cost may change during verification. Re-read at the budget fence.
            if siblings and set(siblings) != set(run.metadata.get("child_results") or {}):
                siblings = []
            child_commitments = unaccounted_child_budget(
                run, _child_reader(store.repository, siblings, budget_only=True)
            )
        except SubtaskContractError as exc:
            raise XiaoxBindingError(exc.code, str(exc)) from exc
        committed = reserved + child_commitments + verification_cost
        if budget_exceeded_payload(run, additional_cost_units=committed + cost_units, scope="xiaox_child"):
            raise XiaoxBindingError("budget_exceeded", "父任务剩余预算不足，未创建业务任务")
        budget = run.metadata.get("ai_cost_budget_units")
        scope = None
        if node.get("budget_units") is not None:
            if plan is None:
                raise XiaoxBindingError("hierarchy_node_required", "子目标预算缺少原目标计划")
            scope = core.remaining_scope_budget(
                node["budget_scope_limits"],
                {key: n["parent_node_id"] for key, n in plan["nodes"].items()},
                {c["child_task_id"]: (
                    [c.get("goal_node_id") or "", *(c.get("repair_source_node_ids") or [])],
                    int(c.get("accounted_cost_units") or 0) + int(c.get("reservation_units") or 0),
                ) for c in calls.values()},
            )
        capacity, reservation, reason = core.child_budget(
            cost_units, parallel_read, committed + int(run.metadata.get("ai_cost_units_total") or 0),
            parent_model_step_headroom(run.metadata), int(budget) if budget is not None else None, scope,
        )
        if reason == "budget_required":
            raise XiaoxBindingError(reason, "有费用的并行查询需要原任务明确预算上限")
        if reason:
            message = "子目标预算不足，未创建业务任务" if reason == "scope" else "原任务剩余预算不足"
            raise XiaoxBindingError("budget_exceeded", message)
        run.metadata["reserved_cost_units"] = reserved + reservation

        publication = {}
        if draft:
            from app.infrastructure.xiaox.office_drafts import bind_draft_claim

            publication["draft_scope"] = bind_draft_claim(run, calls, params, store)
        calls[call_id] = {
            **publication,
            "fingerprint": fingerprint,
            "tool_id": tool_id,
            "action": action,
            "params": copy.deepcopy(params),
            "child_task_id": operation_task_id,
            "child_run_id": "",
            "state": "claimed",
            "receipt": {},
            "read_only": read_only,
            **({"parallel_read": True} if parallel_read else {}),
            **({"free_query": True} if read_only and free_query else {}),
            **({"isolated_artifact": True} if isolated_artifact else {}),
            "created_at": utc_now_iso(),
            "generation": generation,
            **call_origin(metadata, generation=generation),
            "reservation_units": reservation,
            "reservation_state": "held",
            "accounted_cost_units": 0,
            "budget_units": capacity,
            **({"repair_source_node_ids": repair_sources} if repair_sources else {}),
            **(
                {
                    "goal_node_id": goal_node_id,
                    "hierarchy_plan_version": plan["version"],
                    "hierarchy_parent_node_id": node["parent_node_id"],
                    "narrowed_allowed_actions": node.get("allowed_actions"),
                    "context_keys": node.get("context_keys"),
                }
                if plan
                else {}
            ),
        }
        created = True

    binding = store.update(run_id, claim, generation=generation)
    return binding.call_snapshot(call_id), created
