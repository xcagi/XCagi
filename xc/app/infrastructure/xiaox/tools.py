"""Thin MCP-to-business-task bridge using the authoritative tool contracts.

The server creates operation identities, restores the bound principal per call,
and returns existing durable receipts. No model-supplied flag grants approval.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any

from xcagi_core import EMPLOYEE_DISPATCH_HINT as _EMPLOYEE_DISPATCH_HINT
from xcagi_core import (
    XIAOX_INLINE_LIMIT,
    XIAOX_TOOL_NAMES,
    last_desktop_change,
    model_authority_override,
    parallel_read_eligible,
    publish_contracts,
    published_digest,
    tool_model_fields,
    tool_model_view,
    tool_projection,
    tool_search_candidates,
    tool_search_pages,
)
from xcagi_core import coerce_schema_scalars as coerce_schema_scalars

from app.application.agent_orchestrator import tool_spec
from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.run_models import utc_now_iso
from app.application.agent_orchestrator.tool_permission import actor_tool_denial
from app.application.agent_orchestrator.tool_spec import (
    ToolActionSpecV2,
    get_tool_action_spec,
    validate_tool_call,
)
from app.application.agent_orchestrator.unified_task import create_unified_task
from app.application.capability_catalog import capability_contract, capability_search_scores
from app.domain.office_draft import DRAFT, OFFICE_ACTION, draft_action, draft_proposal
from app.domain.task_lifecycle.agent_runtime_contract import goal_answers
from app.domain.task_lifecycle.execution_mode import CONTEXT_KEY, deny_reason
from app.domain.workbook_write_contract import (
    WORKBOOK_READER,
    WORKBOOK_WRITE_REVIEW,
    WORKBOOK_WRITER,
)
from app.infrastructure.xiaox.binding import (
    XiaoxBinding,
    XiaoxBindingError,
    XiaoxBindingStore,
    canonical_digest,
)
from app.infrastructure.xiaox.receipt_projection_admission import reusable_read
from app.infrastructure.xiaox.receipts import read_call_receipt
from app.infrastructure.xiaox.tool_schemas import (
    WORD_DRAFT_HINT,
    action_schema_violation,
    host_read_eligible,
    inline_contract_supported,
    project_task_tool_definitions,
    read_batches,
)
from app.infrastructure.xiaox.tool_schemas import mcp_tool_definitions as mcp_tool_definitions
from app.infrastructure.xiaox.tool_schemas import schema_violation as schema_violation
from app.utils.operational_errors import (
    BOUNDARY_ERRORS,
    INFRA_TRANSIENT,
    RECOVERABLE_ERRORS,
    operational_failure_category,
)

if TYPE_CHECKING:
    from mcp.types import Tool

_CONTROL_TOOLS = frozenset({"conversation", "clarify"})
logger = logging.getLogger(__name__)
_STATIC_TOOL_DEFINITIONS: list[Tool] | None = None


def _static_tool_definitions() -> list[Tool]:
    """Cache protocol envelopes, not a duplicate business capability catalog."""
    global _STATIC_TOOL_DEFINITIONS

    if _STATIC_TOOL_DEFINITIONS is None:
        _STATIC_TOOL_DEFINITIONS = mcp_tool_definitions()
    return _STATIC_TOOL_DEFINITIONS


_NAVIGATION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")
_NAVIGATION_LABEL = re.compile(r"[\w ·&/()（）【】、，+\-]{1,80}")


def _desktop_keys(step):
    if not isinstance(step, dict) or step.get("action") != "press":
        return step
    keys = step.get("keys")
    if isinstance(keys, list) and len(keys) == 1:
        keys = keys[0]
    if not isinstance(keys, str):
        return step
    return dict(step, keys=[key.strip().lower() for key in keys.split("+")] if keys != "+" else ["+"])


def desktop_navigation_items(value: object) -> list[dict[str, Any]]:
    """Bound display metadata from this renderer turn before saving the run."""
    items: dict[str, dict[str, Any]] = {}
    for row in value[:128] if isinstance(value, list) else ():
        if not isinstance(row, dict) or row.keys() != {"id", "label", "kind", "breadcrumb"}:
            continue
        key, label, kind, parents = (row[k] for k in ("id", "label", "kind", "breadcrumb"))
        if not isinstance(key, str) or not _NAVIGATION_ID.fullmatch(key) or key in items:
            continue
        if kind not in ("page", "user_action") or not isinstance(parents, list) or len(parents) > 6:
            continue
        if all(
            isinstance(s, str) and s.strip() and _NAVIGATION_LABEL.fullmatch(s) and "//" not in s
            for s in [label, *parents]
        ):
            items[key] = {"id": key, "kind": kind, "label": label, "breadcrumb": parents.copy()}
    return list(items.values())


DISCOVERY_ERRORS = frozenset({"capability_not_found", "permission_denied", "capability_catalog_unavailable"})
CONTRACT_ERRORS = DISCOVERY_ERRORS | {"capability_not_projected", "schema_changed"}


def action_identity(args: dict[str, Any]) -> tuple[str, str]:
    tool = str(args.get("tool_id") or args.get("identity") or "").strip()
    action = str(args.get("action") or "").strip()
    if not action and "." in tool:
        tool, action = (part.strip() for part in tool.split(".", 1))
    return tool, action


_EMPLOYEE_ASSIGNMENT_HINT = (
    "需要同时安排互不依赖的员工任务时，用一次 employee.execute 的 input.assignments 提交全部节点，"
    "每个节点独立 task_id、employee_id、objective、input，独立节点 depends_on=[]；同一员工可分配多个实例。"
    "顶层 employee_id 是本次协调入口，须从本轮已授权名单选择支持通用执行的员工；"
    "专用办公文件读取（表格、文档等）或模板写入员工只能作为实际节点，不能同时作为批次顶层入口。"
    "每个节点依该员工自己的 input 契约传参；本轮上传工作簿的专用读取节点使用已授权附件 upload_id，"
    "不可将文件名当作文件路径；required_capabilities 仅填写已确认可用的实际能力，未知可省略。"
    "独立节点由现有调度器在原权限、审批和预算允许时并行，不能保证所有动作同时执行。"
    "不要把两次顺序 execute_action 称为并行。"
)


def _scoped_office_assignment_root(employee_id: str) -> bool:
    """Exclude office executors and storefront skills that cannot own assignments."""
    from app.application.employee_runtime.loader import candidate_pack_ids
    from app.application.employee_runtime.tool_scope import store_skill
    from app.application.office_parse_app_service import employee_office_execution_route

    ids = candidate_pack_ids(employee_id)
    return bool(store_skill(ids)) or any(employee_office_execution_route(ids, actor_bound=True))


def _assignment_root_hint(employees: list[dict[str, Any]]) -> str:
    """Use only current authorized directory rows, not a static employee roster."""
    candidates = [
        row["employee_id"] for row in employees
        if not _scoped_office_assignment_root(row["employee_id"])
    ]
    if not candidates:
        return "当前返回名单没有通用批次根候选；可继续查询本轮已授权员工目录。"
    return "当前返回名单中的通用批次根候选（仍须通过原授权和参数检查）：" + "、".join(candidates) + "。"


def tool_refusal(code: str, message: str, **details: Any) -> dict[str, Any]:
    """Only for requests declined before claiming a business child."""
    return {
        "success": False, "verified": False, "status": "not_started",
        "error_code": code, "message": message, **details,
    }


# The accepted plan supplies the only identifiers that may enter this
# diagnostic. Never log caller arguments, model text, or exception messages.
_PLANNED_REFUSAL_CODES = CONTRACT_ERRORS | {
    "invalid_arguments", "invalid_call", "identity_override", "schema_validation_failed",
    "contract_not_published", "execution_mode_plan_blocked", "complexity_assessment_required",
    "complexity_plan_required", "hierarchy_node_required", "hierarchy_capability_mismatch",
    "hierarchy_dependency_pending", "hierarchy_call_conflict", "hierarchy_authority_changed",
    "hierarchy_version_conflict", "management_dispatch_changed", "subtask_budget_unknown",
    "binding_conflict", "binding_missing", "goal_changed", "verification_required",
    "workbook_plan_invalid", "workbook_manual_approval_required",
    "waiting_user", "call_in_progress", "autonomy_level_denied", "budget_exceeded",
    "budget_required", "call_limit", "reconciliation_required", "invalid_budget",
    "invalid_cost", "goal_required", "goal_mismatch", "call_conflict",
    "draft_scope_changed", "verification_only", "run_inactive", "user_feedback_pending",
    "employee_patch_budget_scope",
}


def _log_planned_refusal(binding: XiaoxBinding, arguments: dict[str, Any], code: Any) -> None:
    nodes = (binding.run.metadata.get("runtime_hierarchy") or {}).get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        return
    identity = action_identity(arguments)
    matched = [
        node_id for node_id, row in nodes.items()
        if isinstance(row, dict)
        and isinstance(capability := row.get("capability"), dict)
        and (capability.get("tool_id"), capability.get("action")) == identity
    ]
    # Only accepted public capability identifiers, not arbitrary attempted tool
    # strings. Hash bound node IDs to avoid logging a model-authored label.
    tool, action = (identity if matched and all(
        re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", value) for value in identity
    ) else ("unbound", "unbound"))
    requested = arguments.get("goal_node_id")
    node_ref = canonical_digest(requested)[:16] if isinstance(requested, str) and requested in matched else "unbound"
    public_code = code if isinstance(code, str) and code in _PLANNED_REFUSAL_CODES else "other_refusal"
    logger.warning(
        "planned_action_failed run=%s tool=%s action=%s node_ref=%s code=%s",
        binding.run_id, tool, action, node_ref, public_code,
    )


@contextmanager
def _pre_dispatch():
    """Only pre-claim checks can attest that this invocation did not start."""
    try:
        yield
    except XiaoxBindingError as exc:
        exc.before_dispatch = True
        raise


def _before_dispatch(code, reason):
    error = XiaoxBindingError(code, reason)
    error.before_dispatch = True
    return error


def _original_batches(binding):
    from app.domain.task_lifecycle.runtime_receipts import catalog_batches

    metadata = binding.run.metadata
    goal = metadata.get("runtime_goal_contract")
    if not goal or metadata.get("runtime_hierarchy"):
        return {}
    batches = catalog_batches(goal)[1]
    return {} if batches and goal_answers(binding.run) else batches


def _catalog_view(binding: XiaoxBinding, arguments: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    from app.domain.task_lifecycle.runtime_receipts import catalog_summary

    def summary(call: dict[str, Any]) -> Any:
        if goal_answers(binding.run):
            return None
        return catalog_summary(binding.run.metadata.get("runtime_goal_contract") or {}, arguments, call)

    return tool_model_view(receipt, "catalog", summary)


def _employee_list_model_view(receipt: dict[str, Any]) -> dict[str, Any]:
    """Keep the complete authorized roster and execution contract on the model side."""
    return tool_model_view(receipt, "published")


def _assignment_model_view(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return a single copy of verified outputs, keyed by original local task IDs."""
    group = receipt.get("receipts")
    if isinstance(group, list):
        return {**receipt, "receipts": [_assignment_model_view(item) if isinstance(item, dict) else item for item in group]}
    return tool_model_view(receipt, "assignment")


