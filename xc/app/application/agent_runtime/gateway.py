"""Bind authenticated product requests to the local Xiaox runtime.

Requests supply neither credentials nor a provider. The host binds the original goal
without preplanning business actions; a Xiaox invocation never falls back into another engine.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import sys
from collections.abc import Callable
from typing import Any, Literal

import xcagi_core
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.application.agent_orchestrator.run_lifecycle import continuation_conversation_error
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.run_repository import get_agent_run_repository
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.runtime_context import merge_runtime_context
from app.application.agent_orchestrator.task_context import apply_task_context
from app.application.agent_runtime import instructions as runtime_instructions
from app.application.agent_runtime.configuration import get_account_runtime_settings
from app.application.agent_runtime.goal_admission import (
    trusted_runtime_context as _trusted_context,
)
from app.application.agent_runtime.instructions import (
    frozen_developer_instructions as _frozen_developer_instructions,
)
from app.application.agent_runtime.instructions import goal_instructions as _goal_instructions
from app.application.agent_runtime.public_result import (
    _failure,
    public_runtime_result,
    request_persistence_uncertain,
)
from app.application.agent_runtime.runtime_error_surface import apply_setup_failure
from app.application.agent_runtime.verification_budget import (
    INTERACTIVE_BUDGET_KEY,
    interactive_query_budget,
)
from app.application.agent_runtime.xiaox_runtime import run_xiaox_agent
from app.application.agent_task_context import publish_admitted_chat_run
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.domain.task_lifecycle.agent_runtime_results import base_runtime_result
from app.domain.task_lifecycle.budget import apply_ai_budget_metadata, extract_ai_cost_budget_units
from app.domain.task_lifecycle.subtask_contract import SubtaskContractError
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
from app.infrastructure.llm.response_completion import required_model_capabilities
from app.infrastructure.xiaox import queued_runtime
from app.infrastructure.xiaox.binding import (
    XiaoxBindingError,
    XiaoxBindingStore,
    validate_model_routes,
)
from app.infrastructure.xiaox.local_server import LocalRuntimeServer
from app.infrastructure.xiaox.policy import (
    NATIVE_TRANSPORT,
    RuntimePolicyError,
    RuntimeSettings,
    runtime_settings,
)
from app.infrastructure.xiaox.queued_runtime import admit_runtime_request
from app.infrastructure.xiaox.tools import XiaoxToolBridge
from app.node_role import passive_node_enabled
from app.utils.operational_errors import RECOVERABLE_ERRORS, operational_failure_category

logger = logging.getLogger(__name__)
_GATEWAY_OPERATIONAL_ERRORS = RECOVERABLE_ERRORS + (SQLAlchemyTimeoutError,)


def _log_gateway_failure(stage: str, error: Exception, *, run_id: str, admitted: bool) -> str:
    # Never log exception messages, SQL parameters, model credentials or user goals.
    kind = (
        "database_pool_timeout"
        if isinstance(error, SQLAlchemyTimeoutError)
        else operational_failure_category(error)
    )
    logger.warning(
        "Xiaox gateway failure stage=%s kind=%s error_type=%s admitted=%s run_id=%s",
        stage,
        kind,
        type(error).__name__,
        admitted,
        run_id,
    )
    return kind


def _workspace_authorized(context: dict, *, eligible: bool = True, previous: bool | None = None) -> bool:
    """Use the revalidated host session, never a client-supplied workspace flag."""
    from app.application.agent_runtime.chat import xiaox_admin

    grant = xcagi_core.wire_workspace(context, sys.platform, eligible, xiaox_admin, previous)
    if grant is None:
        raise XiaoxBindingError("owner_changed", "原任务的本地执行权限已变化")
    return bool(grant)


def _actions(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(
        not isinstance(action, str) or not action.strip() or "." not in action for action in value
    ):
        raise XiaoxBindingError("invalid_allowed_actions", "员工工具授权列表无效")
    return sorted(set(value))


def _same_owner(
    run: AgentRun,
    incoming: dict[str, Any],
    owner: str,
    *,
    ancestor: bool = False,
    initial: bool = False,
) -> None:
    original = run.metadata.get("runtime_context") or {}
    if run.user_id != owner:
        raise XiaoxBindingError("owner_changed", "原任务不属于当前登录账号")
    patch = xcagi_core.thread_owner_patch(original, incoming, ancestor)
    if patch is None:
        raise XiaoxBindingError("owner_changed", "原任务的身份、会话或员工范围已变化")
    merge_runtime_context(run, patch)
    _bound_actor(original)
    if "_credential_authorization" in original:
        from app.application.aiopen.service import api_key_execution_context_current

        try:
            credential_current = api_key_execution_context_current(original)
        except OSError as exc:
            raise XiaoxBindingError("owner_changed", "原调用凭据无法核验") from exc
        if not credential_current:
            raise XiaoxBindingError("owner_changed", "原调用凭据已撤销、过期或授权范围已变化")
    conversation = (
        {**original, "history": incoming["history"]} if incoming.get("history") else original
    )
    if error := continuation_conversation_error(run, conversation):
        raise XiaoxBindingError("conversation_changed", error)
    if initial and (run.intent != "xiaox.runtime" or run.metadata.get("runtime_type") != "xiaox"):
        raise XiaoxBindingError(
            "runtime_migration_required", "原请求已存在，须恢复原任务及回执，禁止重新执行"
        )


# The legacy namespace is a persistence and billing protocol. Retain either
# existing ID, but never let two records authorize the same request.
def _request_run_id(repository: SQLAlchemyAgentRunRepository, suffix: str, known: str = "") -> str:
    legacy, renamed = "run_codex_" + suffix, "run_xiaox_" + suffix
    has_legacy = legacy == known or repository.get(legacy) is not None
    has_renamed = renamed == known or repository.get(renamed) is not None
    if has_legacy and has_renamed:
        raise XiaoxBindingError(
            "runtime_identity_conflict", "同一请求存在两套任务记录，须核对原始回执，禁止重复执行"
        )
    return renamed if has_renamed else legacy


def _bound_request(run: AgentRun, key: str, digest: str) -> dict[str, Any] | None:
    requests = run.metadata.get("runtime_requests") or {}
    if key not in requests:
        return None
    request = requests[key]
    if not isinstance(request, dict) or request.get("digest") != digest:
        raise XiaoxBindingError("request_conflict", "同一请求标识已绑定不同任务内容")
    return request


def _duplicate_result(
    run: AgentRun, request: dict[str, Any], repository: SQLAlchemyAgentRunRepository
) -> dict[str, Any]:
    publish_admitted_chat_run(run.run_id, str(request.get("turn_id") or ""))
    if request.get("state") == "queued":
        key = xcagi_core.runtime_request_key(request.get("turn_id"), run.user_id)
        if result := queued_runtime.recover_interrupted_queue_request(repository, run, key):
            return {**public_runtime_result(result), "deduplicated": True}
    if isinstance(request.get("result"), dict):
        return {**public_runtime_result(request["result"]), "deduplicated": True}
    result = _failure(
        "runtime_request_in_progress", "原请求已受理，请读取原任务状态", run_id=run.run_id
    )
    result.update(execution_state=run.status, deduplicated=True, resume_required=True)
    return result


async def run_runtime_task_async(
    *,
    task: str,
    system_prompt: str,
    runtime_context: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
    input_data: dict[str, Any] | None = None,
    run_id: str | None = None,
    completion_mode: Literal["business", "reply", "auto"] = "business",
    allowed_actions: list[str] | None = None,
    gate: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    on_event: Callable[[dict[str, Any]], Any] | None = None,
    answer_to_waiting_input: bool = False,
    settings: RuntimeSettings | None = None,
    start_paused: bool = False,
    start_queued: bool = False,
    _repository: SQLAlchemyAgentRunRepository | None = None,
    _task_id: str | None = None,
    _management_dispatch: bool = False,
    _interactive_chat: bool = False,
) -> dict[str, Any]:
    """Create or explicitly resume a durable host-owned runtime parent."""
    resolved_id = str(run_id or "")
    if passive_node_enabled():
        return _failure("desktop_host_required", "请连接主运行电脑以执行或恢复任务", run_id=resolved_id)
    store = None
    request_key = ""
    admitted = False
    failure_stage = "runtime_admission"
    runtime_invoked = False
    try:
        if (
            not isinstance(task, str)
            or not task.strip()
            or not isinstance(system_prompt, str)
            or completion_mode not in {"business", "reply", "auto"}
            or any(type(v) is not bool for v in (
                answer_to_waiting_input, start_paused, start_queued, _interactive_chat
            ))
            or (start_paused and (start_queued or run_id))
            or (_task_id is not None and (
                not isinstance(_task_id, str) or not _task_id.strip()
                or len(_task_id) > 160 or "/" in _task_id
            ))
        ):
            raise XiaoxBindingError("invalid_request", "任务或完成模式无效")
        context, owner = _trusted_context(runtime_context)
        from app.domain.task_lifecycle import execution_mode

        requested_mode = context.get(execution_mode.CONTEXT_KEY)
        mode = execution_mode.normalize_mode(requested_mode)
        # Tighten only the authenticated task copy, before sealing the request,
        # workspace and queue. Never change the persisted conversation mode.
        if _interactive_chat and execution_mode.requests_read_only_turn(task):
            mode = context[execution_mode.CONTEXT_KEY] = "plan"
        actions = _actions(allowed_actions)
        employee_catalogue_bound = actions is not None
        failure_stage = "runtime_storage"
        repository = _repository or get_agent_run_repository()
        if not isinstance(repository, SQLAlchemyAgentRunRepository):
            raise XiaoxBindingError("durable_storage_required", "运行需要持久化任务仓储")
        store = XiaoxBindingStore(repository)
        parent = repository.get(resolved_id) if run_id else None
        previous = None
        if run_id:
            if parent is None:
                raise XiaoxBindingError("binding_missing", "原运行任务不存在")
            _same_owner(parent, context, owner)
            if resolved_id.startswith(("run_codex_", "run_xiaox_")):
                _request_run_id(repository, resolved_id.split("_", 2)[2], resolved_id)
            if parent.intent != "xiaox.runtime" or parent.metadata.get("runtime_type") != "xiaox":
                raise XiaoxBindingError("runtime_changed", "不能把其他引擎的任务恢复为 Xiaox")
            # Inherit only a stricter bound mode, after owner/session checks. The
            # native request contract still rejects any explicit or policy conflict.
            if _interactive_chat and parent.metadata.get(execution_mode.METADATA_KEY) == "plan":
                if requested_mode == "execute" or execution_mode.requested_mode_from_text(task) == "execute":
                    raise XiaoxBindingError("runtime_changed", "原任务的执行模式不能改变")
                original = parent.metadata.get("runtime_context") or {}
                if (context.get("agent_runtime_run_id") == parent.run_id
                        and original.get(execution_mode.CONTEXT_KEY) == "plan"):
                    mode = context[execution_mode.CONTEXT_KEY] = "plan"
            previous = parent.metadata.get("runtime_route") or (
                parent.metadata.get("xiaox_runtime") or {}
            ).get("runtime_config")
        ancestor = None
        parent_run_id = str(context.get("parent_run_id") or "")
        if not run_id and parent_run_id:
            ancestor = repository.get(parent_run_id)
            if ancestor is None:
                raise XiaoxBindingError("parent_missing", "员工父任务不存在")
            _same_owner(ancestor, context, owner, ancestor=True)
        from app.domain.employee.trigger_binding import event_repair_limits

        patch_tokens, patch_steps, _escalate = event_repair_limits(context)
        if (patch_tokens or patch_steps) and not run_id:
            # One event owns one native loop. Delegating into another loop would
            # replenish the original durable model/tool counters.
            if (
                ancestor is None
                or (ancestor.metadata.get("runtime_context") or {}).get("source")
                != "employee_trigger"
                or len(ancestor.steps) != 1
                or (ancestor.steps[0].tool_id, ancestor.steps[0].action)
                != ("employee", "execute")
            ):
                raise XiaoxBindingError(
                    "employee_patch_budget_scope", "专项修复预算不允许启动独立子执行循环"
                )
        from app.infrastructure.xiaox.hierarchy_tools import (
            narrow_hierarchy_actions,
            scoped_hierarchy_data,
        )

        authority_context = context
        if parent is not None:
            authority_context = parent.metadata.get("runtime_context") or {}
            if actions is None:
                actions = copy.deepcopy(parent.metadata.get("runtime_allowed_actions"))
        actions, gate, context_keys = narrow_hierarchy_actions(
            authority_context, actions, gate, repository=repository
        )
        context = scoped_hierarchy_data(context, context_keys) or {}
        input_data = scoped_hierarchy_data(input_data, context_keys)
        if context_keys is not None and "history" not in context_keys:
            history = None
        task_payload: dict[str, Any] = {
            "task": task,
            "input_data": input_data,
            "history": history,
            "answer_to_waiting_input": answer_to_waiting_input,
        }
        request_key = xcagi_core.runtime_request_key(context["turn_id"], owner)
        instruction_digest = canonical_digest(system_prompt)
        requested = xcagi_core.runtime_request_contract(
            task_payload, parent.metadata if parent is not None else None, _task_id,
            instruction_digest, completion_mode, mode, actions,
            (start_paused, start_queued, bool(_management_dispatch), gate is not None),
            canonical_digest, XiaoxBindingError,
        )
        is_resume = parent is not None
        if parent is not None:
            store._validate_goal(parent, parent.metadata.get("xiaox_runtime") or {})
        else:
            # Authorization revisions and mutable tool configuration must not
            # turn a repeated client request into a new executable task.
            seed = xcagi_core.thread_identity(context, owner, request=True)
            if _task_id is not None:
                seed["task_id"] = _task_id
            resolved_id = _request_run_id(repository, canonical_digest(seed)[:48])
            if ancestor is not None:
                parent_context = ancestor.metadata.get("task_context") or {}
                context["parent_task_id"] = parent_context.get("task_id") or ancestor.run_id
                context["root_run_id"] = parent_context.get("root_run_id") or ancestor.run_id
            else:
                context["root_run_id"] = resolved_id
            context.update(task_id=_task_id or resolved_id, source="xiaox_runtime")
            parent = repository.get(resolved_id)
            if parent is not None:
                _same_owner(parent, context, owner, initial=True)
        digest = canonical_digest(requested)
        if parent is not None:
            if (request := _bound_request(parent, request_key, digest)) is not None:
                return _duplicate_result(parent, request, repository)
            if not is_resume:
                raise XiaoxBindingError("request_conflict", "原运行任务缺少已绑定的请求标识")
            if parent.status != "blocked":
                store._validate_control(parent)
        elif ancestor is not None:
            store._validate_control(ancestor, for_ancestor=True)
        queued = start_queued or (parent is not None and parent.status == "blocked")
        deferred = start_paused or queued
        failure_stage = "runtime_setup"
        first_claim = False
        explicit_settings = settings is not None
        settings = settings or runtime_settings()
        required_capabilities = required_model_capabilities({"input": [input_data, history]})
        if settings.engine != "xiaox":
            return _failure(
                "runtime_not_selected", "当前部署未选择 Xiaox 运行时", run_id=resolved_id
            )
        if (
            not explicit_settings
            and settings.route is None
            and not os.environ.get("XCAGI_AGENT_RUNTIME_CONFIG", "").strip()
        ):
            if run_id and previous is None:
                raise XiaoxBindingError(
                    "runtime_changed", "原任务缺少模型路由绑定，请恢复原部署配置。"
                )
            options = {"qualify": False}
            first_claim = (
                parent is not None and not deferred
                and queued_runtime.first_queue_claim(parent, context["turn_id"])
            )
            if first_claim:
                options["initial_queue_claim"] = True
            from app.application.agent_runtime.model_feedback import RoutingScope
            from app.infrastructure.llm.model_router import RoutingRequest

            mod_binding = context.get("_mod_authorization")
            mod_binding = mod_binding if isinstance(mod_binding, dict) else {}
            settings = await asyncio.to_thread(
                get_account_runtime_settings,
                owner,
                previous=previous,
                task_routing=True,
                routing_request=RoutingRequest(
                    message=task,
                    tool_count=len(actions or []),
                    conversation_history_len=len(history or []),
                    profile=context.get("llm_profile"),
                    required_capabilities=required_capabilities,
                    cost_budget_units=extract_ai_cost_budget_units(context),
                ),
                routing_scope=RoutingScope(
                    repository=repository,
                    tenant_id=str(context.get("tenant_id") or ""),
                    mod_id=str(mod_binding.get("mod_id") or ""),
                ),
                **options,
            )
        previous_workspace = None
        if is_resume:
            assert parent is not None
            previous_workspace = parent.metadata.get("runtime_native_workspace") is True
        native_workspace = _workspace_authorized(
            context,
            eligible=completion_mode == "auto" and mode == "execute" and gate is None
            and actions is None and (_interactive_chat or is_resume),
            previous=previous_workspace,
        )
        surface = "employee" if context.get("employee_id") else "chat"
        if surface not in settings.surfaces:
            raise RuntimePolicyError("当前入口未启用固定 Xiaox 执行器")
        routes = () if deferred else settings.execution_routes()
        route = settings.route if deferred else routes[0]
        if route is None or settings.runtime_root is None:
            raise RuntimePolicyError("Xiaox model route and private runtime_root are required")
        authorized_routes = settings.authorized_route_identities()
        switched = first_claim and previous and (
            route.identity != previous.get("route_identity")
        )
        if is_resume and parent is not None and not switched:
            validate_model_routes(parent, authorized_routes)
        failure_stage = "runtime_admission"
        queue = queued_runtime.durable_queue(repository) if start_queued else None
        if not is_resume:
            from app.application.agent_orchestrator.run_terminal_metrics import observed_source_sha

            policy = runtime_instructions.parse_decomposition_policy(
                runtime_instructions.DECOMPOSITION_POLICY
            )
            developer_instructions = _goal_instructions(system_prompt, policy=policy, surface=surface)
            parent = AgentRun(
                user_id=owner, message=task, run_id=resolved_id, intent="xiaox.runtime"
            )
            parent.metadata["runtime_transport"] = NATIVE_TRANSPORT
            if native_workspace:
                parent.metadata["runtime_native_workspace"] = True
                developer_instructions += (
                    "\n本次可在独立任务目录用 exec_command 执行本地命令，用 write_stdin 跟进进程。"
                    "编辑文件时通过 exec_command 提交独立的 apply_patch heredoc，核对 fileChange 和文件回读。"
                    "禁止联网或访问任务目录外的数据。目录内产物不等同于已交付文件，业务、员工、浏览器和交付仍走授权工具。"
                )
            parent.metadata.update(
                runtime_type="xiaox",
                runtime_task_id=_task_id,
                runtime_context=context,
                runtime_route_identity=route.identity,
                runtime_authorized_model_routes=authorized_routes,
                runtime_route=settings.route_snapshot(),
                runtime_gate_required=gate is not None,
                runtime_instruction_digest=instruction_digest,
                runtime_decomposition_policy=policy,
                runtime_decomposition_policy_digest=canonical_digest(policy),
                _xiaox_developer_instructions=developer_instructions,
                runtime_developer_instruction_digest=canonical_digest(developer_instructions),
                runtime_replanning_strategy_digest=canonical_digest(
                    runtime_instructions.REPLANNING_STRATEGY_PROMPT
                ),
                runtime_planning_source_sha=observed_source_sha(),
                runtime_completion_mode=completion_mode,
                runtime_completion_basis="receipts",
                **{execution_mode.METADATA_KEY: mode},
                runtime_allowed_actions=actions,
                runtime_employee_catalogue_bound=employee_catalogue_bound,
                _xiaox_system_prompt=system_prompt,
                _xiaox_input_data=copy.deepcopy(input_data),
                _xiaox_history=copy.deepcopy(history),
            )
            if _management_dispatch:
                # This is issued only by host admission. The tool bridge checks the
                # original operation again after a queue handoff or an explicit resume.
                if input_data is None or not isinstance(input_data.get("employee_call"), dict) or actions != [
                    "employee.execute"
                ]:
                    raise XiaoxBindingError("invalid_request", "缺少管理端原始派工参数")
                parent.metadata["management_dispatch_sha256"] = canonical_digest(
                    input_data["employee_call"]
                )
            # Freeze the original task and trace identity before any staged/queued event.
            apply_task_context(parent, context)
            admit_runtime_request(parent, request_key, digest, context["turn_id"])
            if deferred:
                parent.status = "paused" if start_paused else "queued"
                parent.metadata["xiaox_runtime"] = {
                    "version": 1,
                    "generation": 0,
                    "coordinator_active": False,
                    "revoked": True,
                    "token_hashes": {},
                    "calls": {},
                    "runtime_status": "not_started",
                }
            if start_paused:
                staged = {
                    **base_runtime_result(resolved_id),
                    "execution_state": "paused",
                    "exit_status": "paused",
                    "resume_required": True,
                    "output": "任务已保存，恢复后开始执行。",
                }
                parent.final_output["xiaox_result"] = copy.deepcopy(staged)
                parent.metadata["runtime_requests"][request_key].update(
                    state="completed", result=copy.deepcopy(staged)
                )
                parent.add_event("runtime.staged", "任务已保存，等待显式恢复")
            elif start_queued:
                queued_runtime.stage_queued_request(parent, request_key, task_payload)
            if _interactive_chat:
                budget = interactive_query_budget(route.context_window)
                budget["active_seconds"] = settings.turn_timeout_seconds
                parent.metadata[INTERACTIVE_BUDGET_KEY] = budget
                apply_ai_budget_metadata(
                    parent, context, {"ai_cost_budget_units": budget["cost_units"]}
                )
            else:
                apply_ai_budget_metadata(parent, context)
            if error := continuation_conversation_error(parent, context):
                raise XiaoxBindingError("conversation_changed", error)
            from app.domain.task_lifecycle.control import TaskLifecycleError

            try:
                parent, created = repository.create_task_run(
                    parent, initial_only=False, queue=queue
                )
            except TaskLifecycleError as exc:
                raise XiaoxBindingError(
                    "runtime_identity_conflict", "原执行队列已有记录，须核对原始回执"
                ) from exc
            _same_owner(parent, context, owner, initial=True)
            admitted = created
        assert parent is not None
        request = _bound_request(parent, request_key, digest)
        if request is not None and not admitted:
            return _duplicate_result(parent, request, repository)
        if is_resume:
            if parent.status == "blocked":
                from app.application.agent_runtime.xiaox_runtime import _resume_error

                rows = store.receipt_snapshot(resolved_id)
                binding = store.get(resolved_id)
                if error := _resume_error(store, binding, rows):
                    raise XiaoxBindingError("reconciliation_required", error)
                parent = binding.run

            def claim(run: AgentRun, _metadata: dict[str, Any]) -> None:
                nonlocal admitted
                admitted = False
                if switched:
                    queued_runtime.switch_initial_route(run, context["turn_id"], previous, route, authorized_routes)
                validate_model_routes(run, authorized_routes)
                requests = run.metadata.setdefault("runtime_requests", {})
                if _bound_request(run, request_key, digest) is not None:
                    return
                transport = xcagi_core.wire_transport(run.metadata)
                if transport is None:
                    raise XiaoxBindingError("runtime_changed", "原任务的运行时绑定缺失或不一致")
                run.metadata["runtime_transport"] = transport
                if len(requests) >= 256:
                    raise XiaoxBindingError("request_limit", "运行任务已达到续跑请求上限")
                # Old bindings authorize only their original model. Normalize
                # that exact authorization under the existing SQL claim lock.
                run.metadata.setdefault("runtime_authorized_model_routes", authorized_routes)
                if isinstance(_metadata.get("runtime_config"), dict):
                    _metadata["runtime_config"].setdefault(
                        "authorized_model_routes", authorized_routes
                    )
                admit_runtime_request(run, request_key, digest, context["turn_id"])
                if queued:
                    queued_runtime.stage_queued_request(run, request_key, task_payload)
                else:
                    admitted = True

            if queued:
                parent = queued_runtime.enqueue_resume(store, parent, claim)
                if parent.status == "blocked":
                    return dict(public_runtime_result(parent.final_output["xiaox_result"]))
                admitted = True
            else:
                claimed = store.update(resolved_id, claim)
                if not admitted:
                    return _duplicate_result(
                        claimed.run, claimed.run.metadata["runtime_requests"][request_key], repository
                    )
                parent = claimed.run
        if admitted:
            publish_admitted_chat_run(resolved_id, str(context["turn_id"]), queued=queued)
        if queued:
            from app.application.agent_orchestrator.task_dispatcher import (
                notify_agent_task_dispatcher,
            )

            notify_agent_task_dispatcher()
        if deferred:
            return dict(public_runtime_result(parent.final_output["xiaox_result"]))
        failure_stage = "runtime_startup"
        from fastapi import FastAPI

        from app.infrastructure.xiaox import XiaoxTransportConfig
        from app.infrastructure.xiaox.mcp_server import MCP_PATH
        from app.infrastructure.xiaox.mcp_server import router as mcp_router
        from app.infrastructure.xiaox.model_gateway import MODEL_PATH, native_context_budget
        from app.infrastructure.xiaox.model_gateway import router as model_router

        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.state.xiaox_binding_store = store
        app.state.xiaox_run_id = resolved_id
        bridge = XiaoxToolBridge(store, gate=gate, run_id=resolved_id)
        app.state.xiaox_tool_bridge = bridge
        app.state.xiaox_model_route = route
        app.state.xiaox_model_routes = routes
        app.include_router(model_router)
        app.include_router(mcp_router)
        # Read the original host-issued budget after queue handoff or resume.
        # A subsequent user message cannot replenish the same run allowance.
        interactive = parent.metadata.get(INTERACTIVE_BUDGET_KEY)
        turn_seconds = settings.turn_timeout_seconds
        model_config = route.runtime_identity()
        if native_workspace:
            model_config["native_workspace"] = True
        if parent.metadata.get("runtime_completion_basis") == "receipts":
            model_config["completion_basis"] = "receipts"
        if interactive is not None:
            turn_seconds = min(turn_seconds, interactive["active_seconds"])
            model_config["max_model_calls"] = min(
                route.max_model_calls, interactive["model_calls"]
            )
        native = parent.metadata["runtime_transport"] == NATIVE_TRANSPORT
        with LocalRuntimeServer(app) as server:
            config = XiaoxTransportConfig(
                runtime_root=settings.runtime_root,
                scope_id=resolved_id,
                model=route.model,
                provider_url=server.url + MODEL_PATH.removesuffix("/responses"),
                provider_token="placeholder-runtime-grant",  # replaced before transport starts
                mcp_url=server.url + MCP_PATH,
                mcp_token="placeholder-runtime-grant",  # replaced before transport starts
                context_window=route.context_window,
                auto_compact_token_limit=route.context_window - route.max_output_tokens,
                codex_bin=None if native else settings.codex_bin,
                turn_timeout_seconds=turn_seconds,
                native_workspace=native_workspace,
                read_window=store.read_window if gate is None else None,
                request_fits_context=(
                    native_context_budget(route, native_workspace=native_workspace)
                    if native else None
                ),
                sampling_limits=(
                    (route.max_request_bytes, model_config.get("max_model_calls", route.max_model_calls))
                    if native
                    else None
                ),
            )
            failure_stage = "runtime_execution"
            runtime_invoked = True
            result = await run_xiaox_agent(
                run_id=resolved_id,
                **task_payload,
                system_prompt=_frozen_developer_instructions(parent, system_prompt),
                config=config,
                binding_store=store,
                completion_mode=completion_mode,
                allowed_actions=actions,
                runtime_config={
                    **model_config,
                    "gate_required": gate is not None,
                    "authorized_model_routes": authorized_routes,
                },
                tool_bridge=bridge,
                on_event=(lambda event: on_event(public_runtime_result(event)))
                if on_event
                else None,
            )
        failure_stage = "runtime_persistence"
        result = dict(public_runtime_result(result))
        try:
            queued_runtime.record_runtime_request_result(store, resolved_id, request_key, result)
        except _GATEWAY_OPERATIONAL_ERRORS as exc:
            _log_gateway_failure(failure_stage, exc, run_id=resolved_id, admitted=admitted)
            return request_persistence_uncertain(result)
        return result
    except asyncio.CancelledError:
        if store is not None and admitted:
            try:
                store.update(
                    resolved_id,
                    lambda run, metadata: run.metadata["runtime_requests"][request_key].update(
                        state="interrupted"
                    ),
                )
            except _GATEWAY_OPERATIONAL_ERRORS as exc:
                _log_gateway_failure("runtime_persistence", exc, run_id=resolved_id, admitted=True)
        raise
    except (
        AgentModAuthorizationError,
        RuntimePolicyError,
        XiaoxBindingError,
        SubtaskContractError,
    ) as exc:
        result = _failure(
            getattr(exc, "code", "runtime_policy_blocked"), str(exc), run_id=resolved_id
        )
        if isinstance(exc, (RuntimePolicyError, SubtaskContractError)) and not admitted:
            result["execution_state"] = "blocked"
        if isinstance(exc, RuntimePolicyError):
            apply_setup_failure(
                result, exc, stage=failure_stage, admitted=admitted,
                resuming=bool(run_id), has_parent=parent is not None,
            )
    except _GATEWAY_OPERATIONAL_ERRORS as exc:
        kind = _log_gateway_failure(
            failure_stage,
            exc,
            run_id=resolved_id if admitted or not run_id else "",
            admitted=admitted,
        )
        result = _failure(
            "runtime_unavailable", "运行未能完成，原任务状态与回执已保留", run_id=resolved_id
        )
        result.update(failure_stage=failure_stage, failure_kind=kind)
        if runtime_invoked:
            # A failed transport or teardown is not proof that the executor did nothing.
            result.update(execution_state="unknown", reconciliation_required=True)
        elif admitted and not run_id and failure_stage == "runtime_startup":
            # A newly committed parent never entered the executor. Do not infer this
            # for a resumed parent or a potentially ambiguous admission commit.
            result.update(execution_state="blocked", execution_started=False)
    if store is not None and admitted:
        try:
            queued_runtime.record_runtime_request_result(
                store, resolved_id, request_key, result, failed_before_execution=not runtime_invoked
            )
        except _GATEWAY_OPERATIONAL_ERRORS as exc:
            _log_gateway_failure("runtime_persistence", exc, run_id=resolved_id, admitted=admitted)
            result = request_persistence_uncertain(result)
    return dict(public_runtime_result(result))


def run_runtime_task(**kwargs: Any) -> dict[str, Any]:
    """Synchronous product seam; keep authenticated context across an existing event loop."""
    from app.utils.async_runtime import run_coroutine_sync

    return dict(run_coroutine_sync(run_runtime_task_async(**kwargs)))


__all__ = ["public_runtime_result", "run_runtime_task", "run_runtime_task_async"]
