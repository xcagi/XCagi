"""员工运行时：风险、感知、记忆、认知与行动；agent 工具和授权解析失败时拒绝执行。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from functools import partialmethod
from pathlib import Path
from typing import Any

from xcagi_core import employee_cognition, employee_failure, summarize_employee_result

from app.application.agent_runtime.pipeline import memory_capture_enabled
from app.application.employee_runtime import executor as _ex
from app.application.employee_runtime import tool_scope
from app.application.employee_runtime.chat_results import conversation_flags
from app.application.employee_runtime.loader import (
    EmployeePackNotFound,
    available_pack_summaries,
    build_employee_context,
    company_duty_pack,
    load_employee_pack_from_disk,
    parse_employee_config_v2,
    resolve_employee_identifier,
    resolve_pack_dir,
)
from app.application.employee_runtime.memory import EmployeeMemoryManager, MemoryContext
from app.application.employee_runtime.office_workers import (
    is_office_pack,
    is_trusted_workbook_pack,
)
from app.application.employee_runtime.result_verifier import pending_employee_result
from app.application.employee_runtime.risk_gate import gate_action_or_block
from app.domain.employee.invocation import employee_invocation
from app.domain.employee.memory_scope import MemoryScope
from app.domain.shared_services import service_failure
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _employee_gate_contract(
    manifest: dict[str, Any],
    config: dict[str, Any],
    tools: list[dict[str, Any]],
) -> str:
    from app.infrastructure.xiaox.binding import canonical_digest

    return canonical_digest({"manifest": manifest, "config": config, "tools": tools})


class PackLookupFailure(dict[str, Any]):
    """Local pre-dispatch proof. An adapter JSON payload cannot originate this type."""


class EmployeeAgent:
    """单个已安装 employee_pack 的运行时实例。"""

    def __init__(self, employee_id: str) -> None:
        self.employee_id = str(employee_id or "").strip()

    def _build_tools(
        self,
        manifest: dict[str, Any],
        config: dict[str, Any],
        runtime_context: dict[str, Any] | None = None,
        *,
        chat: bool,
    ) -> list[dict[str, Any]]:
        """Only explicitly declared read tools can enter chat. Fail closed for either profile."""
        try:
            from app.application.employee_runtime.tool_scope import (
                resolve_employee_chat_tools,
                resolve_employee_tools,
            )

            resolve = resolve_employee_chat_tools if chat else resolve_employee_tools
            return resolve(self.employee_id, manifest, config, runtime_context)
        except RECOVERABLE_ERRORS:
            logger.debug("build employee tools denied", exc_info=True)
            return []

    _build_agent_tools = partialmethod(_build_tools, chat=False)
    _build_chat_tools = partialmethod(_build_tools, chat=True)

    def _build_agent_gate(
        self,
        manifest: dict[str, Any],
        config: dict[str, Any],
        workspace_root: str | None,
        runtime_context: dict[str, Any] | None = None,
    ) -> Any:
        """Keep employee file policy; durable child tasks own business approvals."""
        try:
            from app.application.employee_runtime.workspace_guard import (
                build_employee_gate,
            )

            gate = build_employee_gate(self.employee_id, manifest, config, workspace_root)
            # A successfully loaded pack may declare no extra workspace rules.
            # Keep that explicit verdict distinct from a missing/unrestored gate;
            # the canonical action schema and actor permission still apply.
            return gate if gate is not None else lambda name, args: {"ok": True}
        except RECOVERABLE_ERRORS:
            logger.exception("employee authorization initialization failed closed")
            return lambda name, args: {
                "ok": False,
                "reason": "工具授权初始化失败，未执行",
            }

    def _run_upstream_collaboration(
        self,
        task: str,
        payload: dict[str, Any],
        manifest: dict[str, Any],
        config: dict[str, Any],
        runtime_context: dict[str, Any] | None = None,
        authenticated_user_id: int = 0,
    ) -> dict[str, Any] | None:
        if (runtime_context or {}).get("employee_collaboration_skip") is True:
            return None
        try:
            from app.application.employee_runtime.metrics import record_orchestration
            from app.application.employee_runtime.orchestrator import EmployeeOrchestrator

            orch = EmployeeOrchestrator()
            skill = (runtime_context or {}).get("_management_skill_id")
            node = "skill:" + skill if isinstance(skill, str) else self.employee_id
            if not orch.depends_on(node, manifest, config):
                return None
            record_orchestration(self.employee_id)
            trusted = dict(runtime_context or {})
            try:
                trusted_user_id = int(trusted.get("user_id") or 0)
            except (TypeError, ValueError):
                trusted_user_id = 0
            trusted.update(
                task=task,
                employee_id=self.employee_id,
                user_id=trusted_user_id if trusted_user_id > 0 else authenticated_user_id,
                workspace_root=trusted.get("workspace_root") or payload.get("workspace_root"),
                session_id=trusted.get("session_id") or payload.get("session_id"),
            )
            return orch.run_upstream(
                self.employee_id, task, manifest=manifest, config=config, runtime_context=trusted,
            )
        except ImportError:
            logger.exception("employee collaboration runtime unavailable")
            code, reason = "employee_collaboration_unavailable", "不可用"
        except RECOVERABLE_ERRORS:
            logger.exception("required employee collaboration failed")
            code, reason = "employee_collaboration_failed", "失败"
        return {
            "skipped": False, "success": False, "error_code": code,
            "message": f"声明的上游员工协作{reason}，已阻止当前员工继续执行",
        }

    def _perceive(self, config: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        try:
            from app.application.employee_runtime.perception import PerceptionPipeline

            return PerceptionPipeline(config).process(payload)
        except RECOVERABLE_ERRORS:
            logger.debug("perception fallback", exc_info=True)
            return _ex._perception_real(config, payload)

    # ---- 系统提示词注入记忆 ----
    @staticmethod
    def _append_system_suffix(config: dict[str, Any], suffix: str) -> dict[str, Any]:
        if not suffix:
            return config
        new_cfg = deepcopy(config)
        agent = new_cfg
        for key in ("cognition", "agent"):
            if not isinstance(agent.get(key), dict):
                agent[key] = {}
            agent = agent[key]
        base = str(agent.get("system_prompt") or "")
        agent["system_prompt"] = (base + "\n\n" + suffix) if base else suffix
        return new_cfg

    @classmethod
    def _augment_config_with_memory(
        cls, config: dict[str, Any], mem_ctx: MemoryContext
    ) -> dict[str, Any]:
        return cls._append_system_suffix(config, mem_ctx.as_system_suffix())

    @classmethod
    def _augment_config_with_knowledge(
        cls,
        config: dict[str, Any],
        manifest: dict[str, Any],
        task: str,
        employee_id: str,
        runtime_context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        from app.application.employee_runtime.knowledge_context import employee_knowledge_context

        try:
            suffix = employee_knowledge_context(employee_id, manifest, task, runtime_context)
        except RECOVERABLE_ERRORS:
            logger.debug("employee knowledge recall skipped", exc_info=True)
            return config
        return cls._append_system_suffix(config, suffix)

    @classmethod
    def _augment_config_with_persona(cls, config: dict[str, Any], user_id: int) -> dict[str, Any]:
        """按 SSOT(小C+平台员工共享 Persona)给员工 system_prompt 附加用户人格风格段。

        只取「怎么说话」(四轴风格),保留员工自身岗位身份。fail-safe:无风格则原样返回。
        """
        from app.application.persona_style_inject import persona_style_for_user

        style = persona_style_for_user(user_id)
        if not style:
            return config
        return cls._append_system_suffix(config, "对当前用户的沟通风格：" + style)

    _summarize = staticmethod(summarize_employee_result)

    # ---- 主入口 ----
    def run(
        self,
        task: str,
        input_data: dict[str, Any] | None = None,
        *,
        user_id: int = 0,
        workspace_root: str | None = None,
        session_id: str | None = None,
        runtime_context: dict[str, Any] | None = None,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
        scoped_workbook: bool = False,
        pack_entry: str | None = None,
    ) -> dict[str, Any]:
        employee_id = resolve_employee_identifier(self.employee_id)
        self.employee_id = employee_id
        t0 = time.perf_counter()

        def failure(**details: Any) -> dict[str, Any]:
            return {
                "employee_id": employee_id, "duration_ms": round((time.perf_counter() - t0) * 1000, 3),
                "success": False, "executed_at": datetime.now(UTC).isoformat(), **details,
            }

        payload = dict(input_data or {})
        payload.pop("workspace_root", None)
        source_data = {}
        if "_employee_data_source" in payload:
            source_data["source"] = payload.pop("_employee_data_source")
        trusted_context = dict(runtime_context or {})
        trusted_context.pop("_management_skill_id", None)
        if user_id:
            trusted_context.setdefault("user_id", user_id)
        from app.mod_sdk.data_key_audit import employee_admission_denial, is_audit_employee

        if denial := employee_admission_denial(employee_id, trusted_context, payload=payload):
            return denial

        from app.application.employee_runtime.management_skills import management_dispatch_input

        try:
            management_input = management_dispatch_input(
                employee_id, task, payload, trusted_context, pack_entry
            )
        except (ValueError, TypeError, OSError) as exc:
            return service_failure(error_code="management_dispatch_required", error=str(exc))

        from app.application.admin_control.solution_reception import reception_action

        solution_task = bool(management_input and reception_action(employee_id, management_input))
        if session_id:
            trusted_context.setdefault("session_id", session_id)
        payload = employee_invocation(payload, trusted_context, employee_id)
        if workspace_root:
            payload["workspace_root"] = workspace_root
        logger.info("employee_agent_run task_len=%s", len(task or ""))
        try:
            from app.application.employee_runtime.task_continuity import (
                continuity_command,
                retired_continuity_command,
            )

            # A retired command has no execution or data-read path. Preserve its
            # original explicit rejection before asking about any parent ledger;
            # canonical commands and historical reads still need every gate.
            if not scoped_workbook and workspace_root:
                command = continuity_command(task, payload)
                if command is not None and (rejected := retired_continuity_command(command)):
                    return rejected
            from app.application.employee_runtime.agent_runner import _employee_runtime_context
            from app.infrastructure.xiaox.hierarchy_tools import (
                narrow_hierarchy_actions,
                scoped_hierarchy_data,
            )

            _, _, context_keys = narrow_hierarchy_actions(
                _employee_runtime_context(employee_id, trusted_context, workspace_root), None, None
            )
            trusted_context = scoped_hierarchy_data(trusted_context, context_keys) or {}
            payload = scoped_hierarchy_data(payload, context_keys) or {}
            pack = company_duty_pack(employee_id, trusted_context)
            if pack is None:
                try:
                    pack = load_employee_pack_from_disk(employee_id)
                except (ValueError, OSError) as exc:
                    # Pack lookup happens before any model, tool or business side effect.
                    missing = isinstance(exc, EmployeePackNotFound)
                    detail = str(exc) if missing else "员工运行失败，请查看服务日志"
                    if missing and (hints := available_pack_summaries(context=trusted_context)):
                        detail += f"。当前可用员工包（ID（名称））：{'、'.join(hints)}"
                    code = "employee_pack_not_found" if missing else "employee_pack_load_failed"
                    logger.info("employee pack pre-execution refusal %s", code)
                    return PackLookupFailure(failure(
                        error_code=code, error=detail, message=detail, outcome="failed",
                        execution_state="failed", execution={"outcome": "not_executed", "committed": False},
                        effect="none",
                    ))
            if denial := tool_scope.store_employee_denial(
                [str(pack.get("pack_id") or employee_id)], payload, trusted_context
            ):
                return denial
            if scoped_workbook and not is_trusted_workbook_pack(employee_id, pack):
                return service_failure(
                    error_code="workbook_worker_untrusted",
                    error="受控工作簿操作需要可信的直接执行员工",
                )
            manifest = pack.get("manifest") or {}
            from app.mod_sdk.product_plane import employee_execution_block_reason

            boundary_reason = employee_execution_block_reason(employee_id, manifest, trusted_context)
            if boundary_reason:
                return failure(
                    pack={"id": pack["pack_id"], "version": pack.get("version")},
                    blocked_by_product_plane=True, error=boundary_reason,
                    error_code="control_plane_employee_not_available", retryable=False,
                )
            pack_root = Path(str(pack.get("pack_dir") or resolve_pack_dir(employee_id) or ""))
            skill_id = payload.pop("management_skill_id", None)
            owner_root = pack_root
            if skill_id is not None:
                from app.application.employee_runtime.management_skills import load_management_skill

                try:
                    if pack_entry or scoped_workbook or "assignments" in payload:
                        raise ValueError("管理技能不可改选其他执行入口")
                    manifest, pack_root = load_management_skill(
                        employee_id, pack, skill_id, trusted_context
                    )
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    return service_failure(error_code="management_skill_denied", error=str(exc))
                trusted_context["_management_skill_id"] = skill_id
                # The caller may supply business fields, never select an extra
                # specialized handler from the owning employee's wider catalog.
                if payload.get("handler") == "specialized":
                    from app.mod_sdk.employee_specialized_tools import get_employee_tools

                    if payload.get("tool") not in ["list_tools", *get_employee_tools(skill_id)]:
                        return service_failure(error_code="management_skill_tool_denied")
            from app.application.employee_runtime.management_skills import management_role_context

            role_context = management_role_context(
                employee_id, skill_id, owner_root, manifest, payload, trusted_context
            )
            if role_context is not None:
                return role_context
            config = parse_employee_config_v2(manifest)
            declared_config = deepcopy(config)
            actions_cfg = _ex._normalize_actions_cfg(config)
            handler_list = _ex._handler_list(actions_cfg)
            upstream: dict[str, Any] | None = None

            def record_block(summary: str) -> None:
                from app.application.employee_runtime.metrics import record_employee_run

                record_employee_run(employee_id, success=False, blocked=True, task=task, summary=summary)

            def blocked_action():
                gate = gate_action_or_block(employee_id, manifest, handler_list, trusted_context)
                if not gate.get("ok"):
                    record_block(str(gate.get("reason") or gate.get("message") or ""))
                    return self._blocked_result(pack, task, handler_list, gate, t0)
                return None

            if blocked := blocked_action():
                return blocked

            direct = actions_cfg.get("direct_python") or {}
            single = handler_list == ["direct_python"] and not (skill_id or pack_entry)
            sealed = single and management_input and tool_scope.bound_management_read(
                employee_id, management_input, direct
            )

            mixed_skill = bool(skill_id) and len(handler_list) > 1
            if mixed_skill and payload.get("handler") == "specialized":
                handler_list = ["agent"]
                actions_cfg = {**actions_cfg, "handlers": handler_list}
                config = {**config, "actions": actions_cfg}
            elif pack_entry or mixed_skill:
                # The mounted URL names one registered business script. Preserve
                # its flat payload and handler choice after the original risk gate.
                entry = manifest["module"] if mixed_skill else pack_entry
                if (
                    not isinstance(entry, str)
                    or not entry.isidentifier()
                    or not (pack_root / "backend" / "employees" / f"{entry}.py").is_file()
                ):
                    return service_failure(error_code="employee_pack_entry_unavailable")
                selected = (
                    payload.get("handler")
                    if payload.get("handler") in handler_list
                    else handler_list[0]
                )
                use_agent = (
                    selected == "agent" and direct.get("implementation") != "employee_module"
                )
                handler_list = ["agent" if use_agent else "direct_python"]
                actions_cfg = {
                    **actions_cfg,
                    "handlers": handler_list,
                    "direct_python": {**direct, "module": entry},
                }
                config = {**config, "actions": actions_cfg}

            from app.application.employee_runtime.task_continuity import (
                continuity_requested,
                maybe_continue_employee_task,
            )
            from app.domain.employee.trigger_binding import event_repair_limits

            def cognition_failure(reasoning) -> dict[str, Any]:
                return self._cognition_failed_result(pack, task, handler_list, reasoning, t0)

            chat, context_reply = conversation_flags(payload)
            patch_tokens, patch_steps, _escalate = event_repair_limits(trusted_context)
            if patch_tokens or patch_steps:
                from app.application.employee_runtime.orchestrator import EmployeeOrchestrator

                # Only the durable native Agent runtime has a verifiable lifetime
                # model/tool budget. Do not escape into direct code or a second loop.
                if (
                    handler_list != ["agent"]
                    or pack_entry
                    or scoped_workbook
                    or "assignments" in payload
                    or continuity_requested(task, payload)
                    or EmployeeOrchestrator().depends_on(employee_id, manifest, config)
                ):
                    return cognition_failure(
                        {
                            "error_code": "employee_patch_budget_runtime_unsupported",
                            "error": "当前修复执行器不能证明专项预算，需人工核对",
                            "retryable": False,
                        },
                    )

            if not pack_entry and "assignments" in payload:
                if (
                    not isinstance(payload["assignments"], list)
                    or scoped_workbook
                    or chat
                    or context_reply
                    or trusted_context.get("_employee_assignment_plan") is True
                    or continuity_requested(task, payload)
                ):
                    return service_failure(
                        error_code="employee_assignment_scope_denied",
                        message="拆分提案不能与只读上下文、专用制表、续跑或已有拆分混用",
                    )
                from app.application.employee_runtime.orchestrator import EmployeeOrchestrator

                return EmployeeOrchestrator().run_with_dependencies(
                    employee_id,
                    task,
                    assignments=payload["assignments"],
                    runtime_context=trusted_context,
                )

            if not pack_entry and not scoped_workbook and continuity_requested(task, payload):
                from app.application.employee_runtime.agent_runner import (
                    _xiaox_employee_tool_scope,
                )

                continuity_tools = (
                    []
                    if chat or context_reply
                    else self._build_agent_tools(manifest, declared_config, trusted_context)
                )
                continuity_gate = self._build_agent_gate(
                    manifest, declared_config, workspace_root, trusted_context
                )
                if continuity_gate is None:
                    return cognition_failure(
                        {"error": "员工工具授权门未恢复", "error_code": "gate_required"},
                    )
                actions, check = _xiaox_employee_tool_scope(continuity_tools, continuity_gate)
                narrowed, restricted, _ = narrow_hierarchy_actions(
                    _employee_runtime_context(employee_id, trusted_context, workspace_root),
                    actions,
                    check,
                )
                assert narrowed is not None and restricted is not None
                continuity_context = {
                    **trusted_context,
                    "employee_id": employee_id,
                    "employee_tool_allowlist": narrowed,
                    "_employee_gate_contract": _employee_gate_contract(
                        manifest, declared_config, continuity_tools
                    ),
                }
                if workspace_root:
                    continuity_context["workspace_root"] = workspace_root
                routed = maybe_continue_employee_task(
                    employee_id,
                    task,
                    payload,
                    user_id=user_id,
                    session_id=session_id,
                    workspace_root=workspace_root,
                    runtime_context=continuity_context,
                    gate=restricted,
                )
                if routed is not None:
                    return routed

            if _ex._execution_handlers_conflict(handler_list):
                return cognition_failure(
                    {
                        "error": "执行器配置包含重复执行或混合 Agent，未执行",
                        "error_code": "employee_runtime_handlers_unsupported",
                        "retryable": False,
                    },
                )

            read_input = None
            if single and not (sealed or scoped_workbook or solution_task or chat or context_reply):
                read_input, denial = tool_scope.read_request(
                    employee_id, pack, declared_config, trusted_context, payload, management_input, source_data
                )
                if denial:
                    return denial
            goal = read_input == {}
            if goal:
                trusted_context.pop("_tool_approval_scope", None)
                handler_list = ["agent"]
                if blocked := blocked_action():
                    return blocked

            # The single read grants no cross-employee dispatch. Explicit
            # assignments, skills and collaboration keep their original plans.
            if read_input is None and not (
                pack_entry or scoped_workbook or solution_task or sealed or chat or context_reply
            ):
                upstream = self._run_upstream_collaboration(
                    task,
                    payload,
                    manifest,
                    config,
                    trusted_context,
                    authenticated_user_id=user_id,
                )
            if upstream and upstream.get("success") is False:
                message = str(upstream.get("message") or "上游员工协作未完成，当前员工未执行")
                record_block(message)
                return failure(
                    error_code=str(upstream.get("error_code") or "employee_collaboration_failed"),
                    error=message, collaboration=upstream,
                )
            if upstream and upstream.get("node_outputs"):
                payload["upstream_outputs"] = upstream["node_outputs"]
                payload["collaboration"] = {
                    "plan_id": upstream.get("plan_id"),
                    "success": upstream.get("success"),
                    "node_results": upstream.get("node_results"),
                }

            from app.infrastructure.tenant_scope import current_tenant_id

            tenant = current_tenant_id()
            declared_tenant = trusted_context.get("tenant_id")
            if tenant is None:
                tenant = declared_tenant
            elif declared_tenant is not None and str(declared_tenant) != str(tenant):
                # Do not read or write memory if trusted runtime scopes conflict.
                tenant = None
            declared_actor = trusted_context.get("local_user_id") or trusted_context.get("user_id")
            if declared_actor is not None and str(declared_actor) != str(user_id):
                tenant = None
            scope = MemoryScope.from_config(employee_id, config, tenant_id=tenant)
            memory_mgr = EmployeeMemoryManager(
                scope,
                provenance={
                    **{
                        key: trusted_context[key]
                        for key in (
                            "run_id",
                            "agent_run_id",
                            "employee_run_id",
                            "task_id",
                            "node_id",
                        )
                        if key in trusted_context
                    },
                    "pack_id": pack.get("pack_id"),
                    "pack_version": pack.get("version"),
                },
            )
            mem_ctx = (
                memory_mgr.recall(task, user_id=user_id, session_id=session_id)
                if context_keys is None or "memory_context" in context_keys
                else MemoryContext()
            )
            config = self._augment_config_with_memory(config, mem_ctx)
            config = self._augment_config_with_persona(config, user_id)
            config = self._augment_config_with_knowledge(
                config, manifest, task, employee_id, trusted_context
            )

            build_employee_context(employee_id, payload)
            perceived = self._perceive(config, payload)

            file_path_fast = str(payload.get("file_path") or payload.get("path") or "").strip()
            reply_only, defer_cognition, skip_cognition, direct_handler = employee_cognition(
                handler_list,
                (chat, context_reply),
                (bool(skill_id), payload.get("handler") == "specialized"),
                bool(pack_entry or solution_task or sealed or read_input or file_path_fast),
                lambda: is_audit_employee(employee_id) or is_office_pack(employee_id),
            )
            if skip_cognition:
                reasoning: dict[str, Any] = {
                    "input": management_input if (mixed_skill or sealed) else read_input or dict(
                        (input_data or {}) if pack_entry else payload
                    ),
                    "reasoning": "",
                    "skipped_cognition": True,
                    **{k: payload[k] for k in ("file_path", "path", "user_request") if k in payload},
                }
            else:
                memory = _ex._memory_light({"employee_id": employee_id})
                reasoning = _ex._cognition_fhd(
                    config, perceived, memory, task, defer_to_runtime=defer_cognition
                )
                if reasoning.get("error") and not direct_handler:
                    return cognition_failure(reasoning)

            agent_tools = agent_gate = None
            if defer_cognition:
                build = self._build_chat_tools if reply_only else self._build_agent_tools
                agent_tools = [] if context_reply else build(manifest, config, trusted_context)
                agent_gate = self._build_agent_gate(manifest, config, workspace_root, trusted_context)
                trusted_context["_employee_gate_contract"] = _employee_gate_contract(
                    manifest, declared_config, agent_tools or []
                )
            if reply_only:
                from app.application.employee_runtime.agent_runner import run_agent_handler

                receipt = run_agent_handler(
                    actions_cfg,
                    reasoning,
                    task,
                    employee_id,
                    tools=agent_tools or [],
                    workspace_root=workspace_root,
                    gate=agent_gate,
                    runtime_context=trusted_context,
                    on_event=on_event,
                    completion_mode="reply",
                )
                result = {
                    "task": task,
                    "handlers": handler_list,
                    "outputs": [{"handler": "collaboration_context", **receipt} if context_reply else receipt],
                    "reply_mode": "collaboration_context" if context_reply else "interactive_chat",
                    "summary": "collaboration context"
                    if context_reply
                    else "interactive chat reply",
                }
            else:
                options: dict[str, Any] = {"pack_request": True} if pack_entry else {}
                if goal:
                    # Preserve the original declaration for the live and restored gates.
                    config = {**config, "actions": {**actions_cfg, "handlers": handler_list}}
                    options["completion_mode"] = "business"
                if skill_id:
                    options.update(skill_owner_root=owner_root, skill_id=skill_id, skill_manifest=manifest)
                result = _ex._actions_fhd(
                    config,
                    reasoning,
                    task,
                    employee_id,
                    pack_root,
                    workspace_root,
                    agent_tools=agent_tools,
                    **options,
                    agent_gate=agent_gate,
                    runtime_context=trusted_context,
                    on_event=on_event,
                )
            duration_ms = round((time.perf_counter() - t0) * 1000, 3)
            ok = _ex._handlers_execution_ok(result)
            pending = pending_employee_result(result)
            summary = self._summarize(result)

            from app.application.employee_runtime.metrics import record_employee_run

            record_employee_run(
                employee_id,
                success=ok,
                task=task,
                summary=summary,
                execution_state=str(pending.get("execution_state") or ""),
            )
            if not ok and not pending:
                try:
                    from app.application.employee_runtime.triggers import (
                        publish_employee_task_failed,
                    )

                    publish_employee_task_failed(
                        employee_id,
                        task=task,
                        message=summary,
                        extra={
                            "duration_ms": duration_ms,
                            # A failed remediation is evidence for escalation, not
                            # a new unbounded chain of employee repair events.
                            "retryable": trusted_context.get("source") != "employee_trigger"
                            and not trusted_context.get("_employee_event_binding"),
                        },
                        runtime_context=trusted_context,
                    )
                except RECOVERABLE_ERRORS:
                    logger.debug("publish task failed event skipped", exc_info=True)

            if not pending and not context_reply and memory_capture_enabled(trusted_context):
                memory_mgr.remember(
                    task,
                    summary,
                    user_id=user_id,
                    session_id=session_id,
                    success=ok,
                )
            return {
                "employee_id": employee_id,
                "pack": {"id": pack["pack_id"], "version": pack.get("version")},
                "duration_ms": duration_ms,
                "success": ok,
                "result": result,
                "executed_at": datetime.now(UTC).isoformat(),
                "source": "employee_runtime.local",
                **({"management_skill_id": skill_id} if skill_id else {}),
                "memory_used": mem_ctx.has_content,
                "collaboration_upstream": (
                    upstream if upstream and not upstream.get("skipped") else None
                ),
                **pending,
            }
        except RECOVERABLE_ERRORS:
            result = failure(error="员工运行失败，请查看服务日志")
            logger.exception("employee_agent_run failed")
            return result

    def _failed_result(self, pack, task, handler_list, evidence, t0, *, blocked) -> dict[str, Any]:
        result: dict[str, Any] = employee_failure(
            self.employee_id, pack, task, handler_list, evidence, blocked,
            (round((time.perf_counter() - t0) * 1000, 3), datetime.now(UTC).isoformat()),
        )
        return result

    def _blocked_result(self, pack, task, handler_list, gate, t0) -> dict[str, Any]:
        return self._failed_result(pack, task, handler_list, gate, t0, blocked=True)

    def _cognition_failed_result(self, pack, task, handler_list, reasoning, t0) -> dict[str, Any]:
        return self._failed_result(pack, task, handler_list, reasoning, t0, blocked=False)


def restore_xiaox_employee_gate(
    employee_id: str,
    original_runtime_context: dict[str, Any],
    *,
    input_data: dict[str, Any] | None = None,
) -> tuple[list[str], Callable[[str, str, dict[str, Any]], dict[str, Any]]]:
    """Rebuild a gate only from the original host-owned employee binding.

    The caller must provide persisted context/input, never the resume body's
    fields. A changed pack or tool schema requires a new authorization; this
    helper cannot silently widen an existing run's permissions.
    """
    from app.application.employee_runtime.agent_runner import _xiaox_employee_tool_scope
    from app.mod_sdk.product_plane import employee_execution_block_reason

    # Public support is a separate narrow host protocol, not a restored employee
    # workspace or an automatically granted role. It may only re-read its own
    # D-attested original input through the one public guide action.
    if not employee_id and isinstance(input_data, dict) and input_data.get("support_gate_protocol") == "host.wechat-public-support.v1":
        from app.application.support_runtime_help import restore_public_support_gate

        return restore_public_support_gate(original_runtime_context, input_data)
    if not employee_id or original_runtime_context.get("employee_id") != employee_id:
        raise ValueError("原员工运行绑定不一致")
    expected = original_runtime_context.get("_employee_gate_contract")
    if not isinstance(expected, str) or not expected:
        raise ValueError("原员工工具授权契约缺失，不能恢复")
    pack = company_duty_pack(employee_id, original_runtime_context) or load_employee_pack_from_disk(
        employee_id
    )
    manifest = pack.get("manifest") or {}
    if employee_execution_block_reason(employee_id, manifest, original_runtime_context):
        raise ValueError("原员工当前不可执行")
    if skill_id := original_runtime_context.get("_management_skill_id"):
        from app.application.employee_runtime.management_skills import load_management_skill

        manifest, _ = load_management_skill(employee_id, pack, skill_id, original_runtime_context)
    config = parse_employee_config_v2(manifest)
    if not original_runtime_context.get("_management_skill_id") and tool_scope.read_schema(config):
        if tool_scope.host_employee_denial([employee_id], {}, original_runtime_context) or not (
            tool_scope.trusted_read_pack(employee_id, pack, original_runtime_context)
        ):
            raise ValueError("原员工授权或执行包已变化，不能恢复")
    employee = EmployeeAgent(employee_id)
    # Reconstruct the original profile by its frozen digest, never by resume input.
    for build in (None, employee._build_agent_tools, employee._build_chat_tools):
        tools = [] if build is None else build(manifest, config, original_runtime_context)
        if _employee_gate_contract(manifest, config, tools) == expected:
            break
    else:
        raise ValueError("原员工配置或工具授权契约已变化，不能恢复")
    workspace = original_runtime_context.get("workspace_root")
    if workspace is not None and not isinstance(workspace, str):
        raise ValueError("原员工工作空间绑定无效")
    gate = employee._build_agent_gate(manifest, config, workspace, original_runtime_context)
    if gate is None:
        raise ValueError("原员工工具授权门未恢复")
    from app.infrastructure.xiaox.hierarchy_tools import narrow_hierarchy_actions

    actions, check = _xiaox_employee_tool_scope(tools, gate)
    narrowed, restricted, _ = narrow_hierarchy_actions(original_runtime_context, actions, check)
    assert narrowed is not None and restricted is not None
    return narrowed, restricted


__all__ = ["EmployeeAgent", "restore_xiaox_employee_gate"]