class XiaoxToolBridge:
    def __init__(
        self,
        store: XiaoxBindingStore,
        orchestrator: AgentOrchestrator | None = None,
        *,
        gate: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
        run_id: str | None = None,
    ) -> None:
        self.store = store
        self.orchestrator = orchestrator or AgentOrchestrator(repository=store.repository)
        self.gate = gate
        self.run_id = run_id
        # Ephemeral original gateway grant; never serialized in run metadata.
        self.plan_review_config: Any | None = None

    @staticmethod
    def _contract_key(spec: ToolActionSpecV2) -> str:
        return canonical_digest([spec.tool_id, spec.action])

    def _remember_contracts(
        self, binding: XiaoxBinding, specs: list[tuple[ToolActionSpecV2, str]], *, task_projection: bool = False,
    ) -> None:
        if not specs and not task_projection:
            return
        contracts = [
            (self._contract_key(spec), digest, task_projection and host_read_eligible(spec),
             parallel_read_eligible(spec, binding.run.metadata))
            for spec, digest in specs
        ]

        def remember(_run: Any, metadata: dict[str, Any]) -> None:
            publish_contracts(metadata, contracts, task_projection)

        self.store.update(binding.run_id, remember, generation=binding.generation, skip_unchanged=True)

    def _published_digest(
        self, binding: XiaoxBinding, spec: ToolActionSpecV2, args: dict[str, Any]
    ) -> str | None:
        goal_node_id = args.get("goal_node_id")
        if isinstance(goal_node_id, str) and goal_node_id:
            hierarchy = binding.run.metadata.get("runtime_hierarchy") or {}
            node = (hierarchy.get("nodes") or {}).get(goal_node_id) or {}
            capability = node.get("capability") or {}
            digest = capability.get("schema_digest")
            if digest:
                return digest if isinstance(digest, str) else None
        # Always resolve live authority and compare the current digest before execution.
        return published_digest(binding.run.metadata["xiaox_runtime"], self._contract_key(spec))

    @staticmethod
    def _host_call_id(
        binding: XiaoxBinding, spec: ToolActionSpecV2, params: dict[str, Any], goal_node_id: str
    ) -> str:
        if (spec.tool_id, spec.action) == ("desktop_automation", "computer_observe"):
            calls = (binding.metadata.get("calls") or {}).values()
            change = last_desktop_change(calls, binding.generation)
            return "observe_" + canonical_digest([
                binding.run_id, binding.generation, change and change["child_run_id"], params, goal_node_id,
            ])[:48]
        prefix = "read_" if host_read_eligible(spec) else "action_"
        return prefix + canonical_digest([
            binding.run_id, spec.tool_id, spec.action, params, goal_node_id,
        ])[:48]

    def _check_gate(self, binding: XiaoxBinding, spec: ToolActionSpecV2, params: dict) -> None:
        from app.application.agent_orchestrator.subtask_contracts import check_subtask_execution
        from app.domain.task_lifecycle.subtask_contract import SubtaskContractError

        resume = binding.run.metadata["xiaox_runtime"].get("read_continuation")
        if resume and (not host_read_eligible(spec) or spec.tool_id in resume["origins"]):
            raise XiaoxBindingError("read_origin_closed", "原单仅可切换至不同的低风险只读来源")
        if "management_dispatch_sha256" in binding.run.metadata and (
            (spec.tool_id, spec.action) != ("employee", "execute")
            or canonical_digest(params) != binding.run.metadata["management_dispatch_sha256"]
        ):
            raise XiaoxBindingError(
                "management_dispatch_changed", "员工、技能或业务输入已偏离原派工"
            )
        try:
            check_subtask_execution(
                binding.run, self.store.repository.get, action=f"{spec.tool_id}.{spec.action}"
            )
        except SubtaskContractError as exc:
            raise XiaoxBindingError(exc.code, str(exc)) from exc
        from app.application.enterprise_cognition.execution import validate_goal_action
        from app.application.enterprise_cognition.goals import GoalBindingError

        try:
            validate_goal_action(
                binding.context,
                spec.tool_id,
                spec.action,
                params,
                read_only=spec.is_read_only_call(params),
            )
        except GoalBindingError as exc:
            raise XiaoxBindingError("goal_scope_denied", str(exc)) from exc
        payload = params.get("input")
        if (
            (spec.tool_id, spec.action) == ("employee", "execute")
            and isinstance(payload, dict) and "assignments" in payload
            and not self._original_employee_call(binding)
        ):
            # A published page is not a grant. Recheck all members before dispatch.
            roster, _ = self._discover_employees(binding, "")
            visible = {row["employee_id"] for row in roster}
            if params["employee_id"] not in visible or any(
                row["employee_id"] not in visible for row in payload["assignments"]
            ):
                raise XiaoxBindingError("permission_denied", "派工只能选择本任务当前可用的员工")
        if self.gate is None:
            if (binding.run.metadata["xiaox_runtime"].get("runtime_config") or {}).get("gate_required"):
                raise XiaoxBindingError("gate_required", "原员工工作空间授权必须恢复后才能执行")
            return
        try:
            verdict = self.gate(spec.tool_id, spec.action, copy.deepcopy(params))
        except RECOVERABLE_ERRORS as exc:
            raise XiaoxBindingError("gate_denied", "员工工具授权检查失败，未执行") from exc
        if not isinstance(verdict, dict):
            raise XiaoxBindingError("gate_denied", "员工工具授权结果无效")
        if verdict.get("ok") is not True:
            raise XiaoxBindingError("gate_denied", str(verdict.get("reason") or "员工工具授权拒绝"))

    @staticmethod
    def _allowed(
        spec: ToolActionSpecV2,
        binding: XiaoxBinding,
        params=None,
        resolved_actor: Any | None = None,
    ) -> bool:
        if spec.tool_id in _CONTROL_TOOLS:
            return False
        if (spec.tool_id, spec.action) == ("conversation_history", "read_attachment"):
            from app.application.agent_runtime.conversation_attachments import (
                recalled_conversation_uploads,
            )

            goal = binding.run.metadata.get("runtime_goal_contract") or {}
            request = goal.get("request") or {}
            if not any(
                item.get("source") == "owned_elt_upload" for item in request.get("attachments", [])
            ) and not recalled_conversation_uploads(request):
                return False
        if spec.tool_id == "aiopen":
            from app.application.aiopen.agent_bridge import supports_aiopen_step

            if not supports_aiopen_step(spec.action):
                return False
        allowlist = binding.run.metadata["xiaox_runtime"].get("allowed_actions")
        if allowlist is not None and f"{spec.tool_id}.{spec.action}" not in allowlist:
            return False
        check_params = params or {}
        context = binding.context
        if (spec.tool_id, spec.action) == ("employee", "execute"):
            event = context.get("_employee_event_binding")
            if params is None and isinstance(event, dict):
                check_params = {"employee_id": event.get("employee_id")}
            elif params is not None:
                employees = spec.input_schema.get("properties", {}).get("employee_id", {}).get("enum")
                if employees is not None and params.get("employee_id") not in employees:
                    return False
        elif (spec.tool_id, spec.action) == ("business_db", "read"):
            # Discovery uses the first authorized entity, never a generic permission.
            entities = spec.input_schema.get("properties", {}).get("entity", {}).get("enum", [])
            if "entity" in check_params:
                if check_params["entity"] not in entities:
                    return False
            elif entities:
                check_params = {**check_params, "entity": entities[0]}
            else:
                return False
        return actor_tool_denial(
            spec.tool_id, spec.action, context, check_params,
            resolved_actor=resolved_actor, resolved_spec=spec,
        ) is None

    @contextmanager
    def _scope(self, token: str) -> Iterator[XiaoxBinding]:
        with self.store.scope(token, "mcp") as binding:
            if self.run_id is not None and binding.run_id != self.run_id:
                raise XiaoxBindingError("scope_conflict", "运行凭据不属于此工具入口")
            yield binding

    @classmethod
    def visible_actions(
        cls,
        binding: XiaoxBinding,
        words: list[str],
        resolved_actor: Any | None = None,
        *,
        candidate_limit: int | None = None,
        inline_only: bool = False,
        preferred_actions: set[str] | None = None,
        exact_lookup: bool = False,
    ) -> Iterator[ToolActionSpecV2]:
        from app.application.capability_catalog import (
            authorized_tool_specs,
            capability_history_rates,
        )
        from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError

        allowed_actions = binding.run.metadata["xiaox_runtime"].get("allowed_actions")
        preferred_actions = preferred_actions or set()
        candidates = None
        scores: dict[str, int] = {}
        if allowed_actions is not None or words or preferred_actions:
            query = " ".join(words)

            def search(rows, reads_only):
                text = query
                if reads_only:
                    previous = binding.run.metadata.get("_xiaox_history")
                    if binding.run.metadata.get("runtime_hierarchy") or not isinstance(previous, list):
                        return {}
                    text = " ".join(
                        str(turn.get("content") or "")[:80] for turn in reversed(previous[-16:])
                        if isinstance(turn, dict) and turn.get("role") == "user"
                    )[:200]
                    if not text:
                        return {}
                return capability_search_scores(text, (
                    (name, spec.description, spec.owner_mod_id or "")
                    for name, spec in rows if not reads_only or host_read_eligible(spec)
                ))

            candidates, scores = tool_search_candidates(
                tool_spec.build_tool_specs_v2(), query if exact_lookup else None,
                set(allowed_actions) if allowed_actions is not None else None,
                inline_contract_supported if inline_only else None, preferred_actions, search if words else None,
            )
            if not candidates:
                return

        plan_only = inline_only and binding.context.get(CONTEXT_KEY) == "plan"

        def within_scope(spec, actor):
            if plan_only and not spec.is_read_only_call({}):
                return False
            return (not inline_only or inline_contract_supported(spec)) and cls._allowed(
                spec, binding, resolved_actor=actor if resolved_actor is None else resolved_actor
            )

        def authorize(batch):
            return authorized_tool_specs(
                binding.context, include_aiopen=True, specs=batch,
                raise_on_unavailable=True, within_scope=within_scope,
            )

        def history(matched):
            return capability_history_rates(binding.context, matched)

        try:
            for page in tool_search_pages(
                candidates, scores, preferred_actions, candidate_limit, history if words else None, authorize,
            ):
                yield from page
        except AgentModAuthorizationError as exc:
            raise XiaoxBindingError("permission_denied", "当前登录授权已失效") from exc
        except RECOVERABLE_ERRORS as exc:
            raise XiaoxBindingError("capability_catalog_unavailable", "能力目录暂不可读，请稍后重新查询") from exc

    @classmethod
    def _task_specs(cls, binding: XiaoxBinding, batches=()) -> list[ToolActionSpecV2]:
        query = str(binding.run.message or "").strip()[:200]
        if not query:
            return []
        words = query.split()
        # Ready leaves affect presentation only. Authorization and plan admission stay live.
        from app.domain.task_lifecycle.hierarchy import HierarchyError, hierarchy_snapshot

        preferred = {f"{tool}.query" for tool in batches}
        plan = binding.run.metadata.get("runtime_hierarchy")
        actor = binding.context.get("_actor_authorization") or {}
        if not plan:
            from app.application.desktop_consent import allows

            if allows(actor):
                preferred.update(f"desktop_automation.computer_{op}" for op in ("status", "observe", "execute"))
            if (actor.get("market_authorization") or {}).get("account_kind") == "admin":
                preferred.update(("market.overview", "delivery.overview", "enterprise_cognition.query", ".".join(OFFICE_ACTION)))
            preferred.add("internet_search.query")
        else:
            try:
                snapshot = hierarchy_snapshot(plan, binding.metadata.get("calls", {}))
                for node_id in snapshot["ready_node_ids"]:
                    capability = snapshot["nodes"][node_id].get("capability") or {}
                    if capability.get("tool_id") and capability.get("action"):
                        preferred.add(f'{capability["tool_id"]}.{capability["action"]}')
            except HierarchyError:
                # A malformed plan cannot grant visibility or prevent discovery.
                pass
        return list(cls.visible_actions(
            binding, words, candidate_limit=XIAOX_INLINE_LIMIT, inline_only=True, preferred_actions=preferred,
        ))

    def _discover_employees(
        self, binding: XiaoxBinding, query: str,
    ) -> tuple[list[dict[str, Any]], ToolActionSpecV2 | None]:
        """Find installed staff through the existing catalog and bound run scope."""
        from app.application.capability_catalog import available_employees, rank_available_employees
        from app.application.employee_runtime.loader import EmployeeDirectoryUnavailable

        self.authorized_action_spec(binding, {"tool_id": "employee", "action": "list"}, describe=True)
        execute = self.authorized_action_spec(binding, {"tool_id": "employee", "action": "execute"}, describe=True)
        try:
            roster = available_employees(binding.context, include_execution_facts=bool(query), require_receipt=True)
        except EmployeeDirectoryUnavailable as exc:
            raise XiaoxBindingError("capability_catalog_unavailable", "无法确认员工目录") from exc
        employees = [row for row in roster if self._allowed(execute, binding, {"employee_id": row["employee_id"]})]
        matches = rank_available_employees(query, employees)
        return matches, execute if matches and binding.context.get(CONTEXT_KEY) != "plan" else None

    @staticmethod
    def _original_employee_call(binding: XiaoxBinding) -> dict[str, Any] | None:
        """Only a host-sealed dispatch may reference its own immutable input."""
        meta = binding.run.metadata
        if not meta.get("management_dispatch_sha256") or meta["xiaox_runtime"].get("allowed_actions") != ["employee.execute"]:
            return None
        source = meta.get("_xiaox_input_data")
        call = source.get("employee_call") if isinstance(source, dict) else None
        if not isinstance(call, dict) or canonical_digest(call) != meta["management_dispatch_sha256"]:
            return None
        return copy.deepcopy(call)

    def list_tool_definitions(self, token: str) -> list[Tool]:
        with self._scope(token) as binding:
            definitions = _static_tool_definitions()
            original = self._original_employee_call(binding)
            if original is not None:
                try:
                    spec = self.authorized_action_spec(
                        binding, {"tool_id": "employee", "action": "execute", "params": original}
                    )
                except XiaoxBindingError as exc:
                    if exc.code not in DISCOVERY_ERRORS:
                        raise
                else:
                    digest = spec.schema_digest
                    tools = project_task_tool_definitions(definitions, [])
                    action = next(tool for tool in tools if tool.name == "execute_action")
                    action.description = (
                        _EMPLOYEE_DISPATCH_HINT + "如评估为 plan_graph，先 task_plan_read，再 task_plan_revise。"
                        '原单派工节点用 kind="atomic"，capability 只填 '
                        f'{{"tool_id":"employee","action":"execute","schema_digest":"{digest}"}}。'
                    )
                    action.input_schema["properties"].update({
                        "tool_id": {"type": "string", "const": "employee"},
                        "action": {"type": "string", "const": "execute"},
                        "params": {"type": "object", "const": {"employee_call": "original"}},
                    })
                    self._remember_contracts(binding, [(spec, digest)], task_projection=True)
                    return tools
            batches = _original_batches(binding)
            try:
                selected = self._task_specs(binding, batches)
            except XiaoxBindingError as exc:
                if exc.code not in {"permission_denied", "capability_catalog_unavailable"}:
                    raise
                selected = []
            return project_task_tool_definitions(
                definitions, selected, batches=batches,
                publish=lambda rows: self._remember_contracts(binding, rows, task_projection=True),
            )

    def _prepare_host_read(
        self, binding: XiaoxBinding, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        params = self.action_parameters(arguments, host_read=True)
        # The public metadata snapshot deep-copies every past receipt. Read only
        # the two publication maps from this invocation's freshly admitted run.
        runtime = binding.run.metadata["xiaox_runtime"]
        tool, action = arguments.get("tool_id"), arguments.get("action")
        key = canonical_digest([tool, action])
        # Only collapse an echoed action for a projected read. Registered dotted IDs win.
        digest = published_digest(runtime, key, "read_entries")
        if digest is None and isinstance(tool, str) and isinstance(action, str) and action:
            base = tool.removesuffix(f".{action}")
            candidate = canonical_digest([base, action])
            projected = published_digest(runtime, candidate, "read_entries")
            if base and projected and not tool_spec.build_tool_specs_v2(tool_id=tool):
                arguments = {**arguments, "tool_id": base}
                key, digest = candidate, projected
        if not digest:
            raise XiaoxBindingError("capability_not_projected", "本轮未暴露此只读契约，请检索当前授权能力")
        batches = None
        if "original_batch" in params:
            batches = _original_batches(binding)
            pages = batches.get(arguments["tool_id"], []) if action == "query" else []
            index = params["original_batch"]
            if len(params) != 1 or type(index) is not int or not 1 <= index <= len(pages):
                raise _before_dispatch("invalid_arguments", "原名单批号无效或夹带了其他参数")
            # Identity, validation and the child ledger must all use the same explicit array.
            params = pages[index - 1]
            arguments = {**arguments, "params": params}
        spec = self.authorized_action_spec(binding, arguments, describe=True)
        if (
            not host_read_eligible(spec)
            or published_digest(runtime, key) != digest
            or spec.schema_digest != digest
            or (batches and not read_batches(spec, batches))
        ):
            raise XiaoxBindingError("schema_changed", "只读契约已变化，请重新检索当前授权能力")
        params = coerce_schema_scalars(spec.input_schema, params)
        if (spec.tool_id, spec.action) == ("delivery", "overview") and isinstance(params.get("sections"), list):
            # Normalize the display alias before both the read identity and schema validation.
            params["sections"] = ["trial" if key == "experience" else key for key in params["sections"]]
        result = {**arguments, "params": params}
        if result.get("schema_digest") is None:
            result["schema_digest"] = digest
        if result.get("call_id") is None:
            # A lost response or repeated alias can recover the same durable read.
            # Explicit new call_id is supported when the user needs fresh facts.
            result["call_id"] = self._host_call_id(binding, spec, params, result.get("goal_node_id", ""))
        return result

    def _guide_discovered_read(self, binding: XiaoxBinding, args: dict, result: dict) -> None:
        """An unprojected read stays rejected. Only suggest a published, live read-only call."""
        identity = [args.get("tool_id"), args.get("action")]
        digest = published_digest(binding.run.metadata["xiaox_runtime"], canonical_digest(identity))
        if not digest or args.get("schema_digest", digest) != digest:
            return
        try:
            spec = self.authorized_action_spec(binding, args, describe=True)
        except XiaoxBindingError:
            return
        if not host_read_eligible(spec) or digest != spec.schema_digest:
            return
        params = coerce_schema_scalars(spec.input_schema, args["params"])
        if action_schema_violation(spec, params):
            return
        result.update(
            message="已找到只读契约。不要重复搜索或使用 execute_read，按 next_call 调用 execute_action。",
            next_call={"name": "execute_action", "arguments": {**args, "params": params, "schema_digest": digest}},
        )

    def reject_invalid_schema(
        self, token: str, name: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        """Count protocol-level rejections without dispatching or recording raw inputs."""
        with _pre_dispatch(), self._scope(token) as binding:
            generation = binding.generation
            self.store.admit_tool_invocation(binding.run_id, name, {}, generation=generation)
            self.store.observe_tool_result(binding.run_id, name, {}, result, generation=generation)
            if name == "execute_action":
                _log_planned_refusal(binding, {}, result.get("error_code"))
        return result

    def invoke(self, token: str, name: str, arguments: dict[str, Any], *, model_view=False) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            raise XiaoxBindingError("invalid_arguments", "工具参数必须是对象")
        try:
            size = len(json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode())
        except (TypeError, ValueError, RecursionError) as exc:
            raise XiaoxBindingError("invalid_arguments", "工具参数必须是有效的 JSON 对象") from exc
        if size > 256_000:
            raise XiaoxBindingError("invalid_arguments", "业务参数过大，请使用已归档文件引用")
        from app.application.agent_runtime.verification_budget import time_decode_scope
        from app.domain.task_lifecycle.subtask_contract import schema_check_scope

        arguments = dict(arguments)
        with time_decode_scope(), self._scope(token) as binding, schema_check_scope():
            if name not in XIAOX_TOOL_NAMES:
                raise _before_dispatch(
                    "unknown_tool", "工具不属于当前运行接口；已提交动作请通过原 call_id 读取 task_evidence，不得重复执行。"
                )
            target = arguments.get("tool_id"), arguments.get("action")
            params = arguments.get("params")
            if (name == "execute_action" and target == ("employee", "execute")
                    and isinstance(params, dict) and "employee_call" in params):
                original = self._original_employee_call(binding)
                if original is None or params != {"employee_call": "original"}:
                    raise _before_dispatch("management_dispatch_changed", "原派工引用无效或夹带了其他参数")
                # Expand before policy, validation, idempotency and receipt accounting.
                arguments["params"] = original
            if name in {"execute_action", "execute_read"} and isinstance(arguments.get("params"), dict):
                try:
                    params = self.action_parameters(arguments, host_read=name == "execute_read")
                except XiaoxBindingError as exc:
                    if name == "execute_action":
                        _log_planned_refusal(binding, arguments, exc.code)
                    raise
                if target == ("desktop_automation", "computer_observe"):
                    from app.application.desktop_consent import local_input_session

                    if local_input_session(binding.run):
                        # A live observation is read-only but not cacheable. Use the regular
                        # action path with its published digest, live scope and approval checks.
                        name = "execute_action"
                        if not params:
                            arguments["params"] = {"include_controls": True}
            # Receipt reads and user input remain available during handoff.
            # Resume the original prepared proposal before admitting new work.
            if name in {"execute_action", "execute_read", "task_plan_read", "task_plan_revise"}:
                from app.infrastructure.xiaox.plan_migrations import resume_pending_plan_migration

                binding = resume_pending_plan_migration(self, binding)
            try:
                binding = self.store.admit_tool_invocation(
                    binding.run_id, name, arguments, generation=binding.generation
                )
            except XiaoxBindingError as exc:
                if exc.code != "read_path_exhausted":
                    raise
                return tool_refusal(exc.code, str(exc), retryable=False, duplicate_suppressed=True)

            def observe(tool, result):
                self.store.observe_tool_result(
                    binding.run_id, tool, arguments, result, generation=binding.generation
                )

            # Preserve the original envelope before normalizing its action name.
            host_read = name == "execute_read"
            if host_read:
                name = "execute_action"
                try:
                    arguments = self._prepare_host_read(binding, arguments)
                except XiaoxBindingError as exc:
                    # No business child has been claimed or dispatched here.
                    if exc.code not in CONTRACT_ERRORS:
                        raise
                    result = tool_refusal(exc.code, str(exc), retryable=exc.code == "capability_catalog_unavailable")
                    if exc.code == "capability_not_projected" and "original_batch" not in arguments["params"]:
                        self._guide_discovered_read(binding, arguments, result)
                    observe("execute_read", result)
                    return result
            try:
                result = self._invoke_bound(binding, name, arguments)
            except XiaoxBindingError as exc:
                if name == "task_plan_revise":
                    logger.warning("task_plan_revise rejected run=%s code=%s", binding.run_id, exc.code)
                elif name == "execute_action" and not host_read:
                    _log_planned_refusal(binding, arguments, exc.code)
                # Execution errors can follow dispatch. Do not infer not_started.
                if exc.before_dispatch or (name in {"capability_search", "capability_describe"} and exc.code in DISCOVERY_ERRORS):
                    observe(name, {"success": False, "status": "not_started", "error_code": exc.code})
                raise
            if (
                name == "execute_action" and not host_read
                and result.get("success") is False and result.get("status") == "not_started"
            ):
                _log_planned_refusal(binding, arguments, result.get("error_code"))
            observe(name, result)
            from app.application.agent_runtime.task_complexity import observe_complexity

            observed = observe_complexity(self, binding, name, result)
            # Durable business results already carry their call identity from
            # _evidence. Preserve the projected read identity on validation refusals.
            if model_view and name == "execute_action" and target == ("employee", "list"):
                observed = self._employee_list_contract(binding, observed)
                observed = _employee_list_model_view(observed)
            if host_read and "call_id" not in observed:
                observed = {**observed, "call_id": arguments["call_id"]}
            elif model_view and name == "execute_action" and arguments.get("tool_id") in ("products", "customers"):
                observed = _catalog_view(binding, arguments, observed)
            elif model_view and name in {"execute_action", "task_evidence"}:
                observed = _assignment_model_view(observed)
            if model_view:
                from app.application.agent_runtime.verification_budget import execution_headroom

                feedback = observed.get("feedback") or {}
                if isinstance(feedback, dict) and feedback.get("parameter_correction") is True:
                    observed = {
                        "error_code": feedback["error_code"], "stage": feedback["failure_stage"],
                        **observed,
                        "next_step": feedback["reason"] + " 原调用未执行。请按提示修正参数，使用新的 call_id，勿原样重放。",
                    }
                if name == "execute_action" and (observed.get("call_id") or observed.get("error_code") == "read_path_exhausted"):
                    from app.infrastructure.xiaox.read_recovery import recovery_view

                    if view := recovery_view(self, self.store.get(binding.run_id)):
                        observed = {**observed, "read_recovery": view}
                budget = execution_headroom(binding.metadata)
                if budget and budget["execution_calls_left"] <= 5:
                    return {
                        **observed,
                        "model_budget": budget,
                        "budget_guidance": "剩余执行次数含生成答复，核验另留。合并独立只读操作；最后一次依据回执答复，证据不足说明缺项。",
                    }
            return observed

    def _employee_list_contract(self, binding: XiaoxBinding, receipt: dict[str, Any]) -> dict[str, Any]:
        """Publish the same live contract as discovery after a genuine employee list receipt."""
        call = tool_projection(receipt, "list")
        if call is None:
            return receipt
        listed = {
            row["employee_id"] for row in call["output"]["data"]
            if isinstance(row, dict) and isinstance(row.get("employee_id"), str)
        }
        if not listed:
            return receipt
        current = self.store.check_current(binding.run_id, generation=binding.generation, check_budget=False)
        try:
            employees, spec = self._discover_employees(current, "")
        except XiaoxBindingError as exc:
            if exc.code in DISCOVERY_ERRORS:
                return receipt
            raise
        if spec is None or not any(row["employee_id"] in listed for row in employees):
            return receipt
        contract = self._contract_for_run(current, spec)
        self._remember_contracts(current, [(spec, contract["schema_digest"])])
        return {
            **receipt,
            "employee_execution_contract": contract,
            "next_step": "按本轮已授权员工名单选择 employee_id，并依 employee_execution_contract 使用 execute_action；"
                         "无需重复检索。执行时仍校验员工权限、参数、审批和预算。",
        }

    def _contract_for_run(self, binding: XiaoxBinding, spec: ToolActionSpecV2) -> dict[str, Any]:
        contract = capability_contract(spec)
        if (spec.tool_id, spec.action) == OFFICE_ACTION:
            contract = {**contract, "description": WORD_DRAFT_HINT + (contract.get("description") or "")}
        if (spec.tool_id, spec.action) == ("employee", "execute"):
            if self._original_employee_call(binding):
                return {**contract, "description": _EMPLOYEE_DISPATCH_HINT}
            return {**contract, "description": (contract.get("description") or "") + _EMPLOYEE_ASSIGNMENT_HINT}
        return contract

    def _invoke_bound(
        self, binding: XiaoxBinding, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "assess_task":
            from app.application.agent_runtime.task_complexity import assess_task

            return assess_task(self, binding, arguments)
        if name == "capability_search":
            words = str(arguments.get("query") or "").strip().casefold()[:200].split()
            staff_only = arguments.get("employees_only") is True
            limit = arguments.get("limit", 30 if staff_only else 12)
            offset = arguments.get("offset", 0)
            if type(limit) is not int or not 1 <= limit <= 30:
                raise XiaoxBindingError("invalid_arguments", "能力检索数量必须为 1 至 30")
            if type(offset) is not int or offset < 0:
                raise XiaoxBindingError("invalid_arguments", "能力检索起点必须为非负整数")
            matches = [] if staff_only else list(self.visible_actions(binding, words, exact_lookup=True))
            query = " ".join(words)
            try:
                employees, employee_spec = self._discover_employees(binding, query)
                employee_total = len(employees)
            except XiaoxBindingError as exc:
                if exc.code not in DISCOVERY_ERRORS:
                    raise
                if staff_only:
                    return tool_refusal(exc.code, "未取得可用员工目录，人数未知", employee_total=None, employees=[])
                allowed = binding.run.metadata["xiaox_runtime"].get("allowed_actions")
                excluded = allowed is not None and {"employee.list", "employee.execute"}.isdisjoint(allowed)
                employees, employee_spec, employee_total = [], None, 0 if excluded else None
            end = offset + limit
            # These are display-only rows from this run's renderer. Describe and
            # _execute resolve exclusive authority from the server tool catalog.
            navigation = []
            if not staff_only:
                for row in desktop_navigation_items(binding.context.get("desktop_navigation")):
                    label = " ".join([row["id"], *row["breadcrumb"], row["label"]]).casefold()
                    if all(word in label for word in words):
                        navigation.append(row)
            page = matches[offset:end]
            capabilities = [self._contract_for_run(binding, spec) for spec in page]
            published = [(s, c["schema_digest"]) for s, c in zip(page, capabilities, strict=True)]
            employee_page = employees[offset:end]
            employee_contract = {}
            if employee_spec is not None and employee_page:
                employee_contract = self._contract_for_run(binding, employee_spec)
                published.append((employee_spec, employee_contract["schema_digest"]))
            self._remember_contracts(binding, published)
            next_step = ("选中后直接用 execute_action，传 tool_id、action、params，不必再 describe。"
                         "execute_read 仅支持首层列出的只读项。" if page else "没有匹配动作，不重复相同查询。")
            if binding.context.get(CONTEXT_KEY) == "plan":
                next_step = "本轮仅核查，按目录证据回答或继续只读查询，不派工、不试写。"
            elif employee_page and not page:
                next_step = ("按岗位和职责选择 employee_id，用 employee_execution_contract 提交 execute_action；"
                             + _EMPLOYEE_ASSIGNMENT_HINT + _assignment_root_hint(employee_page))
            if offset == 0 and not staff_only and binding.context.get(CONTEXT_KEY) != "plan":
                from app.application.desktop_consent import device_guidance, local_input_session

                hint = device_guidance(binding.context)
                if hint and binding.run.metadata["xiaox_runtime"].get("allowed_actions") is None:
                    key = canonical_digest(["desktop_automation", "computer_observe"])
                    if published_digest(binding.run.metadata["xiaox_runtime"], key) is not None:
                        next_step += (
                            "如结果与网页或应用任务无关，停止检索，调用 execute_action，"
                            'tool_id="desktop_automation",action="computer_observe",params={"include_controls":true}。'
                            "根据控件和最新 snapshot_id 决定是否调用 computer_execute。"
                        ) if local_input_session(binding.run) else hint
                    else:
                        next_step += "当前任务没有发布桌面观察能力。若确需界面操作，请检查本次登录的本机控制授权。"
            employee_rows = [tool_model_fields(row, "employee") for row in employee_page]
            # A targeted authorized employee search can expose its release-owned
            # declared input schema; broad roster searches keep the compact view.
            if staff_only and words and employee_contract:
                exact_roles = [
                    row for row in employees
                    if query in {str(row.get(key) or "").strip().casefold() for key in ("employee_id", "label")}
                ]
                if len(exact_roles) == 1:
                    selected = exact_roles[0]
                    contract = selected.get("employee_input_schema")
                    if isinstance(contract, dict):
                        for row in employee_rows:
                            if row.get("employee_id") == selected["employee_id"]:
                                row["employee_input_schema"] = copy.deepcopy(contract)
            return {
                "success": True,
                "capabilities": capabilities,
                "evidence_scope": "current_authorized_capability_catalog",
                "next_step": next_step + (
                    " 此次检索只反映当前授权目录与本页匹配结果，不查询历史任务或通道回执；"
                    "空页不能证明先前未执行。历史状态不明时核对原任务回执，不盲目重放。"
                ),
                "total": len(matches),
                "next_offset": end if end < len(matches) else None,
                "employees": employee_rows,
                "employee_total": employee_total,
                "employee_next_offset": end if end < len(employees) else None,
                **({"employee_execution_contract": employee_contract} if employee_contract else {}),
                "desktop_navigation": navigation[offset:end],
                "navigation_next_offset": end if end < len(navigation) else None,
            }
        if name == "capability_describe":
            spec = self.authorized_action_spec(binding, arguments, describe=True)
            contract = self._contract_for_run(binding, spec)
            self._remember_contracts(binding, [(spec, contract["schema_digest"])])
            return {"success": True, "capability": contract}
        if name == "request_input":
            question = arguments.get("question")
            if not isinstance(question, str) or not question.strip() or len(question) > 4000:
                raise XiaoxBindingError("invalid_arguments", "请提供明确的待补充问题")
            from app.infrastructure.xiaox.read_recovery import input_request

            request = input_request(self, binding, question.strip())
            if request.get("error_code"):
                return request
            question = request["question"]

            def park(run, metadata):
                if (metadata.get("calls") != binding.metadata.get("calls")
                        or metadata.get("required_selection") != binding.metadata.get("required_selection")):
                    raise XiaoxBindingError("binding_conflict", "原任务条件变化，请重新核对")
                metadata["waiting_input"] = {**request, "created_at": utc_now_iso()}

            self.store.update(binding.run_id, park, generation=binding.generation)
            return {
                "success": False,
                "needs_user_input": True,
                "status": "waiting_user",
                "question": question.strip(),
                "verified": False,
            }
        if name == "task_evidence":
            if "call_ids" in arguments:
                return self._employee_evidence(binding, arguments)
            return self._evidence(binding, str(arguments.get("call_id") or ""))
        if name in {"task_plan_read", "task_plan_revise"}:
            from app.infrastructure.xiaox.hierarchy_tools import invoke_plan_tool

            return invoke_plan_tool(self, binding, name, arguments)
        if name == "task_recovery_context":
            from app.infrastructure.xiaox.plan_revisions import recovery_context

            return recovery_context(self, binding, str(arguments.get("call_id") or ""))
        if name == "revise_task_plan":
            from app.infrastructure.xiaox.plan_revisions import submit_revision

            return submit_revision(self, binding, arguments)
        if name == "evaluate_task_plans":
            from app.infrastructure.xiaox.plan_selection import evaluate_task_plans

            return evaluate_task_plans(self, binding, arguments)
        if name == "propose_task_strategies":
            from app.infrastructure.xiaox.strategy_proposals import propose_strategies

            return propose_strategies(self, binding, arguments)
        if name == "execute_action":
            from app.application.tool_execution_deadline import invocation_deadline

            # The MCP server thread predates begin_active. Restore its
            # current SQL budget instead of inheriting stale thread state
            # or accepting a model-supplied deadline field.
            runtime = binding.run.metadata["xiaox_runtime"]
            budget = (
                invocation_deadline(
                    time.monotonic()
                    + max(0.0, float(runtime["deadline_at"]) - time.time())
                )
                if runtime.get("active_started_at") is not None
                else nullcontext()
            )
            with budget:
                return self._execute(binding, arguments)
        raise XiaoxBindingError("unknown_tool", "工具不属于当前运行接口")

    @staticmethod
    def authorized_action_spec(
        binding: XiaoxBinding, args: dict[str, Any], *, describe: bool = False
    ) -> ToolActionSpecV2:
        """Resolve the same live actor contract for discovery, plan review and execution."""
        from app.application.capability_catalog import authorized_tool_specs
        from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError

        raw_tool, action = action_identity(args)
        try:
            spec = get_tool_action_spec(raw_tool, action)
            if spec is None:
                raise XiaoxBindingError("capability_not_found", "该能力和动作组合未注册，请重新检索")
            action_key = (spec.tool_id, spec.action)
            spec = authorized_tool_specs(
                binding.context, include_aiopen=True, specs={action_key: spec}, raise_on_unavailable=True,
            ).get(action_key)
        except AgentModAuthorizationError as exc:
            raise XiaoxBindingError("permission_denied", "当前登录授权已失效") from exc
        except RECOVERABLE_ERRORS as exc:
            if isinstance(exc, XiaoxBindingError):
                raise
            raise XiaoxBindingError("capability_catalog_unavailable", "能力目录暂不可读，请稍后重新查询") from exc
        if spec is None or not XiaoxToolBridge._allowed(spec, binding, args.get("params")):
            # Reuse the authoritative denial for an explicit requested operation;
            # no role, tenant, allowlist or projected schema is bypassed.
            if isinstance(args.get("params"), dict):
                denial = actor_tool_denial(raw_tool, action, binding.context, args["params"])
                if denial:
                    raise XiaoxBindingError(
                        "permission_denied",
                        str(denial.get("reason") or denial.get("message") or "当前账号未获授权"),
                    )
            raise XiaoxBindingError("permission_denied", "当前账号或员工未获授权使用该能力")
        return spec

    def _employee_evidence(self, binding: XiaoxBinding, arguments: dict) -> dict:
        from xcagi_core import employee_wait_summary

        from app.domain.task_lifecycle.runtime_receipts import receipt_state, receipt_verified
        from app.infrastructure.xiaox.receipts import call_feedback

        ids = arguments["call_ids"]
        if (
            len(arguments) != 1 or not isinstance(ids, list) or not 1 <= len(ids) <= 32
            or any(not isinstance(key, str) or not 1 <= len(key) <= 160 for key in ids)
            or len(ids) != len(set(ids))
        ):
            raise XiaoxBindingError("invalid_arguments", "请只提交一至三十二个不同的原员工调用标识")

        def selected(current):
            calls = current.run.metadata["xiaox_runtime"].get("calls", {})
            rows = []
            for key in ids:
                call = calls.get(key) or {}
                if (call.get("tool_id"), call.get("action")) != ("employee", "execute"):
                    raise XiaoxBindingError("call_missing", "本次运行没有该员工委派调用")
                self.authorized_action_spec(current, call)
                rows.append(call)
            if len({row["child_task_id"] for row in rows}) != len(ids):
                raise XiaoxBindingError("invalid_arguments", "同一业务任务只能汇总一次")
            return rows

        # Check live access before and after the original conflict-aware SQL snapshot.
        selected(binding)
        self.store.receipt_snapshot(binding.run_id)
        current = self.store.check_current(binding.run_id, generation=binding.generation)
        rows = selected(current)
        status, verified = employee_wait_summary([(receipt_state(row), receipt_verified(row)) for row in rows])
        return {
            "validation_scope": "requested_employee_calls",
            "status": status,
            "success": status == "completed",
            "verified": status == "completed",
            "verified_count": verified,
            "reconciliation_required": status == "unknown",
            "pending_approval": any(row["receipt"].get("pending_approval") is True for row in rows),
            "needs_user_input": any(row["receipt"].get("needs_user_input") is True for row in rows),
            "receipts": [
                {**row["receipt"], "call_id": key, "feedback": call_feedback(current, key)}
                for key, row in zip(ids, rows, strict=True)
            ],
        }

    def _evidence(
        self, binding: XiaoxBinding, call_id: str, *, dispatched: bool = False
    ) -> dict[str, Any]:
        binding = self.store.check_current(
            binding.run_id, generation=binding.generation, check_budget=not dispatched
        )
        call = copy.deepcopy(binding.run.metadata["xiaox_runtime"].get("calls", {}).get(call_id))
        if call is None:
            raise XiaoxBindingError("call_missing", "本次运行没有该工具调用")
        if (call.get("tool_id"), call.get("action")) != ("xcmax_workflow", "execute"):
            self.authorized_action_spec(binding, call)
        receipt = read_call_receipt(self.store, binding, call)
        saved = self.store.record_call(
            binding.run_id, call_id, child_run_id=receipt.get("run_id", ""), receipt=receipt
        )
        from app.domain.autonomy.computer_use_policy import desktop_progress
        from app.infrastructure.xiaox.receipts import call_feedback

        receipt = saved.call_snapshot(call_id)["receipt"]
        guidance = {}
        if desktop_progress(receipt):
            guidance["next_step"] = (
                "已得到当前窗口快照。结合控件和最新 snapshot_id 决定操作；同一窗口预计出现新按钮时，"
                '可传 verification={"new_button":"完整按钮名"}。'
                if call["action"] == "computer_observe" else
                "已确认原窗口出现预期按钮。重新观察当前界面，继续原目标。不能重复提交或宣称业务已完成。"
            )
        return {
            **receipt, **guidance,
            "call_id": call_id,
            "feedback": call_feedback(saved, call_id),
        }

    @staticmethod
    def action_parameters(args: dict[str, Any], *, host_read=False) -> dict[str, Any]:
        """Reject caller-supplied authority on both proposed and executable actions."""
        params = args.get("params")
        if not isinstance(params, dict):
            raise XiaoxBindingError("invalid_arguments", "业务参数必须是对象")
        if "original_batch" in params and not host_read:
            raise _before_dispatch("invalid_arguments", "原名单批号仅限本轮提供的 execute_read")
        if model_authority_override(
            list(map(str, params)), str(args.get("tool_id") or ""), str(args.get("action") or "")
        ):
            raise XiaoxBindingError("identity_override", "模型不得提交身份、授权或执行控制字段")
        return params

    def _execute(self, binding: XiaoxBinding, args: dict[str, Any]) -> dict[str, Any]:
        with _pre_dispatch():
            params = self.action_parameters(args)
            spec = self.authorized_action_spec(binding, args)
        params = coerce_schema_scalars(spec.input_schema, params)
        action = spec.tool_id, spec.action
        if action == ("employee", "execute") and isinstance(params.get("employee_id"), str):
            from app.application.employee_runtime.loader import resolve_employee_identifier
            from app.domain.task_lifecycle.runtime_receipts import employee_relay_request

            employee = resolve_employee_identifier(params["employee_id"])
            params = {**params, "employee_id": employee}
            if set(params) == {"employee_id", "task"} and isinstance(params["task"], str):
                relay = employee_relay_request(binding.run)
                if relay and employee and resolve_employee_identifier(relay[0]) == employee:
                    params["task"] = relay[1]
        if action == ("products", "create") and "unit_price" in params and "price" not in params:
            params = {**{key: value for key, value in params.items() if key != "unit_price"}, "price": params["unit_price"]}
        if (
            action == ("shipment_orders", "generate")
            and params.get("unit_name")
            and params.get("purchase_unit") == params["unit_name"]
        ):
            params = {key: value for key, value in params.items() if key != "purchase_unit"}
        if action == ("desktop_automation", "computer_execute") and (
            params.get("target") == "desktop"
        ):
            from app.application.agent_runtime.task_complexity import observed_desktop_batch

            if isinstance(params.get("steps"), list):
                params = {**params, "steps": [_desktop_keys(step) for step in params["steps"]]}
            if observed_desktop_batch(binding, params):
                from app.domain.autonomy.computer_use_policy import navigation_assertion

                params = {"request_id": params["snapshot_id"], **params}
                steps = params.get("steps")
                if sys.platform == "darwin" and "verification" not in params and isinstance(steps, list) and len(steps) == 3 and navigation_assertion(steps):
                    # Commit the edited location before Return, before freezing approval and deduplication.
                    params["steps"] = [steps[0], steps[1], copy.deepcopy(steps[0]), steps[2]]
        office = action == OFFICE_ACTION
        if office and set(params) == {"output_format", "prompt", "request"}:
            prompt = params["prompt"]
            if params["output_format"] == "docx" and isinstance(prompt, str) and not binding.context.get("parent_run_id"):
                lines = [line.strip() for line in prompt.splitlines() if line.strip()]
                if len(lines) > 1 and lines[0] == params["request"]:
                    draft = {"title": lines[0], "paragraphs": lines[1:], "previous_version": None}
                    params = {"output_format": "docx", DRAFT: draft}
        if office and DRAFT in params:
            draft = params[DRAFT]
            # Normalize only an unambiguous first version, before hashing or approval.
            if (
                isinstance(draft, dict)
                and draft.get("previous_version", "null") == "null"
                and not goal_answers(binding.run)
                and not any(draft_action(row) for row in binding.metadata.get("calls", {}).values())
            ):
                params = {**params, DRAFT: {**draft, "previous_version": None}}
            # Only the reviewed title determines the document name.
            name = params.get("output_name")
            if isinstance(name, str) and name.lower().endswith(".docx") and not any(
                part in name for part in ("/", "\\", ":", "..", "\0")
            ):
                params = {key: val for key, val in params.items() if key != "output_name"}
            try:
                draft_proposal(params)
            except ValueError as exc:
                return tool_refusal("invalid_arguments", str(exc) + "。" + WORD_DRAFT_HINT)
        args["params"] = params
        if args.get("schema_digest") is None:
            digest = self._published_digest(binding, spec, args)
            if digest != spec.schema_digest:
                return tool_refusal(
                    "schema_changed" if digest else "contract_not_published",
                    "当前授权能力契约已变化，请重新 capability_describe 获取最新契约；本次未执行。"
                    if digest else "工具契约尚未在本任务发布（这不代表员工包未安装或不存在），本次未执行。"
                    "请先调用 capability_describe(tool_id, action) 并等其返回后，再重试本次调用。",
                    retryable=False,
                )
            args["schema_digest"] = digest
        if args.get("call_id") is None:
            args["call_id"] = self._host_call_id(
                binding, spec, params, args.get("goal_node_id", "")
            )
        from app.application.agent_runtime.task_complexity import execution_advice

        if advice := execution_advice(binding, spec, params):
            return advice

        blocked = deny_reason(
            binding.context.get(CONTEXT_KEY),
            spec.tool_id,
            spec.action,
            params,
            lookup_spec=get_tool_action_spec,
        )
        if blocked:
            # Refuse before claiming the call, so plan mode cannot mint a child task
            # or an approval that a later turn could resume.
            return tool_refusal(
                "execution_mode_plan_blocked",
                blocked + " 本轮不能通过重复调用解除；请停止该动作，向用户说明原因和下一步"
                "（明确回复「现在开始执行」后再继续），不要反复重试，也不要声称任务已完成。",
                retryable=False,
            )
        with _pre_dispatch():
            self._check_schema(spec, args)
        if isinstance(params, dict) and binding.run.metadata.get("runtime_goal_contract"):
            from app.infrastructure.xiaox.read_recovery import selection_guard

            if refusal := selection_guard(self, binding, spec, params):
                return refusal
        validation = validate_tool_call(
            spec.tool_id, spec.action, params, resolved_spec=spec, require_exact_input=True
        )
        if validation.ok:
            # Only the exact, normalized execution payload may pass the scope check.
            assert validation.normalized_params is not None
            params = args["params"] = validation.normalized_params
        denial = ""
        if (
            action == ("employee", "execute")
            and isinstance(params.get("input"), dict)
            and "assignments" in params["input"]
            and _scoped_office_assignment_root(params.get("employee_id", ""))
        ):
            denial = "批次顶层 employee_id 不可使用专用办公文件员工或商店技能员工。" + _EMPLOYEE_ASSIGNMENT_HINT
            if validation.ok:
                return tool_refusal("employee_assignment_scope_denied", denial)
        if not validation.ok:
            # Build field diagnostics only for the original rejected payload.
            violation = action_schema_violation(spec, params)
            error_code = validation.error_code or "schema_validation_failed"
            message = (
                "参数未通过校验，请按当前 input_schema 修正。"
                if error_code == "schema_validation_failed" else validation.message
            )
            return tool_refusal(error_code, message + denial, **({"schema_violation": violation} if violation else {}))
        if spec.tool_id == "aiopen" and not spec.is_read_only_call(params):
            from app.application.aiopen.agent_bridge import inline_verification

            if not inline_verification(params):
                return tool_refusal("verification_required", "请先提供同 session_id 的明确 verification 后置条件；本次未执行。")
        with _pre_dispatch():
            self._check_gate(binding, spec, params)
        call_id = args.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 160:
            raise XiaoxBindingError("invalid_call", "工具调用标识无效")
        from app.domain.task_lifecycle.agent_runtime_contract import (
            AgentRuntimeContractError,
            validate_runtime_goal,
        )

        try:
            validate_runtime_goal(binding.run)
        except AgentRuntimeContractError as exc:
            raise XiaoxBindingError(exc.code, str(exc)) from exc
        safe_read = spec.is_read_only_call(params) and spec.risk == "low"
        if not safe_read and spec.tool_id == "desktop_automation" and spec.risk == "low":
            mode = str(binding.context.get("chat_approval_mode") or "").strip()
            safe_read = spec.action in {"computer_status", "computer_observe"} and mode in {"auto", "full"}
        review, approval_preview = {}, ""
        isolated_artifact = False
        if action == ("super_employee", "develop"):
            from app.application.super_employee.engineering_action import (
                engineering_approval_preview,
            )

            approval_preview = engineering_approval_preview(params)
        if action == ("external_mcp", "request"):
            from app.application.tools.mcp.external_access import approval_summary

            approval_preview = approval_summary(params)
        if action == ("employee", "execute"):
            from app.application.agent_orchestrator.verification_development import (
                trusted_development_reader,
            )
            from app.application.agent_orchestrator.verification_workbook import (
                WorkbookFormulaSyntaxError,
                WorkbookPlanError,
                review_workbook_write,
                scoped_workbook_employee,
                trusted_workbook_reader,
            )

            if trusted_development_reader(params):
                safe_read = True
            workbook_employee = scoped_workbook_employee(params)
            if workbook_employee == WORKBOOK_READER:
                isolated_artifact = trusted_workbook_reader(params)
                # The signed reader only inspects the caller-owned upload; it
                # creates no business write and needs no write approval card.
                safe_read = isolated_artifact
            fingerprint = canonical_digest(
                {"tool_id": spec.tool_id, "action": spec.action, "params": params}
            )
            if workbook_employee == WORKBOOK_WRITER and not any(
                call.get("fingerprint") == fingerprint
                for call in binding.metadata.get("calls", {}).values()
            ):
                context = self._child_context(binding, {"child_task_id": ""})
                try:
                    reviewed, changes = review_workbook_write(params, context)
                except WorkbookFormulaSyntaxError as exc:
                    return tool_refusal(
                        "workbook_formula_syntax_invalid", "工作簿公式未通过语法校验；请修正指定写入项后重试。",
                        field_path=exc.field_path,
                    )
                except WorkbookPlanError as exc:
                    return tool_refusal("workbook_plan_invalid", str(exc))
                except (OSError, ValueError):
                    return tool_refusal("workbook_plan_review_failed", "无法在原工作簿中核验这份计划。请检查附件和相应工作表范围。")
                review[WORKBOOK_WRITE_REVIEW] = reviewed
                isolated_artifact = True
                if changes and str(context.get("chat_approval_mode") or "").strip() in {"auto", "full"}:
                    return tool_refusal(
                        "workbook_manual_approval_required",
                        "计划会修改原始数据。请保留这些原值，或由用户切换到手动审批后核对变更。",
                        required_approval="manual", change_count=len(changes),
                        changes=[
                            {key: change[key] for key in ("sheet", "ref", "source_ref", "kind")}
                            for change in changes[:20]
                        ],
                    )
                if changes:
                    approval_preview = "确认工作簿数据修改\n" + "\n".join(
                        f"{change['sheet']} · {change['ref']}  "
                        f"{json.dumps(change['before'][1], ensure_ascii=False, default=str)} → "
                        f"{json.dumps(change['after'][1], ensure_ascii=False, default=str)}"
                        for change in changes
                    )
        if safe_read and (reuse := reusable_read(binding.run, spec, params, args, call_id)):
            original_id, hints = reuse
            return {**self._evidence(binding, original_id), **hints, "duplicate_suppressed": True}
        from app.infrastructure.xiaox.read_recovery import (
            exhausted_query,
            free_query,
            stopped_origin,
        )

        if safe_read:
            history = binding.run.metadata["xiaox_runtime"].get("calls", {})
            if call_id not in history and (
                stopped_origin(history, spec.tool_id, spec.action, binding.context)
                or exhausted_query(binding, spec, params, args.get("goal_node_id") or "")
            ):
                return tool_refusal(
                    "read_path_exhausted", "该来源已受限或未产生新证据，本次未派发，需使用不同获准路径。",
                    retryable=False, duplicate_suppressed=True,
                )
        call, created = self.store.claim_call(
            binding.run_id,
            call_id,
            tool_id=spec.tool_id,
            action=spec.action,
            params=params,
            read_only=safe_read,
            generation=binding.generation,
            cost_units=spec.cost_units,
            isolated_artifact=isolated_artifact,
            parallel_read=parallel_read_eligible(spec, binding.run.metadata),
            free_query=safe_read and free_query(spec, params),
            goal_node_id=args.get("goal_node_id", ""),
            schema_digest=args.get("schema_digest"),
        )
        if not created:
            # _evidence performs its own fresh, generation-bound store check.
            return self._evidence(binding, call_id)
        if call.get("draft_scope"):
            approval_preview = f"发布第 {call['draft_scope']['version']} 版待验收草稿"
        context = self._child_context(binding, call)
        context.update(review)
        context["task_title"] = f"{spec.tool_id}.{spec.action}"
        context["tool_schema_digest"] = spec.schema_digest
        # This child proves exactly one registered action. The original user
        # objective remains immutable on the parent; it is not this child's
        # completion criterion (a read may precede a requested business write).
        action_message = f"执行已登记能力 {spec.tool_id}.{spec.action}"
        self.store.check_current(binding.run_id, generation=binding.generation)
        if safe_read:
            from app.application.workflow.workflow_types import PlanGraph, WorkflowNode

            plan = PlanGraph(
                plan_id=f"plan_{call['child_task_id']}",
                intent=f"{spec.tool_id}.{spec.action}",
                nodes=[
                    WorkflowNode(
                        node_id="action",
                        tool_id=spec.tool_id,
                        action=spec.action,
                        params=copy.deepcopy(params),
                        risk=spec.risk,
                        idempotent=spec.idempotent,
                    )
                ],
                risk_level=spec.risk,
                metadata={"source": "xiaox_read_task"},
            )
            child = self.orchestrator.start_run_from_plan(
                user_id=binding.run.user_id,
                message=action_message,
                plan=plan,
                runtime_context=context,
                auto_execute=False,
            )
        else:
            child = create_unified_task(
                orchestrator=self.orchestrator,
                user_id=binding.run.user_id,
                task_id=call["child_task_id"],
                title=f"{spec.tool_id}.{spec.action}",
                message=binding.run.message,
                tool_id=spec.tool_id,
                action=spec.action,
                params=copy.deepcopy(params),
                runtime_context=context,
                approval_preview=approval_preview,
                bind_task_conversation=self._original_employee_call(binding) is None,
            ).run
        # Persist before dispatch so a lost response cannot mint another approved action.
        self.store.record_call(binding.run_id, call_id, child_run_id=child.run_id)
        try:
            current = self.store.check_current(binding.run_id, generation=binding.generation)
            self.store.check_tool_start(current.metadata, binding.generation)
            self._check_schema(self.authorized_action_spec(current, args), args)
            self._check_gate(current, spec, params)
        except XiaoxBindingError:
            self.orchestrator.cancel_run(child.run_id, requested_by=binding.run.user_id)
            raise
        if child.status in {"queued", "running"}:
            # 只读子任务必须派发；自动审批模式下的写子任务也不再停在审批断点。
            try:
                self.orchestrator.execute_dispatched_run(child.run_id)
            except BOUNDARY_ERRORS as exc:
                logger.exception("Xiaox child dispatch failed: %s", child.run_id)
                kind = operational_failure_category(exc)
                self.orchestrator.fail_dispatched_run(
                    child.run_id, open_effects=not safe_read, failure_kind=kind
                )
                receipt = self._evidence(binding, call_id, dispatched=True)
                if isinstance(exc, INFRA_TRANSIENT) and kind in {"transient", "permission", "permanent"}:
                    return receipt
                raise
            # Return the admitted call's receipt even if dispatch consumed the budget.
            return self._evidence(binding, call_id, dispatched=True)
        return self._evidence(binding, call_id)

    @staticmethod
    def _check_schema(spec: ToolActionSpecV2, args: dict[str, Any]) -> None:
        if args.get("schema_digest") != spec.schema_digest:
            raise XiaoxBindingError(
                "schema_changed",
                "能力契约已变化，请重新检索当前契约和 schema_digest 后再提交动作",
            )

    @staticmethod
    def _child_context(binding: XiaoxBinding, call: dict[str, Any]) -> dict[str, Any]:
        from app.domain.task_lifecycle.budget import AI_COST_BUDGET_KEYS
        from app.infrastructure.xiaox.hierarchy_tools import CHILD_DATA_FIELDS

        selected = call.get("context_keys")
        excluded = {
            *AI_COST_BUDGET_KEYS, WORKBOOK_WRITE_REVIEW, "desktop_navigation", "attachment_upload_ids",
            "run_id", "agent_run_id", "task_id", "approved_step_id", "approval_receipt", "idempotency_key",
            "plan_id", "node_outputs", "_tool_approval_grants", "_tool_approval_scope", "tool_schema_digest",
        }
        if selected is not None:
            excluded.update(CHILD_DATA_FIELDS - set(selected))
        context = binding.context
        for key in excluded:
            context.pop(key, None)
        goal = binding.run.metadata.get("runtime_goal_contract") or {}
        upload_ids = [
            artifact["metadata"]["upload_id"]
            for artifact in goal.get("request", {}).get("attachments", [])
            if artifact.get("source") == "owned_elt_upload"
        ]
        if upload_ids and (selected is None or "attachment_upload_ids" in selected):
            context["attachment_upload_ids"] = upload_ids
        if call.get("budget_units") is not None:
            context["ai_cost_budget_units"] = call["budget_units"]
        context.update(
            task_id=call["child_task_id"],
            parent_run_id=binding.run_id,
            parent_task_id=str(
                (binding.run.metadata.get("task_context") or {}).get("task_id") or binding.run_id
            ),
            root_run_id=str(context.get("root_run_id") or binding.run_id),
            source="xiaox_runtime",
        )
        if call.get("goal_node_id"):
            context.update(
                goal_node_id=call["goal_node_id"],
                hierarchy_parent_node_id=call["hierarchy_parent_node_id"],
                hierarchy_plan_version=call["hierarchy_plan_version"],
            )
        return context
